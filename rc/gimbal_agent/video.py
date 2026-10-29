"""The MK15 sends the camera's video to the client's server: no laptop, no HDMI cable.

Only when the control room says this drone's video comes from its MK15 ("Video from: MK15
remote"); otherwise the laptop sends it and this does nothing, not even open the camera.

  camera (RTSP, H.264) --reader thread--> FrameQueue --sender thread--> server (RTMP, as OBS)

Why it stays sharp and doesn't stall (what went wrong with earlier phone-side streaming):
  * the camera's own H.264 is passed on as is, never decoded or re-encoded: full camera
    quality, and almost no CPU, so the MK15's own screen doesn't stutter either;
  * reading the camera never waits for the upload: a slow mobile link can't hold up the
    camera's stream (which would freeze the picture on the MK15 too);
  * if the upload falls behind by more than MAX_LAG_MS, the waiting frames are dropped and
    sending resumes at the next keyframe: a short skip instead of a growing delay or a
    smeared picture; the drops are counted in the log so the bitrate can be set to fit.
    When that keeps happening (a weak mobile link), up to SLOW_LAG_MS is allowed instead:
    a bit more delay rather than a picture that keeps freezing; MAX_LAG_MS is tried again
    after FAST_AGAIN_MS without a skip;
  * the camera is asked for a bitrate a mobile uplink keeps up with (camera_codec.MOBILE_KBPS);
  * lost connections are retried within seconds, and the server is looked up again every
    CHECK_EVERY_S, so a restarted server (new IP) or a switch back to the laptop is followed.

Fault isolation: its own threads; any error here never touches gimbal control.
"""

import collections
import logging
import socket
import threading
import time

from .camera_codec import CameraCodec, switch_to_h264
from .gimbal import bind_to_drone_link
from .rtmp import RtmpError, RtmpPublisher
from .rtsp import RtspClient, RtspError, UnsupportedCodec, size_of

log = logging.getLogger("video")

CAMERA_URLS = ("rtsp://192.168.144.25:8554/main.264",     # ZR10, A8 mini, A2 mini
               "rtsp://192.168.144.25:8554/video1")       # ZT6, ZT30, ZR30
CHECK_EVERY_S = 30.0          # ask central where to send (new IP, laptop/MK15 switch)
RETRY_S = (2.0, 5.0, 10.0)    # waits after failures in a row
MAX_LAG_MS = 500              # upload this far behind the camera: skip to the next keyframe
                              # (1500 let the picture trail the camera by 1.5 s: aiming felt slow)
SLOW_LAG_MS = 1500            # ... unless skips keep coming: then this far (fewer freezes)
SLOW_AFTER = 2                # skips within SLOW_WINDOW_MS that mean "the link can't keep up"
SLOW_WINDOW_MS = 20000
FAST_AGAIN_MS = 300000        # this long without a skip: back to MAX_LAG_MS
TUNE_EVERY_S = 600.0          # asking the camera for a lower bitrate: at most this often
STATS_EVERY_S = 30.0


class FrameQueue:
    """Frames from the camera waiting to be sent. Never blocks the camera side."""

    def __init__(self, max_lag_ms=MAX_LAG_MS, slow_lag_ms=SLOW_LAG_MS):
        self.fast_ms, self.slow_ms = max_lag_ms, max(slow_lag_ms, max_lag_ms)
        self.max_lag_ms = max_lag_ms
        self.frames = collections.deque()
        self.cond = threading.Condition()
        self.need_key = True
        self.dropped = 0
        self.skips = collections.deque()              # camera times of recent skips

    def put(self, frame):
        with self.cond:
            if self.frames and frame.ts_ms - self.frames[0].ts_ms > self.max_lag_ms:
                self.dropped += len(self.frames)          # the upload can't keep up
                self.frames.clear()
                self.need_key = True
                self._skipped(frame.ts_ms)
            else:
                self._maybe_fast_again(frame.ts_ms)
            if self.need_key and not frame.key:
                self.dropped += 1
                return
            self.need_key = False
            self.frames.append(frame)
            self.cond.notify()

    def get(self, timeout):
        with self.cond:
            if not self.frames:
                self.cond.wait(timeout)
            return self.frames.popleft() if self.frames else None

    def restart(self):
        """After a new connection: start again from a keyframe."""
        with self.cond:
            self.frames.clear()
            self.need_key = True
            self.skips.clear()                        # (a new camera session's times start anew)

    def _skipped(self, ts_ms):
        self.skips.append(ts_ms)
        while self.skips and ts_ms - self.skips[0] > SLOW_WINDOW_MS:
            self.skips.popleft()
        if self.max_lag_ms < self.slow_ms and len(self.skips) >= SLOW_AFTER:
            self.max_lag_ms = self.slow_ms
            log.info("[VIDEO] the upload keeps falling behind: allowing up to %.1f s of delay "
                     "instead of skipping", self.slow_ms / 1000)

    def _maybe_fast_again(self, ts_ms):
        if self.max_lag_ms == self.fast_ms:
            return
        last = self.skips[-1] if self.skips else None
        if last is None or ts_ms < last:              # camera clock restarted
            self.skips.clear()
            self.skips.append(ts_ms)
        elif ts_ms - last >= FAST_AGAIN_MS:
            self.max_lag_ms = self.fast_ms
            self.skips.clear()
            log.info("[VIDEO] no skips for %.0f min: back to at most %.1f s of delay",
                     FAST_AGAIN_MS / 60000, self.fast_ms / 1000)


class Timeline:
    """Camera frame times -> the server's decode time (only counts up) and display offset.

    Without B-frames (the usual for these cameras) decode time = display time, offset 0.
    With B-frames, frames arrive in decode order with display times that go back a little;
    the decode clock then runs `reorder` ms behind the display clock. A jump back of more
    than a second is the camera restarting its clock: the timeline just carries on."""

    def __init__(self):
        self.base = None
        self.top = 0              # latest display time so far
        self.reorder = 0
        self.last_dts = -1
        self.b_frames = False

    def place(self, ts_ms):
        if self.base is None:
            self.base = ts_ms
        t = ts_ms - self.base
        if t < self.top - 1000:                           # camera clock restarted
            self.base = ts_ms - self.top - 33
            t = self.top + 33
        if t < self.top:
            if not self.b_frames:
                log.info("[VIDEO] the camera uses B-frames: decode and display times kept apart")
                self.b_frames = True
            self.reorder = max(self.reorder, self.top - t)
        self.top = max(self.top, t)
        dts = max(self.last_dts + 1, t - self.reorder)
        self.last_dts = dts
        return dts, max(0, t + self.reorder - dts)


def _size(params):
    size = size_of(params)
    return f"{size[0]}x{size[1]}" if size else "?"


def _parameter_set(nal, codec):
    """SPS/PPS (and VPS) go in the stream's header, not in every frame."""
    if codec == "H265":
        return len(nal) > 1 and (nal[0] >> 1) & 0x3F in (32, 33, 34)
    return nal[0] & 0x1F in (7, 8)


def h265_key(stream_key):
    """'drone?user=..&pass=..' -> 'drone_h265?user=..&pass=..': the server converts that path
    into 'drone' (H.264) for browsers and the AI worker."""
    path, sep, query = stream_key.partition("?")
    return f"{path}_h265{sep}{query}"


def _camera_connect_direct(host, port, timeout):
    return socket.create_connection((host, port), timeout=min(timeout, 3.0))


def _camera_connect_over_link(host, port, timeout):
    """Like the gimbal: tie the camera connection to the drone link when Wi-Fi is on."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    bound, how = bind_to_drone_link(sock)
    if bound is None:
        sock.close()
        raise OSError(how)
    if bound is not sock:
        sock.close()
    bound.settimeout(timeout)
    bound.connect((host, port))
    return bound


class VideoSender:
    def __init__(self, discovery, camera_urls=None, rtsp_factory=RtspClient, rtmp_factory=RtmpPublisher,
                 connectors=(_camera_connect_direct, _camera_connect_over_link), clock=time.monotonic,
                 check_every_s=CHECK_EVERY_S, fix_codec=None, tune_bitrate=None, view=None):
        self.discovery = discovery
        self.camera_urls = list(camera_urls or CAMERA_URLS)
        self.rtsp_factory, self.rtmp_factory = rtsp_factory, rtmp_factory
        self.connectors = list(connectors)
        self.clock = clock
        self.check_every_s = check_every_s
        # a camera sending H.265 is asked to send H.264 (the ZT6 has no such setting in the SIYI app)
        self.fix_codec = fix_codec or (lambda: switch_to_h264(CameraCodec()))
        self._codec_tried_at = None
        self._codec_result = ""
        # an H.264 camera is asked for a mobile bitrate (service.py passes lower_bitrate); None: never
        self.tune_bitrate = tune_bitrate
        self._tuned_at = None
        # the ZT6/ZT30 view picked in the portal (the gimbal's; None: not known). In "split" (Both)
        # a ZT6 sends H.265 by design, and asking it for H.264 there stopped its video until it
        # was switched off and on (bard Drone 2, 2026-10-29): there it is sent as it is
        self.view = view or (lambda: None)
        self.queue = FrameQueue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self.target = None            # discovery.Ingest, or None: don't send
        self.camera = None            # the open RtspClient
        self.camera_ok = None         # (url, connector) that worked last
        self.params = None            # ("H264", sps, pps) / ("H265", vps, sps, pps), set in one step
        # the camera can't be switched to H.264 (bard's ZR10): send its H.265 to "<stream>_h265",
        # the server converts it (edge/transcode.py)
        self.h265_passthrough = False
        self.state, self.detail = "off", ""
        self.off_reason = "server"    # why not sending: "laptop" (control room) or "server" (none now)
        self.stats = {"frames_in": 0, "frames_out": 0, "bytes_out": 0}
        self.kbps = 0.0
        self.threads = []

    # ------------------------------------------------------------------ what the app shows
    def summary(self):
        """One line for the MK15's screen."""
        return {"off": "Video: sent by the laptop" if self.off_reason == "laptop" else "Video: waiting for the server",
                "camera": f"Video: no camera picture ({self.detail})" if self.detail else "Video: connecting to the camera...",
                "connecting": "Video: connecting to the server...",
                "sending": f"Video: sending {self.kbps / 1000:.1f} Mbps"
                           + (" (H.265, converted on the server)" if self._sending_h265() else ""),
                "error": f"Video: {self.detail}"}.get(self.state, "Video: ...")

    def _sending_h265(self):
        params = self.params
        return bool(params) and params[0] == "H265"

    def _set(self, state, detail=""):
        if (state, detail) != (self.state, self.detail):
            if state in ("error", "camera") and detail:
                log.warning("[VIDEO] %s", detail)
            self.state, self.detail = state, detail

    # ------------------------------------------------------------------ threads
    def start(self):
        for name, fn in (("video-target", self._target_loop), ("video-camera", self._camera_loop),
                         ("video-send", self._send_loop)):
            t = threading.Thread(target=self._guard(fn), daemon=True, name=name)
            t.start()
            self.threads.append(t)
        return self

    def stop(self):
        self._stop.set()
        self._wake.set()
        with self.queue.cond:
            self.queue.cond.notify_all()
        cam = self.camera
        if cam is not None:
            try:
                cam.close()
            except Exception:                  # stopping anyway
                pass
        for t in self.threads:
            t.join(timeout=3)

    def _guard(self, fn):
        def run():
            while not self._stop.is_set():
                try:
                    fn()
                    return
                except Exception:
                    log.exception("[VIDEO] %s failed - starting it again", fn.__name__)
                    self._stop.wait(RETRY_S[-1])
        return run

    def _target_loop(self):
        while not self._stop.is_set():
            self.refresh()
            self._wake.wait(self.check_every_s)
            self._wake.clear()

    def refresh(self):
        """Ask central (or the cache) where this camera's video should go now."""
        try:
            server = self.discovery.resolve()
        except Exception as e:
            log.warning("[VIDEO] lookup failed (%s) - keeping the current target", e)
            return
        new = server.video if server is not None else None
        self.off_reason = "laptop" if server is not None else "server"
        with self._lock:
            old, self.target = self.target, new
        if new != old:
            if new is None:
                log.info("[VIDEO] not sending: %s", "the laptop sends this drone's video" if server else
                         "no server right now")
            else:
                log.info("[VIDEO] sending this drone's video to %s", new.server.split("//")[-1].rstrip("/"))

    def _target(self):
        with self._lock:
            return self.target

    # ------------------------------------------------------------------ camera side
    def _open_camera(self):
        tries = [self.camera_ok] if self.camera_ok else []
        tries += [(u, c) for u in self.camera_urls for c in self.connectors if (u, c) != self.camera_ok]
        errors = []
        for url, connector in tries:
            if self._stop.is_set() or self._target() is None:
                return None
            cam = self.rtsp_factory(url, connect=connector, allow_h265=self.h265_passthrough)
            try:
                cam.open()
            except UnsupportedCodec:
                cam.close()
                raise
            except (RtspError, OSError) as e:
                cam.close()
                errors.append(f"{url.rsplit('/', 1)[-1]}: {e}")
                continue
            if (url, connector) != self.camera_ok:
                log.info("[VIDEO] camera stream %s%s", url,
                         " (over the drone link)" if connector is not self.connectors[0] else "")
            self.camera_ok = (url, connector)
            return cam
        raise RtspError("; ".join(errors) or "camera not reachable")

    def _camera_loop(self):
        fails = 0
        while not self._stop.is_set():
            if self._target() is None:
                self._close_camera()
                self._stop.wait(1.0)
                continue
            try:
                if self.camera is None:
                    if self.state == "off":
                        self._set("camera")
                    self.camera = self._open_camera()
                    if self.camera is None:
                        continue
                    if getattr(self.camera, "codec", "H264") == "H265" and self._may_try_codec() \
                            and not self._in_both_view():
                        # direct H.264 has less delay than converting on the server: ask the camera
                        # again first (a swapped camera, or one that drifted back to H.265)
                        self._close_camera()
                        raise UnsupportedCodec("the camera sends H.265")
                    if getattr(self.camera, "codec", "H264") == "H264":
                        self._tune_soon()
                    self.queue.restart()
                frame = self.camera.read_frame()
                fails = 0
                params = self.camera.params
                if params and params[0] == "H264":
                    self._codec_tried_at = None         # H.264 flowing: a later H.265 may be fixed at once
                if params and self.params != params:
                    if self.params is not None and self.params[0] == params[0]:
                        # a new picture (ZT6 Thermal / Main / Both): the frames still waiting are of
                        # the old one; drop them here, so the new picture's first keyframe (usually
                        # this frame) starts the new stream instead of being thrown away with them
                        self.queue.restart()
                    self.params = params
                self.stats["frames_in"] += 1
                self.queue.put(frame)
            except UnsupportedCodec as e:
                self._close_camera()
                now = self.clock()
                if self._in_both_view():
                    if not self.h265_passthrough:
                        log.info("[VIDEO] Both view: the camera sends H.265 there - sending it as it is, "
                                 "the server converts it (no codec switch in this view)")
                    self.h265_passthrough = True
                    self._stop.wait(0.5)
                    continue
                if self._may_try_codec():
                    self._codec_tried_at = now
                    self._set("error", "the camera sends H.265 - asking it to switch to H.264...")
                    try:
                        self._codec_result = self.fix_codec()
                    except Exception as ex:
                        self._codec_result = f"codec switch failed: {ex}"
                    log.info("[VIDEO] %s", self._codec_result)
                    if not self._codec_result.startswith(("switched", "the camera already")):
                        # it won't send H.264: send its H.265 as it is, the server converts it
                        if not self.h265_passthrough:
                            log.info("[VIDEO] sending the camera's H.265 as it is; the server converts it to H.264")
                        self.h265_passthrough = True
                    self._stop.wait(3.0)
                    continue
                self._set("error", f"camera sends H.265: {self._codec_result}" if self._codec_result else f"{e}")
                self._stop.wait(RETRY_S[-1])
            except (RtspError, OSError) as e:
                self._close_camera()
                if self._stop.is_set():
                    return
                self._set("camera", f"{e}")
                self._stop.wait(RETRY_S[min(fails, len(RETRY_S) - 1)])
                fails += 1

    def _in_both_view(self):
        try:
            return self.view() == "split"
        except Exception:
            return False

    def _tune_soon(self):
        """Ask the camera for a mobile bitrate, on a thread of its own (it takes a few seconds
        and the camera may restart its stream): at most every TUNE_EVERY_S."""
        if self.tune_bitrate is None:
            return
        now = self.clock()
        if self._tuned_at is not None and now - self._tuned_at < TUNE_EVERY_S:
            return
        self._tuned_at = now

        def run():
            try:
                log.info("[VIDEO] bitrate: %s", self.tune_bitrate())
            except Exception as ex:
                log.warning("[VIDEO] asking the camera for a lower bitrate failed: %s", ex)
        threading.Thread(target=run, name="video-bitrate", daemon=True).start()

    def _may_try_codec(self, every_s=60.0):
        """Asking the camera to switch takes a few seconds: at most once a minute."""
        return self._codec_tried_at is None or self.clock() - self._codec_tried_at >= every_s

    def _close_camera(self):
        cam, self.camera = self.camera, None
        if cam is not None:
            try:
                cam.close()
            except Exception:                  # already gone
                pass

    # ------------------------------------------------------------------ server side
    def _send_loop(self):
        pub, pub_target, fails = None, None, 0
        opened_at = 0.0
        clock = Timeline()
        sent_params = None
        last_poll = last_stats = self.clock()
        bytes_mark = 0
        try:
            while not self._stop.is_set():
                target = self._target()
                if target != pub_target and pub is not None:
                    pub.close()
                    pub, pub_target = None, None
                if target is None:
                    self._set("off")
                    self.kbps = 0.0
                    self._stop.wait(1.0)
                    continue
                frame = self.queue.get(timeout=1.0)
                if frame is None:
                    if pub is not None and self.camera is None:
                        pub.close()                     # no camera picture: don't hold the stream
                        pub, pub_target = None, None
                    continue
                params = self.params
                if pub is not None and sent_params is not None and params != sent_params:
                    # the camera changed its picture (Main / Thermal / Both, other size): start a
                    # fresh stream on the server instead of changing it mid-way, with this frame
                    # if it is the new picture's keyframe (no wait for the next one)
                    log.info("[VIDEO] camera picture changed (%s %s -> %s %s) - reconnecting",
                             sent_params[0], _size(sent_params), params[0], _size(params))
                    pub.close()
                    pub, pub_target = None, None
                    if not frame.key:
                        self.queue.restart()
                        continue
                if pub is None:
                    if not params:
                        continue
                    self._set("connecting")
                    try:
                        key = h265_key(target.stream_key) if params[0] == "H265" else target.stream_key
                        pub = self.rtmp_factory(target.server, key).open()
                        size = size_of(params)
                        pub.send_metadata(*(size or (None, None)), codec=params[0])
                        log.info("[VIDEO] streaming to %s (%s%s)", pub.where, params[0],
                                 f" {size[0]}x{size[1]}" if size else "")
                    except (RtmpError, OSError) as e:
                        if pub is not None:
                            pub.close()
                        pub = None
                        self._set("error", f"can't reach the server ({e})")
                        self.queue.restart()
                        self._failed(fails)
                        fails += 1
                        continue
                    pub_target, sent_params, bytes_mark = target, None, 0
                    opened_at = self.clock()
                    clock = Timeline()
                    if not frame.key:
                        self.queue.restart()
                        continue
                dts, cts = clock.place(frame.ts_ms)
                try:
                    if sent_params is None:
                        pub.send_sequence_header(params, dts)
                        sent_params = params
                    nals = [n for n in frame.nals if not _parameter_set(n, params[0])]   # in the header
                    pub.send_frame(nals, frame.key, dts, cts, codec=params[0])
                    self.stats["frames_out"] += 1
                    fails = 0
                    if self.state != "sending":
                        self._set("sending")
                    now = self.clock()
                    if now - last_poll >= 1.0:
                        pub.poll()
                        elapsed = max(now - last_poll, 1e-3)
                        self.kbps = (pub.bytes_sent - bytes_mark) * 8 / 1000 / elapsed
                        self.stats["bytes_out"] += pub.bytes_sent - bytes_mark
                        bytes_mark, last_poll = pub.bytes_sent, now
                    if now - last_stats >= STATS_EVERY_S:
                        self._log_stats(now - last_stats)
                        last_stats = now
                except (RtmpError, OSError) as e:
                    pub.close()
                    pub, pub_target = None, None
                    now = self.clock()
                    if now - opened_at < 5.0:                   # mediamtx checks the password, then hangs up
                        self._set("error", "the server refused the video (wrong password, or old address)")
                    elif "closed the connection" in str(e) and self._kicked(now):
                        # mediamtx gives the stream to the newest sender: someone else keeps taking it
                        self._set("error", "another sender keeps taking this drone's stream - "
                                           "close OBS on the laptop (video is set to come from the MK15)")
                    else:
                        self._set("error", f"connection to the server lost ({e})")
                    self.queue.restart()
                    self._failed(fails)
                    fails += 1
        finally:
            if pub is not None:
                pub.close()

    def _kicked(self, now, window_s=120.0, times=3):
        """The server hung up on a stream that was running: several times in a short while
        means another publisher (an older launcher's OBS) is fighting over the stream."""
        self._kicks = [t for t in getattr(self, "_kicks", []) if now - t < window_s] + [now]
        return len(self._kicks) >= times

    def _failed(self, fails):
        if fails >= 2:
            self._wake.set()                            # maybe the server moved: ask central now
        self._stop.wait(RETRY_S[min(fails, len(RETRY_S) - 1)])

    def _log_stats(self, seconds):
        s = self.stats
        cam = self.camera
        log.info("[VIDEO] last %.0fs: camera %.1f fps, sent %.1f fps at %.2f Mbps, skipped %d frames "
                 "(upload too slow), %d camera frames skipped (waiting for a keyframe)", seconds, s["frames_in"] / seconds,
                 s["frames_out"] / seconds, s["bytes_out"] * 8 / 1e6 / seconds, self.queue.dropped,
                 cam.frames_dropped if cam is not None else 0)
        self.stats = {"frames_in": 0, "frames_out": 0, "bytes_out": 0}
        self.queue.dropped = 0
        if cam is not None:
            cam.frames_dropped = 0

"""The MK15 video sender against real servers, with things going wrong on purpose.

Two mediamtx 1.9 (the version on the edge servers): one plays the SIYI camera (ffmpeg
publishes a test picture into it, the sender reads it over RTSP like the real camera), the
other plays the client's edge server (RTMP in, publish password). Then: the camera
reboots, the server restarts, the picture changes size, the upload is too slow, the
camera sends H.265, the password is wrong. Each time the video must come back by itself.

Opt-in (needs the programs): AGROCAST_MEDIAMTX=<mediamtx> AGROCAST_FFMPEG=<ffmpeg> pytest tests/rc/test_video_field.py
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

from rc.gimbal_agent import video
from rc.gimbal_agent.discovery import Ingest, Server
from rc.gimbal_agent.rtmp import RtmpPublisher

MEDIAMTX, FFMPEG = os.environ.get("AGROCAST_MEDIAMTX"), os.environ.get("AGROCAST_FFMPEG")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytestmark = pytest.mark.skipif(not (MEDIAMTX and FFMPEG), reason="set AGROCAST_MEDIAMTX and AGROCAST_FFMPEG")

PASS = "0123456789abcdef0123"
CAM = "rtsp://127.0.0.1:28554/cam"
EDGE_API = "http://127.0.0.1:29997/v3/paths/get/drone"
GOOD = Ingest("rtmp://127.0.0.1:21935/", f"drone?user=publisher&pass={PASS}")
COMMON = "logLevel: warn\nmetrics: no\npprof: no\nplayback: no\nhls: no\nsrt: no\nwebrtc: no\nprotocols: [tcp]\n"


def mediamtx(tmp_path, name, body, env=None):
    conf = tmp_path / f"{name}.yml"
    conf.write_text(COMMON + body)
    p = subprocess.Popen([MEDIAMTX, str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    time.sleep(1.0)
    return p


def camera_server(tmp_path):
    return mediamtx(tmp_path, "camera", "api: no\nrtmp: no\nrtsp: yes\nrtspAddress: :28554\n"
                                        "paths:\n  all_others:\n")


def edge_server(tmp_path, h265=False):
    """h265: also the converter rule from edge/boot/mediamtx.yml.tmpl (<stream>_h265 -> <stream>),
    with the server's own programs allowed to publish locally, as on the edge."""
    local = "  - user: any\n    pass:\n    ips: ['127.0.0.1']\n    permissions:\n      - action: publish\n        path: drone\n"
    rule = (f"  \"~^(.+)_h265$\":\n    runOnReady: {sys.executable.replace(os.sep, '/')} -m edge.transcode $MTX_PATH $G1\n"
            "    runOnReadyRestart: yes\n")
    return mediamtx(tmp_path, "edge", "api: yes\napiAddress: 127.0.0.1:29997\nrtmp: yes\nrtmpAddress: :21935\n"
                    "rtsp: yes\nrtspAddress: :28555\nauthMethod: internal\nauthInternalUsers:\n"
                    "  - user: any\n    pass:\n    ips: []\n    permissions:\n      - action: read\n      - action: api\n"
                    f"  - user: publisher\n    pass: {PASS}\n    ips: []\n    permissions:\n      - action: publish\n"
                    + (local if h265 else "") + "paths:\n" + (rule if h265 else "") + "  all_others:\n",
                    env={**os.environ, "PYTHONPATH": REPO, "AGROCAST_FFMPEG": FFMPEG or "",
                         "AGROCAST_TRANSCODE_ENCODER": "-c:v libopenh264 -b:v 3M"} if h265 else None)


def camera(size="1280x720", codec="libopenh264", kbps=2500):
    return subprocess.Popen([FFMPEG, "-loglevel", "error", "-re", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
                             "-pix_fmt", "yuv420p", "-c:v", codec, "-b:v", f"{kbps}k", "-g", "30",
                             "-f", "rtsp", "-rtsp_transport", "tcp", CAM],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def edge_path():
    try:
        return json.load(urllib.request.urlopen(EDGE_API, timeout=2))
    except Exception:
        return None


def flowing(after_bytes=0):
    p = edge_path()
    return bool(p and p["ready"] and p["tracks"] == ["H264"] and p["bytesReceived"] > after_bytes + 200_000)


def wait_for(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.25)
    return False


def picture_size_on_edge():
    out = subprocess.run([os.path.join(os.path.dirname(FFMPEG), os.path.basename(FFMPEG).replace("ffmpeg", "ffprobe")), "-v", "error", "-rtsp_transport", "tcp",
                          "-select_streams", "v", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                          "rtsp://127.0.0.1:28555/drone"], capture_output=True, text=True, timeout=20)
    return out.stdout.strip()


class Targets:
    def __init__(self, ingest):
        self.ingest = ingest

    def resolve(self):
        return Server("http://x", "k", "static", self.ingest)


class Throttled:
    """A socket whose upload is limited to `kbps` (a weak mobile link)."""

    def __init__(self, sock, kbps):
        self.sock, self.rate = sock, kbps * 1000 / 8

    def sendall(self, data):
        for i in range(0, len(data), 1400):
            self.sock.sendall(data[i:i + 1400])
            time.sleep(min(len(data) - i, 1400) / self.rate)

    def __getattr__(self, name):
        return getattr(self.sock, name)


@pytest.fixture
def rig(tmp_path):
    procs = {"camsrv": camera_server(tmp_path), "edge": edge_server(tmp_path), "cam": camera()}
    senders = []

    def sender(ingest=GOOD, **kw):
        kw.setdefault("fix_codec", lambda: "test: no real camera to switch")
        v = video.VideoSender(Targets(ingest), camera_urls=[CAM], connectors=[video._camera_connect_direct],
                              check_every_s=1.0, **kw).start()
        senders.append(v)
        return v

    rig = {"tmp": tmp_path, "procs": procs, "sender": sender}
    try:
        time.sleep(1.5)
        yield rig
    finally:
        for v in senders:
            v.stop()
        for p in procs.values():
            p.kill()


def test_streams_and_the_picture_decodes_cleanly(rig):
    v = rig["sender"]()
    assert wait_for(flowing, 15) and v.state == "sending"
    out = subprocess.run([FFMPEG, "-v", "error", "-rtsp_transport", "tcp", "-i", "rtsp://127.0.0.1:28555/drone",
                          "-t", "4", "-f", "null", "-"], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0 and out.stderr.strip() == ""            # no decoding errors at all


def test_camera_reboot_comes_back_by_itself(rig):
    v = rig["sender"]()
    assert wait_for(flowing, 15)
    rig["procs"]["cam"].kill()
    assert wait_for(lambda: v.state in ("camera", "error"), 15)        # noticed: no picture
    time.sleep(2)
    rig["procs"]["cam"] = camera()
    before = (edge_path() or {}).get("bytesReceived", 0)
    assert wait_for(lambda: flowing(before) and v.state == "sending", 30)


def test_server_restart_comes_back_by_itself(rig):
    v = rig["sender"]()
    assert wait_for(flowing, 15)
    rig["procs"]["edge"].kill()
    assert wait_for(lambda: v.state == "error", 15)
    rig["procs"]["edge"] = edge_server(rig["tmp"])
    assert wait_for(lambda: flowing() and v.state == "sending", 30)


def test_picture_change_reaches_the_server_with_its_new_size(rig):
    v = rig["sender"]()
    assert wait_for(flowing, 15)
    assert picture_size_on_edge() == "1280,720"
    rig["procs"]["cam"].kill()                     # like Main -> Thermal on the ZT6: another picture
    rig["procs"]["cam"] = camera(size="640x512")
    assert wait_for(lambda: v.state == "sending" and picture_size_on_edge() == "640,512", 40)


def test_slow_upload_skips_frames_but_never_falls_behind_or_drops_the_stream(rig):
    def slow(server, key):
        def connect(host, port, timeout):
            return Throttled(socket.create_connection((host, port), timeout=timeout), kbps=900)
        return RtmpPublisher(server, key, connect=connect)

    v = rig["sender"](rtmp_factory=slow)                # camera sends 2.5 Mbps, the link takes 0.9
    assert wait_for(flowing, 30)
    lags, start = [], time.time()
    while time.time() - start < 12:
        q = list(v.queue.frames)
        lags.append(q[-1].ts_ms - q[0].ts_ms if len(q) > 1 else 0)
        time.sleep(0.2)
    assert v.queue.dropped > 0                           # it skipped instead of piling up
    assert v.queue.max_lag_ms == video.SLOW_LAG_MS       # skips kept coming: more delay, fewer freezes
    assert max(lags) <= video.SLOW_LAG_MS + 200          # never more than ~1.5 s behind the camera
    assert v.state == "sending" and edge_path()["ready"]


def test_h265_camera_is_recognised_and_asked_to_switch(rig):
    asked = []
    rig["procs"]["cam"].kill()
    rig["procs"]["cam"] = camera(codec="libkvazaar")
    v = rig["sender"](fix_codec=lambda: asked.append(1) or "test: asked")
    assert wait_for(lambda: asked, 20)
    assert not flowing()                                  # H.265 never reaches the server
    rig["procs"]["cam"].kill()
    rig["procs"]["cam"] = camera()                        # the camera now sends H.264
    assert wait_for(lambda: flowing() and v.state == "sending", 30)


def test_wrong_password_is_reported_then_the_right_one_streams(rig):
    bad = Ingest(GOOD.server, "drone?user=publisher&pass=wrongwrongwrongwrong")
    v = rig["sender"](ingest=bad)
    assert wait_for(lambda: v.state == "error" and "refused" in v.detail, 20)
    assert not flowing()
    v.discovery.ingest = GOOD                             # the control room / Parameter Store fixed
    assert wait_for(lambda: flowing() and v.state == "sending", 30)


def test_h265_only_camera_is_sent_as_is_and_converted_to_h264_on_the_server(tmp_path):
    """Like bard's ZR10: H.265 only, ignores the switch. The MK15 sends it to drone_h265, the
    server's converter (edge/transcode.py, started by mediamtx) makes drone in H.264."""
    procs = {"camsrv": camera_server(tmp_path), "edge": edge_server(tmp_path, h265=True)}
    procs["cam"] = camera(codec="libkvazaar")
    v = None
    try:
        time.sleep(1.5)
        v = video.VideoSender(Targets(GOOD), camera_urls=[CAM], connectors=[video._camera_connect_direct],
                              check_every_s=1.0,
                              fix_codec=lambda: "the camera said OK but still sends H.265: ...").start()

        def converted():
            src = edge_path_named("drone_h265")
            return bool(src and src["ready"] and src["tracks"] == ["H265"]) and flowing()
        assert wait_for(converted, 40)
        assert v.state == "sending" and "H.265, converted on the server" in v.summary()
        out = subprocess.run([FFMPEG, "-v", "error", "-rtsp_transport", "tcp", "-i", "rtsp://127.0.0.1:28555/drone",
                              "-t", "4", "-f", "null", "-"], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0 and out.stderr.strip() == ""        # browsers get clean H.264
        assert picture_size_on_edge() == "1280,720"
    finally:
        if v is not None:
            v.stop()
        for p in procs.values():
            p.kill()
        if os.name == "nt":       # the converter's ffmpeg outlives mediamtx on Windows: stop only ours
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-Process ffmpeg -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq '"
                            + os.path.normpath(FFMPEG) + "' } | Stop-Process -Force"], capture_output=True)


def edge_path_named(name):
    try:
        return json.load(urllib.request.urlopen(f"http://127.0.0.1:29997/v3/paths/get/{name}", timeout=2))
    except Exception:
        return None

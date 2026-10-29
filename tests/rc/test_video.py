"""The MK15 video sender: camera RTSP -> frames -> RTMP, without a laptop.

A full run against a real mediamtx + ffmpeg (as the edge server) is in
test_video_against_mediamtx; it runs when AGROCAST_MEDIAMTX and AGROCAST_FFMPEG point at them.
"""

import base64
import json
import os
import socket
import struct
import subprocess
import threading
import time
import urllib.request

import pytest

from rc.gimbal_agent import rtmp, rtsp, video
from rc.gimbal_agent.discovery import Discovery, Ingest, Server
from rc.gimbal_agent.config import AgentConfig

from .fakes import FakeResponse

SPS = bytes.fromhex("6742c01fda014016ec04400000030040000f03c60ca8")     # 1280x720 baseline
PPS = bytes.fromhex("68ce3c80")


# ---------------------------------------------------------------------- RTSP side
def rtp(seq, ts, payload, marker=False):
    return struct.pack(">BBHII", 0x80, (0x80 if marker else 0) | 96, seq & 0xFFFF, ts, 1234) + payload


def fua(nal, size=50):
    """An H.264 NAL cut into FU-A packets."""
    head, body = nal[0], nal[1:]
    parts = [body[i:i + size] for i in range(0, len(body), size)]
    out = []
    for i, p in enumerate(parts):
        fu_head = (0x80 if i == 0 else 0) | (0x40 if i == len(parts) - 1 else 0) | (head & 0x1F)
        out.append(bytes([(head & 0xE0) | 28, fu_head]) + p)
    return out


def stap(*nals):
    return b"\x18" + b"".join(struct.pack(">H", len(n)) + n for n in nals)


class CameraServer:
    """A tiny RTSP camera: answers OPTIONS/DESCRIBE/SETUP/PLAY, then sends the given RTP."""

    def __init__(self, packets, codec="H264"):
        self.packets, self.codec = packets, codec
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        conn, _ = self.srv.accept()
        f = conn.makefile("rb")
        sprop = ",".join(base64.b64encode(x).decode() for x in (SPS, PPS))
        sdp = (f"v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 {self.codec}/90000\r\n"
               f"a=fmtp:96 packetization-mode=1;sprop-parameter-sets={sprop}\r\na=control:trackID=0\r\n")
        while True:
            lines = []
            while True:
                line = f.readline()
                if not line:
                    return
                if line in (b"\r\n", b"\n"):
                    break
                lines.append(line.decode().strip())
            method = lines[0].split()[0]
            cseq = next(l.split(":")[1].strip() for l in lines if l.lower().startswith("cseq"))
            extra, body = "", b""
            if method == "DESCRIBE":
                body = sdp.encode()
                extra = f"Content-Base: rtsp://127.0.0.1:{self.port}/main.264/\r\nContent-Length: {len(body)}\r\n"
            elif method == "SETUP":
                extra = "Session: abc;timeout=60\r\nTransport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n"
            conn.sendall(f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\n{extra}\r\n".encode() + body)
            if method == "PLAY":
                for p in self.packets:
                    conn.sendall(b"$\x00" + struct.pack(">H", len(p)) + p)
            if method == "TEARDOWN":
                conn.close()
                return


def frames_from(packets, n, codec="H264"):
    cam = CameraServer(packets, codec)
    client = rtsp.RtspClient(f"rtsp://127.0.0.1:{cam.port}/main.264").open()
    try:
        return [client.read_frame() for _ in range(n)], client
    finally:
        client.close()


IDR = b"\x65" + bytes(range(256)) * 2
P1, P2 = b"\x41" + b"\x11" * 120, b"\x41" + b"\x22" * 30


def test_frames_rebuilt_from_single_stap_and_fragmented_packets():
    pk = [rtp(1, 9000, stap(SPS, PPS))] + [rtp(2 + i, 9000, p, i == 2) for i, p in enumerate(fua(IDR, 200))]
    pk += [rtp(5, 12000, P1, True), rtp(6, 15000, P2, True)]
    frames, client = frames_from(pk, 3)
    assert frames[0].key and frames[0].nals == [SPS, PPS, IDR] and frames[0].ts_ms == 0
    assert [f.nals for f in frames[1:]] == [[P1], [P2]] and not frames[1].key
    assert [f.ts_ms for f in frames] == [0, 33, 66]
    assert client.sps == SPS and client.pps == PPS
    assert rtsp.picture_size(SPS) == (1280, 720)


def test_nothing_before_the_first_keyframe_and_a_lost_piece_skips_to_the_next():
    idr_parts = fua(IDR, 200)
    pk = [rtp(1, 3000, P1, True)]                                           # before any keyframe
    pk += [rtp(2, 6000, idr_parts[0]), rtp(4, 6000, idr_parts[2], True)]    # keyframe missing a piece
    pk += [rtp(5, 9000, P2, True)]                                          # refers to the broken one
    pk += [rtp(6 + i, 12000, p, i == 2) for i, p in enumerate(idr_parts)]  # a whole keyframe
    pk += [rtp(9, 15000, P1, True)]
    frames, client = frames_from(pk, 2)
    assert frames[0].key and frames[0].nals == [IDR] and frames[0].ts_ms == 100
    assert frames[1].nals == [P1]


def test_h265_camera_is_refused_with_a_clear_reason():
    cam = CameraServer([], codec="H265")
    with pytest.raises(rtsp.UnsupportedCodec, match="H.264"):
        rtsp.RtspClient(f"rtsp://127.0.0.1:{cam.port}/main.264").open()


# ---------------------------------------------------------------------- RTMP side
def test_amf_round_trip_and_chunked_messages_read_back():
    payload = rtmp.amf_encode("connect", 1.0, {"app": "", "tcUrl": "rtmp://h:1935/"}, None, True)
    assert rtmp.amf_decode(payload) == ["connect", 1.0, {"app": "", "tcUrl": "rtmp://h:1935/"}, None, True]
    big = bytes(range(256)) * 50                                            # several chunks
    data = (rtmp.chunk_message(3, rtmp.COMMAND_AMF0, 0, 0, payload, 128)
            + rtmp.chunk_message(6, rtmp.VIDEO, 0x1000000, 1, big, 128))   # extended timestamp
    r = rtmp.ChunkReader()
    got = r.feed(data[:500]) + r.feed(data[500:])
    assert got == [(rtmp.COMMAND_AMF0, 0, payload), (rtmp.VIDEO, 1, big)]


def test_flv_video_messages():
    seq = rtmp.avc_sequence_header(SPS, PPS)
    assert seq[:5] == b"\x17\x00\x00\x00\x00" and seq[5:9] == bytes([1, SPS[1], SPS[2], SPS[3]])
    assert rtmp.avc_frame([P2], False) == b"\x27\x01\x00\x00\x00" + struct.pack(">I", len(P2)) + P2
    assert rtmp.avc_frame([IDR], True)[0] == 0x17
    assert rtmp.RtmpPublisher("rtmp://1.2.3.4:1935/", "drone?user=publisher&pass=x").where == "1.2.3.4:1935/drone"


# ---------------------------------------------------------------------- queue and sender
def F(ts, key=False):
    return rtsp.Frame(ts, [IDR if key else P1], key)


def test_queue_never_blocks_the_camera_and_skips_to_a_keyframe_when_the_upload_lags():
    q = video.FrameQueue(max_lag_ms=1000)
    q.put(F(0))                                                  # no keyframe yet: dropped
    q.put(F(10, True))
    for t in range(40, 1100, 33):
        q.put(F(t))                                              # upload stalled: frames pile up
    assert q.dropped >= 1 and len(q.frames) == 0 and q.need_key  # too far behind: all dropped
    q.put(F(1200))
    q.put(F(1233, True))
    assert [f.ts_ms for f in q.frames] == [1233]


class FakeCam:
    def __init__(self, url, connect=None, allow_h265=False):
        self.url, self.sps, self.pps, self.frames_dropped = url, SPS, PPS, 0
        self.allow_h265 = allow_h265
        self.t = 0

    @property
    def params(self):
        return ("H264", self.sps, self.pps)

    def open(self):
        if "bad" in self.url:
            raise rtsp.RtspError("404")
        return self

    def read_frame(self):
        time.sleep(0.01)
        self.t += 33
        return F(self.t, key=self.t % 330 == 33)

    def close(self):
        pass


class FakePub:
    made = []

    def __init__(self, server, key):
        self.server, self.key, self.sent, self.bytes_sent = server, key, [], 0
        self.where, self.last_ts = server, 0
        FakePub.made.append(self)

    def open(self):
        return self

    def send_metadata(self, w, h, codec="H264"):
        self.sent.append(("meta", w, h))
        self.codec = codec

    def send_sequence_header(self, params, ts):
        self.sent.append(("seq",))

    def send_frame(self, nals, key, ts, cts=0, codec="H264"):
        assert ts >= self.last_ts                                  # never backwards
        self.last_ts = ts
        self.sent.append(("frame", key))
        self.bytes_sent += 100

    def poll(self):
        pass

    def close(self):
        self.sent.append(("closed",))


class Targets:
    def __init__(self, server):
        self.server = server

    def resolve(self):
        return self.server


A = Ingest("rtmp://1.1.1.1:1935/", "drone?user=publisher&pass=a")
B = Ingest("rtmp://2.2.2.2:1935/", "drone?user=publisher&pass=a")


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_sender_follows_the_control_room_and_the_server_ip():
    FakePub.made = []
    d = Targets(Server("http://1.1.1.1:5000", "k", "central"))             # laptop sends: do nothing
    v = video.VideoSender(d, camera_urls=["rtsp://cam/bad", "rtsp://cam/video1"], rtsp_factory=FakeCam,
                          rtmp_factory=FakePub, connectors=[None], check_every_s=0.1).start()
    try:
        time.sleep(0.3)
        assert FakePub.made == [] and v.camera is None and v.summary() == "Video: sent by the laptop"
        d.server = Server("http://1.1.1.1:5000", "k", "central", A)           # switched to the MK15
        assert wait_for(lambda: FakePub.made and len(FakePub.made[0].sent) > 3)
        first = FakePub.made[0]
        assert first.sent[0][0] == "meta" and first.sent[1] == ("seq",) and first.sent[2] == ("frame", True)
        assert v.camera.url == "rtsp://cam/video1" and v.summary().startswith("Video: sending")
        d.server = Server("http://2.2.2.2:5000", "k", "central", B)           # server restarted, new IP
        assert wait_for(lambda: len(FakePub.made) == 2 and len(FakePub.made[1].sent) > 2)
        assert ("closed",) in first.sent and FakePub.made[1].server == B.server
        assert FakePub.made[1].sent[2] == ("frame", True)                     # starts on a keyframe again
        d.server = None                                                       # server stopped
        assert wait_for(lambda: v.camera is None and ("closed",) in FakePub.made[1].sent)
        assert v.summary() == "Video: waiting for the server"
    finally:
        v.stop()


def test_discovery_gives_the_ingest_only_when_the_mk15_sends_and_caches_it(tmp_path):
    cfg = AgentConfig(central_url="https://c", client="acme", device_token="t", state_dir=str(tmp_path))
    answer = {"server_state": "running", "api_base": "http://3.3.3.3:5000", "api_key": "k1",
              "video_source": "remote", "server": "rtmp://3.3.3.3:1935/", "stream_key": "drone?user=publisher&pass=p"}

    class Http:
        def __init__(self, a):
            self.a = a

        def get(self, *a, **k):
            if self.a is None:
                raise OSError("offline")
            return FakeResponse(200, self.a)

    assert Discovery(cfg, Http(answer)).resolve().video == Ingest("rtmp://3.3.3.3:1935/", "drone?user=publisher&pass=p")
    assert Discovery(cfg, Http(None)).resolve().video.server == "rtmp://3.3.3.3:1935/"     # central down: cache
    assert Discovery(cfg, Http({**answer, "video_source": "laptop"})).resolve().video is None


# ---------------------------------------------------------------------- the real thing
MEDIAMTX, FFMPEG = os.environ.get("AGROCAST_MEDIAMTX"), os.environ.get("AGROCAST_FFMPEG")


@pytest.mark.skipif(not (MEDIAMTX and FFMPEG), reason="set AGROCAST_MEDIAMTX and AGROCAST_FFMPEG to run")
def test_video_against_mediamtx(tmp_path):
    """ffmpeg plays the camera, mediamtx (as on the edge server) receives what the sender sends."""
    conf = tmp_path / "mediamtx.yml"
    conf.write_text("logLevel: warn\napi: yes\napiAddress: 127.0.0.1:19997\nrtmp: yes\nrtmpAddress: :11935\n"
                    "rtsp: yes\nprotocols: [tcp]\nrtspAddress: :18554\nhls: no\nsrt: no\nwebrtc: no\nauthMethod: internal\n"
                    "authInternalUsers:\n  - user: any\n    pass:\n    ips: []\n    permissions:\n"
                    "      - action: publish\n        path: cam\n      - action: read\n      - action: api\n"
                    "  - user: publisher\n    pass: 0123456789abcdef0123\n    ips: []\n    permissions:\n"
                    "      - action: publish\npaths:\n  all_others:\n")
    procs = [subprocess.Popen([MEDIAMTX, str(conf)])]
    try:
        time.sleep(1.5)
        procs.append(subprocess.Popen([FFMPEG, "-loglevel", "error", "-re", "-f", "lavfi", "-i",
                                       "testsrc2=size=1280x720:rate=30", "-pix_fmt", "yuv420p", "-c:v", "libopenh264",
                                       "-b:v", "2500k", "-g", "30", "-f", "rtsp", "-rtsp_transport", "tcp",
                                       "rtsp://127.0.0.1:18554/cam"]))
        time.sleep(2)
        target = Server("http://x", "k", "static", Ingest("rtmp://127.0.0.1:11935/",
                                                          "drone?user=publisher&pass=0123456789abcdef0123"))
        v = video.VideoSender(Targets(target), camera_urls=["rtsp://127.0.0.1:18554/cam"],
                              connectors=[video._camera_connect_direct]).start()
        try:
            def ready():
                try:
                    p = json.load(urllib.request.urlopen("http://127.0.0.1:19997/v3/paths/get/drone", timeout=2))
                    return p["ready"] and p["tracks"] == ["H264"] and p["bytesReceived"] > 500_000
                except Exception:
                    return False
            assert wait_for(ready, 15)
            assert v.state == "sending"
        finally:
            v.stop()
    finally:
        for p in procs:
            p.kill()


# ---------------------------------------------------------------------- H.265 camera (ZT6)
class FakeCamUdp:
    """The SIYI camera's UDP side, per stream type (0 recording, 1 main, 2 sub).
    mode "apply": does what it is told (ZT6); "ignore": says OK, changes nothing (ZR10 seen
    2026-10-27); "refuse": says no; "follows0": the live stream follows the recording one."""

    def __init__(self, mode="apply"):
        self.enc = {0: 2, 1: 2, 2: 2}
        self.mode, self.sent, self.reply = mode, [], None

    def settimeout(self, t):
        pass

    def sendto(self, data, addr):
        from rc.gimbal_agent import siyi
        cmd, payload = siyi.parse_packet(data)
        self.sent.append((cmd, payload))
        stream = payload[0]
        if cmd == 0x20:
            body = bytes([stream, self.enc[stream]]) + struct.pack("<HHH", 1920, 1080, 4096) + bytes([30])
        else:
            if self.mode == "apply":
                self.enc[stream] = payload[1]
            elif self.mode == "follows0" and stream == 0:
                self.enc[0] = self.enc[1] = payload[1]
            body = bytes([stream, 0 if self.mode == "refuse" else 1])
        self.reply = siyi.build_packet(cmd, body, 0)

    def recvfrom(self, n):
        if self.reply is None:
            raise socket.timeout()
        r, self.reply = self.reply, None
        return r, ("192.168.144.25", 37260)

    def close(self):
        pass


def switch(mode):
    from rc.gimbal_agent.camera_codec import CameraCodec, switch_to_h264
    cam = FakeCamUdp(mode)
    return switch_to_h264(CameraCodec(sock_factory=lambda: cam, link_binder=None), sleep=lambda s: None), cam


def test_h265_camera_is_switched_to_h264_keeping_its_size_at_a_mobile_bitrate():
    result, cam = switch("apply")
    assert result == "switched the camera to H.264"
    sets = [p for c, p in cam.sent if c == 0x21]
    assert sets == [bytes([1, 1]) + struct.pack("<HHH", 1920, 1080, 2000) + bytes(1)]   # main only: it worked
    from rc.gimbal_agent.camera_codec import CameraCodec, switch_to_h264
    assert switch_to_h264(CameraCodec(sock_factory=lambda: cam, link_binder=None)) == "the camera already sends H.264"


def test_camera_that_says_ok_but_keeps_h265_is_found_out_and_the_other_streams_are_tried():
    result, cam = switch("ignore")                          # the ZR10
    assert "said OK but still sends H.265" in result and "SIYI app" in result
    assert sorted(p[0] for c, p in cam.sent if c == 0x21) == [0, 1, 2]
    result, _ = switch("follows0")                          # live video fed from the recording stream
    assert result == "switched the camera to H.264"
    assert "refused" in switch("refuse")[0]


def test_sender_asks_an_h265_camera_to_switch_then_streams():
    calls = []

    class H265Then264(FakeCam):
        def open(self):
            if not calls:
                raise rtsp.UnsupportedCodec("the camera sends H265")
            return self

    FakePub.made = []
    d = Targets(Server("http://1.1.1.1:5000", "k", "central", A))
    v = video.VideoSender(d, camera_urls=["rtsp://cam/video1"], rtsp_factory=H265Then264, rtmp_factory=FakePub,
                          connectors=[None], fix_codec=lambda: calls.append(1) or "switched the camera to H.264")
    v._stop.wait = lambda t: v._stop.is_set()                # no real waiting in the test
    v.start()
    try:
        assert wait_for(lambda: FakePub.made and len(FakePub.made[0].sent) > 2)
        assert calls == [1]
    finally:
        v.stop()


def test_view_switch_changes_the_picture_and_the_stream_starts_fresh_on_the_server():
    SPS2 = bytes.fromhex("6764001facd9405005bb011000000300100000030320f1831960")   # another size

    class Switching(FakeCam):
        def read_frame(self):
            f = super().read_frame()
            if self.t > 700:
                self.sps = SPS2                            # portal: Thermal -> Main
            return f

    FakePub.made = []
    d = Targets(Server("http://1.1.1.1:5000", "k", "central", A))
    v = video.VideoSender(d, camera_urls=["rtsp://cam/video1"], rtsp_factory=Switching, rtmp_factory=FakePub,
                          connectors=[None]).start()
    try:
        assert wait_for(lambda: len(FakePub.made) == 2 and len(FakePub.made[1].sent) > 2)
        assert ("closed",) in FakePub.made[0].sent
        assert FakePub.made[1].sent[1] == ("seq",) and FakePub.made[1].sent[2] == ("frame", True)
    finally:
        v.stop()


def test_h265_arriving_in_an_h264_session_is_noticed():
    h265 = [bytes([0x40, 0x01]) + b"\x0c" * 20, bytes([0x42, 0x01]) + b"\x01" * 20, bytes([0x44, 0x01]) + b"\xc1" * 8]
    pk = [rtp(1, 9000, stap(SPS, PPS))] + [rtp(2 + i, 9000, p, i == 2) for i, p in enumerate(fua(IDR, 200))]
    pk += [rtp(5 + i, 12000, n, i == 2) for i, n in enumerate(h265)]
    cam = CameraServer(pk)
    client = rtsp.RtspClient(f"rtsp://127.0.0.1:{cam.port}/main.264").open()
    try:
        assert client.read_frame().key
        with pytest.raises(rtsp.UnsupportedCodec, match="H.265"):
            client.read_frame()
    finally:
        client.close()


def test_timeline_without_and_with_b_frames_and_a_camera_restart():
    t = video.Timeline()
    assert [t.place(x) for x in (5000, 5033, 5066)] == [(0, 0), (33, 0), (66, 0)]     # plain: dts = pts
    assert t.place(100) == (99, 0)                       # camera restarted its clock: carries on
    b = video.Timeline()
    out = [b.place(x) for x in (0, 100, 33, 66, 200, 133, 166)]          # I P B B P B B (decode order)
    dts = [d for d, _ in out]
    assert dts == sorted(dts) and len(set(dts)) == len(dts)              # decode time only counts up
    shown = [d + c for d, c in out]
    # once B-frames are known (after the first group), they are shown before their P-frame
    assert shown[5] < shown[6] < shown[4]
    assert all(c >= 0 for _, c in out)


def test_a_laptop_fighting_over_the_stream_is_named_after_a_few_hang_ups():
    v = video.VideoSender(Targets(None))
    assert not v._kicked(0) and not v._kicked(30)
    assert v._kicked(60)                                   # third hang-up within two minutes
    assert not v._kicked(500)                              # long ago ones don't count


# ---------------------------------------------------------------------- H.265 sent as it is (ZR10)
VPS265 = bytes.fromhex("40010c01ffff016000000300b0000003000003005d95980900")
SPS265 = bytes.fromhex("420101016000000300b0000003000003005da00280802d16595964924dc04040400000030040000006"
                       "02")
PPS265 = bytes.fromhex("4401c172b46240")
IDR265 = bytes([0x26, 0x01]) + bytes(range(256)) * 2          # IDR_W_RADL
TRAIL265 = bytes([0x02, 0x01]) + b"\x33" * 90


def fu265(nal, size=150):
    t, body = (nal[0] >> 1) & 0x3F, nal[2:]
    parts = [body[i:i + size] for i in range(0, len(body), size)]
    return [bytes([(nal[0] & 0x81) | (49 << 1), nal[1], (0x80 if i == 0 else 0) | (0x40 if i == len(parts) - 1 else 0) | t])
            + p for i, p in enumerate(parts)]


def ap265(*nals):
    return bytes([48 << 1, 1]) + b"".join(struct.pack(">H", len(n)) + n for n in nals)


def test_h265_camera_read_as_it_is_when_allowed():
    pk = [rtp(1, 9000, ap265(VPS265, SPS265, PPS265))]
    pk += [rtp(2 + i, 9000, p, i == len(fu265(IDR265)) - 1) for i, p in enumerate(fu265(IDR265))]
    n = 2 + len(fu265(IDR265))
    pk += [rtp(n, 12000, TRAIL265, True)]
    cam = CameraServer(pk, codec="H265")
    client = rtsp.RtspClient(f"rtsp://127.0.0.1:{cam.port}/video1", allow_h265=True).open()
    try:
        first, second = client.read_frame(), client.read_frame()
    finally:
        client.close()
    assert client.codec == "H265" and client.params == ("H265", VPS265, SPS265, PPS265)
    assert first.key and first.nals == [VPS265, SPS265, PPS265, IDR265]
    assert not second.key and second.nals == [TRAIL265]


def test_h265_sent_in_enhanced_rtmp_to_the_converted_path():
    seq = rtmp.hevc_sequence_start(VPS265, SPS265, PPS265)
    assert seq[0] == 0x90 and seq[1:5] == b"hvc1" and seq[5] == 1           # SequenceStart, version 1
    assert seq[-len(PPS265):] == PPS265 and VPS265 in seq and SPS265 in seq
    fr = rtmp.hevc_frame([IDR265], True, 40)
    assert fr[0] == 0x91 and fr[1:5] == b"hvc1" and fr[5:8] == (40).to_bytes(3, "big")
    assert fr[8:12] == struct.pack(">I", len(IDR265)) and fr[12:] == IDR265
    assert video.h265_key("drone2?user=publisher&pass=x") == "drone2_h265?user=publisher&pass=x"
    assert video._parameter_set(VPS265, "H265") and not video._parameter_set(IDR265, "H265")


def test_camera_that_wont_switch_is_sent_as_h265_to_its_own_path():
    class H265Cam(FakeCam):
        def open(self):
            if not self.allow_h265:
                raise rtsp.UnsupportedCodec("the camera sends H265")
            return self

        @property
        def params(self):
            return ("H265", VPS265, SPS265, PPS265)

        def read_frame(self):
            time.sleep(0.01)
            self.t += 33
            return rtsp.Frame(self.t, [IDR265] if self.t % 330 == 33 else [TRAIL265], self.t % 330 == 33)

    FakePub.made = []
    v = video.VideoSender(Targets(Server("http://1.1.1.1:5000", "k", "central", A)), camera_urls=["rtsp://cam/main.264"],
                          rtsp_factory=H265Cam, rtmp_factory=FakePub, connectors=[None],
                          fix_codec=lambda: "the camera said OK but still sends H.265: ...")
    v._stop.wait = lambda t: v._stop.is_set()
    v.start()
    try:
        assert wait_for(lambda: FakePub.made and len(FakePub.made[0].sent) > 2)
        pub = FakePub.made[0]
        assert pub.key == "drone_h265?user=publisher&pass=a" and pub.codec == "H265"
        assert pub.sent[2] == ("frame", True) and "converted on the server" in v.summary()
    finally:
        v.stop()


def test_direct_h264_is_preferred_even_after_falling_back_to_conversion():
    state = {"switched": False}

    class SwitchableCam(FakeCam):          # sends H.265 until asked (a ZT6 swapped in for the ZR10)
        def open(self):
            self.codec = "H264" if state["switched"] else "H265"
            if self.codec == "H265" and not self.allow_h265:
                raise rtsp.UnsupportedCodec("the camera sends H265")
            return self

    FakePub.made = []
    v = video.VideoSender(Targets(Server("http://1.1.1.1:5000", "k", "central", A)), camera_urls=["rtsp://cam/video1"],
                          rtsp_factory=SwitchableCam, rtmp_factory=FakePub, connectors=[None],
                          fix_codec=lambda: state.update(switched=True) or "switched the camera to H.264")
    v.h265_passthrough = True                                  # it had fallen back to conversion earlier
    v._stop.wait = lambda t: v._stop.is_set()
    v.start()
    try:
        assert wait_for(lambda: FakePub.made and len(FakePub.made[0].sent) > 2)
        assert state["switched"] and FakePub.made[0].key == "drone?user=publisher&pass=a"   # straight to drone
        assert FakePub.made[0].codec == "H264"
    finally:
        v.stop()



# ---------------------------------------------------------------------- weak mobile uplink (bard Drone 2, 2026-10-29)
def lagging(q, start, until, step=33):
    """The upload stalls: frames pile up until the queue skips."""
    t = start
    q.put(F(t, True))
    while t < until:
        t += step
        q.put(F(t))
    return t


def test_skips_that_keep_coming_allow_more_delay_instead_of_freezing():
    q = video.FrameQueue()
    assert q.max_lag_ms == video.MAX_LAG_MS
    t = lagging(q, 0, 700)                                       # one skip: could be a blip
    assert q.dropped and q.max_lag_ms == video.MAX_LAG_MS
    lagging(q, t + 5000, t + 5700)                               # another within 20 s: the link can't keep up
    assert q.max_lag_ms == video.SLOW_LAG_MS
    q.put(F(t + 6000, True))
    for x in range(t + 6033, t + 6033 + 1200, 33):               # 1.2 s behind: no longer skipped
        q.put(F(x))
    assert len(q.frames) > 30


def test_far_apart_skips_keep_the_short_delay():
    q = video.FrameQueue()
    t = lagging(q, 0, 700)
    lagging(q, t + video.SLOW_WINDOW_MS + 1000, t + video.SLOW_WINDOW_MS + 1700)
    assert q.max_lag_ms == video.MAX_LAG_MS


def test_after_five_quiet_minutes_the_short_delay_is_tried_again():
    q = video.FrameQueue()
    t = lagging(q, 0, 700)
    t = lagging(q, t + 1000, t + 1700)
    assert q.max_lag_ms == video.SLOW_LAG_MS
    q.restart()
    q.put(F(t + 100, True))
    q.frames.clear()
    q.put(F(t + video.FAST_AGAIN_MS - 1000))
    assert q.max_lag_ms == video.SLOW_LAG_MS
    q.frames.clear()                                             # (the upload keeps up meanwhile)
    q.put(F(t + video.FAST_AGAIN_MS + 2000))
    assert q.max_lag_ms == video.MAX_LAG_MS


class BitrateCam(FakeCamUdp):
    """An H.264 camera with a bitrate; mode as FakeCamUdp ("apply", "ignore", "refuse")."""

    def __init__(self, mode="apply", kbps=3000, enc=1):
        super().__init__(mode)
        self.kbps, self.enc = kbps, {0: enc, 1: enc, 2: enc}

    def sendto(self, data, addr):
        from rc.gimbal_agent import siyi
        cmd, payload = siyi.parse_packet(data)
        self.sent.append((cmd, payload))
        if cmd == 0x20:
            body = bytes([payload[0], self.enc[payload[0]]]) + struct.pack("<HHH", 1920, 1080, self.kbps) + bytes([30])
        else:
            if self.mode == "apply":
                self.kbps = struct.unpack("<H", payload[6:8])[0]
            body = bytes([payload[0], 0 if self.mode == "refuse" else 1])
        self.reply = siyi.build_packet(cmd, body, 0)


def lower(cam):
    from rc.gimbal_agent.camera_codec import CameraCodec, lower_bitrate
    return lower_bitrate(CameraCodec(sock_factory=lambda: cam, link_binder=None), sleep=lambda s: None)


def test_the_camera_is_asked_for_a_mobile_bitrate_keeping_its_picture():
    cam = BitrateCam(kbps=3000)
    assert lower(cam) == "the camera now sends 2000 kbps (was 3000)"
    assert [p for c, p in cam.sent if c == 0x21] == [bytes([1, 1]) + struct.pack("<HHH", 1920, 1080, 2000) + bytes(1)]
    assert lower(cam) == "the camera sends 2000 kbps already"                    # once is enough
    assert not [c for c, _ in cam.sent[3:] if c == 0x21]


def test_bitrate_answers_that_change_nothing_are_said_so():
    assert "still reports 3000 kbps" in lower(BitrateCam("ignore"))
    assert "refused" in lower(BitrateCam("refuse"))
    h265 = BitrateCam(enc=2)
    assert "H.265" in lower(h265) and not [c for c, _ in h265.sent if c == 0x21]   # that's switch_to_h264's job


def test_sender_asks_an_h264_camera_for_the_mobile_bitrate_once():
    asked = []
    FakePub.made = []
    d = Targets(Server("http://1.1.1.1:5000", "k", "central", A))
    v = video.VideoSender(d, camera_urls=["rtsp://cam/main.264"], rtsp_factory=FakeCam, rtmp_factory=FakePub,
                          connectors=[None], tune_bitrate=lambda: asked.append(1) or "the camera now sends 2000 kbps")
    v.start()
    try:
        assert wait_for(lambda: asked and FakePub.made and len(FakePub.made[0].sent) > 2)
        v._tune_soon()                                             # as on a camera reconnect
        time.sleep(0.2)
        assert asked == [1]                                       # not again within TUNE_EVERY_S
    finally:
        v.stop()
    assert video.VideoSender(d).tune_bitrate is None              # tests and old callers: never asks



# ---------------------------------------------------------------------- ZT6 "Both" view (bard Drone 2, 2026-10-29)
class H265UnlessAllowed(FakeCam):
    """The ZT6 in Both: H.265 only; taken when the sender allows H.265 (the server converts it)."""
    opened_with = []

    def __init__(self, url, connect=None, allow_h265=False):
        super().__init__(url, connect, allow_h265)
        H265UnlessAllowed.opened_with.append(allow_h265)

    def open(self):
        if not self.allow_h265:
            raise rtsp.UnsupportedCodec("the camera sends H265")
        return self

    codec = "H265"

    @property
    def params(self):
        return ("H265", b"vps", SPS, PPS)


def test_in_both_view_h265_is_sent_as_it_is_and_the_camera_is_never_asked_to_switch():
    """Asking the ZT6 for H.264 in Both stopped its video until it was switched off and on."""
    asked = []
    H265UnlessAllowed.opened_with = []
    FakePub.made = []
    d = Targets(Server("http://1.1.1.1:5000", "k", "central", A))
    v = video.VideoSender(d, camera_urls=["rtsp://cam/video1"], rtsp_factory=H265UnlessAllowed, rtmp_factory=FakePub,
                          connectors=[None], fix_codec=lambda: asked.append(1) or "switched the camera to H.264",
                          view=lambda: "split")
    v._stop.wait = lambda t: v._stop.is_set()
    v.start()
    try:
        assert wait_for(lambda: FakePub.made and any(s[0] == "frame" for s in FakePub.made[-1].sent))
        assert asked == [] and v.h265_passthrough and True in H265UnlessAllowed.opened_with
        assert FakePub.made[-1].key.startswith("drone_h265")                  # the server converts it
    finally:
        v.stop()


def test_outside_both_view_an_h265_camera_is_still_asked_to_switch():
    asked = []
    d = Targets(Server("http://1.1.1.1:5000", "k", "central", A))
    v = video.VideoSender(d, camera_urls=["rtsp://cam/video1"], rtsp_factory=H265UnlessAllowed, rtmp_factory=FakePub,
                          connectors=[None], fix_codec=lambda: asked.append(1) or "the camera refused",
                          view=lambda: "thermal")
    v._stop.wait = lambda t: v._stop.is_set()
    v.start()
    try:
        assert wait_for(lambda: asked)
    finally:
        v.stop()
    broken = video.VideoSender(d, view=lambda: 1 / 0)                         # a failing view: as if not known
    assert broken._in_both_view() is False



def test_a_new_picture_starts_with_its_first_keyframe_not_the_next_one():
    """ZT6 view switch: the frames waiting were of the old picture; dropping them took the new
    picture's first keyframe along, so the new stream waited a whole keyframe interval more."""
    SPS2 = bytes.fromhex("6764001facd9405005bb011000000300100000030320f1831960")   # another size
    first_new_key = []

    class Switching(FakeCam):
        def read_frame(self):
            time.sleep(0.01)
            self.t += 33
            key = self.t % 330 == 33
            if self.t > 700 and key and not first_new_key:
                first_new_key.append(self.t)
                self.sps = SPS2                        # the camera's new picture starts at a keyframe
            return rtsp.Frame(self.t, [IDR + str(self.t).encode() if key else P1], key)

    class Recording(FakePub):
        def send_frame(self, nals, key, ts, cts=0, codec="H264"):
            super().send_frame(nals, key, ts, cts, codec)
            self.nals = getattr(self, "nals", []) + [nals]

    Recording.made = FakePub.made = []
    d = Targets(Server("http://1.1.1.1:5000", "k", "central", A))
    v = video.VideoSender(d, camera_urls=["rtsp://cam/video1"], rtsp_factory=Switching, rtmp_factory=Recording,
                          connectors=[None]).start()
    try:
        assert wait_for(lambda: len(Recording.made) == 2 and getattr(Recording.made[1], "nals", None))
        assert Recording.made[1].nals[0] == [IDR + str(first_new_key[0]).encode()]
        assert Recording.made[1].sent[:3] == [("meta", 1280, 720), ("seq",), ("frame", True)] or \
            Recording.made[1].sent[1:3] == [("seq",), ("frame", True)]
    finally:
        v.stop()

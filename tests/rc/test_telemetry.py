"""The drone's height from its telemetry (MAVLink), read only while measuring asks for it."""

import socket
import threading

from rc.gimbal_agent import mavlink
from rc.gimbal_agent.bridge import Bridge
from rc.gimbal_agent.link import CLEAR
from rc.gimbal_agent import telemetry
from rc.gimbal_agent.telemetry import MK15_DATALINK, DroneTelemetry, address

from .fakes import FakeApi, FakeGimbal, FakeLink

T = 1000.0

# packets made with pymavlink (the reference library), both protocol versions:
# lat 21.1234567, lon 72.8765432, 61.25 m above take-off, heading 273.5
POSITION_V1 = bytes.fromhex("fe1c0701012140e20100072f970cf813702b4474010042ef00007800e2ff0500d66a7db8")
POSITION_V2 = bytes.fromhex("fd1c000007010121000040e20100072f970cf813702b4474010042ef00007800e2ff0500d66ae93e")
# version 2 leaves out trailing zeros: lat -33.5, lon 151.2, on the ground
POSITION_V2_SHORT = bytes.fromhex("fd0c0000070101210000e8030000404e08ec004a1f5ae497")
ATTITUDE_V1 = bytes.fromhex("fe1c0701011e88130000cdcccc3dcdcc4cbe0000c03f0000000000000000000000009926")
HEARTBEAT_V1 = bytes.fromhex("fe0900fabf0000000000120800040319e5")     # from 250/191, onboard controller


def positions(data, parser=None):
    return [mavlink.position(p) for i, p in (parser or mavlink.Parser()).feed(data)
            if i == mavlink.GLOBAL_POSITION_INT]


# ---------------------------------------------------------------- the packets
def test_position_is_read_from_both_protocol_versions():
    want = {"lat": 21.1234567, "lon": 72.8765432, "height": 61.25, "heading": 273.5}
    assert positions(POSITION_V1) == [want] and positions(POSITION_V2) == [want]
    assert positions(POSITION_V2_SHORT) == [{"lat": -33.5, "lon": 151.2, "height": 0.0, "heading": 0.0}]


def test_other_messages_are_stepped_over_and_several_packets_in_one_read_all_count():
    assert len(positions(ATTITUDE_V1 + POSITION_V1 + ATTITUDE_V1 + POSITION_V2)) == 2


def test_a_packet_split_over_two_reads_is_put_together():
    p = mavlink.Parser()
    assert positions(POSITION_V2[:11], p) == [] and len(positions(POSITION_V2[11:], p)) == 1


def test_a_damaged_packet_is_dropped_and_the_next_one_still_read():
    bad = bytearray(POSITION_V1)
    bad[12] ^= 0xFF
    assert positions(bytes(bad)) == []
    assert len(positions(b"\x00\xfe\x03junk" + bytes(bad) + POSITION_V1)) == 1


def test_unknown_heading_is_none():
    payload = bytearray(mavlink.Parser().feed(POSITION_V1)[0][1])
    payload[-2:] = b"\xff\xff"
    assert mavlink.position(payload)["heading"] is None


def test_the_heartbeat_is_a_valid_one_that_does_not_pose_as_the_pilots_ground_station():
    assert mavlink.heartbeat(0) == HEARTBEAT_V1               # byte for byte what pymavlink makes
    (msgid, payload), = mavlink.Parser().feed(mavlink.heartbeat(5))
    assert msgid == mavlink.HEARTBEAT and payload[4] == 18 and payload[4] != 6   # 6 = ground station
    assert mavlink.SYSTEM_ID != 255                           # 255: the usual ground station's id


def test_address_from_settings():
    assert address("10.0.0.5:14550") == ("10.0.0.5", 14550)
    assert address(None) == MK15_DATALINK and address("nonsense") == MK15_DATALINK


# ---------------------------------------------------------------- the reader
class FakeSocket:
    def __init__(self, replies, stop):
        self.replies, self.stop, self.sent, self.closed = list(replies), stop, [], False

    def settimeout(self, t):
        pass

    def sendto(self, data, addr):
        self.sent.append((data, addr))

    def recvfrom(self, n):
        if not self.replies:
            self.stop.set()                 # nothing more: end the loop
            raise socket.timeout()
        return self.replies.pop(0), MK15_DATALINK

    def close(self):
        self.closed = True


def test_reader_says_hello_then_keeps_the_latest_position():
    t = DroneTelemetry(clock=lambda: T)
    stop = threading.Event()
    sock = FakeSocket([ATTITUDE_V1, POSITION_V1], stop)
    t.listen(sock, stop)
    assert sock.sent == [(mavlink.heartbeat(0), MK15_DATALINK)]       # one a second, nothing else
    assert t.latest(T + 1)["height"] == 61.25
    assert t.latest(T + 10) is None                                   # old: not used


def test_nothing_is_opened_or_sent_until_it_is_wanted():
    made = []
    t = DroneTelemetry(make_socket=lambda: made.append(1))
    assert t.wanted is False and t.latest() is None and made == []
    t.want(False)
    assert made == [] and t._thread is None


def test_want_opens_the_link_and_not_wanting_closes_it():
    stop_seen, socks = threading.Event(), []

    def make():
        s = FakeSocket([POSITION_V1], threading.Event())
        s.recvfrom = lambda n, s=s: (stop_seen.wait(0.01), (s.replies.pop(0) if s.replies else b"", MK15_DATALINK))[1]
        socks.append(s)
        return s
    t = DroneTelemetry(make_socket=make)
    t.want(True)
    for _ in range(200):
        if t.latest():
            break
        stop_seen.wait(0.01)
    assert t.latest()["height"] == 61.25
    thread = t._thread
    t.want(False)
    thread.join(2)
    assert not thread.is_alive() and socks[0].closed and t.latest() is None


# ---------------------------------------------------------------- in the bridge
class FakeTelemetry:
    def __init__(self, pos=None, why=None):
        self.pos, self.why, self.wanted, self.asked = pos, why, False, []

    def want(self, on):
        self.asked.append(bool(on))
        self.wanted = bool(on)

    def latest(self, now=None):
        return self.pos

    def problem(self):
        return self.why


def cmd(**kw):
    return dict({"pan": 0, "tilt": 0, "zoom": 0, "ts": T}, **kw)


def test_bridge_reads_the_drone_only_while_the_server_asks_and_reports_its_height():
    tel = FakeTelemetry({"height": 61.25, "lat": 21.1, "lon": 72.8, "heading": 10.0})
    a = FakeApi([cmd(), cmd(telemetry=True), cmd(telemetry=True), cmd(telemetry=False)])
    b = Bridge(FakeGimbal(attitude={"yaw": 0, "pitch": -40, "roll": 0}, zoom=1.0), FakeLink(a), telemetry=tel)
    for i in range(4):
        b.step(T + i)
    assert tel.asked == [False, True, True, False]
    assert ["drone" in s for s in a.status] == [False, True, True, False]
    assert a.status[1]["drone"]["height"] == 61.25


def test_no_position_from_the_drone_is_said_so_the_server_drops_the_old_one():
    a = FakeApi([cmd(telemetry=True)])
    b = Bridge(FakeGimbal(attitude={"yaw": 0, "pitch": -40, "roll": 0}), FakeLink(a), telemetry=FakeTelemetry(None))
    b.step(T)
    assert a.status[0]["drone"] is CLEAR


def test_bridge_without_a_telemetry_reader_is_as_before():
    a = FakeApi([cmd(telemetry=True)])
    b = Bridge(FakeGimbal(attitude={"yaw": 0, "pitch": -40, "roll": 0}), FakeLink(a))
    b.step(T)
    assert "drone" not in a.status[0]


def test_stopping_the_bridge_stops_reading_the_drone():
    tel = FakeTelemetry()
    tel.wanted = True
    Bridge(FakeGimbal(), FakeLink(FakeApi()), telemetry=tel).stop_threads()
    assert tel.asked == [False]


# ---------------------------------------------------------------- why no height
def listen_to(replies):
    """What the reader makes of these datagrams, a second apart."""
    ticks = iter(range(100000))
    t = DroneTelemetry(clock=lambda: T + next(ticks) * 0.25)
    stop = threading.Event()
    t.listen(FakeSocket(replies, stop), stop)
    return t


def test_nothing_arriving_points_at_the_mk15s_datalink_setting():
    t = listen_to([b""] * 8)
    assert t.problem() == telemetry.NOTHING and "Connection must be UDP" in t.problem()


def test_too_early_to_say_says_nothing():
    assert listen_to([b""]).problem() is None


def test_something_that_is_not_the_drones_telemetry():
    assert listen_to([b"\x55\x66\x01\x02hello"] * 8).problem() == telemetry.NOT_MAVLINK


def test_telemetry_without_the_position_message():
    heartbeat = bytes.fromhex("fe0900010100000000000203510403") + b"\x00\x00"
    body = heartbeat[1:-2]
    heartbeat = heartbeat[:-2] + mavlink.x25(bytes([50]), mavlink.x25(body)).to_bytes(2, "little")
    t = listen_to([heartbeat + ATTITUDE_V1] * 8)
    assert t.problem() == telemetry.NO_POSITION


def test_a_position_clears_the_problem_and_switching_off_forgets_it():
    t = listen_to([b""] * 8 + [POSITION_V1])
    assert t.problem() is None and t.latest(T)["height"] == 61.25
    t = listen_to([b""] * 8)
    t.wanted = True
    t.want(False)
    assert t.problem() is None


def test_bridge_passes_on_why_there_is_no_height():
    a = FakeApi([cmd(telemetry=True)])
    tel = FakeTelemetry(None, why=telemetry.NOTHING)
    Bridge(FakeGimbal(attitude={"yaw": 0, "pitch": -40, "roll": 0}), FakeLink(a), telemetry=tel).step(T)
    assert a.status[0]["drone"] == {"problem": telemetry.NOTHING}



# ---------------------------------------------------------------- Mission Planner's mirror
class FakeMirror:
    """The Wi-Fi socket Mission Planner's MAVLink Mirror sends to: never blocks."""
    def __init__(self, datagrams):
        self.datagrams, self.sent, self.closed = list(datagrams), [], False

    def recvfrom(self, n):
        if not self.datagrams:
            raise BlockingIOError()
        return self.datagrams.pop(0), ("192.168.43.20", 55123)

    def sendto(self, data, addr):
        self.sent.append((data, addr))

    def close(self):
        self.closed = True


def mirror_listen(datalink, mirror_datagrams, wifi=lambda: "192.168.43.101"):
    ticks = iter(range(100000))
    t = DroneTelemetry(clock=lambda: T + next(ticks) * 0.25, wifi=wifi)
    stop = threading.Event()
    mirror = FakeMirror(mirror_datagrams)
    t.listen(FakeSocket(datalink, stop), stop, mirror)
    return t, mirror


def test_the_position_comes_from_mission_planner_when_the_datalink_is_on_bluetooth():
    t, mirror = mirror_listen([b""] * 3, [ATTITUDE_V1, POSITION_V1])
    assert t.latest()["height"] == 61.25 and t.problem() is None
    # the only thing sent that way: asking the add-on on the laptop (never anything for the drone)
    assert mirror.sent and all(data == telemetry.ASK and addr[1] == telemetry.ASK_PORT for data, addr in mirror.sent)


def test_it_asks_on_the_wifi_every_2_s_on_both_broadcast_addresses():
    t, mirror = mirror_listen([b""] * 40, [])
    targets = {addr for _, addr in mirror.sent}
    assert targets == {("255.255.255.255", 14556), ("192.168.43.255", 14556)}
    asks = [a for a in mirror.sent if a[1][0] == "255.255.255.255"]
    assert 2 <= len(asks) < 40                                            # every 2 s, not every loop


def test_without_a_wifi_address_it_still_asks_everyone():
    t, mirror = mirror_listen([b""] * 8, [], wifi=lambda: None)
    assert {addr for _, addr in mirror.sent} == {("255.255.255.255", 14556)}


def test_no_wifi_just_keeps_asking():
    class NoWifi(FakeMirror):
        def sendto(self, data, addr):
            raise OSError("Network is unreachable")
    ticks = iter(range(100000))
    t = DroneTelemetry(clock=lambda: T + next(ticks) * 0.25, wifi=lambda: None)
    stop = threading.Event()
    t.listen(FakeSocket([b""] * 8, stop), stop, NoWifi([]))
    assert t.problem().startswith(telemetry.NOTHING)


def test_tests_listening_without_the_wifi_way_never_ask():
    t = listen_to([b""] * 8)
    assert t.problem() == telemetry.NOTHING


def test_packets_split_on_both_ways_in_do_not_mix():
    half = len(POSITION_V1) // 2
    t, _ = mirror_listen([POSITION_V1[:half], POSITION_V1[half:]], [POSITION_V1[:half], POSITION_V1[half:]])
    assert t.latest()["height"] == 61.25


def test_nothing_arriving_also_points_at_the_mission_planner_add_on():
    t, _ = mirror_listen([b""] * 8, [])
    why = t.problem()
    assert why.startswith(telemetry.NOTHING) and "Connection must be UDP" in why
    assert "Agrocast add-on in Mission Planner" in why and "same Wi-Fi as this MK15 (192.168.43.101)" in why
    assert len(why) <= 400                                                # the server keeps 400


def test_without_a_known_wifi_address_it_says_so():
    t, _ = mirror_listen([b""] * 8, [], wifi=lambda: None)
    assert "(address not known)" in t.problem()


def test_the_mirror_port_is_opened_with_the_reader_and_closed_with_it():
    mirrors = []

    def make_mirror():
        m = FakeMirror([POSITION_V1])
        mirrors.append(m)
        return m
    t = DroneTelemetry(make_socket=lambda: FakeSocket([], threading.Event()), make_mirror=make_mirror)
    t.want(True)
    for _ in range(200):
        if t.latest():
            break
        threading.Event().wait(0.01)
    assert t.latest()["height"] == 61.25
    thread = t._thread
    t.want(False)
    thread.join(2)
    assert mirrors and mirrors[0].closed


def test_tests_with_their_own_socket_never_open_a_real_port():
    assert DroneTelemetry(make_socket=lambda: None).make_mirror is None


def test_a_real_mirror_port_is_free_or_said_so():
    first = telemetry.open_mirror_socket(0)                                # any free port
    assert first is not None
    first.close()

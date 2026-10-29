from rc.gimbal_agent import siyi
from rc.gimbal_agent.gimbal import GIMBAL_ADDR, Gimbal

from .fakes import FakeSocket


def reply(cmd, data, seq=0):
    return siyi.build_packet(cmd, data, seq)


def test_speed_goes_to_the_gimbal_address_clamped():
    sock = FakeSocket()
    Gimbal(sock=sock).send_speed(250, -12)
    (cmd, data), addr = sock.sent[0]
    assert (cmd, data, addr) == (siyi.GIMBAL_SPEED, siyi.speed_payload(100, -12), GIMBAL_ADDR)


def test_sequence_numbers_increase_per_packet():
    sock = FakeSocket()
    g = Gimbal(sock=sock)
    g.send_center()
    g.send_center()
    assert g.seq.next() == 2


def test_query_attitude_decodes_matching_reply():
    data = siyi.i16(125) + siyi.i16(-300) + siyi.i16(0)
    sock = FakeSocket([reply(siyi.ACQUIRE_ATTITUDE, data)])
    assert Gimbal(sock=sock).query_attitude() == {"yaw": 12.5, "pitch": -30.0, "roll": 0.0}


def test_query_skips_other_commands_and_corrupt_replies():
    good = reply(siyi.CURRENT_ZOOM, bytes([4, 5]))
    corrupt = good[:-1] + bytes([good[-1] ^ 0xFF])
    other = reply(siyi.ACQUIRE_ATTITUDE, b"\x00" * 6)
    sock = FakeSocket([corrupt, other, good])
    g = Gimbal(sock=sock)
    assert g.query_zoom() == 4.5
    assert g.bad_replies == 1


def test_query_timeout_returns_none_and_restores_short_timeout():
    sock = FakeSocket()
    g = Gimbal(sock=sock)
    assert g.query_attitude() is None
    assert g.query_zoom() is None
    assert sock.timeout == 0.05


def test_zoom_stop_is_sent_without_waiting_and_zoom_in_waits_for_ack():
    sock = FakeSocket([reply(siyi.MANUAL_ZOOM, siyi.u16(45))])
    g = Gimbal(sock=sock)
    g.send_zoom(5)            # clamped to +1
    g.send_zoom(0)
    assert [p for p, _ in sock.sent] == [(siyi.MANUAL_ZOOM, siyi.manual_zoom_payload(1)),
                                        (siyi.MANUAL_ZOOM, siyi.manual_zoom_payload(0))]


def test_send_errors_do_not_raise():
    class Broken(FakeSocket):
        def sendto(self, data, addr):
            raise OSError("network down")
    g = Gimbal(sock=Broken())
    g.send_speed(10, 10)
    g.stop()
    assert g.query_attitude() is None


def test_stop_sends_zero_speed_and_zoom_stop():
    sock = FakeSocket()
    Gimbal(sock=sock).stop()
    assert [p for p, _ in sock.sent] == [(siyi.GIMBAL_SPEED, siyi.speed_payload(0, 0)),
                                        (siyi.MANUAL_ZOOM, siyi.manual_zoom_payload(0))]


# ---------------------------------------------------------------- drone link (camera not answering)
from rc.gimbal_agent import gimbal as gimbal_mod  # noqa: E402


class Binder:
    """Stands in for bind_to_drone_link: records calls, answers as told."""
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, sock):
        self.calls.append(sock)
        return self.answer(sock) if callable(self.answer) else self.answer


def silent_gimbal(binder, now):
    return Gimbal(sock=FakeSocket(), link_binder=binder, clock=lambda: now[0])


def test_a_camera_that_answers_never_touches_the_link():
    sock = FakeSocket([reply(siyi.CURRENT_ZOOM, bytes([2, 0]))] * 5)
    binder = Binder((None, "unused"))
    g = Gimbal(sock=sock, link_binder=binder)
    for _ in range(5):
        assert g.query_zoom() == 2.0
    assert binder.calls == [] and g.reachable and not g.on_link          # like Drone 2: unchanged


def test_silent_camera_ties_traffic_to_the_drone_link_once():
    now = [100.0]
    binder = Binder(lambda sock: (sock, "Android network eth0 (192.168.144.20)"))
    g = silent_gimbal(binder, now)
    g.query_attitude()
    g.query_zoom()
    assert binder.calls == [] and g.reachable                             # two misses: not yet
    g.query_attitude()
    assert len(binder.calls) == 1 and g.on_link and not g.reachable
    for _ in range(5):
        g.query_zoom()
    assert len(binder.calls) == 1                                         # once is enough
    g.sock.replies.append(reply(siyi.CURRENT_ZOOM, bytes([3, 0])))
    assert g.query_zoom() == 3.0 and g.reachable                          # answering again


def test_a_new_link_socket_replaces_the_old_one_and_failures_retry_later():
    now = [0.0]
    fresh = FakeSocket([reply(siyi.CURRENT_ZOOM, bytes([1, 0]))])
    attempts = iter([(None, "no 192.168.144.x address on this device"), (fresh, "source address 192.168.144.20")])
    binder = Binder(lambda sock: next(attempts))
    g = silent_gimbal(binder, now)
    for _ in range(3):
        g.query_zoom()
    assert len(binder.calls) == 1 and not g.on_link                        # failed: try again later
    for _ in range(3):
        g.query_zoom()
    assert len(binder.calls) == 1                                          # not before 30 s
    now[0] = 31.0
    g.query_zoom()
    assert len(binder.calls) == 2 and g.on_link and g.sock is fresh
    assert g.query_zoom() == 1.0 and fresh.timeout == 0.05
    g.send_speed(10, 0)
    assert fresh.sent[-1][0][0] == siyi.GIMBAL_SPEED                       # commands use the new socket


def test_outside_the_android_app_binding_does_nothing():
    sock = FakeSocket()
    assert gimbal_mod.bind_to_drone_link(sock) == (None, "not running inside the Android app")


# ---------------------------------------------------------------- model, zoom range, thermal
def test_model_is_asked_once_and_caps_absolute_zoom():
    sock = FakeSocket([reply(siyi.HARDWARE_ID, b"83xxxxxxxx")])
    g = Gimbal(sock=sock, link_binder=None)
    assert g.query_model() == ("ZT6", 6.0, True) and g.query_model() == ("ZT6", 6.0, True)
    assert [p[0] for p, _ in sock.sent].count(siyi.HARDWARE_ID) == 1         # remembered
    g.send_absolute_zoom(10)
    assert sock.sent[-1][0] == (siyi.ABSOLUTE_ZOOM, bytes([6, 0]))           # a ZT6 tops out at 6x
    assert Gimbal(sock=FakeSocket(), link_binder=None).zoom_max == 30.0       # unknown: as before


def test_a_silent_camera_is_asked_its_model_again_when_it_comes_back():
    sock = FakeSocket([reply(siyi.HARDWARE_ID, b"6B")])
    g = Gimbal(sock=sock, link_binder=None)
    assert g.query_model()[0] == "ZR10"
    for _ in range(3):
        g.query_zoom()                                                     # camera swapped: silence
    assert g.model is None
    sock.replies.append(reply(siyi.HARDWARE_ID, b"83"))
    assert g.query_model()[0] == "ZT6"


def test_measure_point_maps_to_thermal_pixels():
    sock = FakeSocket([reply(siyi.TEMP_AT_POINT, siyi.i16(3655) + siyi.u16(320) + siyi.u16(256))])
    g = Gimbal(sock=sock, link_binder=None)
    assert g.measure_point(0.5, 0.5) == {"temp": 36.55, "x": 320, "y": 256}
    assert sock.sent[-1][0] == (siyi.TEMP_AT_POINT, siyi.temp_point_payload(320, 256, 1))
    assert g.measure_point(2, -1) is None                                   # no answer
    assert sock.sent[-1][0] == (siyi.TEMP_AT_POINT, siyi.temp_point_payload(639, 0, 1))   # clamped


def test_view_switch_sends_the_image_type():
    sock = FakeSocket()
    g = Gimbal(sock=sock, link_binder=None)
    g.set_image_type("thermal")
    g.set_image_type("nonsense")
    assert [p for p, _ in sock.sent] == [(siyi.SET_IMAGE_TYPE, bytes([7]))]      # ZT6 thermal main
    assert g.view == "thermal"                       # remembered, for "temperatures only on thermal"
    g.set_image_type("wide")
    assert g.view == "wide"


def test_camera_chosen_in_the_portal_wins_over_detection():
    sock = FakeSocket([reply(siyi.HARDWARE_ID, b"6B")])
    g = Gimbal(sock=sock, link_binder=None)
    assert g.query_model()[0] == "ZR10"
    g.choose_model("ZT6")
    assert g.model == ("ZT6", 6.0, True) and g.detected[0] == "ZR10" and g.thermal
    g.send_absolute_zoom(20)
    assert sock.sent[-1][0] == (siyi.ABSOLUTE_ZOOM, bytes([6, 0]))
    g.choose_model("auto")
    assert g.model[0] == "ZR10" and g.zoom_max == 30.0
    g.choose_model("nonsense")
    assert g.model[0] == "ZR10"


def test_commands_a_camera_may_not_acknowledge_never_count_as_silence():
    g = Gimbal(sock=FakeSocket(), link_binder=lambda sock: (sock, "x"))
    for _ in range(5):
        g.send_focus(10, 10)          # a ZT6 has no autofocus: never answers
        g.send_zoom(1)
        g.send_absolute_zoom(3)
        g.set_image_type("thermal")
    assert g.reachable and not g.on_link and g.silent == 0


def test_zt6_views_are_the_normal_and_thermal_camera_types():
    assert siyi.IMAGE_TYPES == {"thermal": 7, "wide": 3, "split": 0}


# ---------------------------------------------------------------- ZT6 zoom readout (seen on the real camera)
def test_impossible_zoom_reading_is_ignored_and_the_confirmed_zoom_shown():
    sock = FakeSocket([reply(siyi.ABSOLUTE_ZOOM, bytes([3, 5]))])         # slider 3.5x accepted
    g = Gimbal(sock=sock, link_binder=None)
    g.chosen = siyi.MODELS_BY_NAME["ZT6"]
    g.send_absolute_zoom(3.5)
    g.poll_replies()
    assert g.known_zoom == 3.5
    sock.replies.append(reply(siyi.CURRENT_ZOOM, bytes([15, 4])))         # then "15.4x" on a 6x camera
    assert g.read_zoom() == 3.5                                            # not 15.4, not 6
    sock.replies.append(reply(siyi.CURRENT_ZOOM, bytes([4, 0])))          # a sane reading is used
    assert g.read_zoom() == 4.0 and g.known_zoom == 4.0


def test_zoom_buttons_keep_the_zoom_the_camera_reports_when_stopping():
    sock = FakeSocket()
    g = Gimbal(sock=sock, link_binder=None)
    g.chosen = siyi.MODELS_BY_NAME["ZT6"]
    g.send_zoom(1)
    sock.replies.append(reply(siyi.MANUAL_ZOOM, siyi.u16(10)))            # zoom in starts at 1.0x
    g.poll_replies()
    assert g.known_zoom == 1.0
    g.send_zoom(0)
    sock.replies.append(reply(siyi.MANUAL_ZOOM, siyi.u16(27)))            # stop: ended at 2.7x
    g.poll_replies()
    assert g.known_zoom == 2.7
    assert g.read_zoom() == 2.7                                            # camera silent on 0x18: last known
    assert g.reachable                                                     # zoom replies never count as silence


def test_java_lists_and_enumerations_become_python_lists():
    from rc.gimbal_agent.gimbal import _items

    class JList:                               # like Collections$UnmodifiableRandomAccessList
        def __init__(self, xs):
            self.xs = xs

        def toArray(self):
            return list(self.xs)

        def __iter__(self):
            raise TypeError("'Collections$UnmodifiableRandomAccessList' object is not iterable")

    class JEnum:
        def __init__(self, xs):
            self.xs = list(xs)

        def hasMoreElements(self):
            return bool(self.xs)

        def nextElement(self):
            return self.xs.pop(0)

    assert _items(JList([1, 2])) == [1, 2] and _items(JEnum("ab")) == ["a", "b"]
    assert _items(None) == [] and _items((3,)) == [3]


# ---------------------------------------------------------------- commands never wait for the camera
class Clock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t


def test_commands_never_wait_and_their_answers_are_picked_up_later():
    sock, clock = FakeSocket(), Clock()
    g = Gimbal(sock=sock, link_binder=None, clock=clock)
    g.chosen = siyi.MODELS_BY_NAME["ZT6"]
    timeouts = []
    sock.settimeout = lambda t: timeouts.append(t)
    g.send_speed(10, 0)
    g.send_zoom(1)
    g.send_absolute_zoom(9)                      # capped to the ZT6's 6x
    g.send_center()
    assert [p[0] for p, _ in sock.sent] == [siyi.GIMBAL_SPEED, siyi.MANUAL_ZOOM, siyi.ABSOLUTE_ZOOM, siyi.CENTER]
    assert timeouts == []                        # nothing waited for a reply
    sock.replies += [reply(siyi.GIMBAL_SPEED, b"\x01"), reply(siyi.MANUAL_ZOOM, siyi.u16(23)),
                     reply(siyi.ABSOLUTE_ZOOM, b"\x01")]
    g.poll_replies()
    assert g.known_zoom == 6.0 and g._pending == {} and timeouts == [0, 0.05]


def test_a_missing_zoom_answer_is_logged_after_a_while_not_waited_for(caplog):
    import logging
    caplog.set_level(logging.INFO, logger="gimbal")
    clock = Clock(10.0)
    g = Gimbal(sock=FakeSocket(), link_binder=None, clock=clock)
    g.send_zoom(1)
    g.poll_replies()
    assert "NO ACK" not in caplog.text
    clock.t = 10.5
    g.poll_replies()
    assert caplog.text.count("NO ACK") == 1 and g._pending == {}
    g.send_zoom(0)                               # "stop" without an answer: nothing to say
    clock.t = 11.0
    g.poll_replies()
    assert caplog.text.count("NO ACK") == 1 and g.reachable


def test_a_zoom_answer_arriving_during_a_query_is_not_lost():
    sock = FakeSocket()
    g = Gimbal(sock=sock, link_binder=None)
    g.send_zoom(1)
    sock.replies += [reply(siyi.MANUAL_ZOOM, siyi.u16(18)), reply(siyi.CURRENT_ZOOM, bytes([1, 8]))]
    assert g.query_zoom() == 1.8 and g.known_zoom == 1.8 and g._pending == {}


def test_no_thermal_answer_is_not_camera_silence():
    """A ZR10 (no thermal) never answers temperature requests: that is not 'camera gone'."""
    g = Gimbal(sock=FakeSocket(), link_binder=lambda sock: (sock, "x"))
    for _ in range(3):
        assert g.measure_point(0.5, 0.5) is None
        assert g.query_scene_temps() is None
    assert g.reachable and g.silent == 0 and not g.on_link


class LastSenderCamera:
    """A camera on this PC that, like the SIYI on the drone, sends every reply to the address
    that spoke to it LAST, and answers queries a little late."""

    def __init__(self, delay=0.03):
        import socket as sk
        import threading
        self.sock = sk.socket(sk.AF_INET, sk.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.addr, self.peer, self.delay = self.sock.getsockname(), None, delay
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        import threading
        while not self.stop.is_set():
            try:
                raw, self.peer = self.sock.recvfrom(256)
            except OSError:
                continue
            cmd_id = siyi.parse_packet(raw)[0]
            answer = {siyi.MANUAL_ZOOM: siyi.u16(25), siyi.GIMBAL_SPEED: b"\x01",
                      siyi.ACQUIRE_ATTITUDE: siyi.i16(10) + siyi.i16(20) + siyi.i16(0)}.get(cmd_id)
            if answer is not None:
                threading.Timer(self.delay, lambda c=cmd_id, a=answer: self._reply(c, a)).start()

    def _reply(self, cmd_id, data):
        try:
            self.sock.sendto(reply(cmd_id, data), self.peer)
        except OSError:
            pass

    def close(self):
        self.stop.set()
        self.thread.join(1)
        self.sock.close()


def test_readouts_keep_working_while_speed_commands_stream_out():
    """Seen on bard Drone 2 with two sockets: the replies went to the other one, and the
    camera looked 'not answering' every few seconds. One socket, a receiver thread."""
    import threading
    import time
    cam = LastSenderCamera(delay=0.03)
    g = Gimbal(addr=cam.addr, link_binder=None).start_receiver()
    stop = threading.Event()

    def control():                                  # 10 Hz speed, like the control loop
        while not stop.is_set():
            g.send_speed(20, 0)
            g.poll_replies()
            time.sleep(0.01)
    t = threading.Thread(target=control, daemon=True)
    t.start()
    try:
        answers = [g.query_attitude() for _ in range(20)]
        assert all(a == {"yaw": 1.0, "pitch": 2.0, "roll": 0.0} for a in answers)
        assert g.reachable and g.silent == 0
        g.send_zoom(1)
        assert until_true(lambda: g.known_zoom == 2.5)     # handled by the receiver, no one waited
    finally:
        stop.set()
        t.join(1)
        g.stop_receiver()
        g.sock.close()
        cam.close()


def until_true(cond, timeout=2.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_receiver_follows_the_socket_to_the_drone_link():
    import time
    cam = LastSenderCamera(delay=0)
    import socket as sk
    fresh = sk.socket(sk.AF_INET, sk.SOCK_DGRAM)
    g = Gimbal(addr=cam.addr, link_binder=lambda sock: (fresh, "source address 192.168.144.20"))
    g.addr = ("127.0.0.1", 9)                       # nobody there: the camera looks silent
    g.start_receiver()
    try:
        for _ in range(3):
            g.query_zoom()
        assert g.on_link and g.sock is fresh
        g.addr = cam.addr                           # the camera answers on the new socket
        time.sleep(0.1)
        assert g.query_attitude() == {"yaw": 1.0, "pitch": 2.0, "roll": 0.0}
    finally:
        g.stop_receiver()
        g.sock.close()
        cam.close()



def test_the_zoom_slider_waits_longer_for_its_answer(caplog):
    """A ZR10 answers the slider once it got there (seen: "NO ANSWER" after 0.3 s for 12x)."""
    import logging
    caplog.set_level(logging.INFO, logger="gimbal")
    sock, clock = FakeSocket(), Clock(10.0)
    g = Gimbal(sock=sock, link_binder=None, clock=clock)
    g.send_absolute_zoom(12)
    clock.t = 12.0
    g.poll_replies()
    assert "NO ANSWER" not in caplog.text
    sock.replies.append(reply(siyi.ABSOLUTE_ZOOM, b"\x01"))
    g.poll_replies()
    assert g.known_zoom == 12.0 and "camera answered" in caplog.text
    g.send_absolute_zoom(20)
    clock.t = 15.5
    g.poll_replies()
    assert "slider 20.0x: NO ANSWER in 3 s" in caplog.text

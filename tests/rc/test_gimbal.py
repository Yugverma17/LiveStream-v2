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

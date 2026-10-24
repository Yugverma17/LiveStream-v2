import pytest

from rc.gimbal_agent import siyi


def test_crc_is_crc16_xmodem():
    # standard check value for CRC-16/XMODEM over "123456789"
    assert siyi.crc16(b"123456789") == 0x31C3


def test_crc_table_matches_the_original_hardcoded_table():
    # spot checks against entries of the original gimbal_control.py _CRC16_TABLE
    t = siyi.CRC_TABLE
    assert (t[0], t[1], t[2], t[16], t[128], t[255]) == (0x0000, 0x1021, 0x2042, 0x1231, 0x9188, 0x1EF0)


def test_packet_layout():
    pkt = siyi.build_packet(siyi.GIMBAL_SPEED, b"\x0c\xf4", seq=258)
    assert pkt[:2] == b"\x55\x66"
    assert pkt[2] == 0x01                       # ctrl
    assert pkt[3:5] == b"\x02\x00"              # data length, little-endian
    assert pkt[5:7] == b"\x02\x01"              # seq 258, little-endian
    assert pkt[7] == 0x07                       # command id
    assert pkt[8:10] == b"\x0c\xf4"             # data
    assert int.from_bytes(pkt[10:12], "little") == siyi.crc16(pkt[:10])


def test_sequence_wraps_at_65536():
    s = siyi.Sequencer(start=65535)
    assert (s.next(), s.next()) == (65535, 0)


def test_parse_roundtrip_and_rejects_corruption():
    pkt = siyi.build_packet(siyi.ACQUIRE_ATTITUDE, b"\x01\x02\x03\x04\x05\x06", seq=1)
    assert siyi.parse_packet(pkt) == (0x0D, b"\x01\x02\x03\x04\x05\x06")
    flipped = pkt[:9] + bytes([pkt[9] ^ 0xFF]) + pkt[10:]
    assert siyi.parse_packet(flipped) is None                        # bad CRC: dropped (new)
    assert siyi.parse_packet(flipped, verify_crc=False) is not None  # the original's behaviour
    assert siyi.parse_packet(b"\x55\x66\x01") is None                 # too short
    assert siyi.parse_packet(b"\x00" * 12) is None                    # wrong header
    assert siyi.parse_packet(pkt[:-3]) is None                        # truncated


@pytest.mark.parametrize("yaw,pitch,expected", [(12, -12, b"\x0c\xf4"), (500, -500, b"\x64\x9c"), (0, 0, b"\x00\x00")])
def test_speed_payload_is_clamped_to_plus_minus_100(yaw, pitch, expected):
    assert siyi.speed_payload(yaw, pitch) == expected


def test_attitude_payload_is_tenths_of_a_degree_and_bounded():
    assert siyi.attitude_payload(12.5, -30) == (125).to_bytes(2, "little", signed=True) + (-300).to_bytes(2, "little", signed=True)
    assert siyi.attitude_payload(999, -999) == (1800).to_bytes(2, "little", signed=True) + (-900).to_bytes(2, "little", signed=True)


def test_absolute_zoom_payload():
    assert siyi.absolute_zoom_payload(4.5) == bytes([4, 5])
    assert siyi.absolute_zoom_payload(99) == bytes([30, 0])
    assert siyi.absolute_zoom_payload(0.2) == bytes([1, 0])


def test_focus_payload():
    assert siyi.focus_payload(300, 70000) == b"\x01" + (300).to_bytes(2, "little") + (65535).to_bytes(2, "little")


def test_reply_decoding():
    att = siyi.decode_attitude((125).to_bytes(2, "little", signed=True) +
                               (-300).to_bytes(2, "little", signed=True) + (0).to_bytes(2, "little"))
    assert att == {"yaw": 12.5, "pitch": -30.0, "roll": 0.0}
    assert siyi.decode_attitude(b"\x00\x01") is None
    assert siyi.decode_zoom(bytes([4, 5])) == 4.5
    assert siyi.decode_zoom_ack((45).to_bytes(2, "little")) == 4.5


# ---------------------------------------------------------------- camera models and thermal (ZT6/ZT30)
def test_models_from_the_hardware_id():
    assert siyi.decode_model(b"83abc") == ("ZT6", 6.0, True)
    assert siyi.decode_model(b"6Bxyz") == ("ZR10", 30.0, False)
    assert siyi.decode_model(b"6bxyz") == ("ZR10", 30.0, False)          # case doesn't matter
    assert siyi.decode_model(b"99") == (None, 30.0, False) and siyi.decode_model(b"8") is None


def test_thermal_payloads_and_replies():
    assert siyi.temp_point_payload(320, 256, 1) == siyi.u16(320) + siyi.u16(256) + bytes([1])
    assert siyi.temp_full_payload(1) == bytes([1]) and siyi.image_type_payload(8) == bytes([8])
    assert siyi.decode_temp_point(siyi.i16(3655) + siyi.u16(320) + siyi.u16(256)) == {"temp": 36.55, "x": 320, "y": 256}
    assert siyi.decode_temp_point(siyi.i16(-512) + siyi.u16(1) + siyi.u16(2))["temp"] == -5.12   # below zero
    full = siyi.i16(5230) + siyi.i16(1810) + siyi.u16(10) + siyi.u16(20) + siyi.u16(30) + siyi.u16(40)
    assert siyi.decode_temp_full(full) == {"max": 52.3, "min": 18.1, "max_x": 10, "max_y": 20, "min_x": 30, "min_y": 40}
    assert siyi.decode_temp_point(b"\x00") is None and siyi.decode_temp_full(b"\x00" * 11) is None

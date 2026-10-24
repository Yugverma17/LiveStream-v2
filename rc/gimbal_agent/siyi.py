"""SIYI gimbal SDK protocol: packets, CRC-16, and the payload for each command.

Pure functions, no network. Packet layout (all multi-byte fields little-endian):

    55 66 | CTRL(1) | LEN(2) | SEQ(2) | CMD_ID(1) | DATA(LEN) | CRC16(2)

CRC-16 here is the XMODEM variant (polynomial 0x1021, initial value 0), computed over
every byte before it. Output is byte-for-byte identical to the original
gimbal_control.py (checked in tests/rc/test_siyi_parity.py).

New: `parse_packet` checks the CRC of REPLIES too. The original only protected outgoing
packets, so a corrupted reply (e.g. an angle readout) was trusted.
"""

import struct

HEADER = b"\x55\x66"
CTRL = 0x01
MIN_PACKET = 10                      # header 2 + ctrl 1 + len 2 + seq 2 + cmd 1 + crc 2

# Command ids, as in SIYI's protocol document
HARDWARE_ID = 0x02
AUTO_FOCUS = 0x04
MANUAL_ZOOM = 0x05
GIMBAL_SPEED = 0x07
CENTER = 0x08
ACQUIRE_ATTITUDE = 0x0D
SET_ATTITUDE = 0x0E
ABSOLUTE_ZOOM = 0x0F
SET_IMAGE_TYPE = 0x11                # which camera is the main picture (ZT6/ZT30)
TEMP_AT_POINT = 0x12                 # thermal: temperature of one point (ZT6/ZT30)
TEMP_FULL_IMAGE = 0x14               # thermal: hottest/coldest point of the picture (ZT6/ZT30)
CURRENT_ZOOM = 0x18

# Camera models by the first two bytes of the HARDWARE_ID reply (the same table ArduPilot
# uses): name, highest zoom multiple, has a thermal camera. ZT6/A8/A2 zoom only digitally
# (6x); ZR10/ZR30/ZT30 are 30x hybrid. Asking a 6x camera for more than 6x does nothing.
MODELS = {
    b"6B": ("ZR10", 30.0, False),
    b"78": ("ZR30", 30.0, False),
    b"7A": ("ZT30", 30.0, True),
    b"83": ("ZT6", 6.0, True),
    b"73": ("A8 mini", 6.0, False),
    b"75": ("A2 mini", 6.0, False),
}
MODELS_BY_NAME = {m[0]: m for m in MODELS.values()}   # for the camera chosen in the portal
THERMAL_SIZE = (640, 512)           # ZT6/ZT30 thermal sensor: point coordinates are in these pixels
# 0x11 image types a portal may ask for. The ZT6 has a normal camera (SIYI calls it "zoom")
# and a thermal one, no separate wide-angle camera: the types naming "wide angle" (1, 5, 8)
# do nothing on it (seen on the real ZT6). These are ArduPilot's ZT6 lenses, valid on ZT30 too.
IMAGE_TYPES = {"thermal": 7,         # main: thermal, small: normal
               "wide": 3,            # main: normal camera, small: thermal ("Normal" in the portal)
               "split": 0}           # main: normal + thermal picture-in-picture ("Both")


def _make_crc_table(poly=0x1021):
    table = []
    for byte in range(256):
        crc = byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ poly) if crc & 0x8000 else (crc << 1)
        table.append(crc & 0xFFFF)
    return table


CRC_TABLE = _make_crc_table()


def crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc = ((crc << 8) & 0xFF00) ^ CRC_TABLE[((crc >> 8) & 0xFF) ^ byte]
    return crc & 0xFFFF


class Sequencer:
    """Packet sequence numbers: 0, 1, 2, ... wrapping at 65536."""

    def __init__(self, start=0):
        self.value = start

    def next(self) -> int:
        v = self.value
        self.value = (self.value + 1) % 65536
        return v


def build_packet(cmd_id: int, data: bytes, seq: int) -> bytes:
    body = HEADER + bytes([CTRL]) + struct.pack("<HH", len(data), seq) + bytes([cmd_id]) + data
    return body + struct.pack("<H", crc16(body))


def parse_packet(raw: bytes, verify_crc: bool = True):
    """(cmd_id, data) for a well-formed packet, else None."""
    if len(raw) < MIN_PACKET or raw[:2] != HEADER:
        return None
    data_len = int.from_bytes(raw[3:5], "little")
    end = 8 + data_len
    if len(raw) < end + 2:
        return None
    if verify_crc and int.from_bytes(raw[end:end + 2], "little") != crc16(raw[:end]):
        return None
    return raw[7], raw[8:end]


# ---------------------------------------------------------------- value encoding
def i8(v) -> bytes:
    return int(v).to_bytes(1, "little", signed=True)


def u16(v) -> bytes:
    return max(0, min(65535, int(v))).to_bytes(2, "little", signed=False)


def i16(v) -> bytes:
    return int(v).to_bytes(2, "little", signed=True)


def read_i16(b: bytes) -> int:
    return int.from_bytes(b, "little", signed=True)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


# ---------------------------------------------------------------- payloads
def speed_payload(yaw_speed, pitch_speed) -> bytes:
    """Pan/tilt speed, each -100..100."""
    return i8(clamp(int(yaw_speed), -100, 100)) + i8(clamp(int(pitch_speed), -100, 100))


def manual_zoom_payload(direction) -> bytes:
    """1 = zoom in, -1 = zoom out, 0 = stop."""
    return i8(clamp(int(direction), -1, 1))


def center_payload() -> bytes:
    return bytes([0x01])


def focus_payload(touch_x, touch_y) -> bytes:
    """Auto-focus at a point: auto_focus=1 + x (u16) + y (u16)."""
    return bytes([0x01]) + u16(touch_x) + u16(touch_y)


def attitude_payload(yaw_deg, pitch_deg) -> bytes:
    """Absolute angle in tenths of a degree. These bounds are a generous safety net; the
    gimbal's firmware enforces its real mechanical limits."""
    return i16(clamp(round(yaw_deg * 10), -1800, 1800)) + i16(clamp(round(pitch_deg * 10), -900, 900))


def absolute_zoom_payload(level) -> bytes:
    """Zoom multiple 1.0-30.0 as whole part + tenths, e.g. 4.5 -> 04 05."""
    level = clamp(float(level), 1.0, 30.0)
    whole = int(level)
    tenths = int(round((level - whole) * 10)) % 10
    return bytes([whole, tenths])


def image_type_payload(image_type) -> bytes:
    return bytes([clamp(int(image_type), 0, 8)])


def temp_point_payload(x, y, flag=1) -> bytes:
    """Point temperature: x, y in thermal pixels; flag 0 off, 1 once, 2 continuous (5 Hz)."""
    return u16(x) + u16(y) + bytes([clamp(int(flag), 0, 2)])


def temp_full_payload(flag=1) -> bytes:
    return bytes([clamp(int(flag), 0, 2)])


# ---------------------------------------------------------------- reply decoding
def decode_model(data: bytes):
    """(name, zoom_max, thermal) for a HARDWARE_ID reply; unknown models -> (None, 30.0, False)."""
    if not data or len(data) < 2:
        return None
    return MODELS.get(bytes(data[:2]).upper(), (None, 30.0, False))


def decode_temp_point(data: bytes):
    """{"temp" (C), "x", "y"} or None."""
    if not data or len(data) < 6:
        return None
    return {"temp": read_i16(data[0:2]) / 100.0,
            "x": int.from_bytes(data[2:4], "little"), "y": int.from_bytes(data[4:6], "little")}


def decode_temp_full(data: bytes):
    """Hottest and coldest point of the thermal picture: {"max","min" (C), "max_x".."min_y"}."""
    if not data or len(data) < 12:
        return None
    u = lambda i: int.from_bytes(data[i:i + 2], "little")
    return {"max": read_i16(data[0:2]) / 100.0, "min": read_i16(data[2:4]) / 100.0,
            "max_x": u(4), "max_y": u(6), "min_x": u(8), "min_y": u(10)}

def decode_attitude(data: bytes):
    """{"yaw","pitch","roll"} in degrees, or None if too short."""
    if not data or len(data) < 6:
        return None
    return {"yaw": read_i16(data[0:2]) / 10.0,
            "pitch": read_i16(data[2:4]) / 10.0,
            "roll": read_i16(data[4:6]) / 10.0}


def decode_zoom(data: bytes):
    """Current zoom multiple, or None."""
    if not data or len(data) < 2:
        return None
    return data[0] + data[1] / 10.0


def decode_zoom_ack(data: bytes):
    """The manual-zoom ACK carries the current zoom multiple (u16 / 10)."""
    if not data or len(data) < 2:
        return None
    return read_i16(data[0:2]) / 10.0

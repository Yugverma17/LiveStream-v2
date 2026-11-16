"""The little of MAVLink (the drone's telemetry language, ArduPilot and PX4 alike) the remote
needs: read the drone's position message, and say "I'm listening" (a heartbeat).

A packet: start byte (0xFE version 1, 0xFD version 2), length, header, message id, payload,
checksum. The checksum also covers one secret-per-message byte (CRC_EXTRA), so a packet of a
message not listed here can't be checked and is skipped by its length.
"""

import struct

V1, V2 = 0xFE, 0xFD
HEARTBEAT, GLOBAL_POSITION_INT = 0, 33
CRC_EXTRA = {HEARTBEAT: 50, GLOBAL_POSITION_INT: 104}

# who the remote says it is. Not a ground station (type 6): a flight controller counts
# ground-station heartbeats to notice it lost its pilot's link, and ours must never look
# like the pilot's.
SYSTEM_ID, COMPONENT_ID = 250, 191          # 191: onboard computer
TYPE_ONBOARD_CONTROLLER, AUTOPILOT_INVALID, STATE_ACTIVE = 18, 8, 4

_POSITION = struct.Struct("<IiiiihhhH")     # time, lat, lon, alt, relative_alt, vx, vy, vz, hdg
_HEARTBEAT = struct.Struct("<IBBBBB")


def x25(data, crc=0xFFFF):
    for b in data:
        tmp = (b ^ crc) & 0xFF
        tmp = (tmp ^ (tmp << 4)) & 0xFF
        crc = ((crc >> 8) ^ (tmp << 8) ^ (tmp << 3) ^ (tmp >> 4)) & 0xFFFF
    return crc


def heartbeat(seq=0):
    """A version-1 heartbeat from this remote: all it ever sends."""
    payload = _HEARTBEAT.pack(0, TYPE_ONBOARD_CONTROLLER, AUTOPILOT_INVALID, 0, STATE_ACTIVE, 3)
    body = bytes([len(payload), seq & 0xFF, SYSTEM_ID, COMPONENT_ID, HEARTBEAT]) + payload
    return bytes([V1]) + body + struct.pack("<H", x25(bytes([CRC_EXTRA[HEARTBEAT]]), x25(body)))


def position(payload):
    """{"lat", "lon" (degrees), "height" (m above where it took off), "heading" (degrees or
    None)} from a GLOBAL_POSITION_INT payload; None if it's too short."""
    payload = bytes(payload) + bytes(max(0, _POSITION.size - len(payload)))   # v2 drops trailing zeros
    if len(payload) != _POSITION.size:
        return None
    _, lat, lon, _, relative_alt, _, _, _, hdg = _POSITION.unpack(payload)
    return {"lat": lat / 1e7, "lon": lon / 1e7, "height": relative_alt / 1000.0,
            "heading": None if hdg == 0xFFFF else hdg / 100.0}


class Parser:
    """Bytes in (any chunking), checked packets out: feed() returns [(message id, payload)]
    for the messages in CRC_EXTRA; everything else is skipped. `seen` counts every packet by
    message id (the skipped ones too), `damaged` the ones whose checksum was wrong."""

    def __init__(self):
        self.buf = b""
        self.seen = {}
        self.damaged = 0

    def feed(self, data):
        self.buf += bytes(data)
        out = []
        while True:
            start = min((i for i in (self.buf.find(bytes([V1])), self.buf.find(bytes([V2]))) if i >= 0),
                        default=-1)
            if start < 0:
                self.buf = b""
                return out
            self.buf = self.buf[start:]
            if len(self.buf) < 3:
                return out
            v2 = self.buf[0] == V2
            length = self.buf[1]
            header = 10 if v2 else 6
            signed = 13 if v2 and self.buf[2] & 0x01 else 0
            total = header + length + 2 + signed
            if len(self.buf) < total:
                if len(self.buf) > 600:             # can't be a packet: a stray start byte
                    self.buf = self.buf[1:]
                    continue
                return out
            msgid = int.from_bytes(self.buf[7:10], "little") if v2 else self.buf[5]
            payload = self.buf[header:header + length]
            crc = struct.unpack("<H", self.buf[header + length:header + length + 2])[0]
            extra = CRC_EXTRA.get(msgid)
            if extra is None:
                self.seen[msgid] = self.seen.get(msgid, 0) + 1
                self.buf = self.buf[total:]         # not one we read: step over all of it
                continue
            if x25(bytes([extra]), x25(self.buf[1:header + length])) != crc:
                self.damaged += 1
                self.buf = self.buf[1:]
                continue
            self.seen[msgid] = self.seen.get(msgid, 0) + 1
            out.append((msgid, payload))
            self.buf = self.buf[total:]

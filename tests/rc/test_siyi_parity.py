"""Byte-for-byte check against the ORIGINAL gimbal_control.py (read-only backup).

Skipped if the backup folder isn't on this machine. Only the original's pure functions
are imported; nothing in it is run against hardware or changed.
"""

import importlib.util
import os
import random

import pytest

from rc.gimbal_agent import siyi

ORIGINAL = os.environ.get("AGROCAST_ORIGINAL",
                          r"D:\Projects\Agrocast\LiveStream_original\gimbal_control.py")


@pytest.fixture(scope="module")
def original():
    if not os.path.exists(ORIGINAL):
        pytest.skip("original gimbal_control.py not available")
    spec = importlib.util.spec_from_file_location("original_gimbal_control", ORIGINAL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)          # defines functions only; main() is behind __main__
    return mod


def test_crc_table_is_identical(original):
    assert siyi.CRC_TABLE == original._CRC16_TABLE


def test_packets_are_identical_for_random_commands(original):
    rng = random.Random(42)
    original._seq = 0
    seq = siyi.Sequencer()
    for _ in range(2000):
        cmd = rng.choice([0x04, 0x05, 0x07, 0x08, 0x0D, 0x0E, 0x0F, 0x18])
        data = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 12)))
        assert siyi.build_packet(cmd, data, seq.next()) == original.build_packet(cmd, data)


def test_payload_encoders_match(original):
    for v in (-200, -100, -12, 0, 6, 45, 100, 200):
        assert siyi.speed_payload(v, -v) == original.to_i8(max(-100, min(100, v))) + original.to_i8(max(-100, min(100, -v)))
    for v in (-5, 0, 300, 65535, 70000):
        assert siyi.u16(v) == original.to_u16(v)

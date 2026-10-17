import os

import pytest

from central import security, sizing


def test_password_hash_roundtrip_and_salt():
    h1, h2 = security.hash_password("pw-123456789"), security.hash_password("pw-123456789")
    assert h1 != h2                                   # random salt
    assert security.verify_password("pw-123456789", h1)
    assert not security.verify_password("pw-12345678", h1)
    assert not security.verify_password("x", None)
    assert not security.verify_password("x", "garbage")


def test_tokens_are_random_and_only_hashes_are_compared():
    a, b = security.new_device_token(), security.new_device_token()
    assert a != b and a.startswith("agd_") and len(a) > 40
    assert security.token_hash(a) == security.token_hash(a) != security.token_hash(b)
    assert security.new_api_key().startswith("agk_")


def test_session_sign_verify_tamper_kind_expiry():
    now = [1000.0]
    s = security.SessionSigner(b"k" * 32, clock=lambda: now[0])
    t = s.issue("admin", "yug", ttl_s=60)
    assert s.verify(t, "admin") == "yug"
    assert s.verify(t, "portal") is None                         # an admin cookie isn't a portal cookie
    assert s.verify(t[:-1] + ("0" if t[-1] != "0" else "1"), "admin") is None
    assert security.SessionSigner(b"x" * 32).verify(t, "admin") is None   # other key
    assert s.verify(None, "admin") is None and s.verify("a.b", "admin") is None
    now[0] += 61
    assert s.verify(t, "admin") is None


def test_session_subject_cannot_be_swapped():
    s = security.SessionSigner(b"k" * 32)
    kind, subj, exp, sig = s.issue("portal", "acme", 60).split(".")
    other = s.issue("portal", "evil", 60).split(".")[1]
    assert s.verify(".".join([kind, other, exp, sig]), "portal") is None


def test_session_key_is_created_once_and_kept(tmp_path):
    p = str(tmp_path / "s" / "session.key")
    k1 = security.load_or_create_key(p)
    assert len(k1) == 32 and security.load_or_create_key(p) == k1
    if os.name != "nt":
        assert oct(os.stat(p).st_mode & 0o777) == "0o600"


def test_login_throttle_locks_one_key_only():
    now = [0.0]
    t = security.LoginThrottle(max_failures=3, window_s=60, lockout_s=120, clock=lambda: now[0])
    for _ in range(3):
        t.failed("a")
    assert t.blocked("a") and not t.blocked("b")
    now[0] += 121
    assert not t.blocked("a")
    t.failed("a")
    t.succeeded("a")
    t.failed("a"); t.failed("a")
    assert not t.blocked("a")                         # success cleared the earlier failure


@pytest.mark.parametrize("plan,cams,expected", [
    ("live", 1, [("t3.medium", 1)]),
    ("live", 4, [("t3.medium", 4)]),
    ("live", 5, [("t3.large", 5)]),
    ("live", 10, [("t3.large", 10)]),
    ("live", 12, [("t3.large", 6), ("t3.large", 6)]),
    ("ai", 1, [("g4dn.xlarge", 1)]),
    ("ai", 2, [("g4dn.xlarge", 2)]),
    ("ai", 3, [("g4dn.2xlarge", 3)]),
    ("ai", 4, [("g4dn.2xlarge", 4)]),
    ("ai", 5, [("g4dn.2xlarge", 3), ("g4dn.xlarge", 2)]),
    ("ai", 8, [("g4dn.2xlarge", 4), ("g4dn.2xlarge", 4)]),
])
def test_sizing_table(plan, cams, expected):
    got = sizing.recommend(plan, cams)
    assert [(s["instance_type"], s["cameras"]) for s in got] == expected
    assert sum(s["cameras"] for s in got) == cams

import gzip
import hashlib
import io
import os
import shutil
import sqlite3
import tarfile

import pytest

from central.registry import Registry
from central.releases import COMPONENT, AgentReleases, build_package
from central.settings import REPO_ROOT

AGENT_SRC = os.path.join(REPO_ROOT, "rc", "gimbal_agent")


@pytest.fixture
def reg(tmp_path):
    return Registry(str(tmp_path / "c.db"))


def test_client_server_camera_device_lifecycle(reg):
    reg.create_client("acme", "Acme Farms", "ai", 2)
    s = reg.add_server("acme", "i-0123456789abcdef0", "ai", "g4dn.xlarge")
    reg.add_camera("acme", "cam_drone", "Drone", "drone", s["id"])
    d = reg.add_device("acme", "cam_drone", "remote", "MK15 #1", "hash1")
    assert reg.device_by_token("hash1")["id"] == d["id"]
    assert "token_hash" not in reg.devices("acme")[0]          # never listed back
    reg.revoke_device(d["id"])
    assert reg.device_by_token("hash1") is None
    with pytest.raises(KeyError):
        reg.revoke_device(d["id"])


@pytest.mark.parametrize("args", [("Bad Id", "x", "live", 1), ("acme\n", "x", "live", 1),
                                  ("ok", "x", "gpu", 1), ("ok", "x", "live", 0)])
def test_client_validation(reg, args):
    with pytest.raises(ValueError):
        reg.create_client(*args)


def test_duplicates_and_cross_client_links_are_refused(reg):
    reg.create_client("acme", "A", "live", 1)
    reg.create_client("other", "O", "live", 1)
    s = reg.add_server("acme", "i-0123456789abcdef0", "live")
    with pytest.raises(sqlite3.IntegrityError):
        reg.create_client("acme", "A", "live", 1)
    with pytest.raises(sqlite3.IntegrityError):
        reg.add_server("other", "i-0123456789abcdef0", "live")          # one server, one client
    with pytest.raises(ValueError):
        reg.add_camera("other", "cam", "c", "drone", s["id"])            # not other's server
    with pytest.raises(ValueError):
        reg.add_device("acme", "no_such_cam", "remote", "", "h")
    with pytest.raises(ValueError):
        reg.add_server("acme", "not-an-id", "live")


def test_record_seen_keeps_last_known(reg):
    reg.create_client("acme", "A", "live", 1)
    reg.add_server("acme", "i-0123456789abcdef0", "live")
    reg.record_seen("i-0123456789abcdef0", "running", "3.3.3.3", "t3.medium")
    s = reg.servers("acme")[0]
    assert (s["last_state"], s["last_ip"], s["instance_type"]) == ("running", "3.3.3.3", "t3.medium")


# ------------------------------------------------------------------ releases
def test_package_is_reproducible_and_versioned_by_content():
    a, va = build_package(AGENT_SRC)
    b, vb = build_package(AGENT_SRC)
    assert a == b and va == vb and len(va) == 12


def test_package_contents(tmp_path):
    data, version = build_package(AGENT_SRC)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        names = tar.getnames()
        assert f"{COMPONENT}/__main__.py" in names and f"{COMPONENT}/siyi.py" in names
        assert tar.extractfile(f"{COMPONENT}/VERSION").read().decode().strip() == version
        assert all(n.startswith(f"{COMPONENT}/") and ".." not in n for n in names)
        assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
        assert all(m.mtime == 0 and m.uid == 0 for m in tar.getmembers())


def test_code_change_changes_version_and_line_endings_dont(tmp_path):
    src = tmp_path / "gimbal_agent"
    shutil.copytree(AGENT_SRC, src, ignore=shutil.ignore_patterns("__pycache__"))
    _, v1 = build_package(str(src))
    p = src / "bridge.py"
    lf = p.read_bytes().replace(b"\r\n", b"\n")                   # this checkout may already be CRLF
    p.write_bytes(lf.replace(b"\n", b"\r\n"))
    assert build_package(str(src))[1] == v1                       # CRLF from a Windows checkout
    p.write_bytes(lf)
    assert build_package(str(src))[1] == v1                       # LF from a Linux checkout
    p.write_bytes(p.read_bytes() + b"\n# change\n")
    assert build_package(str(src))[1] != v1


def test_not_an_agent_is_refused(tmp_path):
    (tmp_path / "x.py").write_text("print(1)")
    with pytest.raises(ValueError):
        build_package(str(tmp_path))


def test_publish_rollback_and_lookup(tmp_path, reg):
    rel = AgentReleases(reg, str(tmp_path / "releases"))
    assert rel.current() is None
    src = tmp_path / "gimbal_agent"
    shutil.copytree(AGENT_SRC, src, ignore=shutil.ignore_patterns("__pycache__"))
    r1 = rel.publish(str(src), "yug")
    assert r1["sha256"] == hashlib.sha256(open(rel.package_path(r1["version"]), "rb").read()).hexdigest()
    (src / "bridge.py").write_text((src / "bridge.py").read_text() + "\n# v2\n")
    r2 = rel.publish(str(src), "yug")
    assert rel.current()["version"] == r2["version"] != r1["version"]
    assert rel.publish(str(src), "yug")["version"] == r2["version"]       # unchanged code: same version
    assert len(rel.list()) == 2
    rel.set_current(r1["version"])
    assert rel.current()["version"] == r1["version"]
    with pytest.raises(KeyError):
        rel.set_current("0123456789ab")
    assert rel.package_path("../../etc/passwd") is None

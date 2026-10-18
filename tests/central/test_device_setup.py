"""Drone PC setup files and MK15 pairing codes, from the portal and the control room."""

import json
import os

from central.device_setup import CONFIG_MARKER

from .conftest import H


def fake_launcher(central):
    os.makedirs(os.path.dirname(central.settings.launcher_exe), exist_ok=True)
    with open(central.settings.launcher_exe, "wb") as f:
        f.write(b"MZ-generic-launcher")


def devices_for(central, client="acme"):
    central.http.cookies.clear()
    r = central.http.post("/api/login", json={"id": client, "password": f"{client}-portal-pw"}, headers=H)
    assert r.status_code == 200
    return central.http.get("/api/portal/devices").json()["devices"]


def embedded_config(exe_bytes):
    i = exe_bytes.rfind(CONFIG_MARKER)
    return json.loads(exe_bytes[i + len(CONFIG_MARKER):])


def test_client_downloads_a_working_drone_pc_setup(central):
    central.setup_client()
    fake_launcher(central)
    devs = devices_for(central)
    pc = next(d for d in devs if d["kind"] == "launcher")
    assert pc["ready"] and pc["camera_name"] == "Drone"
    r = central.http.get(f"/api/portal/devices/{pc['id']}/setup.exe")
    assert r.status_code == 200 and r.content.startswith(b"MZ-generic-launcher")
    assert 'filename="Agrocast-Setup-acme-cam_drone.exe"' in r.headers["content-disposition"]
    cfg = embedded_config(r.content)
    assert cfg["client"] == "acme" and cfg["camera_id"] == "cam_drone" and cfg["central_url"] == "https://central.test"
    # the token inside really works for this drone
    d = central.http.get("/api/discover/launcher", params={"client": "acme", "camera": "cam_drone"},
                         headers={"X-Device-Token": cfg["device_token"]})
    assert d.json()["server_state"] == "running"
    # downloading again gives the same, still-valid file
    assert embedded_config(central.http.get(f"/api/portal/devices/{pc['id']}/setup.exe").content) == cfg


def test_without_the_uploaded_launcher_it_says_so(central):
    central.setup_client()
    pc = next(d for d in devices_for(central) if d["kind"] == "launcher")
    r = central.http.get(f"/api/portal/devices/{pc['id']}/setup.exe")
    assert r.status_code == 503 and "uploaded" in r.json()["error"]


def test_pairing_code_sets_up_an_mk15_once(central):
    central.setup_client()
    rc = next(d for d in devices_for(central) if d["kind"] == "remote")
    code = central.http.post(f"/api/portal/devices/{rc['id']}/pairing-code", headers=H).json()
    assert len(code["code"]) == 9 and code["code"][4] == "-" and code["valid_minutes"] == 30
    central.http.cookies.clear()
    pair = lambda c: central.http.post("/api/pair", json={"code": c})
    cfg = pair(code["code"].replace("-", " "))           # spaces/dashes don't matter
    assert cfg.status_code == 200
    agent = cfg.json()
    assert set(agent) == {"central_url", "client", "camera_id", "device_token"}
    d = central.http.get("/api/discover/remote", params={"client": "acme", "camera": "cam_drone"},
                         headers={"X-Device-Token": agent["device_token"]})
    assert d.json()["server_state"] == "running"
    assert pair(code["code"]).status_code == 403                                  # once only
    assert pair("0000-0000").status_code == 403 and pair("12").status_code == 403


def test_pairing_code_expires(central):
    central.setup_client()
    rc = next(d for d in devices_for(central) if d["kind"] == "remote")
    code = central.http.post(f"/api/portal/devices/{rc['id']}/pairing-code", headers=H).json()["code"]
    reg = central.registry
    old = reg.clock
    reg.clock = lambda: old() + 31 * 60
    try:
        assert central.http.post("/api/pair", json={"code": code}).status_code == 403
    finally:
        reg.clock = old


def test_guessing_codes_is_slowed_down(central):
    for _ in range(10):
        central.http.post("/api/pair", json={"code": "1111-1111"})
    assert central.http.post("/api/pair", json={"code": "1111-1111"}).status_code == 429


def test_a_client_cannot_use_another_clients_devices(central):
    central.setup_client()
    central.setup_client(client="other", camera="cam_x", stream="x")
    fake_launcher(central)
    theirs = devices_for(central, "other")
    devices_for(central, "acme")                      # signed in as acme now
    for d in theirs:
        assert central.http.get(f"/api/portal/devices/{d['id']}/setup.exe").status_code == 404
        assert central.http.post(f"/api/portal/devices/{d['id']}/pairing-code", headers=H).status_code == 404


def test_revoked_device_disappears_and_its_code_stops_working(central):
    ids = central.setup_client()
    rc = next(d for d in devices_for(central) if d["kind"] == "remote")
    code = central.http.post(f"/api/portal/devices/{rc['id']}/pairing-code", headers=H).json()["code"]
    central.http.cookies.clear()
    central.login()
    assert central.post(f"/admin/api/devices/{rc['id']}/revoke").status_code == 200
    assert central.http.post("/api/pair", json={"code": code}).status_code == 403
    assert rc["id"] not in [d["id"] for d in devices_for(central)]


def test_admin_gets_setup_file_and_pairing_code_too(central):
    central.setup_client()
    fake_launcher(central)
    central.http.cookies.clear()
    central.login()
    devs = central.registry.devices("acme")
    pc = next(d for d in devs if d["kind"] == "launcher")
    rc = next(d for d in devs if d["kind"] == "remote")
    assert central.http.get(f"/admin/api/devices/{pc['id']}/setup.exe").status_code == 200
    assert central.post(f"/admin/api/devices/{rc['id']}/pairing-code").json()["valid_minutes"] == 30
    assert central.post(f"/admin/api/devices/{pc['id']}/pairing-code").status_code == 400   # PCs don't pair


def test_mk15_page_and_script_are_served(central):
    page = central.http.get("/rc/")
    assert page.status_code == 200 and "f-droid.org/packages/com.termux.boot" in page.text
    script = central.http.get("/rc.sh").text
    assert 'CENTRAL="https://central.test"' in script and "/api/pair" in script and "\r\n" not in script
    assert "read -r CODE < /dev/tty" in script


def test_pages_work_without_the_trailing_slash(central):
    for name in ("rc", "admin", "portal"):
        r = central.http.get(f"/{name}", follow_redirects=False)
        assert r.status_code in (302, 307) and r.headers["location"] == f"/{name}/"
        assert central.http.get(f"/{name}").status_code == 200

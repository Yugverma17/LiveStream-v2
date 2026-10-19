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
    assert set(agent) == {"central_url", "client", "camera_id", "device_token", "camera_name", "client_name"}
    assert agent["camera_name"] == "Drone"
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


def test_mk15_setup_script_is_still_served_as_a_fallback(central):
    assert central.http.get("/rc/").status_code == 404          # no separate setup page any more
    script = central.http.get("/rc.sh").text
    assert 'CENTRAL="https://central.test"' in script and "/api/pair" in script and "\r\n" not in script
    assert "read -r CODE < /dev/tty" in script


def test_pages_work_without_the_trailing_slash(central):
    for name in ("admin", "portal"):
        r = central.http.get(f"/{name}", follow_redirects=False)
        assert r.status_code in (302, 307) and r.headers["location"] == f"/{name}/"
        assert central.http.get(f"/{name}").status_code == 200


def test_remote_app_download_for_signed_in_clients_and_admins(central):
    central.setup_client()
    devices_for(central)                                       # signed in as the client
    assert central.http.get("/api/portal/remote-app.apk").status_code == 503     # not uploaded yet
    os.makedirs(os.path.dirname(central.settings.remote_apk), exist_ok=True)
    with open(central.settings.remote_apk, "wb") as f:
        f.write(b"PK-apk")
    r = central.http.get("/api/portal/remote-app.apk")
    assert r.status_code == 200 and r.content == b"PK-apk"
    assert r.headers["content-type"] == "application/vnd.android.package-archive"
    central.http.cookies.clear()
    assert central.http.get("/api/portal/remote-app.apk").status_code == 401
    central.login()
    assert central.http.get("/admin/api/remote-app.apk").status_code == 200


def kinds_for(central, client, camera):
    return sorted(d["kind"] for d in central.registry.devices(client)
                  if d["camera_id"] == camera and not d["revoked_at"] and central.registry.device_nonce(d["id"]))


def test_new_client_gets_a_pc_file_and_mk15_for_every_camera(central):
    central.login()
    central.post("/admin/api/clients", {"id": "acme", "plan": "live", "cameras": 2})
    central.post("/admin/api/clients/acme/provision")
    for cam in ("cam_drone", "cam_drone2"):
        assert kinds_for(central, "acme", cam) == ["launcher", "remote"]
    labels = sorted(d["label"] for d in central.registry.devices("acme"))
    assert labels == ["Drone 1 MK15", "Drone 1 PC", "Drone 2 MK15", "Drone 2 PC"]
    assert central.http.get("/api/agent/manifest").status_code == 200          # remote code published too


def test_a_camera_added_later_gets_its_own_too(central):
    central.login()
    central.post("/admin/api/clients", {"id": "acme", "plan": "live", "cameras": 1})
    server = central.post("/admin/api/clients/acme/provision").json()["servers"][0]
    r = central.post("/admin/api/clients/acme/cameras", {"camera_id": "cam_drone2", "name": "Drone 2",
                                                         "stream": "drone2", "server_id": server["id"]})
    assert r.status_code == 200
    assert kinds_for(central, "acme", "cam_drone2") == ["launcher", "remote"]
    # adding the same camera again doesn't make duplicates
    central.post("/admin/api/clients/acme/cameras", {"camera_id": "cam_drone2", "name": "Drone 2",
                                                     "stream": "drone2", "server_id": server["id"]})
    assert kinds_for(central, "acme", "cam_drone2") == ["launcher", "remote"]


def test_existing_cameras_get_theirs_at_start_up_and_old_entries_do_not_count(central):
    central.setup_client()                                       # made its devices by hand
    reg = central.registry
    reg.add_camera("acme", "cam_drone9", "Drone 9", "drone9", reg.servers("acme")[0]["id"])
    reg.add_device("acme", "cam_drone9", "launcher", "old r9", "hash-without-nonce")   # pre-feature entry
    central.app.state.ops.setup.ensure_all()
    assert kinds_for(central, "acme", "cam_drone9") == ["launcher", "remote"]
    before = len(reg.devices("acme"))
    central.app.state.ops.setup.ensure_all()                     # nothing new the second time
    assert len(reg.devices("acme")) == before

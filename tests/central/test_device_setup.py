"""Drone PC setup files and MK15 pairing codes: Agrocast prepares every device in the
control room before it goes to the client. Clients don't set up devices (their portal has
no downloads and no codes): they switch the MK15 and the drone on, and it works."""

import json
import os

from central.device_setup import CONFIG_MARKER

from .conftest import H


def fake_launcher(central):
    os.makedirs(os.path.dirname(central.settings.launcher_exe), exist_ok=True)
    with open(central.settings.launcher_exe, "wb") as f:
        f.write(b"MZ-generic-launcher")


def device(central, kind, client="acme"):
    """The client's newest ready device of this kind; signed in as an admin."""
    central.http.cookies.clear()
    central.login()
    return [d for d in central.registry.devices(client)
            if d["kind"] == kind and not d["revoked_at"] and central.registry.device_nonce(d["id"])][-1]


def admin_code(central, dev):
    return central.post(f"/admin/api/devices/{dev['id']}/pairing-code").json()


def embedded_config(exe_bytes):
    i = exe_bytes.rfind(CONFIG_MARKER)
    return json.loads(exe_bytes[i + len(CONFIG_MARKER):])


def test_admin_downloads_a_working_drone_pc_setup(central):
    central.setup_client()
    central.post("/admin/api/clients/acme/cameras/cam_drone/video-source", {"source": "laptop"})   # fallback path
    fake_launcher(central)
    pc = device(central, "launcher")
    r = central.http.get(f"/admin/api/devices/{pc['id']}/setup.exe")
    assert r.status_code == 200 and r.content.startswith(b"MZ-generic-launcher")
    assert 'filename="Agrocast-Setup-acme-cam_drone.exe"' in r.headers["content-disposition"]
    cfg = embedded_config(r.content)
    assert cfg["client"] == "acme" and cfg["camera_id"] == "cam_drone" and cfg["central_url"] == "https://central.test"
    # the token inside really works for this drone
    d = central.http.get("/api/discover/launcher", params={"client": "acme", "camera": "cam_drone"},
                         headers={"X-Device-Token": cfg["device_token"]})
    assert d.json()["server_state"] == "running"
    # downloading again gives the same, still-valid file
    assert embedded_config(central.http.get(f"/admin/api/devices/{pc['id']}/setup.exe").content) == cfg


def test_without_the_uploaded_launcher_it_says_so(central):
    central.setup_client()
    pc = device(central, "launcher")
    r = central.http.get(f"/admin/api/devices/{pc['id']}/setup.exe")
    assert r.status_code == 503 and "uploaded" in r.json()["error"]


def test_pairing_code_sets_up_an_mk15_once(central):
    central.setup_client()
    code = admin_code(central, device(central, "remote"))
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
    code = admin_code(central, device(central, "remote"))["code"]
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


def test_clients_have_no_device_setup_in_their_portal(central):
    central.setup_client()
    fake_launcher(central)
    os.makedirs(os.path.dirname(central.settings.remote_apk), exist_ok=True)
    with open(central.settings.remote_apk, "wb") as f:
        f.write(b"PK-apk")
    rc, pc = device(central, "remote"), device(central, "launcher")
    central.http.cookies.clear()
    assert central.http.post("/api/login", json={"id": "acme", "password": "acme-portal-pw"}, headers=H).status_code == 200
    assert central.http.get("/api/portal/session").status_code == 200          # signed in as the client
    for path in ("/api/portal/devices", "/api/portal/remote-app.apk", f"/api/portal/devices/{pc['id']}/setup.exe"):
        assert central.http.get(path).status_code == 404, path
    # no such route any more (the website's page handler answers a POST with 405)
    assert central.http.post(f"/api/portal/devices/{rc['id']}/pairing-code", headers=H).status_code in (404, 405)
    page = central.http.get("/portal/").text
    js = "".join(central.http.get(f"/portal/js/{n}.js").text for n in ("api", "login"))
    assert "Set up your drones" not in page and "setup-list" not in page
    assert "pairing-code" not in js and "remote-app.apk" not in js and "setup.exe" not in js


def test_revoked_device_disappears_and_its_code_stops_working(central):
    central.setup_client()
    rc = device(central, "remote")
    code = admin_code(central, rc)["code"]
    assert central.post(f"/admin/api/devices/{rc['id']}/revoke").status_code == 200
    assert central.http.post("/api/pair", json={"code": code}).status_code == 403
    assert central.registry.device(rc["id"])["revoked_at"]


def test_admin_gets_setup_file_and_pairing_code_too(central):
    central.setup_client()
    fake_launcher(central)
    pc, rc = device(central, "launcher"), device(central, "remote")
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


def test_remote_app_download_is_for_admins_only(central):
    central.setup_client()
    central.login()
    assert central.http.get("/admin/api/remote-app.apk").status_code == 503     # not uploaded yet
    os.makedirs(os.path.dirname(central.settings.remote_apk), exist_ok=True)
    with open(central.settings.remote_apk, "wb") as f:
        f.write(b"PK-apk")
    r = central.http.get("/admin/api/remote-app.apk")
    assert r.status_code == 200 and r.content == b"PK-apk"
    assert r.headers["content-type"] == "application/vnd.android.package-archive"
    central.http.cookies.clear()
    assert central.http.get("/admin/api/remote-app.apk").status_code == 401


def kinds_for(central, client, camera):
    return sorted(d["kind"] for d in central.registry.devices(client)
                  if d["camera_id"] == camera and not d["revoked_at"] and central.registry.device_nonce(d["id"]))


def test_new_client_gets_a_pc_file_and_mk15_for_every_camera(central):
    central.login()
    central.post("/admin/api/clients", {"id": "acme", "plan": "live", "cameras": 2})
    central.post("/admin/api/clients/acme/provision")
    for cam in ("cam_drone", "cam_drone2"):
        assert kinds_for(central, "acme", cam) == ["remote"]
    labels = sorted(d["label"] for d in central.registry.devices("acme"))
    assert labels == ["Drone 1 MK15", "Drone 2 MK15"]                      # no PC: video comes from the MK15
    assert central.http.get("/api/agent/manifest").status_code == 200          # remote code published too


def test_a_camera_added_later_gets_its_own_too(central):
    central.login()
    central.post("/admin/api/clients", {"id": "acme", "plan": "live", "cameras": 1})
    server = central.post("/admin/api/clients/acme/provision").json()["servers"][0]
    r = central.post("/admin/api/clients/acme/cameras", {"camera_id": "cam_drone2", "name": "Drone 2",
                                                         "stream": "drone2", "server_id": server["id"]})
    assert r.status_code == 200
    assert kinds_for(central, "acme", "cam_drone2") == ["remote"]
    # adding the same camera again doesn't make duplicates
    central.post("/admin/api/clients/acme/cameras", {"camera_id": "cam_drone2", "name": "Drone 2",
                                                     "stream": "drone2", "server_id": server["id"]})
    assert kinds_for(central, "acme", "cam_drone2") == ["remote"]


def test_existing_cameras_get_theirs_at_start_up_and_old_entries_do_not_count(central):
    central.setup_client()                                       # made its devices by hand
    reg = central.registry
    reg.add_camera("acme", "cam_drone9", "Drone 9", "drone9", reg.servers("acme")[0]["id"])
    reg.add_device("acme", "cam_drone9", "launcher", "old r9", "hash-without-nonce")   # pre-feature entry
    central.app.state.ops.setup.ensure_all()
    assert kinds_for(central, "acme", "cam_drone9") == ["remote"]
    before = len(reg.devices("acme"))
    central.app.state.ops.setup.ensure_all()                     # nothing new the second time
    assert len(reg.devices("acme")) == before


def test_new_drones_send_video_from_their_mk15_and_keep_a_chosen_setting(central):
    central.login()
    central.post("/admin/api/clients", {"id": "acme", "plan": "live", "cameras": 1})
    server = central.post("/admin/api/clients/acme/provision").json()["servers"][0]
    assert central.registry.camera("acme", "cam_drone")["video_source"] == "remote"
    # switched back to the laptop by hand: re-adding the camera keeps that choice
    central.registry.set_video_source("acme", "cam_drone", "laptop")
    central.post("/admin/api/clients/acme/cameras", {"camera_id": "cam_drone", "name": "Drone 1",
                                                     "stream": "drone", "server_id": server["id"]})
    assert central.registry.camera("acme", "cam_drone")["video_source"] == "laptop"

from .conftest import ADMIN, H, launch


def test_everything_needs_an_admin_session(central):
    for path in ("/admin/api/overview", "/admin/api/me", "/admin/api/audit", "/admin/api/agent/releases"):
        assert central.http.get(path).status_code == 401
    assert central.post("/admin/api/clients", {"id": "x", "plan": "live"}).status_code == 401
    assert central.post("/admin/api/servers/1/start").status_code == 401


def test_wrong_password_then_throttled(central):
    for _ in range(5):
        r = central.http.post("/admin/api/login", json={"username": ADMIN, "password": "nope"}, headers=H)
        assert r.status_code == 401
    r = central.http.post("/admin/api/login", json={"username": ADMIN, "password": "correct horse battery"},
                          headers=H)
    assert r.status_code == 429
    assert any(e["action"] == "login_failed" for e in central.registry.audit())


def test_cookie_is_httponly_and_strict(central):
    r = central.http.post("/admin/api/login", json={"username": ADMIN, "password": "correct horse battery"},
                          headers=H)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/admin" in cookie


def test_requests_without_the_same_site_header_are_refused(central):
    central.login()
    r = central.http.post("/admin/api/clients", json={"id": "acme", "plan": "live", "cameras": 1})
    assert r.status_code == 403
    r = central.http.post("/admin/api/clients", content="id=acme", headers={**H, "Content-Type": "text/plain"})
    assert r.status_code == 415


def test_create_client_returns_sizing(central):
    central.login()
    r = central.post("/admin/api/clients", {"id": "acme", "name": "Acme", "plan": "ai", "cameras": 5})
    assert r.status_code == 200
    assert [s["instance_type"] for s in r.json()["recommended"]] == ["g4dn.2xlarge", "g4dn.xlarge"]
    assert central.post("/admin/api/clients", {"id": "acme", "plan": "ai", "cameras": 1}).status_code == 409
    assert central.post("/admin/api/clients", {"id": "Bad Id", "plan": "ai"}).status_code == 400
    assert central.http.get("/admin/api/sizing", params={"plan": "live", "cameras": 3}).json() == {
        "servers": [{"role": "live", "cameras": 3, "instance_type": "t3.medium"}]}


def test_attach_server_tags_it_and_creates_key(central):
    central.login()
    central.post("/admin/api/clients", {"id": "acme", "plan": "live", "cameras": 1})
    iid = launch(central.ec2)
    r = central.post("/admin/api/clients/acme/servers", {"instance_id": iid, "role": "live"})
    assert r.status_code == 200 and r.json()["instance_type"] == "t3.medium"
    tags = {t["Key"]: t["Value"] for t in central.ec2.describe_tags(
        Filters=[{"Name": "resource-id", "Values": [iid]}])["Tags"]}
    assert tags["agrocast-client"] == "acme"
    assert central.secrets.api_key("acme")
    # unknown instance, or one already used
    assert central.post("/admin/api/clients/acme/servers",
                        {"instance_id": "i-0000000000000dead", "role": "live"}).status_code == 400
    assert central.post("/admin/api/clients/acme/servers", {"instance_id": iid, "role": "live"}).status_code == 409
    assert central.post("/admin/api/clients/nobody/servers", {"instance_id": iid, "role": "live"}).status_code == 404


def test_overview_shows_state_live_ip_and_edge_lights(central):
    ids = central.setup_client()
    ov = central.http.get("/admin/api/overview").json()
    assert ov["aws_reachable"] is True
    c = ov["clients"][0]
    s = c["servers"][0]
    assert (c["id"], s["state"], s["stale"]) == ("acme", "running", False)
    assert s["ip"] and s["edge"]["reachable"] is True and s["edge"]["cameras"][0]["video_in"] is True
    assert c["has_portal_password"] is True
    assert {d["kind"] for d in c["devices"]} == {"remote", "launcher"}
    assert "token" not in str(c["devices"]) and "token_hash" not in str(c["devices"])
    assert central.secrets.api_key("acme") not in str(ov)         # keys are revealed only on request


def test_start_stop_buttons(central):
    ids = central.setup_client()
    sid = ids["server_id"]
    r = central.post(f"/admin/api/servers/{sid}/stop")
    assert r.status_code == 200 and r.json()["state"] in ("stopping", "stopped") and r.json()["ip"] is None
    r = central.post(f"/admin/api/servers/{sid}/start")
    assert r.status_code == 200 and r.json()["state"] in ("pending", "running")
    assert central.post("/admin/api/servers/999/start").status_code == 404
    actions = [e["action"] for e in central.registry.audit()]
    assert "stop_server" in actions and "start_server" in actions


def test_device_token_is_shown_once(central):
    ids = central.setup_client()
    assert ids["remote_token"].startswith("agd_")
    ov = central.http.get("/admin/api/overview").json()
    assert ids["remote_token"] not in str(ov)
    assert central.post("/admin/api/clients/acme/devices", {"kind": "remote", "camera_id": "nope"}).status_code == 400
    assert central.post("/admin/api/devices/999/revoke").status_code == 404


def test_reveal_api_key_is_audited(central):
    central.setup_client()
    r = central.http.get("/admin/api/clients/acme/api-key")
    assert r.json()["api_key"] == central.secrets.api_key("acme")
    assert r.json()["parameter"] == "/agrocast/clients/acme/api_key"
    assert central.registry.audit()[0]["action"] == "reveal_api_key"


def test_portal_password_minimum(central):
    central.login()
    central.post("/admin/api/clients", {"id": "acme", "plan": "live", "cameras": 1})
    assert central.post("/admin/api/clients/acme/portal-password", {"password": "short"}).status_code == 400


def test_agent_publish_and_rollback_buttons(central):
    central.login()
    assert central.http.get("/api/agent/manifest").status_code == 404
    r1 = central.post("/admin/api/agent/publish").json()
    m = central.http.get("/api/agent/manifest").json()
    assert m["version"] == r1["version"] and m["sha256"] == r1["sha256"]
    pkg = central.http.get(f"/api/agent/package/{m['version']}.tar.gz")
    import hashlib
    assert hashlib.sha256(pkg.content).hexdigest() == m["sha256"]
    assert central.post("/admin/api/agent/current", {"version": "0123456789ab"}).status_code == 404
    assert central.http.get("/admin/api/agent/releases").json()["releases"][0]["version"] == r1["version"]


def test_install_script_has_central_url_filled_in(central):
    s = central.http.get("/api/agent/install.sh").text
    assert 'CENTRAL="https://central.test"' in s and "__CENTRAL_URL__" not in s and "\r\n" not in s
    assert "try_update" in central.http.get("/api/agent/start-agent.sh").text


def test_camera_count_follows_the_cameras_really_added(central):
    ids = central.setup_client(plan="ai", instance_type="g4dn.xlarge")      # made with 1 camera
    count = lambda: next(c for c in central.http.get("/admin/api/overview").json()["clients"]
                         if c["id"] == "acme")["camera_count"]
    assert count() == 1
    central.post("/admin/api/clients/acme/cameras", {"camera_id": "cam_drone2", "name": "Drone 2",
                                                     "stream": "drone2", "server_id": ids["server_id"]})
    assert count() == 2 and central.registry.client("acme")["cameras"] == 2   # sizing sees it too
    central.post("/admin/api/clients/acme/cameras", {"camera_id": "cam_drone2", "name": "Renamed",
                                                     "stream": "drone2", "server_id": ids["server_id"]})
    assert count() == 2                                                     # same camera again: no change
    # a record from before this fix (number left at 1 with 2 cameras) still shows 2
    with central.registry._tx() as db:
        db.execute("UPDATE clients SET cameras=1 WHERE id='acme'")
    page = central.http.get("/admin/api/clients/acme").json()["client"]
    assert page["camera_count"] == 2 and len(page["cameras"]) == 2

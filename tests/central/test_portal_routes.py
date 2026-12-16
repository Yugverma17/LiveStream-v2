import pytest

from central.edge_client import EdgeHttp
from edge.control_api.app import create_app as create_edge_app

from .conftest import H, Central, FakeEdge, serve


def portal_login(central, client="acme", password=None):
    return central.http.post("/api/portal/login", headers=H,
                             json={"client": client, "password": password or f"{client}-portal-pw"})


def test_login_and_session_lists_only_own_things(central):
    central.setup_client()
    central.setup_client(client="other", camera="cam_x", stream="x")
    assert central.http.get("/api/portal/session").status_code == 401
    assert portal_login(central, password="wrong").status_code == 401
    assert portal_login(central).status_code == 200
    s = central.http.get("/api/portal/session").json()
    assert s["client"] == "acme" and [c["camera_id"] for c in s["cameras"]] == ["cam_drone"]
    assert s["servers"][0]["state"] == "running"
    assert "ip" not in str(s["servers"]) and "api_key" not in str(s)       # the browser gets neither


def test_proxy_adds_key_server_side_and_drops_browser_key(central):
    ids = central.setup_client()
    portal_login(central)
    r = central.http.get(f"/api/portal/edge/{ids['server_id']}/get_cameras", params={"apikey": "leaked"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    f = central.edge.forwards[-1]
    assert (f["port"], f["path"], f["api_key"]) == (5000, "get_cameras", central.secrets.api_key("acme"))
    assert ("apikey", "leaked") not in f["query"]


def test_proxy_refuses_other_clients_servers_and_bad_paths(central):
    central.setup_client()
    other = central.setup_client(client="other", camera="cam_x", stream="x")
    portal_login(central)
    assert central.http.get(f"/api/portal/edge/{other['server_id']}/get_cameras").status_code == 404
    assert central.http.get("/api/portal/edge/999/get_cameras").status_code == 404
    for bad in ("..%2F..%2Fetc", "a.php", "a//b", "x%00"):
        assert central.http.get(f"/api/portal/edge/1/{bad}").status_code in (400, 404)
    assert central.edge.forwards == []


def test_post_through_proxy_needs_same_site_header(central):
    ids = central.setup_client()
    portal_login(central)
    url = f"/api/portal/edge/{ids['server_id']}/set_config"
    assert central.http.post(url, json={"conf": 0.4}).status_code == 403
    r = central.http.post(url, json={"conf": 0.4}, headers=H)
    assert r.status_code == 200 and central.edge.forwards[-1]["body"] == b'{"conf":0.4}'


def test_whep_only_to_own_server_and_goes_to_8889(central):
    ids = central.setup_client()
    other = central.setup_client(client="other", camera="cam_x", stream="x")
    portal_login(central)
    sdp = {**H, "Content-Type": "application/sdp"}
    r = central.http.post(f"/api/portal/video/{ids['server_id']}/drone/whep", content=b"v=0 offer", headers=sdp)
    assert r.status_code == 201 and r.text == "v=0 answer" and r.headers["content-type"].startswith("application/sdp")
    f = central.edge.forwards[-1]
    assert (f["port"], f["path"], f["body"]) == (8889, "drone/whep", b"v=0 offer")
    central.http.post(f"/api/portal/video/{ids['server_id']}/drone_ai/whep", content=b"o", headers=sdp)
    assert central.edge.forwards[-1]["path"] == "drone_ai/whep"
    assert central.http.post(f"/api/portal/video/{other['server_id']}/x/whep", content=b"o", headers=sdp).status_code == 404
    assert central.http.post(f"/api/portal/video/{ids['server_id']}/a.b/whep", content=b"o", headers=sdp).status_code == 400


def test_stopped_server_gives_clear_503(central):
    ids = central.setup_client()
    portal_login(central)
    central.ec2.stop_instances(InstanceIds=[ids["instance_id"]])
    r = central.http.get(f"/api/portal/edge/{ids['server_id']}/get_cameras")
    assert r.status_code == 503 and "server is" in r.json()["error"]


def test_portal_cookie_is_not_an_admin_cookie(central):
    central.setup_client()
    central.http.cookies.clear()
    portal_login(central)
    assert central.http.get("/admin/api/overview").status_code == 401


def test_against_a_real_edge_control_api(tmp_path, aws):
    """Central -> real edge control_api over HTTP: the key central adds is the one the
    edge accepts, and replies come back unchanged."""
    ec2, ssm = aws
    from central.cloud import Secrets
    secrets = Secrets(ssm)
    key = secrets.ensure_api_key("acme")
    edge_app = create_edge_app(key, str(tmp_path / "edge.db"), mediamtx_api="http://127.0.0.1:1")
    base, server = serve(edge_app)
    port = int(base.rsplit(":", 1)[1])
    try:
        c = Central(tmp_path, ec2, ssm, secrets=secrets, edge=EdgeHttp(url_for=lambda ip, p: f"http://127.0.0.1:{port}"))
        ids = c.setup_client()
        assert portal_login(c).status_code == 200
        r = c.http.post(f"/api/portal/edge/{ids['server_id']}/add_camera", headers=H,
                        json={"name": "Drone 1", "stream": "drone"})
        assert r.status_code == 200, r.text
        cams = c.http.get(f"/api/portal/edge/{ids['server_id']}/get_cameras").json()
        assert any(cam["stream"] == "drone" for cam in cams)
        # and the admin lights come from the real /status
        c.login()
        s = c.http.get("/admin/api/overview").json()["clients"][0]["servers"][0]["edge"]
        assert s["reachable"] is True and s["version"] == "5.0"
    finally:
        server.should_exit = True


def test_pages_are_served_and_hold_no_secret_or_old_proxy(central):
    import re
    page = central.http.get("/portal/")
    assert page.status_code == 200 and "Client ID" in page.text
    scripts = re.findall(r'src="(js/[a-z]+\.js)"', page.text)
    assert scripts[0] == "js/api.js" and len(scripts) == 11
    js = "".join(central.http.get(f"/portal/{s}").text for s in scripts)
    assert "/proxy.php?" not in js and "PASSWORD='" not in js and "apikey=${" not in js
    assert central.http.get("/portal/css/portal.css").status_code == 200
    admin = central.http.get("/admin/")
    assert admin.status_code == 200 and "Control Room" in admin.text
    assert central.http.get("/admin/admin.js").status_code == 200
    home = central.http.get("/")                    # the website itself is the sign-in page
    assert home.status_code == 200 and "Client ID" in home.text
    assert central.http.get("/js/api.js").status_code == 200 and central.http.get("/css/portal.css").status_code == 200
    assert central.http.get("/api/health").json() == {"status": "running"}      # API routes still win


def test_one_sign_in_box_for_clients_and_admins(central):
    central.setup_client()
    central.http.cookies.clear()
    login = lambda i, p: central.http.post("/api/login", json={"id": i, "password": p}, headers=H)
    r = login("acme", "acme-portal-pw")
    assert r.json() == {"go": "/portal/", "role": "client", "client": "acme"}
    assert central.http.get("/api/portal/session").json()["client"] == "acme"
    assert central.http.get("/admin/api/overview").status_code == 401          # a client is not an admin
    central.http.cookies.clear()
    r = login("yug", "correct horse battery")
    assert r.json()["go"] == "/admin/" and central.http.get("/admin/api/overview").status_code == 200
    assert login("acme", "wrong").status_code == 401 and login("nobody", "x").status_code == 401
    assert central.http.post("/api/login", json={"id": "acme", "password": "acme-portal-pw"}).status_code == 403


def test_admin_opens_a_clients_panel(central):
    central.setup_client()
    central.setup_client(client="other", camera="cam_x", stream="x")
    r = central.post("/admin/api/clients/other/view-as")
    assert r.json() == {"go": "/portal/"}
    assert central.http.get("/api/portal/session").json()["client"] == "other"
    assert central.registry.audit()[0]["action"] == "open_client_panel"
    central.http.cookies.clear()
    assert central.post("/admin/api/clients/other/view-as").status_code == 401  # admins only


def test_client_changes_own_password(central):
    central.setup_client()
    central.http.cookies.clear()
    portal_login(central)
    change = lambda cur, new: central.http.post("/api/portal/password", headers=H, json={"current": cur, "new": new})
    assert change("wrong-password", "brand-new-pass-1").status_code == 403
    assert change("acme-portal-pw", "short").status_code == 400
    assert change("acme-portal-pw", "acme-portal-pw").status_code == 400
    assert change("acme-portal-pw", "brand-new-pass-1").json() == {"status": "ok"}
    central.http.cookies.clear()
    assert portal_login(central).status_code == 401                              # old one no longer works
    assert portal_login(central, password="brand-new-pass-1").status_code == 200
    assert any(e["action"] == "change_own_password" for e in central.registry.audit(50))
    central.http.cookies.clear()
    assert change("brand-new-pass-1", "another-pass-22").status_code == 401       # must be signed in


def test_password_change_on_the_sign_in_screen(central):
    central.setup_client()
    central.http.cookies.clear()
    change = lambda who, cur, new: central.http.post("/api/password", headers=H, json={"id": who, "current": cur, "new": new})
    assert change("acme", "wrong", "brand-new-pass-1").status_code == 403
    assert change("nobody", "x", "brand-new-pass-1").status_code == 403
    assert change("acme", "acme-portal-pw", "short").status_code == 400
    assert change("ACME", "acme-portal-pw", "brand-new-pass-1").json() == {"status": "ok"}   # ID case doesn't matter
    assert portal_login(central).status_code == 401
    assert portal_login(central, password="brand-new-pass-1").status_code == 200
    # admins too (12+ characters)
    central.http.cookies.clear()
    assert change("yug", "correct horse battery", "short-admin").status_code == 400
    assert change("yug", "correct horse battery", "a-new-admin-password").json() == {"status": "ok"}
    r = central.http.post("/api/login", headers=H, json={"id": "yug", "password": "a-new-admin-password"})
    assert r.json()["go"] == "/admin/"
    assert central.http.post("/api/password", json={"id": "acme", "current": "x", "new": "y" * 12}).status_code == 403  # no header


def test_web_pages_are_rechecked_so_updates_show_at_once(central):
    for path in ("/", "/js/api.js", "/admin/"):
        r = central.http.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path


# ---------------------------------------------------------------- page hardening
def test_security_headers_on_pages_and_apis(central):
    for path in ("/", "/js/api.js", "/admin/", "/api/health", "/api/portal/session"):
        r = central.http.get(path)
        csp = r.headers.get("content-security-policy", "")
        assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp, path
        assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff", path
        assert "strict-transport-security" not in r.headers, path        # plain-http test settings: no HSTS


def test_hsts_only_when_cookies_are_secure(central):
    import dataclasses

    from fastapi.testclient import TestClient

    from central.app import create_app
    from central.jobs import Jobs
    app = create_app(dataclasses.replace(central.settings, cookie_secure=True), registry=central.registry,
                     fleet=central.fleet, secrets=central.secrets, commands=central.commands, edge=central.edge,
                     jobs=Jobs(central.registry, run_inline=True), sleep=lambda s: None)
    assert TestClient(app).get("/api/health").headers["strict-transport-security"].startswith("max-age=")


class TypedEdge(FakeEdge):
    """An edge that answers with whatever content type the test sets."""
    content_type = "text/html"

    def forward(self, *args, **kwargs):
        code, _, _ = super().forward(*args, **kwargs)
        return code, self.content_type, b"<script>alert(1)</script>"


def test_relay_passes_on_only_json_or_sdp(tmp_path, aws):
    edge = TypedEdge()
    c = Central(tmp_path, *aws, edge=edge)
    ids = c.setup_client()
    portal_login(c)
    url = f"/api/portal/edge/{ids['server_id']}/get_cameras"
    for upstream, expected in (("text/html", "application/octet-stream"),
                               ("text/html; charset=utf-8", "application/octet-stream"),
                               ("image/svg+xml", "application/octet-stream"),
                               ("application/json", "application/json"),
                               ("application/json; charset=utf-8", "application/json; charset=utf-8")):
        edge.content_type = upstream
        assert c.http.get(url).headers["content-type"] == expected, upstream
    edge.content_type = "application/sdp"
    r = c.http.post(f"/api/portal/video/{ids['server_id']}/drone/whep", content=b"o",
                    headers={**H, "Content-Type": "application/sdp"})
    assert r.headers["content-type"] == "application/sdp"


def test_portal_never_pastes_server_values_into_html_unescaped(central):
    import re
    page = central.http.get("/portal/").text
    js = "".join(central.http.get(f"/portal/{s}").text for s in re.findall(r'src="(js/[a-z]+\.js)"', page))
    assert "const esc=" in js and "const camOf=" in js
    for raw in ("${c.name}", "${c.id}", "${c.stream}", "${c.ai_stream}", "${p.name}", "${b.label}", "${s.camera",
                "${label}", "${id}')"):
        assert raw not in js, raw
    # no server value inside an onclick string: buttons read their id from data-* attributes
    assert not re.search(r"""onclick="[^"]*\('\$\{""", js)


def test_portal_js_runs_on_old_android_browsers(central):
    """The MK15's built-in browser is years old: one '?.' or '??' and the whole script file
    fails to load (no cameras, no drone setup list). Keep the portal to ES2017 syntax."""
    import re
    page = central.http.get("/portal/").text
    for s in re.findall(r'src="(js/[a-z]+\.js)"', page):
        code = "\n".join(line for line in central.http.get(f"/portal/{s}").text.splitlines()
                         if not line.lstrip().startswith("//"))
        assert "?." not in code and "??" not in code, s
        assert not re.search(r"\.(flat|flatMap|replaceAll|at)\(", code), s


def test_recording_uses_the_received_stream_not_a_canvas(central):
    """Recording a canvas copy froze in background tabs and its MP4 path crashed Chrome tabs
    ("Aw, Snap!"): record the camera's own stream, WebM first, in parts."""
    js = central.http.get("/portal/js/manager.js").text
    rec = js[js.index("// ── RECORDING ──"):js.index("// ── SNAPSHOT ──")]
    assert "captureStream" not in rec and "requestAnimationFrame" not in rec
    assert "srcObject" in rec and rec.index("video/webm") < rec.index("video/mp4") and "REC_PART_MS" in rec


def test_relay_does_not_ask_aws_on_every_command(central):
    ids = central.setup_client()
    portal_login(central)
    url = f"/api/portal/edge/{ids['server_id']}/set_gimbal_cmd"
    assert central.http.post(url, json={"pan": 10}, headers=H).status_code == 200
    calls = []
    real = central.fleet.ec2

    class Counting:
        def __getattr__(self, name):
            calls.append(name)
            return getattr(real, name)
    central.fleet.ec2 = Counting()
    for _ in range(5):
        assert central.http.post(url, json={"pan": 10}, headers=H).status_code == 200
    assert calls == []                              # Fleet(cache_s=0) here: only the relay's own view


def test_relay_that_cannot_reach_the_edge_looks_the_server_up_again(central):
    ids = central.setup_client()
    portal_login(central)
    url = f"/api/portal/edge/{ids['server_id']}/get_cameras"
    assert central.http.get(url).status_code == 200
    ip = central.edge.forwards[-1]["ip"]
    central.edge.down.add(ip)
    forgotten = []
    central.fleet.forget = forgotten.append
    assert central.http.get(url).status_code == 502
    assert forgotten == [ids["instance_id"]]


def test_portal_js_parses_as_es2017(central):
    """A real parser, where installed (pip install esprima): catches what the text check can't."""
    import re
    esprima = pytest.importorskip("esprima")
    page = central.http.get("/portal/").text
    for s in re.findall(r'src="(js/[a-z]+\.js)"', page):
        esprima.parseScript(central.http.get(f"/portal/{s}").text)


def test_gimbal_commands_go_out_at_once_and_are_kept_alive_every_300_ms(central):
    js = central.http.get("/portal/js/gimbal.js").text + central.http.get("/portal/js/follow.js").text
    assert "GIMBAL_MIN_PULSE_MS=150;" in js and "GIMBAL_KEEPALIVE_MS=300;" in js
    assert "setInterval(gimbalSend,150)" not in js and js.count("setInterval(gimbalSend,GIMBAL_KEEPALIVE_MS)") == 2
    assert "client:GIMBAL_CLIENT,seq" in js and "showControlDelay(st.control)" in js     # control delay readout
    assert 'id="gimbal-delay"' in central.http.get("/portal/").text


def test_video_receivers_ask_for_the_smallest_buffer_where_the_browser_can(central):
    js = central.http.get("/portal/js/cameras.js").text
    fn = js[js.index("function lowLatencyReceiver"):js.index("async function connectCamera")]
    assert "'jitterBufferTarget' in receiver" in fn and "'playoutDelayHint' in receiver" in fn and "try{" in fn
    assert "lowLatencyReceiver(evt.receiver)" in js and "getReceivers().forEach(lowLatencyReceiver)" in js


def test_on_auto_the_cameras_own_answer_decides_the_thermal_tools(central):
    """bard Drone 2: ZT6 picked earlier, then Auto with a ZR10 on board; the readout still said
    ZT6/thermal. On Auto, the model the camera itself reported wins."""
    js = central.http.get("/portal/js/gimbal.js").text
    fn = js[js.index("function showCameraInfo"):js.index("async function onCameraModelChange")]
    assert fn.index("if(chosen!=='auto'&&CAMERA_MODELS[chosen])") < fn.index("else if(detected)") \
        < fn.index("else if(rep.model!==undefined")



def test_a_restarted_drone_stream_is_reconnected_within_seconds(central):
    """ZT6 view switches restart the stream: the portal used to wait 5 s, then 6 s per retry."""
    js = central.http.get("/portal/js/cameras.js").text
    assert "[1000,2000,4000,6000]" in js and "watchPicture(cam,pc,video)" in js
    connect = js[js.index("async function connectCamera"):js.index("function setStreamLive")]
    assert "setTimeout(()=>connectCamera(cam),5000)" not in connect and "retryCamera(cam,pc)" in connect
    watch = js[js.index("function watchPicture"):js.index("async function connectCamera")]
    assert "video.currentTime" in watch and "document.hidden" in watch and "streamPCs[cam.id]!==pc" in watch


def test_a_view_switch_shows_a_loading_screen_until_the_new_picture_moves(central):
    js = central.http.get("/portal/js/cameras.js").text
    gimbal = central.http.get("/portal/js/gimbal.js").text
    view = gimbal[gimbal.index("async function setThermalView"):gimbal.index("function tempMarker")]
    assert "showSwitching(selectedCamId" in view and "if(from!==name)" in view
    sw = js[js.index("function showSwitching"):js.index("function setStreamLive")]
    assert "'Switching to '+viewName" in sw and "SWITCH_GIVE_UP_MS" in sw
    # Thermal <-> Main/Both: only the new picture size lifts the cover on the Live stream (not a
    # reconnect, not a few seconds: the old Thermal picture showed again, then "offline")
    assert "s.resize===true?(resized||(age>=SWITCH_NO_RESTART_MS&&!s.stalled))" in sw and "restarted" not in sw
    assert "switchResizes(from,name)" in view
    live = js[js.index("function setStreamLive"):]
    assert live.index("if(camSwitching[camId])") < live.index("offline.style.display=live?'none':'flex'")
    assert ".video-offline.switching p::before" in central.http.get("/portal/css/portal.css").text


def test_end_stops_show_as_a_red_edge_on_that_side_of_the_video(central):
    """The MK15 reports at_limit (sides the gimbal can't turn further); each drone's video has
    an edge per side, lit only for the drone being controlled."""
    js = "".join(central.http.get(f"/portal/js/{n}.js").text for n in ("cameras", "gimbal", "follow"))
    css = central.http.get("/portal/css/portal.css").text
    assert 'id="limit-edges-${id}"' in js and "showLimitEdges(selectedCamId,st.at_limit)" in js
    assert "gimbalStatusWhileMoving(pan,tilt)" in js                 # asked sooner while turning
    for side in ("left", "right", "up", "down"):
        assert f".limit-edges.at-{side} .limit-edge.{side}" in css


def test_measure_switch_sizes_on_boxes_and_the_ruler(central):
    """Gimbal tab: a switch per drone, off until pressed. On: sizes on the detection boxes and
    a ruler whose taps go to it, not to focus or to the boxes."""
    page = central.http.get("/portal/").text
    js = "".join(central.http.get(f"/portal/js/{n}.js").text
                 for n in ("measure", "follow", "gimbal", "cameras", "config"))
    css = central.http.get("/portal/css/portal.css").text
    assert 'onclick="toggleMeasure()"' in page and 'id="measure-body" style="display:none"' in page
    assert "onclick=\"startRuler('ground')\"" in page and "onclick=\"startRuler('height')\"" in page
    assert "setMeasure({on:!measureOn(selectedCamId)})" in js
    assert "const size=sizeText(b);" in js and "${esc(b.label)}${size}" in js
    assert "if(rulerTap(camId,video,tapX,tapY))return;" in js           # before focus
    assert "overlay.classList.toggle('ruler',!!rulerKind)" in js
    assert ".detect-overlay.ruler .detect-box{pointer-events:none;}" in css
    assert "measureInterval=setInterval(fetchMeasure,2000)" in js
    # no height-source choice: the drone's data is used by itself, the typed height is the fallback
    assert 'id="measure-source"' not in page and 'id="measure-height"' in page and "(drone)" in js
    measure = central.http.get("/portal/js/measure.js").text
    assert "?." not in measure and "??" not in measure                  # the MK15's old browser


def test_measure_status_says_up_when_the_camera_looks_up_and_asks_to_tilt_down(central):
    js = central.http.get("/portal/js/measure.js").text
    assert "const down=-Number(u.pitch);" in js and "° UP" in js and "Math.abs(Number(u.pitch))" not in js
    assert "if(down<MEASURE_GOOD_DOWN_DEG)" in js and "tilt the camera down" in js


def test_lens_calibration_box_after_a_ruler_reading(central):
    page = central.http.get("/portal/").text
    js = central.http.get("/portal/js/measure.js").text
    assert 'id="measure-cal-row"' in page and 'onclick="calibrateLens()"' in page
    assert 'onclick="resetLensCalibration()"' in page
    assert "edgeUrl(`measure_calibrate`)" in js and "true_length:trueM" in js
    assert "lastRuler={camId:camId" in js

"""Each client has its own code: view, edit, save, deploy, without touching other clients."""

import re
import sqlite3

from central.registry import Registry

from .conftest import H


def two_clients(central):
    a = central.setup_client()
    b = central.setup_client(client="other", camera="cam_x", stream="x")
    central.post(f"/admin/api/servers/{a['server_id']}/deploy", {})     # publishes the shared version
    return a, b


def shared(central):
    return central.app.state.edge_releases.current()["version"]


def test_client_page_shows_its_servers_code_and_ip_sync(central):
    a, _ = two_clients(central)
    page = central.http.get("/admin/api/clients/acme").json()["client"]
    assert page["id"] == "acme" and [s["id"] for s in page["servers"]] == [a["server_id"]]
    assert page["code"]["edge"]["version"] == shared(central)
    assert all(j["target"].startswith("acme ") for j in page["jobs"])
    assert central.http.get("/admin/api/clients/nobody").status_code == 404


def test_files_can_be_listed_and_read(central):
    two_clients(central)
    v = shared(central)
    files = central.http.get(f"/admin/api/clients/acme/code/edge/{v}/files").json()["files"]
    paths = [f["path"] for f in files]
    assert "ai_worker/detector.py" in paths and "control_api/app.py" in paths and "boot/deploy.sh" in paths
    text = central.http.get(f"/admin/api/clients/acme/code/edge/{v}/file", params={"path": "ai_worker/detector.py"}).json()["text"]
    assert "NMS_IOU" in text


def test_editing_one_client_never_changes_another(central):
    a, b = two_clients(central)
    v = shared(central)
    path = "ai_worker/detector.py"
    original = central.http.get(f"/admin/api/clients/acme/code/edge/{v}/file", params={"path": path}).json()["text"]
    r = central.post("/admin/api/clients/acme/code/edge",
                     {"base_version": v, "changes": {path: original.replace("NMS_IOU = 0.35", "NMS_IOU = 0.40")},
                      "note": "looser NMS for acme"})
    assert r.status_code == 200, r.text
    mine = r.json()["version"]
    assert mine != v and r.json()["client_id"] == "acme" and r.json()["based_on"] == v
    # acme now uses its own version; other and the shared one are untouched
    assert central.http.get("/admin/api/clients/acme/code/edge/versions").json()["in_use"] == mine
    assert central.http.get("/admin/api/clients/other/code/edge/versions").json()["in_use"] == v
    assert shared(central) == v
    # other can't even see acme's version
    assert mine not in [x["version"] for x in central.http.get("/admin/api/clients/other/code/edge/versions").json()["versions"]]
    assert central.http.get(f"/admin/api/clients/other/code/edge/{mine}/files").status_code == 404
    assert central.post("/admin/api/clients/other/code/edge/use", {"version": mine}).status_code == 404
    # deploying sends each client its own version
    central.commands.sent.clear()
    central.post("/admin/api/deploy-all", {})
    sent = {c["instance_id"]: re.search(r"AG_VERSION=(\w+)", c["script"]).group(1) for c in central.commands.sent}
    assert sent == {a["instance_id"]: mine, b["instance_id"]: v}
    edited = central.http.get(f"/admin/api/clients/acme/code/edge/{mine}/file", params={"path": path}).json()["text"]
    assert "NMS_IOU = 0.40" in edited


def test_python_with_a_mistake_is_refused_before_it_reaches_a_server(central):
    two_clients(central)
    v = shared(central)
    r = central.post("/admin/api/clients/acme/code/edge",
                     {"base_version": v, "changes": {"ai_worker/detector.py": "def broken(:\n"}})
    assert r.status_code == 400 and "line 1" in r.json()["error"]
    assert central.post("/admin/api/clients/acme/code/edge",
                        {"base_version": v, "changes": {"new_file.py": "x = 1\n"}}).status_code == 400
    assert central.post("/admin/api/clients/acme/code/edge", {"base_version": v, "changes": {}}).status_code == 400
    assert central.http.get("/admin/api/clients/acme/code/edge/versions").json()["in_use"] == v


def test_back_to_shared_version(central):
    two_clients(central)
    v = shared(central)
    path = "control_api/settings.py"
    text = central.http.get(f"/admin/api/clients/acme/code/edge/{v}/file", params={"path": path}).json()["text"]
    mine = central.post("/admin/api/clients/acme/code/edge",
                        {"base_version": v, "changes": {path: text + "\n# acme\n"}}).json()["version"]
    assert central.post("/admin/api/clients/acme/code/edge/use", {"version": None}).json()["in_use"] == v
    assert central.post("/admin/api/clients/acme/code/edge/use", {"version": mine}).json()["in_use"] == mine
    assert any(e["action"] == "edit_edge_code" for e in central.registry.audit(100))


def test_remote_code_per_client_reaches_only_that_clients_remotes(central):
    two_clients(central)                    # creating remotes published the shared agent
    base = central.http.get("/api/agent/manifest").json()["version"]
    path = "bridge.py"
    text = central.http.get(f"/admin/api/clients/acme/code/agent/{base}/file", params={"path": path}).json()["text"]
    mine = central.post("/admin/api/clients/acme/code/agent",
                        {"base_version": base, "changes": {path: text.replace("POLL_INTERVAL = 0.1", "POLL_INTERVAL = 0.05")}}).json()["version"]
    assert central.http.get("/api/agent/manifest", params={"client": "acme"}).json()["version"] == mine
    assert central.http.get("/api/agent/manifest", params={"client": "other"}).json()["version"] == base
    assert central.http.get("/api/agent/manifest").json()["version"] == base
    assert central.http.get(f"/api/agent/package/{mine}.tar.gz").status_code == 200


def test_ip_sync_light(central):
    a, _ = two_clients(central)
    status = central.app.state.status
    status.probe_cache_s = 0
    page = lambda: central.http.get("/admin/api/clients/acme").json()["client"]["servers"][0]
    ip = page()["ip"]
    central.edge.status = lambda i, k, timeout=2.0: {"version": "5.0", "public_ip": i, "cameras": []}
    assert page()["edge"]["ip_synced"] is True
    central.edge.status = lambda i, k, timeout=2.0: {"version": "5.0", "public_ip": "1.1.1.1", "cameras": []}
    assert page()["edge"]["ip_synced"] is False and page()["ip"] == ip
    central.edge.status = lambda i, k, timeout=2.0: {"version": "5.0", "cameras": []}
    assert page()["edge"]["ip_synced"] is None


def test_old_database_gets_new_columns(tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE clients (id TEXT PRIMARY KEY, name TEXT NOT NULL, plan TEXT NOT NULL, cameras INTEGER NOT NULL,
                              portal_password_hash TEXT, created_at REAL NOT NULL);
        CREATE TABLE releases (component TEXT NOT NULL, version TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
                               created_at REAL NOT NULL, created_by TEXT, is_current INTEGER NOT NULL DEFAULT 0,
                               PRIMARY KEY (component, version));
        INSERT INTO clients VALUES ('acme', 'Acme', 'live', 1, NULL, 1);""")
    db.commit()
    db.close()
    reg = Registry(path)
    c = reg.client("acme")
    assert c["name"] == "Acme" and c["edge_version"] is None and c["auto_stop_minutes"] is None

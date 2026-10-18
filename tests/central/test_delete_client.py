"""Deleting a client: its servers, secrets and records go; nothing else does."""

from .conftest import H


def state(central, iid):
    return central.ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["State"]["Name"]


def test_delete_client_terminates_its_servers_and_removes_everything(central):
    a = central.setup_client()
    b = central.setup_client(client="other", camera="cam_x", stream="x")
    token = a["remote_token"]
    central.post(f"/admin/api/servers/{a['server_id']}/deploy", {})
    r = central.post("/admin/api/clients/acme/delete", {"confirm": "acme", "terminate_servers": True})
    assert r.status_code == 200, r.text
    assert r.json() == {"terminated": [a["instance_id"]], "kept": []}
    assert state(central, a["instance_id"]) in ("shutting-down", "terminated")
    # records, secrets and access are gone
    assert central.registry.client("acme") is None and central.registry.servers("acme") == []
    assert central.registry.cameras("acme") == [] and central.registry.devices("acme") == []
    assert central.secrets.api_key("acme") is None and central.secrets.publish_password("acme") is None
    assert central.http.get("/api/discover/remote", params={"client": "acme", "camera": "cam_drone"},
                            headers={"X-Device-Token": token}).status_code == 403
    assert central.http.post("/api/login", json={"id": "acme", "password": "acme-portal-pw"}, headers=H).status_code == 401
    # the other client is untouched
    assert state(central, b["instance_id"]) == "running" and central.registry.client("other")
    assert central.secrets.api_key("other")
    # the log remembers
    actions = [e["action"] for e in central.registry.audit(100)]
    assert "delete_client" in actions and "terminate_server" in actions


def test_wrong_confirmation_deletes_nothing(central):
    a = central.setup_client()
    for confirm in ("", "Acme", "other"):
        assert central.post("/admin/api/clients/acme/delete", {"confirm": confirm}).status_code == 400
    assert central.registry.client("acme") and state(central, a["instance_id"]) == "running"
    central.http.cookies.clear()
    assert central.post("/admin/api/clients/acme/delete", {"confirm": "acme"}).status_code == 401   # admins only


def test_keep_servers_option(central):
    a = central.setup_client()
    r = central.post("/admin/api/clients/acme/delete", {"confirm": "acme", "terminate_servers": False})
    assert r.json() == {"terminated": [], "kept": [a["instance_id"]]}
    assert state(central, a["instance_id"]) == "running" and central.registry.client("acme") is None


def test_never_terminates_a_server_tagged_for_someone_else(central):
    a = central.setup_client()
    central.ec2.create_tags(Resources=[a["instance_id"]], Tags=[{"Key": "agrocast-client", "Value": "someone-else"}])
    r = central.post("/admin/api/clients/acme/delete", {"confirm": "acme"})
    assert r.status_code == 400 and "not tagged for acme" in r.json()["error"]
    assert state(central, a["instance_id"]) == "running"
    assert central.registry.client("acme")                     # nothing removed; can be retried


def test_own_code_versions_are_removed_with_the_client(central):
    a = central.setup_client()
    central.post(f"/admin/api/servers/{a['server_id']}/deploy", {})
    v = central.app.state.edge_releases.current()["version"]
    path = "control_api/settings.py"
    text = central.http.get(f"/admin/api/clients/acme/code/edge/{v}/file", params={"path": path}).json()["text"]
    mine = central.post("/admin/api/clients/acme/code/edge", {"base_version": v, "changes": {path: text + "\n# x\n"}}).json()
    store = central.app.state.edge_releases
    import os
    own_file = os.path.join(store.dir, f"edge-{mine['version']}.tar.gz")
    assert os.path.exists(own_file)
    central.post("/admin/api/clients/acme/delete", {"confirm": "acme"})
    assert not os.path.exists(own_file) and store.release(mine["version"]) is None
    assert store.current()["version"] == v                      # the shared version stays

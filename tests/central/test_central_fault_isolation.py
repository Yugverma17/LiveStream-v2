"""One part failing must not take the rest down."""

from botocore.exceptions import EndpointConnectionError

from central.cloud import Fleet

from .conftest import H


class AwsOutage:
    """Wraps the real (moto) EC2 client; can be switched off."""

    def __init__(self, ec2):
        self.ec2, self.down = ec2, False

    def __getattr__(self, name):
        if self.down:
            def fail(*a, **kw):
                raise EndpointConnectionError(endpoint_url="https://ec2.ap-south-1.amazonaws.com")
            return fail
        return getattr(self.ec2, name)


def with_outage(central):
    outage = AwsOutage(central.ec2)
    central.fleet.ec2 = outage
    return outage


def test_aws_down_discovery_serves_last_known_ip(central):
    ids = central.setup_client()
    good = central.http.get("/api/discover/remote", params={"client": "acme", "camera": "cam_drone"},
                            headers={"X-Device-Token": ids["remote_token"]}).json()
    with_outage(central).down = True
    r = central.http.get("/api/discover/remote", params={"client": "acme", "camera": "cam_drone"},
                         headers={"X-Device-Token": ids["remote_token"]})
    assert r.status_code == 200
    assert r.json() == {**good, "stale": True}


def test_aws_down_overview_still_loads_marked_stale(central):
    central.setup_client()
    with_outage(central).down = True
    ov = central.http.get("/admin/api/overview")
    assert ov.status_code == 200
    body = ov.json()
    assert body["aws_reachable"] is False and body["clients"][0]["servers"][0]["stale"] is True
    assert body["clients"][0]["servers"][0]["state"] == "running"


def test_aws_down_start_stop_is_a_clear_503(central):
    ids = central.setup_client()
    with_outage(central).down = True
    r = central.post(f"/admin/api/servers/{ids['server_id']}/start")
    assert r.status_code == 503 and r.json()["error"].startswith("AWS")


def test_one_dead_edge_does_not_affect_another_client(central):
    a = central.setup_client()
    b = central.setup_client(client="other", camera="cam_x", stream="x")
    views = central.app.state.status.server_views(central.registry.servers())
    central.edge.down.add(views[a["server_id"]]["ip"])
    ov = central.http.get("/admin/api/overview").json()
    edge = {c["id"]: c["servers"][0]["edge"]["reachable"] for c in ov["clients"]}
    assert edge == {"acme": False, "other": True}
    # acme's proxy fails cleanly, other's still works
    central.http.post("/api/portal/login", json={"client": "acme", "password": "acme-portal-pw"}, headers=H)
    assert central.http.get(f"/api/portal/edge/{a['server_id']}/get_cameras").status_code == 502
    central.http.post("/api/portal/login", json={"client": "other", "password": "other-portal-pw"}, headers=H)
    assert central.http.get(f"/api/portal/edge/{b['server_id']}/get_cameras").status_code == 200


def test_a_crashing_request_is_a_500_for_that_request_only(central):
    central.setup_client()
    real = central.registry.audit
    central.registry.audit = lambda limit=100: 1 / 0
    assert central.http.get("/admin/api/audit").status_code == 500
    central.registry.audit = real
    assert central.http.get("/admin/api/overview").status_code == 200
    assert central.http.get("/api/health").json() == {"status": "running"}


def test_no_published_agent_is_a_404_not_a_crash(central):
    assert central.http.get("/api/agent/manifest").status_code == 404
    assert central.http.get("/api/agent/package.tar.gz").status_code == 404
    assert central.http.get("/api/agent/package/0123456789ab.tar.gz").status_code == 404

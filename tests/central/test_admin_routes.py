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


# ---------------------------------------------------------------- server size
def instance_type(central, sid):
    iid = central.registry.server(sid)["instance_id"]
    return central.ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["InstanceType"]


def stopped_ai_server(central):
    ids = central.setup_client(plan="ai", instance_type="g4dn.xlarge")
    sid = ids["server_id"]
    central.post(f"/admin/api/servers/{sid}/stop")
    return sid


def test_a_stopped_server_goes_bigger_for_the_day_and_back_to_its_usual_size(central):
    sid = stopped_ai_server(central)
    r = central.post(f"/admin/api/servers/{sid}/size", {"instance_type": "g4dn.2xlarge"})
    assert r.status_code == 200 and r.json()["instance_type"] == "g4dn.2xlarge"
    assert r.json()["usual_type"] == "g4dn.xlarge" and instance_type(central, sid) == "g4dn.2xlarge"
    srv = central.http.get("/admin/api/clients/acme", headers=H).json()["client"]["servers"][0]
    assert srv["instance_type"] == "g4dn.2xlarge" and srv["usual_type"] == "g4dn.xlarge"
    assert srv["sizes"][:2] == ["g4dn.xlarge", "g4dn.2xlarge"]
    r = central.post(f"/admin/api/servers/{sid}/size", {"usual": True})
    assert r.status_code == 200 and instance_type(central, sid) == "g4dn.xlarge"
    details = [e["detail"] for e in central.registry.audit() if e["action"] == "resize_server"]
    assert any("g4dn.xlarge -> g4dn.2xlarge (usual g4dn.xlarge)" in d for d in details)
    assert any("g4dn.2xlarge -> g4dn.xlarge (usual)" in d for d in details)


def test_the_new_size_can_become_the_usual_one(central):
    sid = stopped_ai_server(central)
    r = central.post(f"/admin/api/servers/{sid}/size", {"instance_type": "g4dn.2xlarge", "make_usual": True})
    assert r.json()["usual_type"] == "g4dn.2xlarge"
    central.post(f"/admin/api/servers/{sid}/size", {"usual": True})
    assert instance_type(central, sid) == "g4dn.2xlarge"


def test_size_is_changed_only_when_stopped_and_only_to_a_listed_size_of_its_kind(central):
    ids = central.setup_client(plan="ai", instance_type="g4dn.xlarge")
    sid = ids["server_id"]
    r = central.post(f"/admin/api/servers/{sid}/size", {"instance_type": "g4dn.2xlarge"})
    assert r.status_code == 409 and "Stop the server first" in r.json()["error"]
    central.post(f"/admin/api/servers/{sid}/stop")
    for bad in ("t3.medium", "p4d.24xlarge", "", None):
        assert central.post(f"/admin/api/servers/{sid}/size", {"instance_type": bad}).status_code == 400
    assert instance_type(central, sid) == "g4dn.xlarge"
    assert central.post("/admin/api/servers/999/size", {"instance_type": "g4dn.2xlarge"}).status_code == 404


def test_no_capacity_at_start_says_what_to_do(central, monkeypatch):
    from central.cloud import CloudError
    sid = stopped_ai_server(central)

    def no_capacity(iid):
        raise CloudError(f"start {iid}: An error occurred (InsufficientInstanceCapacity) when calling the "
                         "StartInstances operation: Insufficient capacity.")
    monkeypatch.setattr(central.fleet, "start", no_capacity)
    r = central.post(f"/admin/api/servers/{sid}/start")
    assert r.status_code == 503 and "no spare g4dn.xlarge" in r.json()["error"] and "press Size" in r.json()["error"]


def test_control_room_has_the_size_button(central):
    js = central.http.get("/admin/admin.js").text
    assert 'onclick="openSize(${s.id})"' in js and "sizeBack(${s.id})" in js
    assert "api(`/servers/${id}/size`, 'POST', {usual: true})" in js


def test_the_policy_lets_central_resize_only_its_own_servers_to_listed_sizes():
    import json
    import os
    from central import sizing
    policy = json.load(open(os.path.join(os.path.dirname(__file__), "..", "..", "central", "iam-policy.json")))
    st = next(s for s in policy["Statement"] if s["Action"] == "ec2:ModifyInstanceAttribute")
    assert st["Condition"]["StringEquals"] == {"aws:ResourceTag/agrocast-managed": "true"}
    assert sorted(st["Condition"]["StringLike"]["ec2:Attribute/InstanceType"]) == sorted(
        t for sizes in sizing.SIZES.values() for t in sizes)


# ---------------------------------------------------------------- the account's vCPU limit
class FakeQuotas:
    """Stands in for the Service Quotas client: GPU servers limited to `gpu` vCPUs."""

    def __init__(self, gpu=8, applied=True, denied=False):
        self.gpu, self.applied, self.denied, self.calls = gpu, applied, denied, 0

    def _err(self, code):
        from botocore.exceptions import ClientError
        return ClientError({"Error": {"Code": code, "Message": code}}, "GetServiceQuota")

    def get_service_quota(self, ServiceCode, QuotaCode):
        self.calls += 1
        if self.denied:
            raise self._err("AccessDeniedException")
        if not self.applied:
            raise self._err("NoSuchResourceException")
        return {"Quota": {"Value": float(self.gpu)}}

    def get_aws_default_service_quota(self, ServiceCode, QuotaCode):
        return {"Quota": {"Value": float(self.gpu)}}


def test_sizes_over_the_accounts_vcpu_limit_are_known_and_refused(central):
    central.fleet.quotas = FakeQuotas(gpu=8)
    sid = stopped_ai_server(central)
    srv = central.http.get("/admin/api/clients/acme", headers=H).json()["client"]["servers"][0]
    assert srv["vcpu_limit"] == 8 and srv["vcpus"]["g4dn.4xlarge"] == 16 and srv["vcpus"]["g4dn.2xlarge"] == 8
    r = central.post(f"/admin/api/servers/{sid}/size", {"instance_type": "g4dn.4xlarge"})
    assert r.status_code == 400 and "needs 16 vCPUs" in r.json()["error"] and "only 8" in r.json()["error"]
    assert instance_type(central, sid) == "g4dn.xlarge"
    assert central.post(f"/admin/api/servers/{sid}/size", {"instance_type": "g5.xlarge"}).status_code == 200


def test_the_limit_is_asked_rarely_falls_back_to_the_default_and_unknown_is_allowed(central):
    from central import sizing
    q = FakeQuotas(gpu=16, applied=False)
    central.fleet.quotas = q
    assert central.fleet.vcpu_limit(sizing.GPU_QUOTA) == 16          # never raised: AWS's default
    central.fleet.vcpu_limit(sizing.GPU_QUOTA)
    assert q.calls == 1                                              # remembered for a while
    central.fleet.quotas, central.fleet._limits = FakeQuotas(denied=True), {}
    assert central.fleet.vcpu_limit(sizing.GPU_QUOTA) is None       # no permission: unknown
    sid = stopped_ai_server(central)
    assert central.post(f"/admin/api/servers/{sid}/size", {"instance_type": "g4dn.4xlarge"}).status_code == 200


def test_going_back_to_the_usual_size_is_never_blocked(central):
    sid = stopped_ai_server(central)
    central.post(f"/admin/api/servers/{sid}/size", {"instance_type": "g4dn.4xlarge"})
    central.fleet.quotas = FakeQuotas(gpu=8)
    assert central.post(f"/admin/api/servers/{sid}/size", {"usual": True}).status_code == 200
    assert instance_type(central, sid) == "g4dn.xlarge"


def test_the_vcpu_limit_error_at_start_says_what_to_do(central, monkeypatch):
    from central.cloud import CloudError
    sid = stopped_ai_server(central)
    central.post(f"/admin/api/servers/{sid}/size", {"instance_type": "g4dn.4xlarge"})

    def over(iid):
        raise CloudError(f"start {iid}: An error occurred (VcpuLimitExceeded) when calling the StartInstances "
                         "operation: You have requested more vCPU capacity than your current vCPU limit of 8 "
                         "allows for the instance bucket that the specified instance type belongs to.")
    monkeypatch.setattr(central.fleet, "start", over)
    err = central.post(f"/admin/api/servers/{sid}/start").json()["error"]
    assert "g4dn.4xlarge (16 vCPUs)" in err and "only 8 vCPUs" in err and "Service Quotas" in err


def test_the_policy_may_read_the_limits():
    import json
    import os
    policy = json.load(open(os.path.join(os.path.dirname(__file__), "..", "..", "central", "iam-policy.json")))
    st = next(s for s in policy["Statement"] if s["Sid"] == "ReadServerLimits")
    assert set(st["Action"]) == {"servicequotas:GetServiceQuota", "servicequotas:GetAWSDefaultServiceQuota"}


# ---------------------------------------------------------------- capacity reservation
class Ec2WithReservations:
    """The simulated EC2 (moto), plus capacity reservations, which moto doesn't have."""

    def __init__(self, ec2, no_capacity=False):
        self._ec2, self.no_capacity, self.made, self.cancelled = ec2, no_capacity, [], []

    def __getattr__(self, name):
        return getattr(self._ec2, name)

    def create_capacity_reservation(self, **kw):
        if self.no_capacity:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "InsufficientInstanceCapacity", "Message": "no"}},
                              "CreateCapacityReservation")
        rid = f"cr-{len(self.made):017d}"
        self.made.append(dict(kw, id=rid))
        return {"CapacityReservation": {"CapacityReservationId": rid}}

    def cancel_capacity_reservation(self, CapacityReservationId):
        self.cancelled.append(CapacityReservationId)
        return {"Return": True}

    def describe_capacity_reservations(self, Filters):
        import datetime
        assert {"Name": "tag:agrocast-managed", "Values": ["true"]} in Filters
        return {"CapacityReservations": [
            {"CapacityReservationId": m["id"], "InstanceType": m["InstanceType"], "State": "active",
             "AvailabilityZone": m["AvailabilityZone"], "CreateDate": datetime.datetime(2026, 11, 17, 10, 0,
                                                                                        tzinfo=datetime.timezone.utc),
             "Tags": m["TagSpecifications"][0]["Tags"]}
            for m in self.made if m["id"] not in self.cancelled]}


def test_reserve_holds_a_machine_of_the_servers_size_in_its_zone_and_cancel_lets_it_go(central):
    ids = central.setup_client(plan="ai", instance_type="g4dn.xlarge")
    sid, iid = ids["server_id"], ids["instance_id"]
    ec2 = central.fleet.ec2 = Ec2WithReservations(central.ec2)
    r = central.post(f"/admin/api/servers/{sid}/reserve")
    assert r.status_code == 200 and r.json()["reservation"]["instance_type"] == "g4dn.xlarge"
    made = ec2.made[0]
    zone = central.ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["Placement"]
    assert made["AvailabilityZone"] == zone["AvailabilityZone"] and made["InstanceCount"] == 1
    assert made["InstanceMatchCriteria"] == "open" and made["InstancePlatform"] == "Linux/UNIX"
    assert {"Key": "agrocast-server", "Value": iid} in made["TagSpecifications"][0]["Tags"]
    srv = central.http.get("/admin/api/clients/acme", headers=H).json()["client"]["servers"][0]
    assert srv["reservation"]["id"] == made["id"] and srv["reservation"]["since"]
    assert central.post(f"/admin/api/servers/{sid}/reserve").status_code == 409     # one per server
    r = central.post(f"/admin/api/servers/{sid}/unreserve")
    assert r.status_code == 200 and ec2.cancelled == [made["id"]]
    assert central.http.get("/admin/api/clients/acme", headers=H).json()["client"]["servers"][0]["reservation"] is None
    assert central.post(f"/admin/api/servers/{sid}/unreserve").status_code == 404
    actions = [e["action"] for e in central.registry.audit()]
    assert "reserve_server" in actions and "unreserve_server" in actions


def test_reserving_when_aws_has_none_says_so(central):
    ids = central.setup_client(plan="ai", instance_type="g4dn.xlarge")
    central.fleet.ec2 = Ec2WithReservations(central.ec2, no_capacity=True)
    r = central.post(f"/admin/api/servers/{ids['server_id']}/reserve")
    assert r.status_code == 503 and "no spare server of this size to reserve" in r.json()["error"]


def test_the_page_works_when_reservations_cannot_be_read(central):
    central.setup_client()
    srv = central.http.get("/admin/api/clients/acme", headers=H).json()["client"]["servers"][0]
    assert srv["reservation"] is None                          # moto has no reservations: unknown, no error


def test_control_room_has_reserve_and_cancel(central):
    js = central.http.get("/admin/admin.js").text
    assert 'onclick="reserveServer(${s.id})"' in js and 'onclick="unreserveServer(${s.id})"' in js
    assert "billed until cancelled" in js and "Its reservation stays, and is billed" in js


def test_the_policy_lets_central_reserve_and_cancel_only_its_own_reservations():
    import json
    import os
    policy = json.load(open(os.path.join(os.path.dirname(__file__), "..", "..", "central", "iam-policy.json")))
    by = {s["Sid"]: s for s in policy["Statement"]}
    assert by["ReserveMachinesOnlyAsAgrocast"]["Condition"]["StringEquals"] == {"aws:RequestTag/agrocast-managed": "true"}
    assert by["CancelOnlyAgrocastReservations"]["Condition"]["StringEquals"] == {"aws:ResourceTag/agrocast-managed": "true"}
    assert by["TagReservationsWhenMade"]["Condition"]["StringEquals"]["ec2:CreateAction"] == "CreateCapacityReservation"
    assert "ec2:DescribeCapacityReservations" in by["SeeServers"]["Action"]

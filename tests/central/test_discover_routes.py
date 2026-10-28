import pytest

from .conftest import H


def ask(central, kind, token, client="acme", camera="cam_drone"):
    return central.http.get(f"/api/discover/{kind}", params={"client": client, "camera": camera},
                            headers={"X-Device-Token": token} if token else {})


def test_remote_gets_current_ip_and_key(central):
    ids = central.setup_client()
    central.post("/admin/api/clients/acme/cameras/cam_drone/video-source", {"source": "laptop"})   # fallback path
    r = ask(central, "remote", ids["remote_token"])
    assert r.status_code == 200
    body = r.json()
    ip = central.ec2.describe_instances(InstanceIds=[ids["instance_id"]])["Reservations"][0]["Instances"][0]["PublicIpAddress"]
    assert body == {"server_state": "running", "api_base": f"http://{ip}:5000",
                    "api_key": central.secrets.api_key("acme"), "stale": False, "video_source": "laptop"}


def test_launcher_gets_rtmp_ingest(central):
    ids = central.setup_client(stream="field1")
    central.post("/admin/api/clients/acme/cameras/cam_drone/video-source", {"source": "laptop"})   # fallback path
    body = ask(central, "launcher", ids["launcher_token"]).json()
    assert body["server_state"] == "running" and body["stream"] == "field1"
    assert body["server"].startswith("rtmp://") and body["server"].endswith(":1935/")
    assert body["stream_key"] == f"field1?user=publisher&pass={central.secrets.publish_password('acme')}"
    assert "api_key" not in body                       # a launcher only needs to publish video


def test_video_from_the_mk15_gives_the_remote_the_ingest_and_sends_the_laptop_away(central):
    ids = central.setup_client(stream="field1")
    r = central.post("/admin/api/clients/acme/cameras/cam_drone/video-source", {"source": "remote"})
    assert r.status_code == 200 and r.json()["video_source"] == "remote"
    body = ask(central, "remote", ids["remote_token"]).json()
    assert body["video_source"] == "remote" and body["stream"] == "field1"
    assert body["server"].startswith("rtmp://") and body["server"].endswith(":1935/")
    assert body["stream_key"] == f"field1?user=publisher&pass={central.secrets.publish_password('acme')}"
    assert body["ingest_url"] == body["server"] + body["stream_key"] and body["api_key"]
    assert ask(central, "launcher", ids["launcher_token"]).json() == {"server_state": "video_from_remote",
                                                                      "stream": "field1"}
    # back to the laptop: the remote no longer holds the publish password
    central.post("/admin/api/clients/acme/cameras/cam_drone/video-source", {"source": "laptop"})
    body = ask(central, "remote", ids["remote_token"]).json()
    assert body["video_source"] == "laptop" and "stream_key" not in body and "ingest_url" not in body
    assert ask(central, "launcher", ids["launcher_token"]).json()["server_state"] == "running"


def test_video_source_rejects_unknown_values_and_cameras(central):
    central.setup_client()
    assert central.post("/admin/api/clients/acme/cameras/cam_drone/video-source",
                        {"source": "drone"}).status_code == 400
    assert central.post("/admin/api/clients/acme/cameras/cam_nope/video-source",
                        {"source": "remote"}).status_code == 400
    assert central.registry.camera("acme", "cam_drone")["video_source"] == "remote"      # the default, unchanged


def test_stopped_server_says_so_without_ip_or_key(central):
    ids = central.setup_client()
    central.ec2.stop_instances(InstanceIds=[ids["instance_id"]])
    body = ask(central, "remote", ids["remote_token"]).json()
    assert body["server_state"] in ("stopping", "stopped") and set(body) == {"server_state"}


def test_new_ip_after_restart_is_picked_up(central):
    ids = central.setup_client()
    first = ask(central, "remote", ids["remote_token"]).json()["api_base"]
    central.registry.record_seen(ids["instance_id"], "running", "9.9.9.9")      # pretend old IP was cached
    assert ask(central, "remote", ids["remote_token"]).json()["api_base"] == first   # AWS wins over memory


@pytest.mark.parametrize("case", ["none", "garbage", "wrong_kind", "wrong_camera", "wrong_client", "revoked"])
def test_refusals(central, case):
    ids = central.setup_client()
    central.setup_client(client="other")
    token, client, camera, kind = ids["remote_token"], "acme", "cam_drone", "remote"
    if case == "none":
        token = None
    elif case == "garbage":
        token = "agd_nope"
    elif case == "wrong_kind":
        kind = "launcher"
    elif case == "wrong_camera":
        camera = "cam_other"
    elif case == "wrong_client":
        client = "other"
    elif case == "revoked":
        assert central.post(f"/admin/api/devices/{ids['remote_device']}/revoke").status_code == 200
    r = ask(central, kind, token, client, camera)
    assert r.status_code == 403
    assert "api_key" not in r.text


def test_last_seen_is_recorded(central):
    ids = central.setup_client()
    ask(central, "remote", ids["remote_token"])
    dev = central.registry.device(ids["remote_device"])
    assert dev["last_seen"] is not None


def test_install_command_is_complete(central):
    ids = central.setup_client()
    cmd = ids["install"]["install_command"]
    assert cmd == (f"curl -fsSL https://central.test/api/agent/install.sh | bash -s -- "
                   f"acme cam_drone {ids['remote_token']}")


def test_a_new_drone_sends_from_its_mk15_by_default(central):
    ids = central.setup_client(stream="field1")
    body = ask(central, "remote", ids["remote_token"]).json()
    assert body["video_source"] == "remote" and body["ingest_url"].startswith("rtmp://")
    assert ask(central, "launcher", ids["launcher_token"]).json()["server_state"] == "video_from_remote"

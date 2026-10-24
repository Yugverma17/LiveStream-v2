"""MK15s send their own log lines to central; admins read them in the control room."""

from .conftest import H


def post_log(central, token, lines, client="acme", camera="cam_drone"):
    return central.http.post("/api/agent/log", json={"client": client, "camera": camera, "lines": lines},
                             headers={"X-Device-Token": token})


def test_a_remote_sends_its_log_and_admins_read_it(central):
    ids = central.setup_client()
    assert post_log(central, ids["remote_token"], ["[GIMBAL] camera says it is ZT6", "[ZOOM] cmd=+1 NO ACK"]).status_code == 200
    central.login()
    lines = central.http.get(f"/admin/api/devices/{ids['remote_device']}/log").json()["lines"]
    assert [l["line"] for l in lines] == ["[GIMBAL] camera says it is ZT6", "[ZOOM] cmd=+1 NO ACK"]
    central.http.cookies.clear()
    assert central.http.get(f"/admin/api/devices/{ids['remote_device']}/log").status_code == 401


def test_only_the_remote_itself_can_write_its_log(central):
    ids = central.setup_client()
    assert post_log(central, "agd_wrong", ["x"]).status_code == 403
    assert post_log(central, ids["remote_token"], ["x"], camera="cam_other").status_code == 403
    assert post_log(central, ids["remote_token"], "not a list").status_code == 400
    assert post_log(central, ids["remote_token"], ["x"] * 201).status_code == 400


def test_only_the_last_lines_are_kept(central):
    ids = central.setup_client()
    reg = central.registry
    for i in range(6):
        reg.add_device_log(ids["remote_device"], [f"line {i}"], keep=4)
    assert [l["line"] for l in reg.device_log(ids["remote_device"])] == ["line 2", "line 3", "line 4", "line 5"]


def test_deleting_a_client_removes_its_device_logs(central):
    ids = central.setup_client()
    post_log(central, ids["remote_token"], ["x"])
    central.registry.delete_client("acme")
    assert central.registry.device_log(ids["remote_device"]) == []

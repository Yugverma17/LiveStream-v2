"""Client website passwords: generated as <id>@<digits> when a client is created, kept (in
simulated Parameter Store) so admins can see the current one, also after the client
changes it on the sign-in screen."""

import re

from central import client_passwords

from .conftest import H


def sign_in(central, who, password):
    return central.http.post("/api/login", headers=H, json={"id": who, "password": password})


def new_client(central, cid="bard"):
    central.login()
    r = central.post("/admin/api/clients", {"id": cid, "name": cid.title(), "plan": "live", "cameras": 1})
    assert r.status_code == 200, r.text
    return r.json()


def shown(central, cid):
    r = central.http.get(f"/admin/api/clients/{cid}/portal-password", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_generated_passwords_are_the_id_and_random_digits():
    pw = client_passwords.new_password("bard")
    assert re.fullmatch(r"bard@\d{6}", pw)
    assert re.fullmatch(r"ad@\d{7}", client_passwords.new_password("ad"))       # still 10+ characters
    assert len({client_passwords.new_password("bard") for _ in range(50)}) > 45
    # different clients can never share one: the id is part of it and ids can't contain "@"
    assert client_passwords.new_password("a1").split("@")[0] != client_passwords.new_password("a12").split("@")[0]


def test_a_new_client_gets_a_password_that_signs_in_and_shows_in_the_control_room(central):
    c = new_client(central)
    pw = c["portal_password"]
    assert re.fullmatch(r"bard@\d{6}", pw) and c["has_portal_password"]
    assert shown(central, "bard") == {"password": pw, "set": True}
    central.http.cookies.clear()
    assert sign_in(central, "bard", pw).status_code == 200


def test_looking_at_a_password_is_logged(central):
    new_client(central)
    shown(central, "bard")
    actions = [e["action"] for e in central.registry.audit(limit=10)]
    assert "reveal_portal_password" in actions and "set_portal_password" in actions


def test_the_same_client_id_twice_is_refused(central):
    new_client(central)
    r = central.post("/admin/api/clients", {"id": "bard", "name": "Again", "plan": "ai", "cameras": 2})
    assert r.status_code == 409 and "already taken" in r.json()["error"]
    r = central.post("/admin/api/clients", {"id": "BARD", "name": "Again", "plan": "ai", "cameras": 2})
    assert r.status_code == 409                                  # IDs are lower-case: same ID


def test_when_the_client_changes_it_the_control_room_shows_the_new_one(central):
    pw = new_client(central)["portal_password"]
    r = central.http.post("/api/password", headers=H, json={"id": "bard", "current": pw, "new": "my-own-password-1"})
    assert r.json() == {"status": "ok"}
    assert shown(central, "bard")["password"] == "my-own-password-1"
    central.http.cookies.clear()
    assert sign_in(central, "bard", pw).status_code == 401
    assert sign_in(central, "bard", "my-own-password-1").status_code == 200


def test_admin_generates_or_types_a_new_one(central):
    old = new_client(central)["portal_password"]
    r = central.post("/admin/api/clients/bard/portal-password", {"generate": True})
    new = r.json()["password"]
    assert r.status_code == 200 and re.fullmatch(r"bard@\d{6}", new)
    assert shown(central, "bard")["password"] == new
    assert central.post("/admin/api/clients/bard/portal-password", {"password": "typed-by-admin"}).json()["password"] == "typed-by-admin"
    assert shown(central, "bard")["password"] == "typed-by-admin"
    central.http.cookies.clear()
    assert sign_in(central, "bard", old).status_code == 401
    assert sign_in(central, "bard", "typed-by-admin").status_code == 200


def test_a_password_set_before_they_were_kept_shows_as_unknown(central):
    from central import security
    new_client(central)
    central.registry.set_portal_password("bard", security.hash_password("old-hash-only-pw"))
    central.secrets.ssm.delete_parameter(Name=central.secrets.parameter_name("bard", "portal_password"))
    central.secrets._cache.clear()
    assert shown(central, "bard") == {"password": None, "set": True}


def test_aws_down_changes_nothing(central, monkeypatch):
    from central.cloud import CloudError
    pw = new_client(central)["portal_password"]

    def down(*a, **k):
        raise CloudError("Parameter Store not answering")
    monkeypatch.setattr(central.secrets, "put", down)
    assert central.post("/admin/api/clients/bard/portal-password", {"generate": True}).status_code == 503
    r = central.http.post("/api/password", headers=H, json={"id": "bard", "current": pw, "new": "my-own-password-1"})
    assert r.status_code == 503
    central.http.cookies.clear()
    assert sign_in(central, "bard", pw).status_code == 200          # the old one still works


def test_deleting_a_client_deletes_its_kept_password(central):
    new_client(central)
    name = central.secrets.parameter_name("bard", "portal_password")
    assert central.ssm.get_parameter(Name=name, WithDecryption=True)
    r = central.post("/admin/api/clients/bard/delete", {"confirm": "bard"})
    assert r.status_code == 200, r.text
    assert name not in [p["Name"] for p in central.ssm.describe_parameters()["Parameters"]]

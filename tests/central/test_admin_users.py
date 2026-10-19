"""Admins managing admins from the control room: list, add, reset a password, remove."""

import pytest
from fastapi.testclient import TestClient

from central import security

from .conftest import ADMIN, ADMIN_PW, H


def sign_in(http, username, password):
    return http.post("/admin/api/login", json={"username": username, "password": password}, headers=H)


def names(central):
    return [a["username"] for a in central.http.get("/admin/api/admins").json()["admins"]]


def test_needs_an_admin_session(central):
    assert central.http.get("/admin/api/admins").status_code == 401
    assert central.post("/admin/api/admins", {"username": "eve", "password": "x" * 20}).status_code == 401
    assert central.post(f"/admin/api/admins/{ADMIN}/remove").status_code == 401
    assert [a["username"] for a in central.registry.admins()] == [ADMIN]


def test_a_client_session_is_not_an_admin_session(central):
    central.setup_client("acme")
    central.http.cookies.clear()
    r = central.http.post("/api/login", json={"id": "acme", "password": "acme-portal-pw"}, headers=H)
    assert r.json()["role"] == "client"
    assert central.http.get("/admin/api/admins").status_code == 401
    assert central.post("/admin/api/admins", {"username": "eve", "password": "x" * 20}).status_code == 401


def test_list_never_shows_password_hashes(central):
    central.login()
    r = central.http.get("/admin/api/admins")
    assert r.status_code == 200
    assert r.json()["you"] == ADMIN
    assert r.json()["admins"][0]["username"] == ADMIN
    assert "scrypt" not in r.text and "password" not in r.text


def test_add_an_admin_who_can_then_sign_in(central):
    central.login()
    r = central.post("/admin/api/admins", {"username": " priya ", "password": "a long enough pw"})
    assert r.status_code == 200 and r.json() == {"status": "added", "username": "priya"}
    assert names(central) == ["priya", ADMIN]
    central.http.cookies.clear()
    assert sign_in(central.http, "priya", "a long enough pw").status_code == 200
    assert central.http.get("/admin/api/me").json() == {"user": "priya"}
    # and through the website's one sign-in box too
    r = central.http.post("/api/login", json={"id": "priya", "password": "a long enough pw"}, headers=H)
    assert r.json()["role"] == "admin"


def test_reset_an_admins_password(central):
    central.login()
    central.post("/admin/api/admins", {"username": "priya", "password": "first password!"})
    added = {a["username"]: a["created_at"] for a in central.registry.admins()}["priya"]
    r = central.post("/admin/api/admins", {"username": "priya", "password": "second password!"})
    assert r.status_code == 200 and r.json()["status"] == "reset"
    assert {a["username"]: a["created_at"] for a in central.registry.admins()}["priya"] == added
    assert security.verify_password("second password!", central.registry.admin_password_hash("priya"))
    central.http.cookies.clear()
    assert sign_in(central.http, "priya", "first password!").status_code == 401
    assert sign_in(central.http, "priya", "second password!").status_code == 200


def test_short_password_and_bad_usernames_are_refused(central):
    central.login()
    r = central.post("/admin/api/admins", {"username": "priya", "password": "x" * 11})
    assert r.status_code == 400 and "12" in r.json()["error"]
    for bad in ("", "a", "two words", "<b>", "x" * 41, "-dash", "quote'"):
        assert central.post("/admin/api/admins", {"username": bad, "password": "x" * 20}).status_code == 400, bad
    # resetting is held to the same minimum
    assert central.post("/admin/api/admins", {"username": ADMIN, "password": "short"}).status_code == 400
    assert names(central) == [ADMIN]
    assert security.verify_password(ADMIN_PW, central.registry.admin_password_hash(ADMIN))


def test_a_client_id_cannot_become_an_admin_name(central):
    central.setup_client("acme")
    r = central.post("/admin/api/admins", {"username": "Acme", "password": "x" * 20})
    assert r.status_code == 409
    assert names(central) == [ADMIN]


def test_remove_an_admin_signs_them_out(central):
    central.login()
    central.post("/admin/api/admins", {"username": "priya", "password": "a long enough pw"})
    other = TestClient(central.app)                 # priya, in another browser
    assert sign_in(other, "priya", "a long enough pw").status_code == 200
    assert other.get("/admin/api/me", headers=H).status_code == 200
    r = central.post("/admin/api/admins/priya/remove")
    assert r.status_code == 200 and r.json() == {"status": "removed"}
    assert names(central) == [ADMIN]
    assert other.get("/admin/api/me", headers=H).status_code == 401          # their session ends at once
    assert sign_in(central.http, "priya", "a long enough pw").status_code == 401
    assert central.post("/admin/api/admins/nobody/remove").status_code == 404


def test_cannot_remove_yourself(central):
    central.login()
    central.post("/admin/api/admins", {"username": "priya", "password": "a long enough pw"})
    r = central.post(f"/admin/api/admins/{ADMIN}/remove")
    assert r.status_code == 400 and "yourself" in r.json()["error"]
    assert names(central) == ["priya", ADMIN]


def test_the_last_admin_is_never_removed(central):
    central.registry.add_admin("priya", security.hash_password("a long enough pw"))
    central.registry.remove_admin("priya")
    with pytest.raises(ValueError):
        central.registry.remove_admin(ADMIN)
    assert [a["username"] for a in central.registry.admins()] == [ADMIN]


def test_every_change_is_in_the_audit_log(central):
    central.login()
    central.post("/admin/api/admins", {"username": "priya", "password": "a long enough pw"})
    central.post("/admin/api/admins", {"username": "priya", "password": "another long pw"})
    central.post("/admin/api/admins/priya/remove")
    logged = [(e["actor"], e["action"], e["target"]) for e in central.registry.audit()
              if e["action"] in ("add_admin", "reset_admin_password", "remove_admin")]
    assert logged == [(ADMIN, "remove_admin", "priya"), (ADMIN, "reset_admin_password", "priya"),
                      (ADMIN, "add_admin", "priya")]
    assert not any("long" in (e["detail"] or "") for e in central.registry.audit())

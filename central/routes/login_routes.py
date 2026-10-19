"""One sign-in box for everyone (the website's login page).

  POST /api/login  {id, password}
    an admin's username + password -> admin session, {"go": "/admin/"}  (control room,
                                      and from there any client's panel)
    a client's ID + password       -> that client's session, {"go": "/portal/"}  (only theirs)

Every client and every admin has their own password, checked here on the server.
"""

from fastapi import APIRouter, Depends, Request, Response

from .. import client_passwords, security
from ..deps import client_ip, error, json_object, same_site_only, user_errors
from . import admin_routes, portal_routes

# compared against when a name doesn't exist, so a wrong name takes as long as a wrong
# password and nobody can find out which admin usernames exist by timing
_DUMMY_HASH = security.hash_password("no such user")


def build(registry, signer, throttle, cookie_secure, secrets=None):
    r = APIRouter(prefix="/api", dependencies=[Depends(same_site_only)])

    @r.post("/login")
    def login(request: Request, response: Response, data=Depends(json_object)):
        who, password = str(data.get("id", "")).strip(), str(data.get("password", ""))
        ip = client_ip(request)
        key = (ip, "login", who.lower())
        if throttle.blocked(key):
            error(429, "too many attempts, try again in a few minutes")

        admin_hash = registry.admin_password_hash(who)
        if security.verify_password(password, admin_hash or _DUMMY_HASH) and admin_hash:
            throttle.succeeded(key)
            registry.log(who, "login", detail=ip)
            response.set_cookie(admin_routes.COOKIE, signer.issue("admin", who, admin_routes.SESSION_S),
                                max_age=admin_routes.SESSION_S, httponly=True, secure=cookie_secure,
                                samesite="strict", path="/admin")
            return {"go": "/admin/", "role": "admin"}

        client_id = who.lower()
        client_hash = registry.portal_password_hash(client_id)
        if security.verify_password(password, client_hash or _DUMMY_HASH) and client_hash:
            throttle.succeeded(key)
            response.set_cookie(portal_routes.COOKIE, signer.issue("portal", client_id, portal_routes.SESSION_S),
                                max_age=portal_routes.SESSION_S, httponly=True, secure=cookie_secure,
                                samesite="lax", path="/api/portal")
            return {"go": "/portal/", "role": "client", "client": client_id}

        throttle.failed(key)
        registry.log(who or "?", "login_failed", detail=ip)
        error(401, "wrong ID or password")

    @r.post("/password")
    def change_password(request: Request, data=Depends(json_object)):
        """Change a password from the sign-in screen: ID + current password + new password.
        Works for clients and for admins; nobody else ever needs to know it."""
        who, current, new = (str(data.get(k, "")) for k in ("id", "current", "new"))
        who = who.strip()
        ip = client_ip(request)
        key = (ip, "password", who.lower())
        if throttle.blocked(key):
            error(429, "too many attempts, try again in a few minutes")
        admin_hash = registry.admin_password_hash(who)
        is_admin = bool(admin_hash) and security.verify_password(current, admin_hash)
        client_id = who.lower()
        client_hash = None if is_admin else registry.portal_password_hash(client_id)
        is_client = bool(client_hash) and security.verify_password(current, client_hash)
        if not (is_admin or is_client):
            if not admin_hash and not client_hash:
                security.verify_password(current, _DUMMY_HASH)          # same time for unknown names
            throttle.failed(key)
            registry.log(who or "?", "password_change_failed", detail=ip)
            error(403, "wrong ID or current password")
        minimum = security.MIN_ADMIN_PASSWORD if is_admin else admin_routes.MIN_PASSWORD
        if len(new) < minimum:
            error(400, f"use at least {minimum} characters")
        if new == current:
            error(400, "the new password is the same as the old one")
        throttle.succeeded(key)
        if is_admin:
            registry.add_admin(who, security.hash_password(new))
        else:
            with user_errors():
                client_passwords.save(registry, secrets, client_id, new)   # admins can see the new one
        registry.log(who if is_admin else client_id, "change_own_password", None if is_admin else client_id, ip)
        return {"status": "ok"}

    return r

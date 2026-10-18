"""Shared helpers for central's route modules."""

import sqlite3
from contextlib import contextmanager

from fastapi import HTTPException, Request

from .cloud import CloudError

MAX_BODY = 1_000_000            # portal requests and WHEP offers are a few KB


def error(status, message):
    raise HTTPException(status_code=status, detail=message)


async def json_object(request: Request):
    """The JSON object sent. Anything that changes state must send JSON: a cross-site
    form can't, so this (with SameSite cookies) blocks cross-site request forgery."""
    if not request.headers.get("content-type", "").startswith("application/json"):
        error(415, "send JSON")
    try:
        data = await request.json()
    except Exception:
        error(400, "invalid JSON")
    if not isinstance(data, dict):
        error(400, "expected a JSON object")
    return data


async def limited_body(request: Request) -> bytes:
    body = await request.body()
    if len(body) > MAX_BODY:
        error(413, "request too large")
    return body


CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "agrocast"


def same_site_only(request: Request):
    """Anything but GET must carry `X-Requested-With: agrocast`. Another website can't add
    a custom header to a request to us (the browser would ask first, and we don't allow
    it), so a page elsewhere can't press buttons with the admin's or client's cookie."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        error(403, "missing X-Requested-With header")


def client_ip(request: Request):
    # Behind the website's reverse proxy the real address is the LAST X-Forwarded-For entry
    # (the one our proxy added); earlier entries are whatever the caller chose to send.
    fwd = request.headers.get("x-forwarded-for")
    return fwd.split(",")[-1].strip() if fwd else (request.client.host if request.client else "?")


def exe_response(name, data):
    from fastapi.responses import Response
    return Response(content=data, media_type="application/vnd.microsoft.portable-executable",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def apk_response(path):
    import os
    from fastapi.responses import FileResponse
    if not os.path.isfile(path):
        error(503, "the Agrocast Remote app hasn't been uploaded to central yet")
    return FileResponse(path, media_type="application/vnd.android.package-archive",
                        filename="AgrocastRemote.apk", headers={"Cache-Control": "no-store"})


@contextmanager
def user_errors():
    """Turn expected failures into clear 4xx/503 replies instead of a 500."""
    try:
        yield
    except ValueError as e:
        error(400, str(e))
    except KeyError as e:
        error(404, f"not found: {e}")
    except sqlite3.IntegrityError:
        error(409, "already exists")
    except CloudError as e:
        error(503, f"AWS: {e}")
    except FileNotFoundError as e:
        error(503, str(e))

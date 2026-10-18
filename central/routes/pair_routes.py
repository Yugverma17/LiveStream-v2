"""MK15 setup with a pairing code (no long secret to copy onto the remote).

  GET  /rc.sh      the setup script:  curl -fsSL livestreamxk.com/rc.sh | bash
  POST /api/pair   {code} -> the remote's agent.json, once per code, within 30 minutes
"""

import os

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from ..deps import client_ip, error, json_object

NO_CACHE = {"Cache-Control": "no-store"}


def build(setup, throttle, termux_dir, public_url):
    r = APIRouter()

    @r.post("/api/pair")
    def pair(request: Request, data=Depends(json_object)):
        key = (client_ip(request), "pair")
        if throttle.blocked(key):                 # 8 digits: slow down anyone guessing
            error(429, "too many wrong codes, wait a few minutes")
        cfg = setup.pair(data.get("code"))
        if not cfg:
            throttle.failed(key)
            error(403, "that code is wrong, already used or older than 30 minutes")
        throttle.succeeded(key)
        return {k: cfg[k] for k in ("central_url", "client", "camera_id", "device_token", "camera_name", "client_name")}

    @r.get("/rc.sh", response_class=PlainTextResponse)
    def rc_script():
        try:
            with open(os.path.join(termux_dir, "pair.sh"), encoding="utf-8") as f:
                text = f.read().replace("\r\n", "\n")
        except OSError:
            error(404, "not available")
        return PlainTextResponse(text.replace("__CENTRAL_URL__", public_url), headers=NO_CACHE)

    return r

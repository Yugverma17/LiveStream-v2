"""API key check. Accepts the `X-Api-Key` header (preferred: keeps keys out of URLs and
logs) or the `?apikey=` query parameter (what the current website and remote still send)."""

import hmac

from fastapi import HTTPException, Request


def make_key_check(api_key: str):
    expected = api_key.encode()

    def require_key(request: Request):
        given = request.headers.get("X-Api-Key") or request.query_params.get("apikey") or ""
        if not hmac.compare_digest(given.encode(), expected):   # constant-time compare
            raise HTTPException(status_code=403, detail="unauthorized")

    return require_key

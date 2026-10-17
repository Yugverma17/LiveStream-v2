"""Control API configuration, from the environment (written by agrocast-boot at boot)."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ApiSettings:
    api_key: str
    db_path: str
    legacy_json: str          # the original API's data file, imported once if present
    mediamtx_api: str         # mediamtx's own HTTP API, for "is video arriving?"
    host: str = "0.0.0.0"
    port: int = 5000


def load(env=None) -> ApiSettings:
    env = os.environ if env is None else env
    key = env.get("AGROCAST_API_KEY", "")
    if not key:
        raise SystemExit("AGROCAST_API_KEY is not set (normally written by agrocast-boot)")
    return ApiSettings(
        api_key=key,
        db_path=env.get("AGROCAST_DB", "/var/lib/agrocast/control.db"),
        legacy_json=env.get("AGROCAST_LEGACY_JSON", "/home/ubuntu/agrocast_data.json"),
        mediamtx_api=env.get("AGROCAST_MEDIAMTX_API", "http://127.0.0.1:9997"),
        port=int(env.get("AGROCAST_API_PORT", "5000")),
    )

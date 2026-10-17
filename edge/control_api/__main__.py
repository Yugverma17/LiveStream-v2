"""Run with: python -m edge.control_api   (systemd unit: agrocast-api)"""

import logging

import uvicorn

from . import settings
from .app import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
cfg = settings.load()
app = create_app(cfg.api_key, cfg.db_path, cfg.legacy_json, cfg.mediamtx_api)
uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="warning")

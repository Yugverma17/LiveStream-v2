"""Gimbal agent on the MK15 (Termux). Started and kept alive by start-agent.sh."""

import logging
import signal
import sys

from . import config, remote_log
from .bridge import Bridge
from .discovery import Discovery
from .gimbal import Gimbal
from .link import ServerLink
from .updater import UpdateWatcher, installed_version


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    log = logging.getLogger("agent")
    cfg = config.load()

    updater = UpdateWatcher(cfg.central_url, client=cfg.client)
    updater.start()
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))

    log.info("Gimbal agent %s for %s (%s mode)", installed_version(), cfg.camera_id,
             "static" if cfg.static else "discovery")
    gimbal = Gimbal()
    bridge = Bridge(gimbal, ServerLink(Discovery(cfg), cfg.camera_id))
    shipper = remote_log.attach(cfg)
    from .camera_codec import CameraCodec, lower_bitrate
    from .video import VideoSender                    # camera -> server when the control room says so
    video = VideoSender(Discovery(cfg), camera_urls=[cfg.camera_rtsp] if cfg.camera_rtsp else None,
                        tune_bitrate=lambda: lower_bitrate(CameraCodec()),
                        view=lambda: gimbal.view).start()
    try:
        bridge.run(lambda: stop["flag"] or updater.update_available.is_set())
    finally:
        video.stop()
        remote_log.detach(shipper)

    if updater.update_available.is_set():
        log.info("[UPDATE] gimbal stopped - exiting so start-agent.sh can apply the update")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Where this worker reads its configuration from.

Nothing here is hardcoded per client. On an edge server everything runs on the same
machine, so the defaults point at localhost; the API key comes from the environment,
which `edge/boot/agrocast-boot.sh` fills from AWS Parameter Store at boot.
"""

import argparse
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class WorkerSettings:
    stream: str            # mediamtx path of the raw feed, e.g. "drone", "drone2"
    camera_id: str         # id used by the control API, e.g. "cam_drone"
    camera_name: str       # human-readable, written into session logs
    rtsp_input: str        # raw feed in
    rtmp_output: str       # annotated feed out
    api_base: str          # control API
    api_key: str
    frame_w: int = 1920
    frame_h: int = 1080
    fps: int = 25


def load(argv=None, env=None) -> WorkerSettings:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description="Agrocast AI worker (one process per camera)")
    parser.add_argument("--stream", default=env.get("AGROCAST_STREAM", "drone"),
                        help="stream path for this camera, e.g. drone, drone2")
    parser.add_argument("--name", default=None, help="camera name for session logs")
    args, _ = parser.parse_known_args(argv)

    stream = args.stream
    media_host = env.get("AGROCAST_MEDIA_HOST", "127.0.0.1")
    api_base = env.get("AGROCAST_API_BASE", "http://127.0.0.1:5000")
    api_key = env.get("AGROCAST_API_KEY", "")
    if not api_key:
        raise SystemExit("AGROCAST_API_KEY is not set (normally written by agrocast-boot)")

    default_name = "ZR10 Main" if stream == "drone" else f"ZR10 ({stream})"
    return WorkerSettings(
        stream=stream,
        camera_id=f"cam_{stream}",
        camera_name=args.name or default_name,
        rtsp_input=f"rtsp://{media_host}:8554/{stream}",
        rtmp_output=f"rtmp://{media_host}:1935/{stream}_ai",
        api_base=api_base.rstrip("/"),
        api_key=api_key,
    )

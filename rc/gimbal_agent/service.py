"""The gimbal agent as a long-running service, for the Agrocast Remote Android app.

Same parts as `python -m gimbal_agent` (discovery, link, bridge, updater), plus the video
sender (video.py: camera -> server without a laptop, when the control room says so). In addition:
  * status.json in the state folder, so the app can show "Connected - Drone 1";
  * pair(): trade the 8-digit code from the portal for this remote's settings;
  * install_update(): fetch a newer agent package, check its SHA-256, unpack it next to
    the current one; the app's bootstrap then starts the new version.

Everything is in one state folder (the app's private files):
  agent.json      settings from pairing (client, camera, device token, central URL)
  status.json     what the app shows
  agent/<ver>/    downloaded agent versions;  agent/current  the one to use
"""

import hashlib
import io
import json
import logging
import os
import tarfile
import time

import requests

from . import config, remote_log
from .bridge import POLL_INTERVAL, Bridge
from .discovery import Discovery
from .link import ServerLink
from .telemetry import DroneTelemetry
from .telemetry import address as telemetry_address
from .updater import UpdateWatcher, installed_version

log = logging.getLogger("service")

STATUS_EVERY_S = 1.0
VERSION_OK = set("0123456789abcdef")


# ------------------------------------------------------------------ files in the state folder
def _write_json(path, data, mode=0o644):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)


def agent_json(state_dir):
    return os.path.join(state_dir, "agent.json")


def is_paired(state_dir):
    return os.path.isfile(agent_json(state_dir))


def write_status(state_dir, state, message, **extra):
    _write_json(os.path.join(state_dir, "status.json"),
                {"state": state, "message": message, "ts": time.time(), **extra})


def read_status(state_dir):
    try:
        with open(os.path.join(state_dir, "status.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"state": "starting", "message": "Starting..."}


# ------------------------------------------------------------------ pairing
def pair(state_dir, central_url, code, http=requests):
    """Returns (True, camera name) or (False, message for the person)."""
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    if len(digits) != 8:
        return False, "The code has 8 digits."
    try:
        r = http.post(f"{central_url.rstrip('/')}/api/pair", json={"code": digits}, timeout=20)
    except Exception:
        return False, "No internet connection. Connect the remote to Wi-Fi and try again."
    if r.status_code == 429:
        return False, "Too many wrong codes. Wait a few minutes."
    if r.status_code != 200:
        return False, "That code didn't work (wrong, already used, or older than 30 minutes). Get a new one in the portal."
    cfg = r.json()
    os.makedirs(state_dir, exist_ok=True)
    _write_json(agent_json(state_dir), cfg, mode=0o600)
    return True, cfg.get("camera_name") or cfg.get("camera_id", "")


def unpair(state_dir):
    for name in ("agent.json", "last_server.json", "status.json"):
        try:
            os.remove(os.path.join(state_dir, name))
        except OSError:
            pass


# ------------------------------------------------------------------ updates
def current_package(state_dir):
    """Folder of the downloaded agent version to use, or None (use the one in the app)."""
    try:
        with open(os.path.join(state_dir, "agent", "current"), encoding="utf-8") as f:
            version = f.read().strip()
    except OSError:
        return None
    path = os.path.join(state_dir, "agent", version)
    return path if version and os.path.isdir(os.path.join(path, "gimbal_agent")) else None


def install_update(state_dir, central_url, client, http=requests):
    """Download, verify and unpack the version central offers this client. Returns the
    new version, or None if there was nothing to do or anything was wrong (keep current)."""
    try:
        m = http.get(f"{central_url.rstrip('/')}/api/agent/manifest", params={"client": client}, timeout=15)
        if m.status_code != 200:
            return None
        man = m.json()
        version, sha = str(man["version"]), str(man["sha256"])
        if not version or not set(version) <= VERSION_OK or version == installed_version():
            return None
        r = http.get(f"{central_url.rstrip('/')}/api/agent/package/{version}.tar.gz", timeout=60)
        if r.status_code != 200 or hashlib.sha256(r.content).hexdigest() != sha:
            log.warning("[UPDATE] package %s missing or checksum mismatch - keeping current", version)
            return None
        target = os.path.join(state_dir, "agent", version)
        tmp = target + ".new"
        os.makedirs(tmp, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz") as tar:
            for member in tar.getmembers():
                if member.name.startswith(("/", "..")) or ".." in member.name.split("/") or not member.isfile():
                    continue                                       # only plain files, inside the folder
                tar.extract(member, tmp)
        if os.path.isdir(target):
            import shutil
            shutil.rmtree(target)
        os.replace(tmp, target)
        with open(os.path.join(state_dir, "agent", "current"), "w", encoding="utf-8") as f:
            f.write(version)
        log.info("[UPDATE] agent %s installed", version)
        return version
    except Exception:
        log.exception("[UPDATE] failed - keeping current version")
        return None


# ------------------------------------------------------------------ the loop
def _video_line(video):
    try:
        return video.summary()
    except Exception:
        return "Video: -"


def run(state_dir, should_stop, gimbal=None, http=None, clock=time.time, sleep=None, video=None):
    """Drive the gimbal until should_stop() or a new agent version is available.
    Returns "update" (the caller installs it and starts again) or "stopped"."""
    if not is_paired(state_dir):
        write_status(state_dir, "unpaired", "Type the code from the Agrocast portal.")
        return "stopped"
    cfg = config.load(agent_json(state_dir))
    with open(agent_json(state_dir), encoding="utf-8") as f:
        name = json.load(f).get("camera_name") or cfg.camera_id
    if gimbal is None:
        from .gimbal import Gimbal
        gimbal = Gimbal()
    shipper = remote_log.attach(cfg, http)            # this remote's log, readable in the control room
    updater = UpdateWatcher(cfg.central_url, client=cfg.client, **({"http": http} if http else {}))
    updater.start()
    link = ServerLink(Discovery(cfg, **({"http": http} if http else {})), cfg.camera_id)
    # the drone's height, read only while the portal's measuring switch asks for it
    drone = DroneTelemetry(telemetry_address(cfg.drone_telemetry))
    bridge = Bridge(gimbal, link, telemetry=drone).start()     # its poller and camera threads
    if video is None:
        from .camera_codec import CameraCodec, lower_bitrate
        from .video import VideoSender
        video = VideoSender(Discovery(cfg, **({"http": http} if http else {})),
                            camera_urls=[cfg.camera_rtsp] if cfg.camera_rtsp else None,
                            tune_bitrate=lambda: lower_bitrate(CameraCodec()),
                            view=lambda: getattr(gimbal, "view", None))
    try:
        video.start()
    except Exception:
        log.exception("[VIDEO] could not start - gimbal control carries on without it")
    last_status = 0.0
    try:
        while not should_stop() and not updater.update_available.is_set():
            now = clock()
            try:
                bridge.control(now)                   # never waits for the camera or the server
            except Exception:
                log.exception("cycle failed - stopping the gimbal and carrying on")
                bridge._failsafe_stop(now)
            if now - last_status >= STATUS_EVERY_S:
                last_status = now
                if link.api is None:
                    write_status(state_dir, "waiting", f"{name}: waiting for the video server (it may be off).",
                                 camera=name, version=installed_version())
                elif link.failing_since is not None:
                    write_status(state_dir, "reconnecting", f"{name}: reconnecting...", camera=name,
                                 version=installed_version())
                elif not getattr(gimbal, "reachable", True):
                    # the server is fine but the camera doesn't answer: say so on the MK15 itself
                    write_status(state_dir, "no_camera", f"{name}: connected, but the camera isn't answering. "
                                 "Is the drone on and linked to this remote?", camera=name,
                                 version=installed_version())
                else:
                    write_status(state_dir, "connected", f"Connected - {name}\n{_video_line(video)}", camera=name,
                                 version=installed_version(), video=getattr(video, "state", None))
            if sleep is None:
                bridge.wait_for_cmd(POLL_INTERVAL)    # at once when a command arrives
            else:
                sleep(POLL_INTERVAL)
    finally:
        bridge.stop_threads()
        gimbal.stop()
        try:
            video.stop()
        except Exception:
            log.exception("[VIDEO] stop failed")
        remote_log.detach(shipper)
    if updater.update_available.is_set():
        write_status(state_dir, "updating", "Updating the remote software...", camera=name)
        return "update"
    return "stopped"

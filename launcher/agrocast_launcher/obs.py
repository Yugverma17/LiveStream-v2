"""Everything about OBS: find it, write the Agrocast profile and scene, start and stop it.

Only the stream address and key are rewritten on every start. Video size, bitrate and
the capture card choice are written once and then left alone, so anything the client
changes in OBS is kept.
"""

import json
import os
import subprocess
import uuid

PROFILE = "Agrocast"
COLLECTION = "Agrocast"
INSTALLED = [r"C:\Program Files\obs-studio\bin\64bit\obs64.exe",
             r"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe"]

BASIC_INI = """[General]
Name={profile}

[Output]
Mode=Advanced

[AdvOut]
Encoder=obs_x264
TrackIndex=1
ApplyServiceSettings=true

[Video]
BaseCX=1920
BaseCY=1080
OutputCX=1920
OutputCY=1080
FPSType=0
FPSCommon=30
"""

# low latency for live drone video: a keyframe every second, no B-frames
STREAM_ENCODER = {"rate_control": "CBR", "bitrate": 4000, "keyint_sec": 1, "preset": "veryfast",
                  "profile": "high", "tune": "zerolatency", "x264opts": "bframes=0"}


def find_obs(app_dir):
    """(path to obs64.exe, portable?) or (None, False). A portable copy in an "obs" folder
    next to the launcher wins, so a laptop can carry its own OBS with no install."""
    portable = os.path.join(app_dir, "obs", "bin", "64bit", "obs64.exe")
    if os.path.isfile(portable):
        return portable, True
    for p in INSTALLED:
        if os.path.isfile(p):
            return p, False
    return None, False


def config_dir(exe, portable):
    if portable:
        root = os.path.dirname(os.path.dirname(os.path.dirname(exe)))     # obs/bin/64bit/obs64.exe -> obs
        return os.path.join(root, "config", "obs-studio")
    return os.path.join(os.environ.get("APPDATA", ""), "obs-studio")


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def write_profile(cfg_dir, server, stream_key, capture_name=None):
    """Returns True on the very first setup (so the launcher can show the one-time tip)."""
    prof = os.path.join(cfg_dir, "basic", "profiles", PROFILE)
    os.makedirs(prof, exist_ok=True)
    first = not os.path.exists(os.path.join(prof, "basic.ini"))
    if first:
        with open(os.path.join(prof, "basic.ini"), "w", encoding="utf-8") as f:
            f.write(BASIC_INI.format(profile=PROFILE))
        _write_json(os.path.join(prof, "streamEncoder.json"), STREAM_ENCODER)
    _write_json(os.path.join(prof, "service.json"),
                {"type": "rtmp_custom", "settings": {"server": server, "key": stream_key,
                                                     "use_auth": False, "bwtest": False}})
    _ensure_scene(cfg_dir, capture_name)
    _skip_first_run_wizard(cfg_dir)
    return first


def _skip_first_run_wizard(cfg_dir):
    """On a laptop where OBS has never run, its setup wizard would pop up and wait for a
    click instead of streaming. Mark the first run done, only if OBS has no settings yet
    (global.ini up to OBS 30, user.ini from OBS 31): existing settings are never touched."""
    if any(os.path.exists(os.path.join(cfg_dir, n)) for n in ("global.ini", "user.ini")):
        return
    with open(os.path.join(cfg_dir, "global.ini"), "w", encoding="utf-8") as f:
        f.write(f"[General]\nFirstRun=true\n\n[Basic]\nProfile={PROFILE}\nProfileDir={PROFILE}\n"
                f"SceneCollection={COLLECTION}\nSceneCollectionFile={COLLECTION}\n")


def _ensure_scene(cfg_dir, capture_name=None):
    scenes = os.path.join(cfg_dir, "basic", "scenes")
    path = os.path.join(scenes, f"{COLLECTION}.json")
    if os.path.exists(path):
        return
    os.makedirs(scenes, exist_ok=True)
    cam, scene = str(uuid.uuid4()), str(uuid.uuid4())
    _write_json(path, {
        "name": COLLECTION, "current_scene": "Drone", "current_program_scene": "Drone",
        "scene_order": [{"name": "Drone"}],
        "sources": [
            {"id": "dshow_input", "versioned_id": "dshow_input", "name": "Capture card", "uuid": cam,
             # OBS stores a device as "name:path"; with the name alone it finds the device by name
             "settings": {"video_device_id": f"{capture_name}:"} if capture_name else {},
             "enabled": True, "flags": 0, "volume": 1.0, "mixers": 255, "muted": False},
            {"id": "scene", "versioned_id": "scene", "name": "Drone", "uuid": scene, "enabled": True,
             "flags": 0, "volume": 1.0, "mixers": 0, "muted": False,
             "settings": {"id_counter": 1, "items": [
                 {"name": "Capture card", "source_uuid": cam, "visible": True, "id": 1, "align": 5,
                  "pos": {"x": 0, "y": 0}, "scale": {"x": 1, "y": 1},
                  "bounds_type": 2, "bounds": {"x": 1920, "y": 1080}, "bounds_align": 0}]}},
        ],
    })


def is_running(name="obs64.exe"):
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH"], capture_output=True,
                             text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except OSError:
        return False
    return name.lower() in out.lower()


class ObsProcess:
    """Starts OBS with the Agrocast profile and streaming on, and stops it."""

    def __init__(self, exe, portable):
        self.exe, self.portable = exe, portable
        self.proc = None

    def args(self):
        a = [self.exe, "--profile", PROFILE, "--collection", COLLECTION, "--startstreaming",
             "--disable-shutdown-check", "--disable-updater"]
        return a + (["--portable"] if self.portable else [])

    def start(self):
        # OBS must be started from its own folder or it can't find its files
        self.proc = subprocess.Popen(self.args(), cwd=os.path.dirname(self.exe))

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

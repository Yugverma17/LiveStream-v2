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
OutputCX=1280
OutputCY=720
FPSType=0
FPSCommon=30
"""

# Low latency for live drone video: a keyframe every second, no B-frames (browsers' WebRTC
# can't use them). 720p with x264 "superfast" so ordinary laptops (e.g. a 15 W i5) keep up;
# 1080p "veryfast" overloaded one in the first real test.
STREAM_ENCODER = {"rate_control": "CBR", "bitrate": 2500, "keyint_sec": 1, "preset": "superfast",
                  "profile": "high", "tune": "zerolatency", "x264opts": "bframes=0"}
# Bumped when the settings above change, so PCs set up earlier get them too (only the
# Agrocast profile is touched, and only once per change).
PROFILE_VERSION = "2"
WEBCAM_WORDS = ("webcam", "integrated", "front", "facetime", "user facing")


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


def write_profile(cfg_dir, server, stream_key, capture_name=None, capture_id=None):
    """Returns True on the very first setup (so the launcher can show the one-time tip)."""
    prof = os.path.join(cfg_dir, "basic", "profiles", PROFILE)
    os.makedirs(prof, exist_ok=True)
    first = not os.path.exists(os.path.join(prof, "basic.ini"))
    marker = os.path.join(prof, "agrocast-profile-version.txt")
    try:
        with open(marker, encoding="utf-8") as f:
            have = f.read().strip()
    except OSError:
        have = ""
    if first or have != PROFILE_VERSION:
        with open(os.path.join(prof, "basic.ini"), "w", encoding="utf-8") as f:
            f.write(BASIC_INI.format(profile=PROFILE))
        _write_json(os.path.join(prof, "streamEncoder.json"), STREAM_ENCODER)
        with open(marker, "w", encoding="utf-8") as f:
            f.write(PROFILE_VERSION)
    _write_json(os.path.join(prof, "service.json"),
                {"type": "rtmp_custom", "settings": {"server": server, "key": stream_key,
                                                     "use_auth": False, "bwtest": False}})
    _ensure_scene(cfg_dir, capture_id or (f"{capture_name}:" if capture_name else None))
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


def looks_like_webcam(device_id):
    return any(w in (device_id or "").lower() for w in WEBCAM_WORDS)


def _ensure_scene(cfg_dir, capture_id=None):
    scenes = os.path.join(cfg_dir, "basic", "scenes")
    path = os.path.join(scenes, f"{COLLECTION}.json")
    if os.path.exists(path):
        _fix_capture_device(path, capture_id)
        return
    os.makedirs(scenes, exist_ok=True)
    cam, scene = str(uuid.uuid4()), str(uuid.uuid4())
    _write_json(path, {
        "name": COLLECTION, "current_scene": "Drone", "current_program_scene": "Drone",
        "scene_order": [{"name": "Drone"}],
        "sources": [
            {"id": "dshow_input", "versioned_id": "dshow_input", "name": "Capture card", "uuid": cam,
             # OBS stores a device as "name:path"; it needs the path to open it
             "settings": {"video_device_id": capture_id} if capture_id else {},
             "enabled": True, "flags": 0, "volume": 1.0, "mixers": 255, "muted": False},
            {"id": "scene", "versioned_id": "scene", "name": "Drone", "uuid": scene, "enabled": True,
             "flags": 0, "volume": 1.0, "mixers": 0, "muted": False,
             "settings": {"id_counter": 1, "items": [
                 {"name": "Capture card", "source_uuid": cam, "visible": True, "id": 1, "align": 5,
                  "pos": {"x": 0, "y": 0}, "scale": {"x": 1, "y": 1},
                  "bounds_type": 2, "bounds": {"x": 1920, "y": 1080}, "bounds_align": 0}]}},
        ],
    })


def _fix_capture_device(path, capture_id):
    """An existing scene with no device, a laptop webcam, or our capture card without its path
    (which OBS can't open) gets the capture card's full id. A device someone chose that isn't
    a webcam is left alone."""
    if not capture_id:
        return False
    capture_name, _, capture_path = capture_id.partition(":")
    try:
        with open(path, encoding="utf-8") as f:
            scene = json.load(f)
    except (OSError, ValueError):
        return False
    changed = False
    for src in scene.get("sources", []):
        if src.get("id") != "dshow_input" or src.get("name") != "Capture card":
            continue
        current = (src.get("settings") or {}).get("video_device_id", "")
        cur_name, _, cur_path = current.partition(":")
        if current == capture_id:
            continue
        # our device written without its (correctly escaped) path by an earlier launcher
        same_device_missing_path = cur_name == capture_name and capture_path and cur_path != capture_path
        if not current or looks_like_webcam(current) or same_device_missing_path:
            src.setdefault("settings", {})["video_device_id"] = capture_id
            changed = True
    if changed:
        _write_json(path, scene)
    return changed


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

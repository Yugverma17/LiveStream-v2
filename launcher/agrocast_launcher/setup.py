"""First-run setup on the client's drone PC, so one double-click is all it takes:

  * copy itself to %LOCALAPPDATA%\\Agrocast\\<client>-<camera>\\ and put an
    "Agrocast Live - <camera>" shortcut on the desktop (and optionally in Startup);
  * if OBS Studio isn't installed: download the official installer (a fixed version,
    SHA-256 checked), and install it silently (Windows asks one "Yes");
  * find the capture card, so OBS uses it without anyone opening its settings.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

from . import obs

OBS_VERSION = "32.2.2"
OBS_URL = (f"https://github.com/obsproject/obs-studio/releases/download/{OBS_VERSION}/"
           f"OBS-Studio-{OBS_VERSION}-Windows-x64-Installer.exe")
OBS_SHA256 = "c3a0b880adbe64dc4bcb68f93016916ab5b55ae43fd227115287bf80257d92dc"   # published by GitHub
OBS_SIZE = 159809104
CAPTURE_WORDS = ("capture", "hdmi", "usb3 video", "usb video", "cam link", "elgato", "av.io", "magewell",
                 "ezcap", "grabber", "video", "uvc")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _ps(script, timeout=60):
    """Run a PowerShell snippet, return its output ("" on any failure)."""
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


# ------------------------------------------------------------------ install + shortcuts
def install_root():
    return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Agrocast")


def install_self(cfg, exe_path=None):
    """Copy the running program to its own folder and make the shortcuts. Returns the
    installed program's path (the shortcuts point there)."""
    exe_path = exe_path or sys.executable
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in f"{cfg.client}-{cfg.camera_id}")
    folder = os.path.join(install_root(), safe)
    target = os.path.join(folder, "AgrocastLive.exe")
    os.makedirs(folder, exist_ok=True)
    if os.path.abspath(exe_path) != os.path.abspath(target):
        shutil.copyfile(exe_path, target + ".new")
        os.replace(target + ".new", target)
    make_shortcut(desktop_dir(), shortcut_name(cfg), target)
    return target


def shortcut_name(cfg):
    return f"Agrocast Live - {cfg.camera_name or cfg.camera_id}.lnk"


def desktop_dir():
    out = _ps("[Environment]::GetFolderPath('Desktop')").strip()
    return out or os.path.join(os.path.expanduser("~"), "Desktop")


def startup_dir():
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", "Startup")


def make_shortcut(folder, name, target):
    link = os.path.join(folder, name)
    _ps(f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(link)});"
        f"$s.TargetPath={_ps_quote(target)};$s.WorkingDirectory={_ps_quote(os.path.dirname(target))};$s.Save()")
    return link


def set_autostart(cfg, target, on):
    """Start streaming when Windows starts (a shortcut in the Startup folder)."""
    link = os.path.join(startup_dir(), shortcut_name(cfg))
    if on:
        make_shortcut(startup_dir(), shortcut_name(cfg), target)
    elif os.path.exists(link):
        os.remove(link)


def autostart_on(cfg):
    return os.path.exists(os.path.join(startup_dir(), shortcut_name(cfg)))


# ------------------------------------------------------------------ OBS
def download_obs(say, opener=urllib.request.urlopen, dest_dir=None):
    """The official OBS installer in a temp folder, checksum verified. Raises on any problem."""
    dest = os.path.join(dest_dir or tempfile.mkdtemp(prefix="agrocast-obs-"), os.path.basename(OBS_URL))
    h, done, last = hashlib.sha256(), 0, -1
    with opener(urllib.request.Request(OBS_URL, headers={"User-Agent": "AgrocastLauncher"}), timeout=60) as r, \
            open(dest, "wb") as f:
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            pct = done * 100 // OBS_SIZE
            if pct // 10 != last:
                last = pct // 10
                say(f"Downloading OBS Studio {OBS_VERSION}: {min(pct, 100)}%")
    if h.hexdigest() != OBS_SHA256:
        os.remove(dest)
        raise RuntimeError("the OBS download didn't match its official checksum - not installed")
    return dest


def ensure_obs(say, app_dir, download=download_obs, run_installer=None):
    """(obs64.exe, portable) - installing OBS first if it isn't there. (None, False) if that failed."""
    exe, portable = obs.find_obs(app_dir)
    if exe:
        return exe, portable
    say("OBS Studio isn't installed yet. Installing it now (about 160 MB, one time)...")
    try:
        installer = download(say)
    except Exception as e:
        say(f"Couldn't download OBS ({e}). Check the internet connection and start this again.")
        return None, False
    say("Installing OBS Studio. Windows will ask for permission: click Yes.")
    (run_installer or _run_installer_elevated)(installer)
    exe, portable = obs.find_obs(app_dir)
    if not exe:
        say("OBS didn't install (was permission refused?). Start this again to retry.")
    return exe, portable


def _run_installer_elevated(path):
    # silent install (/S) with the one administrator prompt Windows always shows for installs
    _ps(f"Start-Process -FilePath {_ps_quote(path)} -ArgumentList '/S' -Verb RunAs -Wait", timeout=1800)


# ------------------------------------------------------------------ capture card
# DirectShow (what OBS uses) opens a device by its interface path, which Windows keeps in
# the registry under the capture category; the video category tells video from audio.
CAPTURE_CLASS = r"SYSTEM\CurrentControlSet\Control\DeviceClasses\{65e8773d-8f56-11d0-a3b9-00a0c9223196}"
VIDEO_CLASS = r"SYSTEM\CurrentControlSet\Control\DeviceClasses\{6994ad05-93ef-11d0-a3cc-00a0c9223196}"


def interface_path(key_name):
    r"""'##?#USB#VID_..#{guid}' (registry) -> '\\?\usb#vid_..#{guid}\global' (DirectShow)."""
    return "\\\\?\\" + key_name[4:].lower() + "\\global"


def _instances(winreg, cls):
    out = {}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls) as root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            name = winreg.EnumKey(root, i)
            try:
                with winreg.OpenKey(root, name) as k:
                    inst = winreg.QueryValueEx(k, "DeviceInstance")[0]
                try:
                    with winreg.OpenKey(root, name + "\\#GLOBAL\\Device Parameters") as p:
                        friendly = winreg.QueryValueEx(p, "FriendlyName")[0]
                except OSError:
                    friendly = ""
            except OSError:
                continue
            out[inst.upper()] = (name, friendly)
    return out


def video_devices_with_paths(winreg=None):
    """{friendly name: DirectShow path} for video capture devices (empty if unavailable)."""
    try:
        winreg = winreg or __import__("winreg")
        capture, video = _instances(winreg, CAPTURE_CLASS), _instances(winreg, VIDEO_CLASS)
    except (ImportError, OSError):
        return {}
    return {friendly: interface_path(key) for inst, (key, friendly) in capture.items()
            if friendly and inst in video}


def obs_encode(text):
    """OBS escapes '#' and ':' inside a device's name and path (seen in OBS's own saved ids:
    '...usb#22vid_3277&pid_0034...'); without this OBS can't match the device."""
    return text.replace("#", "#22").replace(":", "#3A")


def device_id(name, paths):
    """What OBS stores for a device: 'name:path', each part escaped the way OBS does."""
    return f"{obs_encode(name)}:{obs_encode(paths.get(name, ''))}" if name else None


def capture_devices():
    out = _ps("Get-CimInstance Win32_PnPEntity | Where-Object { $_.Status -eq 'OK' -and "
              "($_.PNPClass -in 'Camera','Image' -or ($_.PNPClass -eq 'MEDIA' -and $_.Name -match "
              "'capture|hdmi|video|cam link|elgato')) } | ForEach-Object { $_.Name }")
    return [line.strip() for line in out.splitlines() if line.strip()]


def pick_capture(devices):
    """The capture card's name: one that sounds like a capture card, else the only device,
    else the first one. None if there's no video device at all."""
    if not devices:
        return None
    for word in CAPTURE_WORDS:
        for d in devices:
            if word in d.lower() and not obs.looks_like_webcam(d):
                return d
    others = [d for d in devices if not obs.looks_like_webcam(d)]
    return (others or devices)[0]

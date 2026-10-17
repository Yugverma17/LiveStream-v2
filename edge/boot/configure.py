"""Edge server configuration. Standard library only (runs before any package is installed).

  python -m edge.boot.configure boot              at every boot (agrocast-boot.service):
      ask AWS (instance metadata) for this server's public IP, render mediamtx.yml with it,
      and start one AI worker per camera on AI servers. This replaces the hand-edited
      `sed ... webrtcAdditionalHosts` step of update-servers.ps1: a new IP after a restart
      is picked up by itself.
  python -m edge.boot.configure write-config      during deploy: config JSON from central
      on stdin -> /etc/agrocast/edge.env (mode 600) and cameras.json
  python -m edge.boot.configure register-cameras  during deploy: make sure the control API
      knows every camera central has for this server (idempotent)

--root lets the tests run all of it inside a temporary folder.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "mediamtx.yml.tmpl")
IMDS = "http://169.254.169.254/latest"
SAFE_VALUE = re.compile(r"^[A-Za-z0-9_.:/,@=+\-]*$")       # nothing a shell or systemd could misread
STREAM = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
ENV_KEYS = {"client": "AGROCAST_CLIENT", "role": "AGROCAST_ROLE", "server_id": "AGROCAST_SERVER_ID",
            "central_url": "AGROCAST_CENTRAL_URL", "api_key": "AGROCAST_API_KEY",
            "publish_pass": "AGROCAST_PUBLISH_PASS"}


class Paths:
    def __init__(self, root=""):
        self.etc = os.path.join(root or "/", "etc", "agrocast")
        self.env = os.path.join(self.etc, "edge.env")
        self.cameras = os.path.join(self.etc, "cameras.json")
        self.mediamtx = os.path.join(self.etc, "mediamtx.yml")
        # the IP this server configured itself with; the control API reports it to the admin room
        self.public_ip = os.path.join(root or "/", "var", "lib", "agrocast", "public_ip")


# ------------------------------------------------------------------ files
def write_atomic(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def give_group(path, group):
    try:
        import grp
        os.chown(path, 0, grp.getgrnam(group).gr_gid)
    except (ImportError, KeyError, PermissionError):
        pass                                        # tests / Windows: nothing to do


def parse_env(text):
    env = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def read_env(paths):
    try:
        with open(paths.env, encoding="utf-8") as f:
            return parse_env(f.read())
    except FileNotFoundError:
        return {}


# ------------------------------------------------------------------ write-config
def env_text(config):
    """edge.env from central's config. Rejects anything that isn't a plain value."""
    lines = ["# Written by deploy from central. Do not edit: the next deploy overwrites it."]
    for key, name in ENV_KEYS.items():
        value = str(config.get(key, ""))
        if not value or not SAFE_VALUE.fullmatch(value):
            raise ValueError(f"config value for {key!r} is missing or unsafe")
        lines.append(f"{name}={value}")
    if config["role"] not in ("live", "ai"):
        raise ValueError("role must be live or ai")
    streams = [c["stream"] for c in config.get("cameras", [])]
    if not all(STREAM.fullmatch(s) for s in streams):
        raise ValueError("bad stream name")
    lines.append(f"AGROCAST_STREAMS={','.join(streams)}")
    lines.append("AGROCAST_DB=/var/lib/agrocast/control.db")
    return "\n".join(lines) + "\n"


def write_config(config, paths):
    text = env_text(config)                         # validate everything before writing anything
    cams = [{"stream": c["stream"], "name": str(c.get("name") or c["stream"])[:80]}
            for c in config.get("cameras", [])]
    write_atomic(paths.env, text, mode=0o600)       # holds the API key
    write_atomic(paths.cameras, json.dumps(cams, indent=1) + "\n")


# ------------------------------------------------------------------ boot
def public_ip(timeout=2.0):
    """This server's public IPv4 from the instance metadata service (IMDSv2)."""
    if os.environ.get("AGROCAST_PUBLIC_IP"):
        return os.environ["AGROCAST_PUBLIC_IP"]
    req = urllib.request.Request(f"{IMDS}/api/token", method="PUT",
                                 headers={"X-aws-ec2-metadata-token-ttl-seconds": "300"})
    token = urllib.request.urlopen(req, timeout=timeout).read().decode()
    req = urllib.request.Request(f"{IMDS}/meta-data/public-ipv4", headers={"X-aws-ec2-metadata-token": token})
    return urllib.request.urlopen(req, timeout=timeout).read().decode().strip()


def render_mediamtx(template, ip, publish_pass):
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip or ""):
        raise ValueError(f"not an IPv4 address: {ip!r}")
    if not re.fullmatch(r"[0-9a-f]{20,}", publish_pass or ""):
        raise ValueError("publish password missing or malformed")
    return template.replace("__PUBLIC_IP__", ip).replace("__PUBLISH_PASS__", publish_pass)


def worker_plan(env, running):
    """(to_start, to_stop) worker unit names: one per camera on AI servers, none on live."""
    want = set()
    if env.get("AGROCAST_ROLE") == "ai":
        want = {f"agrocast-worker@{s}.service" for s in env.get("AGROCAST_STREAMS", "").split(",") if s}
    return sorted(want), sorted(set(running) - want)


def running_workers(systemctl):
    out = subprocess.run([systemctl, "list-units", "--all", "--plain", "--no-legend", "agrocast-worker@*"],
                         capture_output=True, text=True).stdout
    return [line.split()[0] for line in out.splitlines() if line.strip()]


def boot(paths, systemctl="systemctl", template_path=TEMPLATE):
    env = read_env(paths)
    if not env:
        print("[boot] no /etc/agrocast/edge.env yet - waiting for the first deploy")
        return 0
    with open(template_path, encoding="utf-8") as f:
        template = f.read()
    ip = public_ip()
    write_atomic(paths.mediamtx, render_mediamtx(template, ip, env.get("AGROCAST_PUBLISH_PASS")), mode=0o640)
    give_group(paths.mediamtx, "agrocast")         # mediamtx runs as user agrocast, not root
    write_atomic(paths.public_ip, ip + "\n")
    print(f"[boot] mediamtx configured for public IP {ip}")
    if systemctl:
        start, stop = worker_plan(env, running_workers(systemctl))
        for unit in stop:
            subprocess.run([systemctl, "disable", "--now", unit])
        for unit in start:
            subprocess.run([systemctl, "enable", unit])
            subprocess.run([systemctl, "restart", "--no-block", unit])
        print(f"[boot] AI workers: {', '.join(start) or 'none'}")
    return 0


# ------------------------------------------------------------------ register-cameras
def register_cameras(paths, api_base="http://127.0.0.1:5000"):
    env = read_env(paths)
    with open(paths.cameras, encoding="utf-8") as f:
        cams = json.load(f)
    for cam in cams:
        body = json.dumps({"name": cam["name"], "stream": cam["stream"]}).encode()
        req = urllib.request.Request(f"{api_base}/add_camera", data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "X-Api-Key": env["AGROCAST_API_KEY"]})
        with urllib.request.urlopen(req, timeout=5) as r:
            if r.status != 200:
                raise RuntimeError(f"add_camera {cam['stream']}: HTTP {r.status}")
        print(f"[cameras] {cam['stream']} ({cam['name']}) ok")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m edge.boot.configure")
    p.add_argument("command", choices=["boot", "write-config", "register-cameras"])
    p.add_argument("--root", default="")
    p.add_argument("--systemctl", default="systemctl", help="'' to skip service changes")
    p.add_argument("--api-base", default=os.environ.get("AG_API_BASE", "http://127.0.0.1:5000"))
    a = p.parse_args(argv)
    paths = Paths(a.root)
    if a.command == "write-config":
        write_config(json.load(sys.stdin), paths)
        print("[config] edge.env and cameras.json written")
        return 0
    if a.command == "register-cameras":
        return register_cameras(paths, a.api_base)
    return boot(paths, a.systemctl)


if __name__ == "__main__":
    sys.exit(main())

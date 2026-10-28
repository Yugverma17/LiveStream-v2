"""Setting up a client's devices without copying secrets around.

  Drone PC  -> one personalised AgrocastLauncher .exe: the generic launcher with this
               device's settings appended at the end (the launcher reads them from its own
               file). Downloadable again later, from the portal or the control room.
  MK15      -> an 8-digit pairing code, valid 30 minutes and once. The MK15's setup script
               (livestreamxk.com/rc.sh) trades it for the device's settings.

A device's token isn't stored: it is made again from central's key and the device's
random nonce when a setup file or pairing needs it. Only its hash is kept for checking.
"""

import json
import os

from . import security

PAIRING_TTL_S = 30 * 60
CONFIG_MARKER = b"AGROCAST-CONFIG:"


class DeviceSetup:
    def __init__(self, registry, key, settings, agent_releases=None):
        self.registry, self.key, self.settings = registry, key, settings
        self.agent_releases = agent_releases

    def ensure_for_camera(self, client_id, camera_id, actor="automatic"):
        """Every camera has its MK15 ready (made if missing; old entries that can't be paired
        don't count). Video comes from the MK15, so no drone PC is made any more: one can still
        be added by hand in the control room, as a fallback."""
        cam = self.registry.camera(client_id, camera_id)
        if not cam:
            return []
        active = [d for d in self.registry.devices(client_id)
                  if d["camera_id"] == camera_id and not d["revoked_at"] and self.registry.device_nonce(d["id"])]
        made = []
        for kind, suffix in (("remote", "MK15"),):
            if not any(d["kind"] == kind for d in active):
                dev, _ = self.create_device(client_id, camera_id, kind, f"{cam['name']} {suffix}")
                self.registry.log(actor, "add_device", client_id, f"{kind} #{dev['id']} {camera_id} (automatic)")
                made.append(dev)
        if any(d["kind"] == "remote" for d in made) and self.agent_releases and not self.agent_releases.current():
            rel = self.agent_releases.publish(self.settings.agent_source, actor)   # the app needs something to run
            self.registry.log(actor, "publish_agent", rel["version"], "automatic, first remote")
        return made

    def ensure_all(self):
        """For every camera of every client (run at start-up; does nothing if all is set)."""
        for c in self.registry.clients():
            for cam in self.registry.cameras(c["id"]):
                self.ensure_for_camera(c["id"], cam["camera_id"])

    def create_device(self, client_id, camera_id, kind, label):
        nonce = security.new_device_nonce()
        token = security.device_token(self.key, nonce)
        device = self.registry.add_device(client_id, camera_id, kind, label, security.token_hash(token), nonce)
        return device, token

    def token_for(self, device):
        nonce = self.registry.device_nonce(device["id"])
        return security.device_token(self.key, nonce) if nonce else None

    def config_for(self, device):
        """What a remote's agent.json or a launcher needs (None if it can't be made again)."""
        token = self.token_for(device)
        if not token:
            return None
        client = self.registry.client(device["client_id"])
        cam = self.registry.camera(device["client_id"], device["camera_id"]) or {}
        return {"central_url": self.settings.public_url, "client": device["client_id"],
                "camera_id": device["camera_id"], "device_token": token,
                "client_name": client["name"] if client else device["client_id"],
                "camera_name": cam.get("name", device["camera_id"])}

    # ---------------------------------------------------------------- drone PC
    def setup_exe(self, device):
        """(file name, bytes) of this drone's personalised launcher."""
        if device["kind"] != "launcher" or device.get("revoked_at"):
            raise ValueError("not an OBS laptop device")
        cfg = self.config_for(device)
        if not cfg:
            raise ValueError("this device was made before re-downloads existed: create a new one")
        if not os.path.isfile(self.settings.launcher_exe):
            raise FileNotFoundError("the launcher program hasn't been uploaded to central yet")
        with open(self.settings.launcher_exe, "rb") as f:
            exe = f.read()
        name = f"Agrocast-Setup-{device['client_id']}-{device['camera_id']}.exe"
        return name, exe + CONFIG_MARKER + json.dumps(cfg).encode()

    # ---------------------------------------------------------------- MK15
    def pairing_code(self, device, actor):
        if device["kind"] != "remote" or device.get("revoked_at"):
            raise ValueError("not an MK15 remote device")
        if not self.registry.device_nonce(device["id"]):
            raise ValueError("this device was made before pairing codes existed: create a new one")
        code = security.new_pairing_code()
        self.registry.add_pairing(security.token_hash(code), device["id"], PAIRING_TTL_S, actor)
        return {"code": code, "valid_minutes": PAIRING_TTL_S // 60}

    def pair(self, code):
        """The remote's agent.json for a valid, unused, unexpired code; else None."""
        code = security.normalize_pairing_code(code)
        if not code:
            return None
        device_id = self.registry.use_pairing(security.token_hash(code))
        if not device_id:
            return None
        cfg = self.config_for(self.registry.device(device_id))
        self.registry.log(f"device #{device_id}", "paired", cfg["client"] if cfg else None, "MK15 set up with a code")
        return cfg

"""A small simulated world for replaying auto-follow scenarios end to end.

What is real: FramePipeline (with its FollowEngine, GlobalMotion, locator, controller) and
the Comms follow job, exactly as on the edge server. What is simulated:
  * a gimbal that turns at the commanded speed (deg/s per unit = `gain`), driven like the MK15
    bridge: it reads the latest follow command every 0.1 s, and each command reaches the server
    20-150 ms after comms sends it (HTTP, the remote's own link): pulses over-run as on hardware;
  * a camera whose picture is `latency` seconds old (the video path), cut from a textured
    panorama (or a flat thermal one) at the gimbal's angle and zoom;
  * objects moving in world angles, drawn into the picture (their brightness is what the fake
    ReID compares), detected when big enough, and given track ids by a scriptable fake tracker
    that can drop ids, swap them between two objects, and restart after a cut.

Pinhole maths in the follow code vs a linear angle mapping here: a deliberate small model
mismatch, like a real lens.
"""

import math
from dataclasses import dataclass, field
from typing import Callable, Optional

import cv2
import numpy as np

from edge.ai_worker.boxes import Box
from edge.ai_worker.comms import Comms
from edge.ai_worker.follow.geometry import fov_at_zoom
from edge.ai_worker.follow.params import CameraOptics
from edge.ai_worker.pipeline import FramePipeline
from edge.ai_worker.state import SharedState

W, H = 640, 360
FPS = 25.0
PX_PER_DEG = 12.0          # panorama resolution
PANO_AZ = (-150.0, 150.0)
PANO_EL = (-60.0, 60.0)
BRIDGE_PERIOD = 0.1


def _panorama(thermal, seed):
    rng = np.random.default_rng(seed)
    w = int((PANO_AZ[1] - PANO_AZ[0]) * PX_PER_DEG)
    h = int((PANO_EL[1] - PANO_EL[0]) * PX_PER_DEG)
    if thermal:
        # night thermal: a smooth, almost featureless background
        x = np.linspace(0, 1, w, dtype=np.float32)[None, :]
        y = np.linspace(0, 1, h, dtype=np.float32)[:, None]
        pano = 40 + 10 * x + 6 * y + rng.normal(0, 0.6, (h, w)).astype(np.float32)
    else:
        noise = rng.normal(0, 1, (h // 4, w // 4)).astype(np.float32)
        noise = cv2.resize(noise, (w, h), interpolation=cv2.INTER_CUBIC)
        fine = cv2.GaussianBlur(rng.normal(0, 1, (h, w)).astype(np.float32), (0, 0), 2)
        pano = 110 + 35 * noise + 20 * fine
    return np.clip(pano, 0, 255).astype(np.uint8)


@dataclass
class Obj:
    ident: str
    cls: int
    path: Callable[[float], tuple]          # t -> (az, el) in degrees
    size: tuple = (1.0, 2.0)                 # (w, h) in degrees
    look: int = 200                          # brightness = appearance
    visible: Callable[[float], bool] = lambda t: True
    cls_at: Optional[Callable[[float], int]] = None   # class flicker (car <-> truck)


@dataclass
class IdModel:
    """Fake ByteTrack: one id per object, new id after `drop_after` s unseen, scripted swaps."""
    drop_after: float = 0.6
    swaps: list = field(default_factory=list)          # (t, ident_a, ident_b)
    next_id: int = 1
    ids: dict = field(default_factory=dict)
    last_seen: dict = field(default_factory=dict)
    done_swaps: set = field(default_factory=set)

    def tid(self, ident, t):
        for i, (ts, a, b) in enumerate(self.swaps):
            if t >= ts and i not in self.done_swaps and a in self.ids and b in self.ids:
                self.ids[a], self.ids[b] = self.ids[b], self.ids[a]
                self.done_swaps.add(i)
        if ident not in self.ids or t - self.last_seen.get(ident, -1e9) > self.drop_after:
            self.ids[ident] = self.next_id
            self.next_id += 1
        self.last_seen[ident] = t
        return self.ids[ident]

    def reset(self):
        self.ids.clear()
        self.last_seen.clear()

    def ident_of(self, tid):
        for k, v in self.ids.items():
            if v == tid:
                return k
        return None


class FakeDetector:
    loading, current = False, "sim"

    def switch(self, name):
        pass

    def detect(self, frame, conf, classes):
        return "result"


class SimTracker:
    def __init__(self, world):
        self.world = world

    def update(self, result, class_ids, extra=()):
        return self.world.detections()

    def reset(self):
        self.world.ids.reset()


class NullWriter:
    def write(self, frame):
        pass


class World:
    def __init__(self, objects, *, optics=None, zoom=lambda t: 1.0, latency=0.8, gain=1.0,
                 thermal=False, seed=1, yaw0=0.0, pitch0=0.0, min_px=5, ids=None, slider=22.0,
                 reid=None, src_shape=(1080, 1920, 3)):
        self.objects = objects
        self.optics = optics or CameraOptics()
        self.zoom_fn = zoom
        self.latency = latency
        self.gain = gain
        self.thermal = thermal
        self.min_px = min_px
        self.ids = ids or IdModel()
        self.pano = _panorama(thermal, seed)
        self.t = 0.0
        self.yaw, self.pitch = yaw0, pitch0
        self.pose = [(0.0, yaw0, pitch0)]
        self.speed = (0.0, 0.0)
        self.next_bridge = 0.0
        self.server_cmd = {"pan": 0.0, "tilt": 0.0, "active": False, "ts": 0.0}
        self.in_transit = []                    # (arrives_at, cmd)
        self.rng = np.random.default_rng(seed)
        self.src_shape = src_shape
        self.generation = 0
        self.frames_paused = []                 # (t0, t1): no frames reach the worker
        self.view_changes = []                  # (t, optics, thermal, src_shape)
        self.log = []                           # per processed frame
        self.commands = []                      # (t, pan, tilt) at the gimbal

        self.state = SharedState(clock=lambda: self.t)
        self.state.set_settings(class_ids=tuple(range(24)), follow_speed=slider)
        self.state.set_gimbal(zoom=zoom(0.0))           # what the remote's readout reports
        self.pipe = FramePipeline(W, H, self.state, FakeDetector(), SimTracker(self), reid, NullWriter())
        self.pipe.counter.warmup = 0
        self.comms = Comms(_Api(self), self.state, W, H)
        self._frame_cache = None

    # ---------------------------------------------------------------- camera
    def _pose_at(self, t):
        for ts, yaw, pitch in reversed(self.pose):
            if ts <= t:
                return yaw, pitch
        return self.pose[0][1], self.pose[0][2]

    def _view(self, t):
        yaw, pitch = self._pose_at(t)
        z = self.zoom_fn(t)
        return yaw, pitch, fov_at_zoom(self.optics.hfov_1x, z), fov_at_zoom(self.optics.vfov_1x, z)

    def _to_px(self, az, el, view):
        yaw, pitch, hfov, vfov = view
        return (0.5 + (az - yaw) / hfov) * W, (0.5 + (el - pitch) / vfov) * H

    def render(self):
        t = self.t - self.latency
        view = self._view(t)
        yaw, pitch, hfov, vfov = view
        cx = (yaw - PANO_AZ[0]) * PX_PER_DEG
        cy = (pitch - PANO_EL[0]) * PX_PER_DEG
        patch = cv2.getRectSubPix(self.pano, (max(2, int(hfov * PX_PER_DEG)), max(2, int(vfov * PX_PER_DEG))),
                                  (cx, cy))
        frame = cv2.resize(patch, (W, H), interpolation=cv2.INTER_LINEAR)
        frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        for o in self.objects:
            if not o.visible(t):
                continue
            az, el = o.path(t)
            x, y = self._to_px(az, el, view)
            bw, bh = o.size[0] / hfov * W, o.size[1] / vfov * H
            cv2.rectangle(frame, (int(x - bw / 2), int(y - bh / 2)), (int(x + bw / 2), int(y + bh / 2)),
                          (o.look, o.look, o.look), -1)
        return frame

    def detections(self):
        t = self.t - self.latency
        view = self._view(t)
        out = []
        for o in self.objects:
            if not o.visible(t):
                continue
            az, el = o.path(t)
            x, y = self._to_px(az, el, view)
            bw, bh = o.size[0] / view[2] * W, o.size[1] / view[3] * H
            if bh < self.min_px or x < 0 or x > W or y < 0 or y > H:
                continue
            x1, y1 = max(0, int(x - bw / 2)), max(0, int(y - bh / 2))
            x2, y2 = min(W, int(x + bw / 2)), min(H, int(y + bh / 2))
            cls = o.cls_at(t) if o.cls_at else o.cls
            out.append(Box(x1, y1, x2, y2, cls, self.ids.tid(o.ident, t), 0.8))
        return out

    # ---------------------------------------------------------------- scenario controls
    def select(self, ident, with_hint=False):
        for b in self.detections():
            if self.ids.ident_of(b.tid) == ident:
                hint = {"x": b.x1 / W, "y": b.y1 / H, "w": (b.x2 - b.x1) / W, "h": (b.y2 - b.y1) / H}
                self.state.set_selection(b.tid, b.cls, hint if with_hint else None)
                return b.tid
        raise AssertionError(f"{ident} not visible to select")

    def target_error(self, ident):
        """Where the object is in the CURRENT (not delayed) view: fraction from centre."""
        o = next(o for o in self.objects if o.ident == ident)
        az, el = o.path(self.t)
        _, _, hfov, vfov = self._view(self.t)
        return (az - self.yaw) / hfov, (el - self.pitch) / vfov

    # ---------------------------------------------------------------- run
    def _bridge(self):
        while self.next_bridge <= self.t:
            while self.in_transit and self.in_transit[0][0] <= self.next_bridge:
                self.server_cmd = self.in_transit.pop(0)[1]
            c = self.server_cmd
            fresh = c.get("active") and self.next_bridge - c.get("ts", 0) <= 1.0
            self.speed = (c["pan"], c["tilt"]) if fresh else (0.0, 0.0)
            self.commands.append((self.next_bridge, *self.speed))
            self.next_bridge += BRIDGE_PERIOD

    def _apply_view_changes(self):
        for ch in list(self.view_changes):
            if self.t - self.latency >= ch[0]:
                self.view_changes.remove(ch)
                _, self.optics, thermal, self.src_shape = ch
                if thermal != self.thermal:
                    self.thermal = thermal
                    self.pano = _panorama(thermal, 7)

    def run(self, seconds, on_frame=None):
        end = self.t + seconds
        dt = 1.0 / FPS
        while self.t < end - 1e-9:
            self.t = round(self.t + dt, 6)
            # gimbal: integrate the speed it was told, comms and bridge on their own clocks
            self.yaw += self.speed[0] * self.gain * dt
            self.pitch -= self.speed[1] * self.gain * dt     # negative tilt = camera down
            self.pose.append((self.t, self.yaw, self.pitch))
            self._apply_view_changes()
            paused = any(a <= self.t < b for a, b in self.frames_paused)
            if not paused:
                frame = self.render()
                self.pipe.process(frame, self.t, generation=self.generation, src_shape=self.src_shape)
                _, _, corr, reacq, tid, _ = self.state.outputs()
                hl = self.pipe.follow.last_box if tid is not None else None
                self.log.append({"t": self.t, "tid": tid, "found": corr.get("found"),
                                 "highlight": self.ids.ident_of(hl.tid) if hl is not None else None})
                if reacq is not None and reacq != tid:
                    self.state.set_selection(reacq, self.state.selection()[1])   # the website's echo
                if on_frame:
                    on_frame(self)
            for k in range(5):              # comms loop ticks every 20 ms
                now = self.t - dt + (k + 1) * dt / 5
                if self.comms._due("follow_cmd", 0.1, now) or self.comms._follow_changed(now):
                    self.comms._push_follow(now)
            self._bridge()

    # ---------------------------------------------------------------- metrics
    def highlighted(self, since=0.0):
        return {e["highlight"] for e in self.log if e["t"] >= since and e["highlight"] is not None}

    def reversals(self, axis=0, since=0.0):
        signs = [math.copysign(1, c[1 + axis]) for c in self.commands if c[0] >= since and c[1 + axis] != 0]
        return sum(1 for a, b in zip(signs, signs[1:]) if a != b)

    def moving_between(self, t0, t1):
        return any((c[1] or c[2]) for c in self.commands if t0 <= c[0] < t1)


class _Api:
    """The control API as the comms thread sees it, writing the command the bridge reads."""

    def __init__(self, world):
        self.world = world

    def set_follow_cmd(self, pan, tilt, active, track_id, state=None):
        w = self.world
        arrive = w.t + float(w.rng.uniform(0.02, 0.15))
        if w.in_transit:
            arrive = max(arrive, w.in_transit[-1][0])            # in order
        w.in_transit.append((arrive, {"pan": pan, "tilt": tilt, "active": active, "ts": arrive,
                                      "state": state}))
        return True

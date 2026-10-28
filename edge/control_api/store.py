"""State of one edge server, in two halves.

Persistent (SQLite, survives restarts): cameras, per-camera settings, gimbal presets,
saved sessions. Every write is a transaction, so a crash mid-write can't corrupt the data
(the original rewrote one JSON file in place and silently lost everything if that failed).

Live (memory only): commands, counts, follow state, box lists, heartbeats. These only
matter for the next second or two, exactly as in the original.
"""

import json
import os
import sqlite3
import threading
import time

DEFAULT_CLASSES = {"0": "person", "56": "chair", "63": "laptop"}
SESSIONS_KEPT = 100


def default_config(with_classes=True):
    cfg = {"conf": 0.25, "model": "yolov8s.pt", "classes": dict(DEFAULT_CLASSES) if with_classes else {}}
    return cfg


SCHEMA = """
CREATE TABLE IF NOT EXISTS cameras (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, stream TEXT NOT NULL,
    ai_stream TEXT NOT NULL, added_at REAL NOT NULL, position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS configs (cam_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS presets (
    cam_id TEXT NOT NULL, preset_id TEXT NOT NULL, name TEXT NOT NULL,
    yaw REAL NOT NULL, pitch REAL NOT NULL, PRIMARY KEY (cam_id, preset_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL
);
"""


class PersistentStore:
    def __init__(self, path):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    def _tx(self):
        return _Transaction(self._db, self._lock)

    # ---------------------------------------------------------------- cameras
    def cameras(self):
        with self._lock:
            rows = self._db.execute("SELECT * FROM cameras ORDER BY position").fetchall()
        return [{"id": r["id"], "name": r["name"], "stream": r["stream"],
                 "ai_stream": r["ai_stream"], "added_at": r["added_at"]} for r in rows]

    def camera(self, cam_id):
        return next((c for c in self.cameras() if c["id"] == cam_id), None)

    def upsert_camera(self, cam_id, name, stream, ai_stream):
        with self._tx() as db:
            if db.execute("SELECT 1 FROM cameras WHERE id=?", (cam_id,)).fetchone():
                db.execute("UPDATE cameras SET name=?, ai_stream=? WHERE id=?", (name, ai_stream, cam_id))
            else:
                pos = db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM cameras").fetchone()[0]
                db.execute("INSERT INTO cameras VALUES (?,?,?,?,?,?)",
                           (cam_id, name, stream, ai_stream, time.time(), pos))
            if not db.execute("SELECT 1 FROM configs WHERE cam_id=?", (cam_id,)).fetchone():
                db.execute("INSERT INTO configs VALUES (?,?)", (cam_id, json.dumps(default_config())))
        return self.camera(cam_id)

    def rename_camera(self, cam_id, name):
        with self._tx() as db:
            n = db.execute("UPDATE cameras SET name=? WHERE id=?", (name, cam_id)).rowcount
        return self.camera(cam_id) if n else None

    def remove_camera(self, cam_id):
        with self._tx() as db:
            db.execute("DELETE FROM cameras WHERE id=?", (cam_id,))
            db.execute("DELETE FROM configs WHERE cam_id=?", (cam_id,))

    # ---------------------------------------------------------------- configs
    def config(self, cam_id):
        with self._lock:
            row = self._db.execute("SELECT data FROM configs WHERE cam_id=?", (cam_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def all_configs(self):
        with self._lock:
            rows = self._db.execute("SELECT cam_id, data FROM configs").fetchall()
        return {r["cam_id"]: json.loads(r["data"]) for r in rows}

    def update_config(self, cam_id, changes):
        """Merge `changes` into the camera's config (created with no classes if missing,
        as in the original) and return the result."""
        with self._tx() as db:
            row = db.execute("SELECT data FROM configs WHERE cam_id=?", (cam_id,)).fetchone()
            cfg = json.loads(row["data"]) if row else default_config(with_classes=False)
            cfg.update(changes)
            db.execute("INSERT OR REPLACE INTO configs VALUES (?,?)", (cam_id, json.dumps(cfg)))
        return cfg

    # ---------------------------------------------------------------- presets
    def presets(self, cam_id):
        with self._lock:
            rows = self._db.execute("SELECT * FROM presets WHERE cam_id=?", (cam_id,)).fetchall()
        return {r["preset_id"]: {"name": r["name"], "yaw": r["yaw"], "pitch": r["pitch"]} for r in rows}

    def save_preset(self, cam_id, preset_id, name, yaw, pitch):
        with self._tx() as db:
            db.execute("INSERT OR REPLACE INTO presets VALUES (?,?,?,?,?)",
                       (cam_id, preset_id, name, float(yaw), float(pitch)))

    def remove_preset(self, cam_id, preset_id):
        with self._tx() as db:
            db.execute("DELETE FROM presets WHERE cam_id=? AND preset_id=?", (cam_id, preset_id))

    # ---------------------------------------------------------------- sessions
    def sessions(self):
        """Newest first, like the original."""
        with self._lock:
            rows = self._db.execute("SELECT data FROM sessions ORDER BY seq DESC").fetchall()
        return [json.loads(r["data"]) for r in rows]

    def add_session(self, session):
        with self._tx() as db:
            db.execute("INSERT INTO sessions (data) VALUES (?)", (json.dumps(session),))
            db.execute("DELETE FROM sessions WHERE seq NOT IN "
                       "(SELECT seq FROM sessions ORDER BY seq DESC LIMIT ?)", (SESSIONS_KEPT,))

    def clear_sessions(self):
        with self._tx() as db:
            db.execute("DELETE FROM sessions")

    # ---------------------------------------------------------------- migration
    def import_legacy_json(self, path):
        """One-time import of the original API's agrocast_data.json, so existing clients
        keep their cameras, settings, presets and session history. Returns True if done."""
        if not os.path.exists(path) or self.cameras() or self.all_configs():
            return False
        with open(path) as f:
            d = json.load(f)
        with self._tx() as db:
            for pos, c in enumerate(d.get("cameras", [])):
                db.execute("INSERT OR IGNORE INTO cameras VALUES (?,?,?,?,?,?)",
                           (c["id"], c.get("name", c["id"]), c.get("stream", ""),
                            c.get("ai_stream", c.get("stream", "") + "_ai"), c.get("added_at", time.time()), pos))
            for cam_id, cfg in d.get("camera_configs", {}).items():
                db.execute("INSERT OR REPLACE INTO configs VALUES (?,?)", (cam_id, json.dumps(cfg)))
            for cam_id, presets in d.get("gimbal_presets", {}).items():
                for pid, p in presets.items():
                    db.execute("INSERT OR REPLACE INTO presets VALUES (?,?,?,?,?)",
                               (cam_id, pid, p.get("name", "Preset"), p.get("yaw", 0), p.get("pitch", 0)))
            for s in reversed(d.get("sessions", [])[:SESSIONS_KEPT]):   # stored newest-first
                db.execute("INSERT INTO sessions (data) VALUES (?)", (json.dumps(s),))
        return True


class _Transaction:
    def __init__(self, db, lock):
        self.db, self.lock = db, lock

    def __enter__(self):
        self.lock.acquire()
        self.db.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, *_):
        try:
            self.db.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.lock.release()
        return False


class LiveState:
    """In-memory state. One lock; every method is short."""

    def __init__(self):
        self.lock = threading.RLock()
        self.counts = {}                 # cam -> {cls: {label, in_frame, total, unique}}
        self.gimbal_cmds = {}            # cam -> {pan, tilt, zoom, ts}
        self.one_shot = {                # cam -> value; popped when the remote reads them
            "center": {}, "focus": {}, "zoom_target": {}, "attitude_target": {}, "save_preset_request": {},
            "measure_temp": {}, "image_type": {},
        }
        self.temps = {}                  # cam -> latest "measure here" answer from the remote
        self.gimbal_status = {}          # cam -> {yaw, pitch, zoom, ts}
        self.follow_targets = {}         # cam -> {track_id, class_id, ts}
        self.follow_cmds = {}            # cam -> {pan, tilt, active, ts}
        self.detections = {}             # cam -> {boxes, w, h, ts}
        self.reset_flags = set()         # cams whose worker must reset its counts
        self.session = {"active": False, "start": 0}
        self.worker_heartbeats = {}      # cam -> {ts, ...info}
        self.remote_seen = {}            # cam -> ts of the remote's last command poll
        # Long-poll (GET /get_gimbal_cmd?wait=..): a counter per camera, bumped by anything the
        # remote must hear about at once (command, one-shot, follow), the counter the remote saw
        # at its last poll, and the waiting polls to wake.
        self.cmd_version = {}
        self.remote_version = {}
        self._waiters = {}               # cam -> set of callables (thread-safe wake-ups)
        self.applied = {}                # cam -> when the remote applied the latest command

    def pop_one_shot(self, kind, cam, default=None):
        with self.lock:
            return self.one_shot[kind].pop(cam, default)

    def set_one_shot(self, kind, cam, value):
        with self.lock:
            self.one_shot[kind][cam] = value
        self.changed(cam)

    # ---------------------------------------------------------------- long-poll
    def changed(self, cam):
        """Something new for this camera's remote: answer its waiting poll now."""
        with self.lock:
            self.cmd_version[cam] = self.cmd_version.get(cam, 0) + 1
            waiters = list(self._waiters.get(cam, ()))
        for wake in waiters:
            try:
                wake()
            except Exception:                # a poll that just ended (its loop closed)
                pass

    def pending(self, cam):
        """True if something changed since the remote's last poll (or it never polled)."""
        with self.lock:
            return self.remote_version.get(cam) != self.cmd_version.get(cam, 0)

    def add_waiter(self, cam, wake):
        with self.lock:
            self._waiters.setdefault(cam, set()).add(wake)

    def remove_waiter(self, cam, wake):
        with self.lock:
            self._waiters.get(cam, set()).discard(wake)

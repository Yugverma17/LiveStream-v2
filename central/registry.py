"""Central's own records: clients, their servers and cameras, devices, agent releases,
admins and the audit log. SQLite, every write a transaction.

No secret is stored in the clear: passwords are scrypt hashes, device tokens are SHA-256
hashes, and edge API keys live in Parameter Store (see cloud.Secrets).
"""

import os
import re
import sqlite3
import threading
import time

PLANS = ("live", "ai")
DEVICE_KINDS = ("remote", "launcher")
VIDEO_SOURCES = ("laptop", "remote")      # who sends a camera's video: the OBS laptop or its MK15
CLIENT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}$")
NAME_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
INSTANCE_ID = re.compile(r"^i-[0-9a-f]{8,17}$")
ADMIN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{1,39}$")     # typed into the sign-in box as is
CLIENT_COLUMNS = ("SELECT id, name, plan, cameras, auto_stop_minutes, created_at, edge_version, agent_version, "
                  "portal_password_hash IS NOT NULL AS has_portal_password ")

SCHEMA = """
CREATE TABLE IF NOT EXISTS admins (
    username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS clients (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, plan TEXT NOT NULL, cameras INTEGER NOT NULL,
    portal_password_hash TEXT, auto_stop_minutes INTEGER, created_at REAL NOT NULL,
    edge_version TEXT, agent_version TEXT           -- this client's own code version, NULL = shared
);
CREATE TABLE IF NOT EXISTS servers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL REFERENCES clients(id),
    instance_id TEXT NOT NULL UNIQUE, role TEXT NOT NULL, instance_type TEXT,
    last_state TEXT, last_ip TEXT, last_seen REAL, deployed_version TEXT, deployed_at REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cameras (
    client_id TEXT NOT NULL REFERENCES clients(id), camera_id TEXT NOT NULL,
    name TEXT NOT NULL, stream TEXT NOT NULL,
    server_id INTEGER NOT NULL REFERENCES servers(id),
    video_source TEXT NOT NULL DEFAULT 'laptop',
    PRIMARY KEY (client_id, camera_id)
);
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL REFERENCES clients(id), camera_id TEXT NOT NULL,
    kind TEXT NOT NULL, label TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL, last_seen REAL, revoked_at REAL,
    nonce TEXT          -- lets central make the same token again for a re-download
);
CREATE TABLE IF NOT EXISTS pairings (
    code_hash TEXT PRIMARY KEY, device_id INTEGER NOT NULL REFERENCES devices(id),
    created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL, created_by TEXT
);
CREATE TABLE IF NOT EXISTS device_logs (       -- what each MK15 reports about itself (last lines only)
    id INTEGER PRIMARY KEY AUTOINCREMENT, device_id INTEGER NOT NULL, ts REAL NOT NULL, line TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS device_logs_by_device ON device_logs (device_id, id);
CREATE TABLE IF NOT EXISTS releases (
    component TEXT NOT NULL, version TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
    created_at REAL NOT NULL, created_by TEXT, is_current INTEGER NOT NULL DEFAULT 0,
    client_id TEXT, based_on TEXT, note TEXT,        -- client_id set = made for that client only
    PRIMARY KEY (component, version)
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, target TEXT, actor TEXT NOT NULL,
    state TEXT NOT NULL, log TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, target TEXT, detail TEXT
);
"""


class Registry:
    def __init__(self, path, clock=time.time):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.clock = clock
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self._add_missing_columns()
        # a restart interrupts whatever was running; say so instead of showing "running" forever
        self._db.execute("UPDATE jobs SET state='interrupted', finished_at=? WHERE state IN ('queued','running')",
                         (self.clock(),))

    def _add_missing_columns(self):
        """Databases made by an older version get the new columns (data is kept)."""
        wanted = {"clients": ["edge_version TEXT", "agent_version TEXT", "auto_stop_minutes INTEGER"],
                  "servers": ["deployed_version TEXT", "deployed_at REAL", "usual_type TEXT"],
                  "releases": ["client_id TEXT", "based_on TEXT", "note TEXT"],
                  "devices": ["nonce TEXT"],
                  "cameras": ["video_source TEXT NOT NULL DEFAULT 'laptop'"]}
        for table, cols in wanted.items():
            have = {r[1] for r in self._db.execute(f"PRAGMA table_info({table})")}
            for col in cols:
                if col.split()[0] not in have:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")

    def _tx(self):
        return _Transaction(self._db, self._lock)

    def _all(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        rows = self._all(sql, args)
        return rows[0] if rows else None

    # ---------------------------------------------------------------- admins
    def add_admin(self, username, password_hash):
        """Add an admin, or give an existing one a new password (keeps when they were added)."""
        with self._tx() as db:
            if not db.execute("UPDATE admins SET password_hash=? WHERE username=?",
                              (password_hash, username)).rowcount:
                db.execute("INSERT INTO admins VALUES (?,?,?)", (username, password_hash, self.clock()))

    def admins(self):
        return self._all("SELECT username, created_at FROM admins ORDER BY username")

    def remove_admin(self, username):
        """Remove an admin; the last one never goes, or nobody could sign in to the control room."""
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM admins WHERE username=?", (username,)).fetchone():
                raise KeyError(username)
            if db.execute("SELECT COUNT(*) FROM admins").fetchone()[0] <= 1:
                raise ValueError("the last admin can't be removed")
            db.execute("DELETE FROM admins WHERE username=?", (username,))

    def admin_password_hash(self, username):
        row = self._one("SELECT password_hash FROM admins WHERE username=?", (username,))
        return row["password_hash"] if row else None

    # ---------------------------------------------------------------- clients
    def create_client(self, client_id, name, plan, cameras):
        if not CLIENT_ID.fullmatch(client_id or ""):
            raise ValueError("client id: 2-31 lowercase letters, digits or '-'")
        if plan not in PLANS:
            raise ValueError(f"plan must be one of {PLANS}")
        cameras = int(cameras)
        if not 1 <= cameras <= 50:
            raise ValueError("cameras must be 1-50")
        with self._tx() as db:
            db.execute("INSERT INTO clients (id, name, plan, cameras, created_at) VALUES (?,?,?,?,?)",
                       (client_id, (name or client_id).strip()[:80], plan, cameras, self.clock()))
        return self.client(client_id)

    def client(self, client_id):
        return self._one(CLIENT_COLUMNS + "FROM clients WHERE id=?", (client_id,))

    def clients(self):
        return self._all(CLIENT_COLUMNS + "FROM clients ORDER BY id")

    def set_auto_stop(self, client_id, minutes):
        if minutes is not None and not 5 <= int(minutes) <= 24 * 60:
            raise ValueError("auto-stop: 5 to 1440 minutes, or off")
        with self._tx() as db:
            if not db.execute("UPDATE clients SET auto_stop_minutes=? WHERE id=?",
                              (None if minutes is None else int(minutes), client_id)).rowcount:
                raise KeyError(client_id)

    def set_portal_password(self, client_id, password_hash):
        with self._tx() as db:
            if not db.execute("UPDATE clients SET portal_password_hash=? WHERE id=?",
                              (password_hash, client_id)).rowcount:
                raise KeyError(client_id)

    def portal_password_hash(self, client_id):
        row = self._one("SELECT portal_password_hash FROM clients WHERE id=?", (client_id,))
        return row["portal_password_hash"] if row else None

    # ---------------------------------------------------------------- servers
    def add_server(self, client_id, instance_id, role, instance_type=None):
        if not INSTANCE_ID.fullmatch(instance_id or ""):
            raise ValueError("instance id looks like i-0123456789abcdef0")
        if role not in PLANS:
            raise ValueError(f"role must be one of {PLANS}")
        with self._tx() as db:
            cur = db.execute("INSERT INTO servers (client_id, instance_id, role, instance_type, created_at) "
                             "VALUES (?,?,?,?,?)", (client_id, instance_id, role, instance_type, self.clock()))
            server_id = cur.lastrowid
        return self.server(server_id)

    def server(self, server_id):
        return self._one("SELECT * FROM servers WHERE id=?", (server_id,))

    def servers(self, client_id=None):
        if client_id is None:
            return self._all("SELECT * FROM servers ORDER BY id")
        return self._all("SELECT * FROM servers WHERE client_id=? ORDER BY id", (client_id,))

    def record_seen(self, instance_id, state, ip, instance_type=None):
        """Remember the last state and IP AWS reported, for when AWS can't be reached."""
        with self._tx() as db:
            db.execute("UPDATE servers SET last_state=?, last_ip=?, last_seen=?, "
                       "instance_type=COALESCE(?, instance_type) WHERE instance_id=?",
                       (state, ip, self.clock(), instance_type, instance_id))

    def record_size(self, server_id, instance_type, usual_type):
        """The size a server was just switched to, and the size it normally runs at."""
        with self._tx() as db:
            db.execute("UPDATE servers SET instance_type=?, usual_type=? WHERE id=?",
                       (instance_type, usual_type, server_id))

    def record_deployed(self, server_id, version):
        with self._tx() as db:
            db.execute("UPDATE servers SET deployed_version=?, deployed_at=? WHERE id=?",
                       (version, self.clock(), server_id))

    def server_by_instance(self, instance_id):
        return self._one("SELECT * FROM servers WHERE instance_id=?", (instance_id,))

    # ---------------------------------------------------------------- cameras
    def add_camera(self, client_id, camera_id, name, stream, server_id):
        if not NAME_ID.fullmatch(camera_id or "") or not NAME_ID.fullmatch(stream or ""):
            raise ValueError("camera id and stream: letters, digits, '_' or '-'")
        server = self.server(server_id)
        if not server or server["client_id"] != client_id:
            raise ValueError("that server does not belong to this client")
        with self._tx() as db:
            # a new drone sends its video from its MK15 (no laptop); a drone already set up keeps
            # its setting (the control room can still switch one back to the laptop)
            db.execute("INSERT INTO cameras (client_id, camera_id, name, stream, server_id, video_source) "
                       "VALUES (?,?,?,?,?,'remote') "
                       "ON CONFLICT (client_id, camera_id) DO UPDATE SET name=excluded.name, "
                       "stream=excluded.stream, server_id=excluded.server_id",
                       (client_id, camera_id, (name or camera_id).strip()[:80], stream, server_id))
            # the client's camera number (shown in the control room, used for sizing) never
            # stays below the cameras it really has
            db.execute("UPDATE clients SET cameras = MAX(cameras, (SELECT COUNT(*) FROM cameras WHERE client_id=?)) "
                       "WHERE id=?", (client_id, client_id))
        return self.camera(client_id, camera_id)

    def camera(self, client_id, camera_id):
        return self._one("SELECT * FROM cameras WHERE client_id=? AND camera_id=?", (client_id, camera_id))

    def cameras(self, client_id):
        return self._all("SELECT * FROM cameras WHERE client_id=? ORDER BY camera_id", (client_id,))

    def set_video_source(self, client_id, camera_id, source):
        """Laptop (OBS) or MK15 remote: only that one is given the address to send video to."""
        if source not in VIDEO_SOURCES:
            raise ValueError(f"video source must be one of {VIDEO_SOURCES}")
        if not self.camera(client_id, camera_id):
            raise ValueError("no such camera")
        with self._tx() as db:
            db.execute("UPDATE cameras SET video_source=? WHERE client_id=? AND camera_id=?",
                       (source, client_id, camera_id))
        return self.camera(client_id, camera_id)

    # ---------------------------------------------------------------- devices
    def add_device(self, client_id, camera_id, kind, label, token_hash, nonce=None):
        if kind not in DEVICE_KINDS:
            raise ValueError(f"kind must be one of {DEVICE_KINDS}")
        if not self.camera(client_id, camera_id):
            raise ValueError("add the camera first")
        with self._tx() as db:
            cur = db.execute("INSERT INTO devices (client_id, camera_id, kind, label, token_hash, created_at, nonce) "
                             "VALUES (?,?,?,?,?,?,?)",
                             (client_id, camera_id, kind, (label or kind).strip()[:80], token_hash, self.clock(), nonce))
            device_id = cur.lastrowid
        return self.device(device_id)

    def device_nonce(self, device_id):
        row = self._one("SELECT nonce FROM devices WHERE id=? AND revoked_at IS NULL", (device_id,))
        return row["nonce"] if row else None

    # ---------------------------------------------------------------- pairing codes (MK15 setup)
    def add_pairing(self, code_hash, device_id, ttl_s, created_by):
        now = self.clock()
        with self._tx() as db:
            db.execute("INSERT INTO pairings VALUES (?,?,?,?,?,?)",
                       (code_hash, device_id, now, now + ttl_s, None, created_by))

    def use_pairing(self, code_hash):
        """The device id for a valid code, and marks it used; None if unknown, used or expired."""
        now = self.clock()
        with self._tx() as db:
            row = db.execute("SELECT p.device_id FROM pairings p JOIN devices d ON d.id = p.device_id "
                             "WHERE p.code_hash=? AND p.used_at IS NULL AND p.expires_at > ? "
                             "AND d.revoked_at IS NULL", (code_hash, now)).fetchone()
            if not row:
                return None
            db.execute("UPDATE pairings SET used_at=? WHERE code_hash=?", (now, code_hash))
            return row[0]

    def device(self, device_id):
        return self._one("SELECT id, client_id, camera_id, kind, label, created_at, last_seen, revoked_at "
                         "FROM devices WHERE id=?", (device_id,))

    def devices(self, client_id):
        return self._all("SELECT id, client_id, camera_id, kind, label, created_at, last_seen, revoked_at "
                         "FROM devices WHERE client_id=? ORDER BY id", (client_id,))

    def device_by_token(self, token_hash):
        """The active device with this token, or None (unknown or revoked)."""
        return self._one("SELECT id, client_id, camera_id, kind, label FROM devices "
                         "WHERE token_hash=? AND revoked_at IS NULL", (token_hash,))

    def touch_device(self, device_id):
        with self._tx() as db:
            db.execute("UPDATE devices SET last_seen=? WHERE id=?", (self.clock(), device_id))

    # ---------------------------------------------------------------- device logs (MK15 diagnostics)
    def add_device_log(self, device_id, lines, keep=500):
        now = self.clock()
        with self._tx() as db:
            db.executemany("INSERT INTO device_logs (device_id, ts, line) VALUES (?,?,?)",
                           [(device_id, now, str(line)[:500]) for line in lines])
            db.execute("DELETE FROM device_logs WHERE device_id=? AND id <= "
                       "(SELECT id FROM device_logs WHERE device_id=? ORDER BY id DESC LIMIT 1 OFFSET ?)",
                       (device_id, device_id, keep))

    def device_log(self, device_id, limit=300):
        rows = self._all("SELECT ts, line FROM device_logs WHERE device_id=? ORDER BY id DESC LIMIT ?",
                         (device_id, int(limit)))
        return list(reversed(rows))

    def delete_client(self, client_id):
        """Remove a client and everything under it, in one transaction. The audit log is kept.
        Returns the client-only code versions removed, so their package files can go too."""
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM clients WHERE id=?", (client_id,)).fetchone():
                raise KeyError(client_id)
            own = [dict(r) for r in db.execute("SELECT component, version FROM releases WHERE client_id=?",
                                               (client_id,)).fetchall()]
            db.execute("DELETE FROM pairings WHERE device_id IN (SELECT id FROM devices WHERE client_id=?)",
                       (client_id,))
            db.execute("DELETE FROM device_logs WHERE device_id IN (SELECT id FROM devices WHERE client_id=?)",
                       (client_id,))
            for table in ("devices", "cameras", "servers"):
                db.execute(f"DELETE FROM {table} WHERE client_id=?", (client_id,))
            db.execute("DELETE FROM releases WHERE client_id=?", (client_id,))
            db.execute("DELETE FROM clients WHERE id=?", (client_id,))
        return own

    def revoke_device(self, device_id):
        with self._tx() as db:
            if not db.execute("UPDATE devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                              (self.clock(), device_id)).rowcount:
                raise KeyError(device_id)

    # ---------------------------------------------------------------- releases
    def add_release(self, component, version, sha256, size, created_by, client_id=None, based_on=None, note=None):
        with self._tx() as db:
            db.execute("INSERT OR IGNORE INTO releases (component, version, sha256, size, created_at, created_by, "
                       "client_id, based_on, note) VALUES (?,?,?,?,?,?,?,?,?)",
                       (component, version, sha256, size, self.clock(), created_by, client_id, based_on, note))

    def set_current_release(self, component, version):
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM releases WHERE component=? AND version=?",
                              (component, version)).fetchone():
                raise KeyError(version)
            db.execute("UPDATE releases SET is_current=0 WHERE component=?", (component,))
            db.execute("UPDATE releases SET is_current=1 WHERE component=? AND version=?", (component, version))

    def current_release(self, component):
        return self._one("SELECT * FROM releases WHERE component=? AND is_current=1", (component,))

    def releases(self, component):
        return self._all("SELECT * FROM releases WHERE component=? ORDER BY created_at DESC", (component,))

    def releases_for(self, component, client_id):
        """The shared versions plus the ones made for this client (never another client's)."""
        return self._all("SELECT * FROM releases WHERE component=? AND (client_id IS NULL OR client_id=?) "
                         "ORDER BY created_at DESC", (component, client_id))

    def set_client_version(self, client_id, component, version):
        """Pin a client to its own code version (None = follow the shared current one)."""
        col = {"edge": "edge_version", "gimbal_agent": "agent_version"}[component]
        with self._tx() as db:
            if version is not None:
                row = db.execute("SELECT client_id FROM releases WHERE component=? AND version=?",
                                 (component, version)).fetchone()
                if not row:
                    raise KeyError(version)
                if row[0] not in (None, client_id):
                    raise ValueError("that version was made for another client")
            if not db.execute(f"UPDATE clients SET {col}=? WHERE id=?", (version, client_id)).rowcount:
                raise KeyError(client_id)

    # ---------------------------------------------------------------- jobs
    def add_job(self, kind, target, actor):
        with self._tx() as db:
            return db.execute("INSERT INTO jobs (kind, target, actor, state, created_at) VALUES (?,?,?,?,?)",
                              (kind, target, actor, "queued", self.clock())).lastrowid

    def job_state(self, job_id, state):
        with self._tx() as db:
            db.execute("UPDATE jobs SET state=?, finished_at=CASE WHEN ? IN ('succeeded','failed') "
                       "THEN ? ELSE finished_at END WHERE id=?", (state, state, self.clock(), job_id))

    def job_log(self, job_id, line):
        with self._tx() as db:
            db.execute("UPDATE jobs SET log = substr(log || ? || char(10), -20000) WHERE id=?", (line, job_id))

    def job(self, job_id):
        return self._one("SELECT * FROM jobs WHERE id=?", (job_id,))

    def jobs(self, limit=50):
        return self._all("SELECT id, kind, target, actor, state, created_at, finished_at FROM jobs "
                         "ORDER BY id DESC LIMIT ?", (int(limit),))

    # ---------------------------------------------------------------- audit
    def log(self, actor, action, target=None, detail=None):
        with self._tx() as db:
            db.execute("INSERT INTO audit (ts, actor, action, target, detail) VALUES (?,?,?,?,?)",
                       (self.clock(), actor, action, target, detail))

    def audit(self, limit=100):
        return self._all("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (int(limit),))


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

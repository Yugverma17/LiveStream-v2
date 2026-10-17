"""Versioned code packages, published by the admin with one click:

  gimbal_agent   rc/gimbal_agent -> the MK15 remotes (they pull it themselves)
  edge           edge/           -> the client servers (central pushes it with "Deploy")

The version is a hash of the code itself, so publishing unchanged code gives the same
version and nothing updates for nothing. Packages are built byte-for-byte reproducibly
(fixed timestamps, owners and order), so the SHA-256 always matches the file. Old
versions are kept, so a rollback is one click too.
"""

import gzip
import hashlib
import io
import os
import re
import tarfile

COMPONENT = "gimbal_agent"
VERSION_RE = re.compile(r"^[0-9a-f]{12}$")
SKIP_DIRS = {"__pycache__", ".pytest_cache"}
SKIP_FILES = {"VERSION"}
TEXT_SUFFIXES = (".py", ".sh", ".txt", ".tmpl", ".service", ".md", ".json", ".yml", ".yaml", ".ini", ".cfg")
MAX_EDIT_BYTES = 500_000


def is_text(rel):
    return rel.endswith(TEXT_SUFFIXES)


def _source_files(source_dir):
    out = []
    for root, dirs, files in os.walk(source_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if name in SKIP_FILES or name.endswith((".pyc", ".pyo")):
                continue
            path = os.path.join(root, name)
            rel = os.path.relpath(path, source_dir).replace(os.sep, "/")
            with open(path, "rb") as f:
                data = f.read()
            out.append((rel, data.replace(b"\r\n", b"\n")))     # same bytes from Windows or Linux
    return sorted(out)


def build_package(source_dir, top=COMPONENT, marker="__main__.py"):
    """(tar.gz bytes, version) for the code in `source_dir`, packed under `top/`."""
    files = _source_files(source_dir)
    if not any(rel == marker for rel, _ in files):
        raise ValueError(f"{source_dir} doesn't look like {top} (no {marker})")
    return pack(files, top)


def pack(files, top):
    """(tar.gz bytes, version) from [(relative path, bytes)], reproducibly."""
    files = sorted(files)
    h = hashlib.sha256()
    for rel, data in files:
        h.update(rel.encode() + b"\0" + data + b"\0")
    version = h.hexdigest()[:12]

    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for rel, data in files + [("VERSION", version.encode() + b"\n")]:
                info = tarfile.TarInfo(f"{top}/{rel}")
                info.size, info.mtime = len(data), 0
                info.mode = 0o755 if rel.endswith(".sh") else 0o644
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue(), version


class ReleaseStore:
    def __init__(self, registry, releases_dir, component, top, marker):
        self.registry = registry
        self.dir = releases_dir
        self.component, self.top, self.marker = component, top, marker

    def _path(self, version):
        return os.path.join(self.dir, f"{self.component}-{version}.tar.gz")

    def publish(self, source_dir, actor):
        data, version = build_package(source_dir, self.top, self.marker)
        path = self._path(version)
        if not os.path.exists(path):
            os.makedirs(self.dir, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)                    # a half-written package is never served
        self.registry.add_release(self.component, version, hashlib.sha256(data).hexdigest(), len(data), actor)
        self.registry.set_current_release(self.component, version)
        return self.registry.current_release(self.component)

    def set_current(self, version):
        if not self.package_path(version):
            raise KeyError(version)
        self.registry.set_current_release(self.component, version)

    def current(self):
        rel = self.registry.current_release(self.component)
        return rel if rel and os.path.exists(self._path(rel["version"])) else None

    def release(self, version):
        return next((r for r in self.registry.releases(self.component) if r["version"] == version), None)

    def package_path(self, version):
        if not VERSION_RE.fullmatch(version or ""):
            return None
        path = self._path(version)
        return path if self.release(version) and os.path.exists(path) else None

    def list(self):
        return self.registry.releases(self.component)

    # ---------------------------------------------------------------- browsing and editing code
    def read_files(self, version):
        """[(relative path, bytes)] inside a version (without its VERSION stamp)."""
        path = self.package_path(version)
        if not path:
            raise KeyError(f"version {version}")
        out = []
        with tarfile.open(path, mode="r:gz") as tar:
            for m in tar.getmembers():
                rel = m.name.split("/", 1)[1] if "/" in m.name else m.name
                if m.isfile() and rel != "VERSION":
                    out.append((rel, tar.extractfile(m).read()))
        return sorted(out)

    def file_list(self, version):
        return [{"path": rel, "size": len(data), "editable": is_text(rel)} for rel, data in self.read_files(version)]

    def read_file(self, version, rel):
        for name, data in self.read_files(version):
            if name == rel:
                if not is_text(rel):
                    raise ValueError("only text files can be opened here")
                return data.decode("utf-8")
        raise KeyError(rel)

    def publish_edit(self, base_version, changes, actor, client_id, note=""):
        """A new version = base_version with some files changed, made for ONE client. The shared
        version and other clients are not affected. Python files must compile, so a typo is
        caught here instead of on the server."""
        files = dict(self.read_files(base_version))
        if not changes:
            raise ValueError("nothing changed")
        for rel, text in changes.items():
            if rel not in files:
                raise ValueError(f"{rel} is not in version {base_version}")
            if not is_text(rel):
                raise ValueError(f"{rel} can't be edited here")
            if len(text) > MAX_EDIT_BYTES:
                raise ValueError(f"{rel} is too large")
            data = text.replace("\r\n", "\n").encode("utf-8")
            if rel.endswith(".py"):
                try:
                    compile(data, rel, "exec")
                except SyntaxError as e:
                    raise ValueError(f"{rel} line {e.lineno}: {e.msg}") from e
            files[rel] = data
        data, version = pack(list(files.items()), self.top)
        if version == base_version:
            raise ValueError("nothing changed")
        path = self._path(version)
        if not os.path.exists(path):
            os.makedirs(self.dir, exist_ok=True)
            with open(path + ".tmp", "wb") as f:
                f.write(data)
            os.replace(path + ".tmp", path)
        self.registry.add_release(self.component, version, hashlib.sha256(data).hexdigest(), len(data), actor,
                                  client_id=client_id, based_on=base_version,
                                  note=(note or "edited: " + ", ".join(sorted(changes)))[:300])
        return self.release(version)

    def version_for(self, client):
        """The version a client's servers/remotes should run: its own if pinned, else the shared one."""
        pinned = client.get("edge_version" if self.component == "edge" else "agent_version")
        if pinned and self.package_path(pinned):
            return self.release(pinned)
        return self.current()


def AgentReleases(registry, releases_dir):
    return ReleaseStore(registry, releases_dir, "gimbal_agent", "gimbal_agent", "__main__.py")


def EdgeReleases(registry, releases_dir):
    return ReleaseStore(registry, releases_dir, "edge", "edge", "control_api/app.py")

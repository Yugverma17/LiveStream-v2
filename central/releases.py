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


def AgentReleases(registry, releases_dir):
    return ReleaseStore(registry, releases_dir, "gimbal_agent", "gimbal_agent", "__main__.py")


def EdgeReleases(registry, releases_dir):
    return ReleaseStore(registry, releases_dir, "edge", "edge", "control_api/app.py")

"""Versioned packages of the gimbal agent, published by the admin with one click.

The version is a hash of the code itself, so publishing unchanged code gives the same
version and no remote updates for nothing. Packages are built byte-for-byte
reproducibly (fixed timestamps, owners and order), so the SHA-256 in the manifest
always matches the file. Old versions are kept, so a rollback is one click too.
"""

import gzip
import hashlib
import io
import os
import re
import tarfile

COMPONENT = "gimbal_agent"
VERSION_RE = re.compile(r"^[0-9a-f]{12}$")
SKIP_DIRS = {"__pycache__"}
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


def build_package(source_dir):
    """(tar.gz bytes, version) for the agent in `source_dir`."""
    files = _source_files(source_dir)
    if not any(rel == "__main__.py" for rel, _ in files):
        raise ValueError(f"{source_dir} doesn't look like the gimbal agent")
    h = hashlib.sha256()
    for rel, data in files:
        h.update(rel.encode() + b"\0" + data + b"\0")
    version = h.hexdigest()[:12]

    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for rel, data in files + [("VERSION", version.encode() + b"\n")]:
                info = tarfile.TarInfo(f"{COMPONENT}/{rel}")
                info.size, info.mtime, info.mode = len(data), 0, 0o644
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue(), version


class AgentReleases:
    def __init__(self, registry, releases_dir):
        self.registry = registry
        self.dir = releases_dir

    def _path(self, version):
        return os.path.join(self.dir, f"{COMPONENT}-{version}.tar.gz")

    def publish(self, source_dir, actor):
        data, version = build_package(source_dir)
        path = self._path(version)
        if not os.path.exists(path):
            os.makedirs(self.dir, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)                    # a half-written package is never served
        self.registry.add_release(COMPONENT, version, hashlib.sha256(data).hexdigest(), len(data), actor)
        self.registry.set_current_release(COMPONENT, version)
        return self.registry.current_release(COMPONENT)

    def set_current(self, version):
        if not self.package_path(version):
            raise KeyError(version)
        self.registry.set_current_release(COMPONENT, version)

    def current(self):
        rel = self.registry.current_release(COMPONENT)
        return rel if rel and os.path.exists(self._path(rel["version"])) else None

    def package_path(self, version):
        if not VERSION_RE.match(version or ""):
            return None
        known = any(r["version"] == version for r in self.registry.releases(COMPONENT))
        path = self._path(version)
        return path if known and os.path.exists(path) else None

    def list(self):
        return self.registry.releases(COMPONENT)

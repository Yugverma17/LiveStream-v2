"""What an edge server's deploy script downloads. Both links are signed by central for
one server and one version and expire in 15 minutes."""

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from ..deps import error

NO_CACHE = {"Cache-Control": "no-store"}


def build(ops, edge_releases):
    r = APIRouter(prefix="/api/edge")

    @r.get("/config")
    def config(t: str = ""):
        cfg = ops.edge_config(t)
        if not cfg:
            error(403, "link expired or invalid")
        return JSONResponse(cfg, headers=NO_CACHE)

    @r.get("/bundle/{version}.tar.gz")
    def bundle(version: str, t: str = ""):
        if not ops.bundle_allowed(t, version):
            error(403, "link expired or invalid")
        path = edge_releases.package_path(version)
        if not path:
            error(404, "unknown version")
        return FileResponse(path, media_type="application/gzip")

    return r

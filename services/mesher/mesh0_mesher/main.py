"""mesh0 meshing service - FastAPI application."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.responses import FileResponse

from . import __version__
from .config import settings
from .routers import account, events, meshes, projects

app = FastAPI(title="mesh0 mesher", version=__version__, description="Geometry processing and FE meshing service (gmsh / OpenCASCADE)")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
                   allow_methods=["*"], allow_headers=["*"])
app.add_middleware(GZipMiddleware, minimum_size=2048)
app.include_router(projects.router)
app.include_router(meshes.router)
app.include_router(account.router)
app.include_router(events.router)


@app.get("/api/health")
def health() -> dict:
    import gmsh

    return {"status": "ok", "service": "mesh0-mesher", "version": __version__, "gmsh": gmsh.__version__,
            "cpus": os.cpu_count(), "max_threads": settings.max_threads}


# Serve the built web app when present (single-container deployment)
_dist = Path(os.environ.get("MESH0_WEB_DIST", Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"))
if _dist.exists():
    app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = _dist / path
        if path and f.exists() and f.is_file():
            return FileResponse(f)
        return FileResponse(_dist / "index.html")

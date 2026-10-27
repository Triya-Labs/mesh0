"""mesh0 meshing service - FastAPI application."""
from __future__ import annotations

import os
from pathlib import Path

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import FileResponse, JSONResponse

from . import __version__, store
from .config import settings
from .jobs import manager
from .routers import account, events, meshes, projects


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # jobs that were running when the previous process died can never finish: mark them so the UI recovers
    for p in store.list_projects():
        if p.geometry and p.geometry.status == "processing":
            p.geometry.status = "failed"
            p.geometry.error = "The service restarted while the geometry was being processed. Re-import it."
            store.save_project(p)
    yield
    manager.shutdown()


app = FastAPI(title="mesh0 mesher", version=__version__, description="Geometry processing and FE meshing service (gmsh / OpenCASCADE)", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
                   allow_methods=["*"], allow_headers=["*"])


class SelectiveGZip(GZipMiddleware):
    """gzip for JSON/text only: compressing multi-megabyte binary mesh buffers on the event loop stalls every other request."""

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope.get("type") == "http" else ""
        if path.endswith("/buffer") or path.endswith("/tessellation") or "/export/" in path or path.startswith("/assets"):
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)


app.add_middleware(SelectiveGZip, minimum_size=2048)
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

    _root = _dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/") or path == "api":
            return JSONResponse({"detail": "Not found"}, status_code=404)
        f = (_root / path).resolve()
        # containment check: '..' segments and symlinks must never escape the web build directory
        if path and f.is_relative_to(_root) and f.is_file():
            return FileResponse(f)
        if not (_root / "index.html").exists():
            raise HTTPException(404, "Not found")
        return FileResponse(_root / "index.html")

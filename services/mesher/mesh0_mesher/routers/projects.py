"""Projects, geometry upload/processing and topology access."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from .. import store
from ..config import settings
from ..jobs import manager
from ..models import GeometryState, HealingSettings, Job, MeshSettings, Project, ProjectCreate, utcnow
from ..worker.geometry_io import SUPPORTED, detect_format

router = APIRouter(prefix="/api", tags=["projects"])

SAMPLES = {
    "bracket": {"name": "Bracket", "file": "bracket.step", "description": "Plate with bolt holes, boss and fillet", "difficulty": "easy"},
    "flange": {"name": "Pipe flange", "file": "flange.step", "description": "Thin-wall flange with a bolt circle: curvature capture", "difficulty": "medium"},
    "housing": {"name": "Housing assembly", "file": "housing.step", "description": "Two bodies sharing a contact face: conformal multi-body mesh", "difficulty": "medium"},
    "tiny_features": {"name": "Small features", "file": "tiny_features.step", "description": "Sliver faces, short edges and a 0.8 mm hole: small-feature detection", "difficulty": "hard"},
}


def _project_or_404(pid: str) -> Project:
    p = store.get_project(pid)
    if not p:
        raise HTTPException(404, "Project not found")
    return p


@router.get("/samples")
def list_samples() -> list[dict[str, Any]]:
    out = []
    for key, s in SAMPLES.items():
        path = settings.samples_dir / s["file"]
        if path.exists():
            out.append({"id": key, **s, "size_bytes": path.stat().st_size})
    return out


@router.get("/formats")
def formats() -> dict[str, Any]:
    return {"supported": SUPPORTED, "preferred": ".step", "max_upload_mb": settings.max_upload_mb}


@router.get("/projects")
def list_projects() -> list[Project]:
    return store.list_projects()


@router.post("/projects", status_code=201)
def create_project(body: ProjectCreate) -> Project:
    p = Project(name=body.name.strip() or "Untitled project", description=body.description)
    store.save_project(p)
    if body.sample:
        s = SAMPLES.get(body.sample)
        if not s:
            raise HTTPException(400, f"Unknown sample '{body.sample}'")
        src = settings.samples_dir / s["file"]
        _ingest_geometry(p, src, s["file"], HealingSettings())
    return store.get_project(p.id) or p


@router.get("/projects/{pid}")
def get_project(pid: str) -> Project:
    return _project_or_404(pid)


@router.patch("/projects/{pid}")
def update_project(pid: str, body: dict[str, Any]) -> Project:
    p = _project_or_404(pid)
    for k in ("name", "description", "tags"):
        if k in body:
            setattr(p, k, body[k])
    return store.save_project(p)


@router.delete("/projects/{pid}", status_code=204)
def delete_project(pid: str) -> None:
    _project_or_404(pid)
    store.delete_project(pid)


# ---- geometry -------------------------------------------------------------------------------
def _ingest_geometry(p: Project, src: Path, filename: str, healing: HealingSettings) -> Job:
    try:
        fmt = detect_format(filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    gdir = store.geometry_dir(p.id)
    if gdir.exists():
        shutil.rmtree(gdir, ignore_errors=True)
    gdir.mkdir(parents=True, exist_ok=True)
    dest = gdir / f"source{fmt}"
    shutil.copyfile(src, dest)
    job = Job(project_id=p.id, kind="geometry", cpu_cores=2)
    manager.create(job)
    p.geometry = GeometryState(filename=filename, format=fmt, size_bytes=dest.stat().st_size, uploaded_at=utcnow(), status="processing", job_id=job.id)
    p.mesh_settings.healing = healing
    store.save_project(p)

    def done(j: Job) -> None:
        proj = store.get_project(p.id)
        if not proj or not proj.geometry:
            return
        if j.status == "succeeded" and j.result:
            proj.geometry.status = "ready"
            proj.geometry.stats = j.result.get("stats", {})
            proj.geometry.error = None
        else:
            proj.geometry.status = "failed"
            proj.geometry.error = j.error or "Geometry processing failed"
        store.save_project(proj)

    manager.start(job, "mesh0_mesher.worker.geometry_worker", store.jobs_dir(p.id) / job.id,
                  {"source_path": str(dest), "filename": filename, "healing": healing.model_dump(), "out_dir": str(gdir), "threads": 2}, done)
    return job


@router.post("/projects/{pid}/geometry", status_code=202)
async def upload_geometry(pid: str, file: UploadFile = File(...)) -> Job:
    p = _project_or_404(pid)
    tmp = store.project_dir(pid) / "upload.tmp"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    with open(tmp, "wb") as f:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > settings.max_upload_mb << 20:
                f.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, f"File larger than {settings.max_upload_mb} MB")
            f.write(chunk)
    try:
        return _ingest_geometry(p, tmp, file.filename or "geometry.step", p.mesh_settings.healing)
    finally:
        tmp.unlink(missing_ok=True)


@router.post("/projects/{pid}/geometry/sample/{sample}", status_code=202)
def load_sample(pid: str, sample: str) -> Job:
    p = _project_or_404(pid)
    s = SAMPLES.get(sample)
    if not s:
        raise HTTPException(400, f"Unknown sample '{sample}'")
    return _ingest_geometry(p, settings.samples_dir / s["file"], s["file"], p.mesh_settings.healing)


@router.post("/projects/{pid}/geometry/reprocess", status_code=202)
def reprocess_geometry(pid: str, healing: HealingSettings) -> Job:
    """Re-import with different healing / defeaturing settings. Entity tags may change."""
    p = _project_or_404(pid)
    if not p.geometry:
        raise HTTPException(400, "No geometry uploaded")
    src = store.geometry_dir(pid) / f"source{p.geometry.format}"
    if not src.exists():
        raise HTTPException(404, "Source geometry missing")
    tmp = store.project_dir(pid) / "reprocess.tmp"
    shutil.copyfile(src, tmp)
    try:
        return _ingest_geometry(p, tmp, p.geometry.filename, healing)
    finally:
        tmp.unlink(missing_ok=True)


@router.get("/projects/{pid}/geometry/topology")
def topology(pid: str) -> Any:
    p = _project_or_404(pid)
    f = store.geometry_dir(pid) / "topology.json"
    if not p.geometry or not f.exists():
        raise HTTPException(404, "Topology not available yet")
    return FileResponse(f, media_type="application/json")


@router.get("/projects/{pid}/geometry/tessellation")
def tessellation(pid: str) -> Any:
    f = store.geometry_dir(pid) / "tess.m0b"
    if not f.exists():
        raise HTTPException(404, "Tessellation not available yet")
    return FileResponse(f, media_type="application/octet-stream", headers={"Cache-Control": "no-cache"})


@router.get("/projects/{pid}/geometry/source")
def download_source(pid: str) -> Any:
    p = _project_or_404(pid)
    if not p.geometry:
        raise HTTPException(404, "No geometry")
    f = store.geometry_dir(pid) / f"source{p.geometry.format}"
    return FileResponse(f, filename=p.geometry.filename)


# ---- mesh settings --------------------------------------------------------------------------
@router.get("/projects/{pid}/mesh-settings")
def get_settings(pid: str) -> MeshSettings:
    return _project_or_404(pid).mesh_settings


@router.put("/projects/{pid}/mesh-settings")
def put_settings(pid: str, body: MeshSettings) -> MeshSettings:
    p = _project_or_404(pid)
    p.mesh_settings = body
    store.save_project(p)
    return p.mesh_settings

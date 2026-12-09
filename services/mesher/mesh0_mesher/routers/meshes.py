"""Mesh jobs, estimates, results, exports."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import pricing, store
from ..config import max_tets_per_part, settings
from ..jobs import distinct_bodies, job_time_limit, manager
from ..models import Estimate, Job, LedgerEntry, MeshSettings, MeshSummary, new_id, utcnow
from ..worker.mesh_worker import EXPORTS
from .projects import check_id

router = APIRouter(prefix="/api", tags=["meshes"])


class MeshRequest(BaseModel):
    name: str | None = None
    settings: MeshSettings | None = None  # defaults to the project's saved settings


def _project(pid: str):
    check_id(pid)
    p = store.get_project(pid)
    if not p:
        raise HTTPException(404, "Project not found")
    if not p.geometry or p.geometry.status != "ready":
        raise HTTPException(409, "Geometry is not ready")
    return p


def _topology(pid: str) -> dict[str, Any]:
    f = store.geometry_dir(pid) / "topology.json"
    if not f.exists():
        return {}
    return json.loads(f.read_text())


def _clamp_threads(ms: MeshSettings) -> int:
    """Threads are capped to what the host can deliver BEFORE the job (and its bill) is created."""
    ms.global_settings.threads = max(1, min(ms.global_settings.threads, settings.max_threads))
    return 1 if ms.global_settings.deterministic else ms.global_settings.threads  # deterministic mode meshes on one thread


def _payload(p, ms: MeshSettings, out_dir: Path, mode: str, name: str) -> dict[str, Any]:
    topo = _topology(p.id)
    extra: dict[str, Any] = {}
    if ms.connections.active():
        # connections (PR-D6): the mesh job resolves the accepted fasteners and the interface choices against what the
        # import found, in the report's own tags (worker/connections.plan). Not sent when nothing is chosen
        extra["connections"] = {"fasteners": topo.get("fasteners"), "interfaces": topo.get("interfaces") or []}
    offered = [int(b["tag"]) for b in topo.get("bodies", [])
               if ((b.get("thin_wall") or {}).get("shell") or {}).get("offered") and ((b.get("thin_wall") or {}).get("shell") or {}).get("status") == "shell"]
    if offered:
        # PR-D4 (C8-6): the bodies the import offers as shells, for the offer on a failed volume mesh (jobs.shell_offer)
        extra["shell_offered"] = offered
    return {
        **extra,
        "source_path": str(store.geometry_dir(p.id) / f"source{p.geometry.format}"),
        "filename": p.geometry.filename, "settings": ms.model_dump(), "out_dir": str(out_dir), "mode": mode,
        "body_names": body_names(topo, ms), "mesh_name": name,
        "units": topo.get("units", "mm"),
        "max_tets_per_part": max_tets_per_part(),
        # the mesh job reads the geometry the way the geometry job did (which engine, instanced or not), and from the
        # prepared files of that import when there are any (worker/instanced.py; worker/prepare.py for the shape after
        # its defeature steps)
        "route": topo.get("kernel"), "prepared_dir": str(store.geometry_dir(p.id)),
    }


def body_names(topo: dict[str, Any], ms: MeshSettings) -> dict[str, str]:
    """Body names from the topology report, with the user's renames (F2) on top."""
    names = {str(b["tag"]): b["name"] for b in topo.get("bodies", [])}
    for bn in ms.body_names:
        if not bn.outdated and str(bn.entity.tag) in names and bn.name.strip():
            names[str(bn.entity.tag)] = bn.name.strip()
    return names


# last successful estimate per project: used to enforce the element limit on mesh requests
LAST_ESTIMATE: dict[str, dict[str, Any]] = {}


@router.post("/projects/{pid}/estimate", status_code=202)
def estimate(pid: str, body: MeshRequest) -> Job:
    p = _project(pid)
    ms = body.settings or p.mesh_settings
    for old in manager.running(pid, "estimate"):  # a newer estimate supersedes a running one
        manager.cancel(old.id)
    cores = _clamp_threads(ms)
    job = Job(project_id=pid, kind="estimate", cpu_cores=cores)
    manager.create(job)
    out_dir = store.jobs_dir(pid) / job.id / "out"

    def done(j: Job) -> None:
        if j.status != "succeeded" or not j.result:
            return
        est = j.result.get("estimate", {})
        gs = ms.global_settings
        # a hex job that sweeps (hex_method auto) has no subdivision step: its count is exact for the swept bodies
        # ... and a wrap is meshed with tetrahedra whatever the element shape
        etype = "tetrahedral" if (est.get("hex") or {}).get("method") == "auto" or est.get("wrap") else gs.element_type
        if est.get("shell"):      # every body is a shell (PR-D3): a quad mesh of the mid-surface, no volume mesh
            etype = "surface_quad"
        e = pricing.estimate(est.get("elements", 0), est.get("nodes", 0), est.get("surface_elements", 0), gs.threads,
                             gs.algorithm_3d, gs.element_order, etype, j.result.get("warnings"))
        e["hmax"], e["hmin"] = est.get("hmax"), est.get("hmin")
        if est.get("hex"):
            e["hex"] = est["hex"]
        if est.get("shell"):
            e["shell"] = est["shell"]
        if est.get("wrap"):
            e["wrap"] = True      # the estimate is of a wrapped mesh (a rough count; the wrap runs with the mesh job)
        j.result = {"estimate": e}
        j.estimate_credits = e["credits"]
        LAST_ESTIMATE[pid] = {"elements": e["elements"], "credits": e["credits"], "settings": ms.model_dump()}
        shutil.rmtree(out_dir, ignore_errors=True)

    manager.start(job, "mesh0_mesher.worker.mesh_worker", store.jobs_dir(pid) / job.id, _payload(p, ms, out_dir, "estimate", "estimate"), done)
    return job


@router.post("/projects/{pid}/meshes", status_code=202)
def create_mesh(pid: str, body: MeshRequest) -> Job:
    p = _project(pid)
    ms = body.settings or p.mesh_settings
    if body.settings:
        p.mesh_settings = body.settings
        store.save_project(p)
    acc = store.get_account()
    if acc.balance_credits <= 0:
        raise HTTPException(402, "Insufficient credits")
    if manager.running(pid, "mesh"):
        raise HTTPException(409, "A mesh job is already running for this project")
    cores = _clamp_threads(ms)
    last = LAST_ESTIMATE.get(pid)
    if last and last["settings"] == ms.model_dump():
        if last["elements"] > settings.max_elements:
            raise HTTPException(409, f"Estimated {last['elements']:,} elements exceeds the {settings.max_elements:,} element limit")
        if last["credits"] > acc.balance_credits:
            raise HTTPException(402, f"Estimated cost {last['credits']:.2f} credits exceeds the balance {acc.balance_credits:.2f}")
    mid = new_id("msh")
    name = body.name or f"Mesh {len(p.mesh_ids) + 1}"
    ghash = p.geometry.hash  # the geometry this mesh is made from
    job = Job(project_id=pid, kind="mesh", cpu_cores=cores)
    manager.create(job)
    out_dir = store.mesh_dir(pid, mid)

    def done(j: Job) -> None:
        if not store.project_exists(pid):
            shutil.rmtree(out_dir, ignore_errors=True)
            return
        if j.status == "succeeded" and j.result and "summary" in j.result:
            s = j.result["summary"]
            credits = pricing.credits_for(j.wall_seconds, j.cpu_cores)
            metered = pricing.metered_credits(j.wall_seconds, j.cpu_cores)
            summary = MeshSummary(
                id=mid, project_id=pid, name=name, created_at=utcnow(), settings=ms,
                num_nodes=s["num_nodes"], num_elements=s["num_elements"], element_counts=s["element_counts"], per_body=s["per_body"],
                quality=s["quality"], gates=s.get("gates"), dof=s.get("dof", 0), worst_elements=s["worst_elements"], wall_seconds=j.wall_seconds, cpu_cores=j.cpu_cores,
                cost_credits=credits, exports=s["exports"], warnings=s.get("warnings", []), bbox=s.get("bbox", []),
                skin_triangles=s.get("skin_triangles", 0), mesh_seconds=s.get("mesh_seconds", 0.0), metered_credits=metered,
                geometry_hash=ghash, deterministic=s.get("deterministic"), threads_used=s.get("threads_used"),
                algorithm_3d_used=s.get("algorithm_3d_used"), gmsh_version=s.get("gmsh_version"), retries=s.get("retries", []), high_order=s.get("high_order"), virtual_topology=s.get("virtual_topology"),
                instancing=s.get("instancing"), hex=s.get("hex"), repair=s.get("repair"), containment=s.get("containment"),
                wrap=s.get("wrap"), shell=s.get("shell"), connections=s.get("connections"),
            )
            store.save_mesh_summary(summary)
            store.update_project(pid, lambda proj: proj.mesh_ids.append(mid))
            store.charge(LedgerEntry(project_id=pid, job_id=j.id, kind="mesh", credits=-credits,
                                     description=f"Mesh '{name}' - {s['num_elements']:,} elements",
                                     detail={"wall_seconds": j.wall_seconds, "cores": j.cpu_cores,
                                             "rate": round(settings.mesh_credits_per_core_second, 6), "metered_credits": metered,
                                             "minimum_applied": credits > metered, "mesh_id": mid}))
            j.cost_credits = credits
            j.result = {"mesh_id": mid, "summary": {k: v for k, v in s.items() if k not in ("worst_elements",)}, "credits": credits}
        else:
            shutil.rmtree(out_dir, ignore_errors=True)

    # an instanced job gets more time per distinct body (decision D5 b of the Wave D plan, jobs.job_time_limit)
    manager.start(job, "mesh0_mesher.worker.mesh_worker", store.jobs_dir(pid) / job.id, _payload(p, ms, out_dir, "mesh", name), done,
                  time_limit_s=job_time_limit(distinct_bodies(_topology(pid))))
    return job


@router.get("/projects/{pid}/meshes")
def list_meshes(pid: str) -> list[MeshSummary]:
    check_id(pid)
    if not store.get_project(pid):
        raise HTTPException(404, "Project not found")
    return store.list_mesh_summaries(pid)


@router.get("/projects/{pid}/meshes/{mid}")
def get_mesh(pid: str, mid: str) -> MeshSummary:
    check_id(pid), check_id(mid)
    s = store.get_mesh_summary(pid, mid)
    if not s:
        raise HTTPException(404, "Mesh not found")
    return s


@router.patch("/projects/{pid}/meshes/{mid}")
def rename_mesh(pid: str, mid: str, body: dict[str, Any]) -> MeshSummary:
    check_id(pid), check_id(mid)
    s = store.get_mesh_summary(pid, mid)
    if not s:
        raise HTTPException(404, "Mesh not found")
    if "name" in body:
        s.name = str(body["name"])
    store.save_mesh_summary(s)
    return s


@router.delete("/projects/{pid}/meshes/{mid}", status_code=204)
def delete_mesh(pid: str, mid: str) -> None:
    check_id(pid), check_id(mid)
    store.delete_mesh(pid, mid)


@router.get("/projects/{pid}/meshes/{mid}/buffer")
def mesh_buffer(pid: str, mid: str) -> Any:
    check_id(pid), check_id(mid)
    f = store.mesh_dir(pid, mid) / "mesh.m0b"
    if not f.exists():
        raise HTTPException(404, "Mesh buffer not found")
    return FileResponse(f, media_type="application/octet-stream")


@router.get("/projects/{pid}/meshes/{mid}/export/{fmt}")
def export_mesh(pid: str, mid: str, fmt: str) -> Any:
    if fmt not in EXPORTS:
        raise HTTPException(400, f"Unknown format {fmt}. Available: {', '.join(EXPORTS)}")
    check_id(pid), check_id(mid)
    s = store.get_mesh_summary(pid, mid)
    f = store.mesh_dir(pid, mid) / EXPORTS[fmt]
    if s and not f.exists() and fmt in ("vtk", "unv", "bdf") and (store.mesh_dir(pid, mid) / EXPORTS["msh"]).exists():
        # derived formats are produced on first request from the binary .msh master and cached
        src = store.mesh_dir(pid, mid) / EXPORTS["msh"]
        r = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.export_worker", str(src), str(f)],
                           cwd=str(Path(__file__).resolve().parents[2]), capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise HTTPException(500, f"Export {fmt} failed")
    if not s or not f.exists():
        raise HTTPException(404, "Export not found")
    stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in s.name) or "mesh"
    return FileResponse(f, filename=f"{stem}.{fmt}", media_type="application/octet-stream")


# ---- jobs -----------------------------------------------------------------------------------
@router.get("/jobs")
def list_jobs(project_id: str | None = None) -> list[Job]:
    if project_id:
        check_id(project_id)
    return [j.model_copy(update={"log": j.log[-5:]}) for j in manager.list(project_id)]


@router.get("/jobs/{job_id}")
def get_job(job_id: str, since: int = 0) -> Any:
    check_id(job_id)
    j = manager.get(job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    data = j.model_dump()
    lines, total = manager.log_since(j, since)
    data["log"] = [l.model_dump() for l in lines]
    data["log_offset"] = since
    data["log_total"] = total
    data["version"] = manager.version(job_id)
    return data


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> Job:
    check_id(job_id)
    j = manager.cancel(job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    return j

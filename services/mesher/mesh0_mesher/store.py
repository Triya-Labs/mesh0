"""File-backed persistence. A prototype stand-in for Postgres + object storage: every project is a
folder with JSON documents and binary artefacts, which keeps the service dependency-free."""
from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path
from typing import Any

from .config import settings
from .models import Account, LedgerEntry, MeshSummary, Project

_lock = threading.RLock()


def project_dir(pid: str) -> Path:
    return settings.data_dir / "projects" / pid


def geometry_dir(pid: str) -> Path:
    return project_dir(pid) / "geometry"


def mesh_dir(pid: str, mid: str) -> Path:
    return project_dir(pid) / "meshes" / mid


def jobs_dir(pid: str) -> Path:
    return project_dir(pid) / "jobs"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text())


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str))
    tmp.replace(path)


# ---- projects -------------------------------------------------------------------------------
def list_projects() -> list[Project]:
    root = settings.data_dir / "projects"
    if not root.exists():
        return []
    out = []
    for d in root.iterdir():
        f = d / "project.json"
        if f.exists():
            try:
                out.append(Project.model_validate(_read_json(f)))
            except Exception:
                continue
    out.sort(key=lambda p: p.updated_at, reverse=True)
    return out


def get_project(pid: str) -> Project | None:
    f = project_dir(pid) / "project.json"
    if not f.exists():
        return None
    return Project.model_validate(_read_json(f))


def save_project(p: Project) -> Project:
    with _lock:
        from .models import utcnow

        p.updated_at = utcnow()
        _write_json(project_dir(p.id) / "project.json", p.model_dump())
    return p


def update_project(pid: str, mutate) -> Project | None:
    """Read-modify-write under the store lock so concurrent writers cannot lose each other's updates."""
    with _lock:
        p = get_project(pid)
        if not p:
            return None
        mutate(p)
        return save_project(p)


def project_exists(pid: str) -> bool:
    return (project_dir(pid) / "project.json").exists()


def delete_project(pid: str) -> None:
    with _lock:
        shutil.rmtree(project_dir(pid), ignore_errors=True)


# ---- meshes ---------------------------------------------------------------------------------
def save_mesh_summary(s: MeshSummary) -> None:
    _write_json(mesh_dir(s.project_id, s.id) / "mesh.json", s.model_dump())


def get_mesh_summary(pid: str, mid: str) -> MeshSummary | None:
    f = mesh_dir(pid, mid) / "mesh.json"
    if not f.exists():
        return None
    return MeshSummary.model_validate(_read_json(f))


def list_mesh_summaries(pid: str) -> list[MeshSummary]:
    root = project_dir(pid) / "meshes"
    if not root.exists():
        return []
    out = []
    for d in root.iterdir():
        f = d / "mesh.json"
        if f.exists():
            try:
                out.append(MeshSummary.model_validate(_read_json(f)))
            except Exception:
                continue
    out.sort(key=lambda m: m.created_at, reverse=True)
    return out


def delete_mesh(pid: str, mid: str) -> None:
    with _lock:
        shutil.rmtree(mesh_dir(pid, mid), ignore_errors=True)
        p = get_project(pid)
        if p and mid in p.mesh_ids:
            p.mesh_ids.remove(mid)
            save_project(p)


# ---- account / ledger -----------------------------------------------------------------------
def _account_path() -> Path:
    return settings.data_dir / "account.json"


def get_account() -> Account:
    f = _account_path()
    if not f.exists():
        acc = Account(balance_credits=settings.demo_balance_credits, ledger=[
            LedgerEntry(project_id=None, job_id=None, kind="grant", description="Welcome credits", credits=settings.demo_balance_credits)
        ])
        _write_json(f, acc.model_dump())
        return acc
    return Account.model_validate(_read_json(f))


def charge(entry: LedgerEntry) -> Account:
    with _lock:
        acc = get_account()
        acc.balance_credits = round(acc.balance_credits + entry.credits, 4)
        acc.ledger.insert(0, entry)
        acc.ledger = acc.ledger[:500]
        _write_json(_account_path(), acc.model_dump())
        if entry.project_id:
            def _spend(p: Project) -> None:
                p.credits_spent = round(p.credits_spent - min(0.0, entry.credits), 4)
            update_project(entry.project_id, _spend)
        return acc


def storage_bytes(pid: str) -> int:
    d = project_dir(pid)
    if not d.exists():
        return 0
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file())

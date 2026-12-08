"""MMG on a patch, and MMG's level-set discretisation for the wrap: the only module that imports mmgpy, and only inside
a child process under a time budget.

The parent side (`remesh_patch`) writes the patch to a scratch folder, starts `python -m mesh0_mesher.repair.mmg
<folder>` and waits at most `budget_s`. An overrun kills the child; an overrun, a crash or an MMG error all come back
as "no_change" with the reason, so a bad patch costs one operator and never the job (MMG's optimisation of a whole
30,000-element mesh did not return in five minutes in the Wave C spikes).

What MMG may not touch is handed over as required triangles: every interface triangle of the patch (shared with the
rest of the body), every CAD triangle on a locked face, and with `freeze_surface` every CAD triangle. The child
checks that each node of a required triangle is still where it was and names, for every node of the result, the
patch node it is (`origin`), so `patch.put_back` keeps those nodes bit for bit.

`levelset` (PR-C4, the watertight wrap) hands MMG3D a background mesh with a signed distance at its nodes; MMG cuts
the mesh along the zero level, remeshes it to the sizes given and the child returns the tetrahedra on the negative
side. Same child, same budget rule: an overrun, a crash or an MMG error come back as "no_change" with the reason.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .patch import INTERFACE, Patch

MMGPY_VERSION = "0.18.0"       # requirements.txt pins the same release
DEFAULT_BUDGET_S = 20.0
# a result node within this fraction of the patch diagonal of a patch node is that node
MATCH_RTOL = 1e-9
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class MmgResult:
    """status "remeshed": xyz / tets / tris / tri_face are MMG's mesh of the patch; "no_change": they are None."""
    status: str                              # "remeshed" | "no_change"
    reason: str = ""                         # why nothing changed: "budget", "crashed", "error", "required_moved"
    message: str = ""
    seconds: float = 0.0
    pid: int | None = None
    xyz: np.ndarray | None = None            # (n, 3) as MMG returned them
    tets: np.ndarray | None = None           # (m, 4) rows of xyz, positively oriented
    tris: np.ndarray | None = None           # (s, 3) boundary triangles of the result
    tri_face: np.ndarray | None = None       # (s,) CAD face tag, INTERFACE for interface triangles
    origin: np.ndarray | None = None         # (n,) patch node of each result node, -1 for a new or moved node
    required_shift: float = 0.0              # largest distance of a node of a required triangle from where it was
    versions: dict[str, str] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return self.status == "remeshed"


def _no_change(reason: str, message: str, t0: float, pid: int | None) -> MmgResult:
    return MmgResult(status="no_change", reason=reason, message=message, seconds=round(time.monotonic() - t0, 3), pid=pid)


def remesh_patch(patch: Patch, budget_s: float = DEFAULT_BUDGET_S, freeze_surface: bool = True,
                 scratch: str | os.PathLike[str] | None = None, **options: Any) -> MmgResult:
    """Let MMG3D improve the patch in a child process. options go to mmgpy's `remesh` (default: optimisation only,
    sizes kept: optim=True, and nosurf=True when the surface is frozen). Returns "no_change" on an overrun of
    budget_s (the child is killed), on a crash, on an MMG error and when a required node moved."""
    t0 = time.monotonic()
    required = patch.skin_locked | (~patch.interface if freeze_surface else False)
    opts = {"optim": True, "nosurf": bool(freeze_surface), "verbose": -1, **options}
    with tempfile.TemporaryDirectory(prefix="mmg_", dir=scratch) as folder:
        np.savez(Path(folder) / "in.npz", xyz=patch.xyz, tets=patch.tets, skin=patch.skin, skin_face=patch.skin_face,
                 required=np.nonzero(required)[0], edges=patch.edges, edge_curve=patch.edge_curve, corners=patch.corners)
        (Path(folder) / "options.json").write_text(json.dumps(opts))
        failed, pid = _run_child(folder, budget_s, t0)
        if failed is not None:
            return failed
        data = np.load(Path(folder) / "out.npz")
        info = json.loads((Path(folder) / "out.json").read_text())
        return MmgResult(status="remeshed", seconds=round(time.monotonic() - t0, 3), pid=pid, xyz=data["xyz"],
                         tets=data["tets"], tris=data["tris"], tri_face=data["tri_face"], origin=data["origin"],
                         required_shift=float(info["required_shift"]), versions=info["versions"])


def _run_child(folder: str, budget_s: float, t0: float) -> tuple[MmgResult | None, int | None]:
    """Start the child on a prepared folder and wait at most budget_s. Returns (None, pid) when it ended well, else
    the "no_change" result."""
    env = {**os.environ, "OMP_NUM_THREADS": "1", "PYTHONPATH": os.pathsep.join(
        [str(_PACKAGE_ROOT)] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []))}
    child = subprocess.Popen([sys.executable, "-m", "mesh0_mesher.repair.mmg", folder], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        _, err = child.communicate(timeout=max(0.0, float(budget_s)))
    except subprocess.TimeoutExpired:
        child.kill()
        child.communicate()
        return _no_change("budget", f"MMG did not finish within {budget_s:g} s and was stopped", t0, child.pid), child.pid
    if child.returncode != 0:
        if child.returncode < 0:
            try:
                name = signal.Signals(-child.returncode).name
            except ValueError:
                name = f"signal {-child.returncode}"
            return _no_change("crashed", f"MMG ended on {name}", t0, child.pid), child.pid
        out = Path(folder) / "error.json"
        if out.exists():
            info = json.loads(out.read_text())
            return _no_change(info.get("reason", "error"), info.get("message", ""), t0, child.pid), child.pid
        return _no_change("error", (err or "").strip()[-400:], t0, child.pid), child.pid
    return None, child.pid


# the references MMG gives the two sides of a level set (MG_MINUS, MG_PLUS)
LEVELSET_INSIDE_REF = 3
LEVELSET_OUTSIDE_REF = 2
WRAP_BUDGET_S = 120.0


def levelset(xyz: np.ndarray, tets: np.ndarray, phi: np.ndarray, budget_s: float = WRAP_BUDGET_S,
             scratch: str | os.PathLike[str] | None = None, **options: Any) -> MmgResult:
    """Let MMG3D cut a background mesh along the zero level of phi (one value per node, negative inside) and remesh
    it to the sizes in options (hmax, hmin, hausd, hgrad). On success xyz / tets are the tetrahedra of the negative
    side (nodes renumbered to those in use); tris, tri_face and origin are None."""
    t0 = time.monotonic()
    opts = {"verbose": -1, **options}
    if scratch is not None:
        Path(scratch).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mmg_ls_", dir=scratch) as folder:
        np.savez(Path(folder) / "levelset.npz", xyz=np.asarray(xyz, dtype=np.float64), tets=np.asarray(tets, dtype=np.int32),
                 phi=np.asarray(phi, dtype=np.float64))
        (Path(folder) / "options.json").write_text(json.dumps(opts))
        failed, pid = _run_child(folder, budget_s, t0)
        if failed is not None:
            return failed
        data = np.load(Path(folder) / "out.npz")
        info = json.loads((Path(folder) / "out.json").read_text())
        return MmgResult(status="remeshed", seconds=round(time.monotonic() - t0, 3), pid=pid, xyz=data["xyz"],
                         tets=data["tets"], versions=info["versions"])


# ---- child process ------------------------------------------------------------------------------------------------------
def _child_levelset(folder: Path) -> None:
    """Runs in the child only: the level-set discretisation of the wrap."""
    import mmgpy

    data = np.load(folder / "levelset.npz")
    opts = json.loads((folder / "options.json").read_text())
    mesh = mmgpy.MmgMesh3D(data["xyz"], data["tets"])
    mesh.remesh_levelset(data["phi"].reshape(-1, 1), **opts)
    out_xyz = np.asarray(mesh.get_vertices(), dtype=np.float64)
    out_tets, refs = mesh.get_tetrahedra_with_refs()
    out_tets, refs = np.asarray(out_tets, dtype=np.int64), np.asarray(refs, dtype=np.int64)
    inside = out_tets[refs == LEVELSET_INSIDE_REF]
    used = np.unique(inside)
    remap = np.full(len(out_xyz), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    np.savez(folder / "out.npz", xyz=out_xyz[used], tets=remap[inside])
    (folder / "out.json").write_text(json.dumps({"refs": {str(int(r)): int((refs == r).sum()) for r in np.unique(refs)},
                                                 "versions": {"mmgpy": getattr(mmgpy, "__version__", ""),
                                                              "mmg": str(getattr(mmgpy, "MMG_VERSION", ""))}}))


def _child(folder: Path) -> None:
    """Runs in the child only: mmgpy (and scipy, which it brings) are imported here and nowhere else."""
    import mmgpy
    from scipy.spatial import cKDTree

    data = np.load(folder / "in.npz")
    opts = json.loads((folder / "options.json").read_text())
    xyz, tets, skin, skin_face = data["xyz"], data["tets"], data["skin"], data["skin_face"]
    required, edges, edge_curve, corners = data["required"], data["edges"], data["edge_curve"], data["corners"]
    # MMG references: the CAD face tag; the interface gets a tag of its own above every face tag
    interface_ref = int(skin_face.max()) + 1 if len(skin_face) else 1
    refs = np.where(skin_face == INTERFACE, interface_ref, skin_face).astype(np.int32)

    mesh = mmgpy.MmgMesh3D()
    mesh.set_mesh_size(vertices=len(xyz), tetrahedra=len(tets), triangles=len(skin), edges=len(edges))
    mesh.set_vertices(np.ascontiguousarray(xyz, dtype=np.float64))
    mesh.set_tetrahedra(np.ascontiguousarray(tets, dtype=np.int32), np.ones(len(tets), dtype=np.int32))
    mesh.set_triangles(np.ascontiguousarray(skin, dtype=np.int32), refs)
    if len(edges):
        mesh.set_edges(np.ascontiguousarray(edges, dtype=np.int32), edge_curve.astype(np.int32))
        mesh.set_ridge_edges(np.arange(len(edges), dtype=np.int32))
    if len(corners):
        mesh.set_corners(corners.astype(np.int32))
    if len(required):
        mesh.set_required_triangles(required.astype(np.int32))
    mesh.remesh(**opts)

    out_xyz = np.asarray(mesh.get_vertices(), dtype=np.float64)
    out_tets = np.asarray(mesh.get_tetrahedra(), dtype=np.int64)
    out_tris, out_refs = mesh.get_triangles_with_refs()
    out_tris, out_refs = np.asarray(out_tris, dtype=np.int64), np.asarray(out_refs, dtype=np.int64)

    # which patch node each result node is: the nearest one within the tolerance, one to one
    diagonal = float(np.linalg.norm(xyz.max(axis=0) - xyz.min(axis=0))) if len(xyz) else 0.0
    dist, near = cKDTree(xyz).query(out_xyz)
    origin = np.where(dist <= MATCH_RTOL * diagonal, near, -1).astype(np.int64)
    taken, first = np.unique(origin[origin >= 0], return_index=True)
    if len(taken) != int((origin >= 0).sum()):   # two result nodes at one patch node: keep the first, the others are new
        keep = np.zeros(len(origin), dtype=bool)
        keep[np.nonzero(origin >= 0)[0][first]] = True
        origin[~keep] = -1
    must = np.unique(skin[required]) if len(required) else np.zeros(0, dtype=np.int64)
    back = np.full(len(xyz), -1, dtype=np.int64)
    back[origin[origin >= 0]] = np.nonzero(origin >= 0)[0]
    if (back[must] < 0).any():
        (folder / "error.json").write_text(json.dumps({"reason": "required_moved", "message":
            f"{int((back[must] < 0).sum())} node(s) of required triangles are not where they were after MMG"}))
        raise SystemExit(3)
    shift = float(np.linalg.norm(out_xyz[back[must]] - xyz[must], axis=1).max()) if len(must) else 0.0
    np.savez(folder / "out.npz", xyz=out_xyz, tets=out_tets, tris=out_tris,
             tri_face=np.where(out_refs == interface_ref, INTERFACE, out_refs), origin=origin)
    (folder / "out.json").write_text(json.dumps({"required_shift": shift, "versions": {
        "mmgpy": getattr(mmgpy, "__version__", ""), "mmg": str(getattr(mmgpy, "MMG_VERSION", ""))}}))


if __name__ == "__main__":
    _folder = Path(sys.argv[1])
    try:
        if (_folder / "levelset.npz").exists():
            _child_levelset(_folder)
        else:
            _child(_folder)
    except SystemExit:
        raise
    except Exception as e:   # MMG errors and anything else: the parent reads the reason and keeps the mesh as it is
        if not (_folder / "error.json").exists():
            (_folder / "error.json").write_text(json.dumps({"reason": "error", "message": f"{type(e).__name__}: {e}"[:400]}))
        sys.exit(2)

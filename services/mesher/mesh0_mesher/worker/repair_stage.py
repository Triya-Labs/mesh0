"""The repair stage of a mesh job: between the linear mesh and the quadratic step (docs/qa-audit/WAVE_C_PLAN.md
section 4). It reads the tetrahedra of the gmsh model into plain arrays, hands them to the repair engine
(mesh0_mesher/repair/) and returns the report that goes into the job summary.

PR-C1: the stage only measures. It counts the tetrahedra at or below the contract's target, says why each fails
(repair/patch.causes) and how large the patches around them are. It reads the model and writes nothing to it: every
deck is bit for bit the deck of a job with repair "off". PR-C2 puts the operators here.
"""
from __future__ import annotations

import time
from typing import Any, Callable

import gmsh
import numpy as np

from ..repair import metrics, patch as P, report as R
from ..repair.spec import RepairSpec

TET_TYPES = {4: 4, 11: 10}        # gmsh type -> nodes per element (the corners are the first four)
TRI_TYPES = {2: 3, 9: 6}
LINE_TYPES = {1: 2, 8: 3}
CAUSE_LABELS = {
    "short_boundary_edge": "short boundary edge",
    "short_boundary_edge_apex_inside": "short boundary edge, one node inside",
    "boundary_feature": "features under the element size",
    "interior": "inside the body",
    "other": "other",
    "curved_only": "only when curved",
}


def _node_lookup() -> tuple[np.ndarray, np.ndarray]:
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    tags = np.asarray(tags, dtype=np.int64)
    lut = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    lut[tags] = np.arange(len(tags))
    return np.asarray(xyz, dtype=np.float64).reshape(-1, 3), lut


def _corners(dim: int, types: dict[int, int], corners: int, lut: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Corner connectivity and entity tag of every element of the given types, entity by entity."""
    conn, owner = [], []
    for _, tag in gmsh.model.getEntities(dim):
        for etype, per in types.items():
            _, nodes = gmsh.model.mesh.getElementsByType(etype, tag)
            if len(nodes):
                c = lut[np.asarray(nodes, dtype=np.int64).reshape(-1, per)[:, :corners]]
                conn.append(c)
                owner.append(np.full(len(c), tag, dtype=np.int64))
    if not conn:
        return np.zeros((0, corners), dtype=np.int64), np.zeros(0, dtype=np.int64)
    return np.concatenate(conn), np.concatenate(owner)


def shared_faces() -> frozenset[int]:
    """CAD faces between two volumes (shared topology): their triangles are an interface, locked for every operator."""
    out = set()
    for _, tag in gmsh.model.getEntities(2):
        up, _ = gmsh.model.getAdjacencies(2, tag)
        if len(up) > 1:
            out.add(int(tag))
    return frozenset(out)


def read_tets() -> P.TetMesh:
    """Nodes and tetrahedra of the model (corner skeleton), without the boundary classification."""
    xyz, lut = _node_lookup()
    tets, body = _corners(3, TET_TYPES, 4, lut)
    return P.TetMesh(xyz=xyz, tets=tets, tet_body=body)


def read_model(locked_faces: frozenset[int] | None = None) -> P.TetMesh:
    """The model's tetrahedra with the CAD classification of the boundary: triangles by face, curve edges by curve,
    the nodes of CAD vertices. locked_faces: faces no operator may change, besides the shared ones."""
    xyz, lut = _node_lookup()
    tets, body = _corners(3, TET_TYPES, 4, lut)
    return with_boundary(P.TetMesh(xyz=xyz, tets=tets, tet_body=body), lut, locked_faces)


def with_boundary(mesh: P.TetMesh, lut: np.ndarray, locked_faces: frozenset[int] | None = None) -> P.TetMesh:
    tris, face = _corners(2, TRI_TYPES, 3, lut)
    edges, curve = _corners(1, LINE_TYPES, 2, lut)
    corners = []
    for _, tag in gmsh.model.getEntities(0):
        _, _, nodes = gmsh.model.mesh.getElements(0, tag)
        for n in nodes:
            corners.extend(lut[np.asarray(n, dtype=np.int64)].tolist())
    return P.TetMesh(xyz=mesh.xyz, tets=mesh.tets, tet_body=mesh.tet_body, tris=tris, tri_face=face, edges=edges,
                     edge_curve=curve, corners=np.array(sorted(set(corners)), dtype=np.int64),
                     locked_faces=shared_faces() | (locked_faces or frozenset()))


def targets(spec: RepairSpec, sicn: np.ndarray, edge_ratio: np.ndarray | None = None) -> np.ndarray:
    """Elements the loop works on: SICN at or below the contract's minimum (or not a number), and with a maximum edge
    ratio in the contract the elements above it."""
    mask = ~(sicn > spec.min_sicn)
    if spec.max_edge_ratio is not None and edge_ratio is not None:
        mask |= edge_ratio > spec.max_edge_ratio
    return mask


def run(mode: str, spec: RepairSpec, log: Callable[..., None] | None = None) -> dict[str, Any]:
    """The stage. Returns the repair report (repair/report.py). Nothing in the model is changed."""
    t0 = time.monotonic()
    if mode == "off":
        return R.build("off", spec, "off", message="Repair is off for this job: nothing was measured.")
    xyz, lut = _node_lookup()
    tets, body = _corners(3, TET_TYPES, 4, lut)
    if len(tets) == 0:
        return R.build(mode, spec, "no_tetrahedra", seconds=time.monotonic() - t0,
                       message="No tetrahedra at the repair stage (surface mesh or hexahedra).")
    mesh = P.TetMesh(xyz=xyz, tets=tets, tet_body=body)
    sicn = metrics.tet_sicn(xyz, tets)
    ratio = metrics.tet_edge_ratio(xyz, tets) if spec.max_edge_ratio is not None else None
    failing = np.nonzero(targets(spec, sicn, ratio))[0]
    volume = float(metrics.tet_volume(xyz, tets).sum())
    worst = float(np.nanmin(sicn)) if np.isfinite(sicn).any() else None
    if len(failing) == 0:
        return R.build(mode, spec, "clean", before=R.counts(len(tets), 0, worst), volume_before=volume,
                       seconds=time.monotonic() - t0, message="No element at or below the target: the mesh is left as it is.")
    mesh = with_boundary(mesh, lut)
    names = P.causes(mesh, failing)
    by_cause = P.count_causes(names)
    bodies = []
    for tag in np.unique(body[failing]):
        own = [n for n, b in zip(names, body[failing]) if b == tag]
        bodies.append({"body": int(tag), "failing": len(own), "min_sicn": float(np.nanmin(sicn[failing][body[failing] == tag])),
                       "by_cause": P.count_causes(own)})
    found = P.patches(mesh, failing)
    patch_counts = {"count": len(found), "rings": P.RINGS}
    for key in ("tetrahedra", "interface_triangles", "cad_triangles", "locked_triangles"):
        patch_counts[key] = int(sum(p.counts()[key] for p in found))
    seconds = time.monotonic() - t0
    if log is not None:
        parts = ", ".join(f"{CAUSE_LABELS[c]} {n:,}" for c, n in by_cause.items() if n)
        log(f"Repair check: {len(failing):,} of {len(tets):,} tetrahedra at or below SICN {spec.min_sicn:g} before the "
            f"quadratic step ({parts}); {len(found):,} patch(es), {patch_counts['tetrahedra']:,} tetrahedra. "
            "Measured only: this version has no repair operator.")
    return R.build(mode, spec, "measured", before=R.counts(len(tets), len(failing), worst, by_cause), volume_before=volume,
                   patches=patch_counts, bodies=bodies, seconds=seconds,
                   message="Failing elements were counted by cause. This version measures only: no element was changed.")


def count_curved_only(report: dict[str, Any] | None, spec: RepairSpec, blocks: list[dict[str, Any]], coords: np.ndarray,
                      sicn: np.ndarray, order: int) -> None:
    """After the quality step: how many quadratic tetrahedra of the finished mesh are at or below the target only
    because their edges are curved (straight-sided they are above it). Written into the report as "curved_only"."""
    if report is None or report["status"] in ("off", "no_tetrahedra") or order != 2:
        return
    n = 0
    for b in blocks:
        if b["gmsh_type"] != 11:
            continue
        lo = b["offset"]
        curved = sicn[lo: lo + len(b["tags"])]
        low = np.nonzero(~(curved > spec.min_sicn))[0]
        if len(low):
            straight = metrics.tet_sicn(coords, b["conn"][low, :4])
            n += int(np.sum(straight > spec.min_sicn))
    report["curved_only"] = n

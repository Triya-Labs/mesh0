"""Geometry operations replayed after every import (twin of apps/web/src/engine/operations.ts).

The operations are an ordered list in the project's mesh settings. Geometry, estimate and mesh jobs all import the
source file again, so each of them replays the list right after healing; that keeps the entity tags identical in
every job. An operation names its body by tag and fingerprint: the body is looked up again by the matcher of
remap.py, so a split survives a re-heal or a replaced CAD file as long as the body itself is still there.

Split: the body is fragmented with a planar face through `point` with normal `normal`, sized to cover the body. Both
halves are kept and share the cut face (a conformal interface), or only the half on the positive (normal) side or
the negative side.
"""
from __future__ import annotations

import math
from typing import Any

import gmsh

from ..remap import same_entity, scale_fingerprint


def _center(dim: int, tag: int) -> list[float]:
    try:
        return [float(v) for v in gmsh.model.occ.getCenterOfMass(dim, tag)]
    except Exception:
        bb = gmsh.model.getBoundingBox(dim, tag)
        return [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]


def _body_fingerprint(tag: int) -> dict[str, Any]:
    try:
        vol = float(gmsh.model.occ.getMass(3, tag))
    except Exception:
        vol = 0.0
    return {"type": "Volume", "centroid": _center(3, tag), "size": vol, "bbox": [float(v) for v in gmsh.model.getBoundingBox(3, tag)]}


def _model_diag() -> float:
    try:
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
        return math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) or 1.0
    except Exception:
        return 1.0


def resolve_body(ref: dict[str, Any], ratio: float = 1.0) -> tuple[str, int | None, list[int]]:
    """Find the body an operation refers to in the current model (same rules as remap.match_ref). ratio: the scale of
    this import over the scale the operation was defined at."""
    tag = int(ref.get("tag", -1))
    fp = scale_fingerprint(ref.get("fingerprint"), 3, ratio)
    vols = [t for _, t in gmsh.model.getEntities(3)]
    if not fp:
        return ("kept", tag, []) if tag in vols else ("unmatched", None, [])
    diag = _model_diag()
    if tag in vols and same_entity(fp, _body_fingerprint(tag), diag):
        return "kept", tag, []
    cands = [t for t in vols if same_entity(fp, _body_fingerprint(t), diag)]
    if len(cands) == 1:
        return "remapped", cands[0], []
    if len(cands) > 1:
        return "ambiguous", None, sorted(cands)
    return "unmatched", None, []


def _unit(v: list[float]) -> list[float] | None:
    n = math.sqrt(sum(c * c for c in v)) if len(v) == 3 else 0.0
    return [c / n for c in v] if n > 1e-12 else None


def _plane_face(point: list[float], normal: list[float], center: list[float], half: float) -> int:
    """A square face of side 2*half in the plane (point, normal), centred on the projection of `center`."""
    occ = gmsh.model.occ
    d = sum((center[i] - point[i]) * normal[i] for i in range(3))
    c = [center[i] - d * normal[i] for i in range(3)]
    face = occ.addRectangle(-half, -half, 0, 2 * half, 2 * half)
    # rotate +z onto the normal
    ax = [-normal[1], normal[0], 0.0]  # z x n
    s = math.sqrt(ax[0] ** 2 + ax[1] ** 2)
    if s > 1e-12:
        occ.rotate([(2, face)], 0, 0, 0, ax[0], ax[1], ax[2], math.atan2(s, normal[2]))
    elif normal[2] < 0:
        occ.rotate([(2, face)], 0, 0, 0, 1, 0, 0, math.pi)
    occ.translate([(2, face)], c[0], c[1], c[2])
    return face


def split_body(op: dict[str, Any], scale: float = 1.0) -> dict[str, Any]:
    occ = gmsh.model.occ
    ratio = scale / float(op.get("scale") or 1.0)
    status, tag, cands = resolve_body(op.get("body") or {}, ratio)
    res: dict[str, Any] = {"id": op.get("id", ""), "status": status, "body_tag": tag, "candidates": cands, "pieces": [], "message": ""}
    if tag is None:
        res["message"] = "The body to split was not found in this geometry." if status == "unmatched" else "More than one body looks like the one to split."
        return res
    n = _unit([float(v) for v in op.get("normal", [])])
    p = [float(v) * ratio for v in op.get("point", [])]
    if n is None or len(p) != 3:
        res.update(status="invalid", message="The split plane needs a point and a non-zero normal.")
        return res
    bb = gmsh.model.getBoundingBox(3, tag)
    half = math.sqrt((bb[3] - bb[0]) ** 2 + (bb[4] - bb[1]) ** 2 + (bb[5] - bb[2]) ** 2) or 1.0
    face = _plane_face(p, n, [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2], half)
    cad_name = gmsh.model.getEntityName(3, tag)
    _, out_map = occ.fragment([(3, tag)], [(2, face)])
    occ.synchronize()
    pieces = [t for d, t in out_map[0] if d == 3]
    # OCC keeps the STEP part name on one piece only: every piece is still that part (and keeps its NS_ tag)
    for t in pieces:
        if cad_name and not gmsh.model.getEntityName(3, t):
            gmsh.model.setEntityName(3, t, cad_name)
    # the parts of the plane outside the body are not geometry
    leftovers = [(2, t) for d, t in out_map[1] if d == 2 and len(gmsh.model.getAdjacencies(2, t)[0]) == 0]
    if leftovers:
        occ.remove(leftovers, recursive=True)
        occ.synchronize()
    if len(pieces) < 2:
        res.update(status="missed", pieces=pieces, body_tag=pieces[0] if pieces else tag, message="The plane does not cut the body.")
        return res
    keep = op.get("keep", "both")
    if keep in ("positive", "negative"):
        def side(t: int) -> float:
            c = _center(3, t)
            return sum((c[i] - p[i]) * n[i] for i in range(3))
        drop = [t for t in pieces if (side(t) > 0) != (keep == "positive")]
        if drop and len(drop) < len(pieces):
            occ.remove([(3, t) for t in drop], recursive=True)
            occ.synchronize()
            pieces = [t for t in pieces if t not in drop]
    res.update(status="applied" if status == "kept" else status, pieces=sorted(pieces))
    return res


def apply_operations(ops: list[dict[str, Any]], log=lambda *_: None, scale: float = 1.0,
                     done: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Replay the operations on the current (OpenCASCADE) model, imported at `scale`; one status per operation.

    done: statuses of the operations that ran earlier in the import (the virtual-topology kinds, right after healing:
    worker/virtual_topology.py), by operation id; they are reported in list order with the others."""
    results = []
    for op in ops:
        if done and op.get("id", "") in done:
            results.append(done[op.get("id", "")])
            continue
        if not op.get("enabled", True):
            results.append({"id": op.get("id", ""), "status": "disabled", "body_tag": None, "candidates": [], "pieces": [], "message": ""})
            continue
        try:
            if op.get("kind", "split") == "split":
                r = split_body(op, scale)
            else:
                r = {"id": op.get("id", ""), "status": "invalid", "body_tag": None, "candidates": [], "pieces": [], "message": f"Unknown operation {op.get('kind')}"}
        except Exception as e:  # pragma: no cover - depends on geometry
            r = {"id": op.get("id", ""), "status": "failed", "body_tag": None, "candidates": [], "pieces": [], "message": f"{type(e).__name__}: {e}"}
        if r["status"] not in ("applied", "remapped", "disabled"):
            log(f"Operation '{op.get('name', 'Split')}': {r['message'] or r['status']}", "warning")
        results.append(r)
    return results

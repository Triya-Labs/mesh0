"""The repair loop on arrays: measure, pick the operator for the cause, apply it on a copy of the patch, measure again,
keep only what is better (docs/qa-audit/WAVE_C_PLAN.md section 4).

Order:
1. surgery (repair/collapse.py: collapse, snap, peel) on the patch of every group of targets: the failing elements the
   surface mesh itself makes (short boundary edges, nodes on an opposite edge, flat elements on a face);
2. MMG with the surface frozen (repair/mmg.py, a child process under a time budget) on the patches that still hold a
   target inside the body (at most two nodes on the boundary). The PR-C2 spike measured no gain from MMG on anything
   else, so nothing else is handed to it.
The third operator of the plan, one re-mesh with a finer local size, needs the mesher and lives in the worker
(worker/repair_stage.py); it calls this loop again on the new mesh.

A patch result is kept only if it has fewer targets, the body's volume stays inside the contract, the element caps
hold (the job's cap per body, the contract's cap over the whole mesh) and it is never worse for the gate: no more
elements than before that the quality gate fails or warns about (metrics.tet_flagged). A mesh without a target is
returned as it is (the same object). Nothing here imports gmsh.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable

import numpy as np

from . import collapse as C
from . import mmg as MMG
from . import patch as P
from .metrics import tet_flagged, tet_sicn, tet_volume
from .spec import GATE_SICN_FAIL, RepairSpec

# all MMG children of one job together may take this long; a patch gets at most MMG_PATCH_BUDGET_S of it
MMG_BUDGET_S = 60.0
MMG_PATCH_BUDGET_S = 20.0
# a node of a required triangle may be this far from where it was after MMG, as a fraction of the body diagonal
MMG_REQUIRED_RTOL = 1e-12
OPERATOR_CAUSE = {"collapse": "short_boundary_edge", "snap": "overlapping_boundary_edges", "peel": "other", "mmg": "interior"}


@dataclass
class LoopResult:
    mesh: P.TetMesh                           # the repaired mesh (the input object itself when nothing was kept)
    changed: bool
    before: dict[str, Any]                    # report.counts blocks
    after: dict[str, Any]
    operators: list[dict[str, Any]] = field(default_factory=list)
    bodies: list[dict[str, Any]] = field(default_factory=list)
    largest_node_move: float = 0.0
    volume_before: float = 0.0
    volume_after: float = 0.0
    patches: dict[str, int] | None = None
    merged_corners: list[tuple[int, int]] = field(default_factory=list)   # mesh nodes (gone, kept): CAD vertices merged
    regions: list[dict[str, Any]] = field(default_factory=list)            # where elements were rewritten
    absorbed_faces: list[int] = field(default_factory=list)                # CAD faces that lost all their triangles
    absorbed_curves: list[int] = field(default_factory=list)               # CAD curves that lost all their edges
    left: dict[str, int] = field(default_factory=dict)                     # why the targets left were refused
    notes: list[str] = field(default_factory=list)
    seconds: float = 0.0


@dataclass
class _Replacement:
    patch: P.Patch
    tets: np.ndarray                          # in the numbering of xyz (the patch's own when xyz is None)
    xyz: np.ndarray | None = None
    origin: np.ndarray | None = None
    tris: np.ndarray | None = None            # None: the boundary of the patch is unchanged
    tri_face: np.ndarray | None = None
    edges: np.ndarray | None = None
    edge_curve: np.ndarray | None = None


def _rows_in(rows: np.ndarray, nodes: np.ndarray, n: int) -> np.ndarray:
    """Indices of the rows whose nodes all are among `nodes`."""
    if len(rows) == 0:
        return np.zeros(0, dtype=np.int64)
    inside = np.zeros(n, dtype=bool)
    inside[nodes] = True
    return np.nonzero(inside[rows].all(axis=1))[0]


def apply(mesh: P.TetMesh, replacements: list[_Replacement]) -> P.TetMesh:
    """The mesh with every patch replaced by its result. Elements and boundary rows outside the patches keep their
    order; new rows are appended; new nodes are appended; no node is removed or moved."""
    if not replacements:
        return mesh
    n = len(mesh.xyz)
    keep_tet = np.ones(len(mesh.tets), dtype=bool)
    keep_tri = np.ones(len(mesh.tris), dtype=bool)
    keep_edge = np.ones(len(mesh.edges), dtype=bool)
    xyz_new: list[np.ndarray] = []
    tets_new, body_new, tris_new, face_new, edges_new, curve_new = [], [], [], [], [], []
    next_node = n
    for r in replacements:
        p = r.patch
        keep_tet[p.elements] = False
        if r.xyz is None:
            to_mesh = p.nodes
        else:
            origin = r.origin if r.origin is not None else np.arange(len(r.xyz))
            kept = origin >= 0
            used = np.zeros(len(r.xyz), dtype=bool)
            used[r.tets.ravel()] = True
            fresh = np.nonzero(~kept & used)[0]
            to_mesh = np.full(len(r.xyz), -1, dtype=np.int64)
            to_mesh[kept] = p.nodes[origin[kept]]
            to_mesh[fresh] = next_node + np.arange(len(fresh))
            next_node += len(fresh)
            xyz_new.append(np.asarray(r.xyz, dtype=np.float64)[fresh])
        tets = to_mesh[r.tets]
        if (tets < 0).any():
            raise ValueError("a repaired element uses a node that is neither a patch node nor a new one")
        tets_new.append(tets)
        body_new.append(np.full(len(tets), p.body, dtype=mesh.tet_body.dtype))
        if r.tris is not None:
            cad = {tuple(sorted(t)) for t, f in zip(p.nodes[p.skin].tolist(), p.skin_face.tolist()) if f != P.INTERFACE}
            for i in _rows_in(mesh.tris, p.nodes, n):
                if tuple(sorted(mesh.tris[i].tolist())) in cad:
                    keep_tri[i] = False
            tris_new.append(to_mesh[r.tris])
            face_new.append(np.asarray(r.tri_face, dtype=np.int64))
            old = {(tuple(sorted(e)), int(c)) for e, c in zip(p.nodes[p.edges].tolist(), p.edge_curve.tolist())} if len(p.edges) else set()
            for i in _rows_in(mesh.edges, p.nodes, n):
                if (tuple(sorted(mesh.edges[i].tolist())), int(mesh.edge_curve[i])) in old:
                    keep_edge[i] = False
            if r.edges is not None and len(r.edges):
                edges_new.append(to_mesh[r.edges])
                curve_new.append(np.asarray(r.edge_curve, dtype=np.int64))

    def cat(old: np.ndarray, keep: np.ndarray, new: list[np.ndarray]) -> np.ndarray:
        return np.concatenate([old[keep]] + [np.asarray(x, dtype=old.dtype).reshape((-1,) + old.shape[1:]) for x in new])

    return replace(mesh, xyz=np.concatenate([mesh.xyz] + xyz_new) if xyz_new else mesh.xyz,
                   tets=cat(mesh.tets, keep_tet, tets_new), tet_body=cat(mesh.tet_body, keep_tet, body_new),
                   tris=cat(mesh.tris, keep_tri, tris_new), tri_face=cat(mesh.tri_face, keep_tri, face_new),
                   edges=cat(mesh.edges, keep_edge, edges_new), edge_curve=cat(mesh.edge_curve, keep_edge, curve_new))


def _counts(mesh: P.TetMesh, spec: RepairSpec) -> tuple[np.ndarray, dict[str, Any], list[str]]:
    from . import report as R
    sicn = tet_sicn(mesh.xyz, mesh.tets)
    targets = np.nonzero(C.target_mask(spec)(mesh.xyz, mesh.tets))[0]
    names = P.causes(mesh, targets) if len(targets) else []
    worst = float(np.nanmin(sicn)) if np.isfinite(sicn).any() else None
    return targets, R.counts(len(mesh.tets), len(targets), worst, P.count_causes(names)), names


def _body_boxes(mesh: P.TetMesh, bodies: np.ndarray) -> dict[int, float]:
    """Diagonal of the bounding box of every given body."""
    out = {}
    for b in bodies:
        nodes = np.unique(mesh.tets[mesh.tet_body == b])
        p = mesh.xyz[nodes]
        out[int(b)] = float(np.linalg.norm(p.max(axis=0) - p.min(axis=0))) if len(p) else 0.0
    return out


def _body_volumes(mesh: P.TetMesh) -> dict[int, float]:
    vol = tet_volume(mesh.xyz, mesh.tets)
    return {int(b): float(vol[mesh.tet_body == b].sum()) for b in np.unique(mesh.tet_body)}


def _region(p: P.Patch, rows: np.ndarray | None = None) -> dict[str, Any]:
    pts = p.xyz[np.unique(p.tets[p.seeds])] if len(p.seeds) else p.xyz
    centre = pts.mean(axis=0)
    return {"body": int(p.body), "center": [float(v) for v in centre],
            "radius": float(np.linalg.norm(pts - centre, axis=1).max()) if len(pts) else 0.0,
            "bbox": [float(v) for v in pts.min(axis=0)] + [float(v) for v in pts.max(axis=0)]}


def run(mesh: P.TetMesh, spec: RepairSpec, max_elements: dict[int, int] | int | None = None, use_mmg: bool = True,
        mmg_budget_s: float = MMG_BUDGET_S, scratch: str | None = None, log: Callable[[str], None] | None = None) -> LoopResult:
    """Repair the targets of the mesh. max_elements: the cap on the elements of a body after the repair ({body: cap},
    or one number for every body; the contract's own max_elements wins when it is smaller)."""
    from . import report as R
    t0 = time.monotonic()
    targets, before, _ = _counts(mesh, spec)
    volume = float(tet_volume(mesh.xyz, mesh.tets).sum())
    if len(targets) == 0:
        return LoopResult(mesh=mesh, changed=False, before=before, after=before, volume_before=volume, volume_after=volume,
                          seconds=time.monotonic() - t0)
    bodies = np.unique(mesh.tet_body[targets])
    diagonal = _body_boxes(mesh, bodies)
    vol0 = _body_volumes(mesh)
    size0 = {int(b): int((mesh.tet_body == b).sum()) for b in bodies}

    def cap(body: int) -> int | None:           # the job's cap on the elements of one body
        return max_elements.get(body) if isinstance(max_elements, dict) else max_elements

    def flagged(xyz: np.ndarray, tets: np.ndarray) -> int:
        """Elements the quality gate fails or warns about (rules on straight-sided tetrahedra)."""
        return int(tet_flagged(xyz, tets, GATE_SICN_FAIL).sum())

    operators: list[dict[str, Any]] = []
    notes: list[str] = []
    left: dict[str, int] = {}
    merged: list[tuple[int, int]] = []
    regions: list[dict[str, Any]] = []
    volume_used = {int(b): 0.0 for b in bodies}        # |volume change| of the body so far
    growth = {int(b): 0 for b in bodies}
    largest = 0.0

    def fits(p: P.Patch, tets_after: int, volume_change: float) -> str | None:
        b = int(p.body)
        limit = spec.max_volume_change_percent / 100.0 * abs(vol0[b])
        if volume_used[b] + abs(volume_change) > limit:
            return "the body's volume would change by more than the contract allows"
        more = tets_after - len(p.tets)
        c = cap(b)
        if c is not None and more > 0 and size0[b] + growth[b] + more > c:
            return "over the element cap of the body"
        if spec.max_elements is not None and more > 0 and len(mesh.tets) + sum(growth.values()) + more > spec.max_elements:
            return "over the element cap of the contract"
        return None

    def no_new_warnings(p: P.Patch, xyz: np.ndarray, tets: np.ndarray) -> str | None:
        """Never worse: a patch is not traded for one with more elements the gate fails or warns about."""
        if flagged(xyz, tets) > flagged(p.xyz, p.tets):
            return "more elements with a quality warning than before"
        return None

    # ---- 1. surgery ------------------------------------------------------------------------------------------------------
    t1 = time.monotonic()
    found = P.patches(mesh, targets)
    patch_counts = {"count": len(found), "rings": P.RINGS}
    for key in ("tetrahedra", "interface_triangles", "cad_triangles", "locked_triangles"):
        patch_counts[key] = int(sum(p.counts()[key] for p in found))
    kept: list[_Replacement] = []
    steps: list[dict[str, Any]] = []
    for p in found:
        res = C.repair_patch(p, spec, diagonal[int(p.body)])
        for reason, n in res.refused.items():
            left[reason] = left.get(reason, 0) + n
        if res.note:
            notes.append(f"body {p.body}: {res.note}")
        if not res.changed:
            continue
        change = float(tet_volume(p.xyz, res.tets).sum() - tet_volume(p.xyz, p.tets).sum())
        why = fits(p, len(res.tets), change) or no_new_warnings(p, p.xyz, res.tets)
        if why:
            notes.append(f"body {p.body}: collapse, snap and peel were dropped on a patch: {why}")
            continue
        volume_used[int(p.body)] += abs(change)
        growth[int(p.body)] += len(res.tets) - len(p.tets)
        kept.append(_Replacement(patch=p, tets=res.tets, tris=res.tris, tri_face=res.tri_face, edges=res.edges, edge_curve=res.edge_curve))
        for s in res.steps:
            steps.append({**s, "body": int(p.body)})
        merged += [(int(p.nodes[b]), int(p.nodes[a])) for b, a in res.merged_corners]
        regions.append(_region(p))
        largest = max(largest, res.largest_move)
    out = apply(mesh, kept)
    volume_now = volume
    surgery_seconds = time.monotonic() - t1
    for name in C.OPERATORS:
        own = [s for s in steps if s["op"] == name]
        if not own and not (name == "collapse" and not steps):
            continue
        vol_after = volume_now + sum(float(s["volume_change"]) for s in own) if own else volume_now
        row = R.operator_row(name, OPERATOR_CAUSE[name], sum(s["elements_before"] for s in own),
                             sum(s["targets_before"] for s in own), sum(s["targets_after"] for s in own),
                             max((s["move"] for s in own), default=0.0), volume_now, vol_after, bool(own),
                             surgery_seconds if name == "collapse" or not operators else 0.0,
                             note="" if own else _why_none(spec, left))
        row["steps"] = len(own)
        operators.append(row)
        volume_now = vol_after
    volume_now = float(tet_volume(out.xyz, out.tets).sum())

    # ---- 2. MMG on what is left inside the body ---------------------------------------------------------------------------
    targets_1, counts_1, names_1 = _counts(out, spec) if kept else (targets, before, P.causes(mesh, targets))
    inside = targets_1[np.asarray([n == "interior" for n in names_1], dtype=bool)] if len(targets_1) else targets_1
    if use_mmg and len(inside):
        t2 = time.monotonic()
        wanted = set(inside.tolist())
        tried = better = touched = fail_before = fail_after = 0
        reasons: dict[str, int] = {}
        mmg_kept: list[_Replacement] = []
        is_target = C.target_mask(spec)
        for p in P.patches(out, targets_1):
            if not wanted.intersection(p.elements[p.seeds].tolist()):
                continue
            remaining = mmg_budget_s - (time.monotonic() - t2)
            if remaining <= 0.5:
                reasons["budget"] = reasons.get("budget", 0) + 1
                continue
            tried += 1
            res = MMG.remesh_patch(p, budget_s=min(MMG_PATCH_BUDGET_S, remaining), freeze_surface=True, scratch=scratch)
            if not res.changed:
                reasons[res.reason or "no change"] = reasons.get(res.reason or "no change", 0) + 1
                continue
            bad_old, bad_new = int(is_target(p.xyz, p.tets).sum()), int(is_target(res.xyz, res.tets).sum())
            q_old, q_new = tet_sicn(p.xyz, p.tets), tet_sicn(res.xyz, res.tets)
            if (tet_volume(res.xyz, res.tets) <= 0).any() or res.required_shift > MMG_REQUIRED_RTOL * max(diagonal[int(p.body)], 1e-300):
                reasons["invalid result"] = reasons.get("invalid result", 0) + 1
                continue
            if not (bad_new < bad_old or (bad_new == bad_old and q_new.min() > q_old.min())):
                reasons["not better"] = reasons.get("not better", 0) + 1
                continue
            change = float(tet_volume(res.xyz, res.tets).sum() - tet_volume(p.xyz, p.tets).sum())
            why = fits(p, len(res.tets), change) or no_new_warnings(p, res.xyz, res.tets)
            if why:
                reasons[why] = reasons.get(why, 0) + 1
                continue
            volume_used[int(p.body)] += abs(change)
            growth[int(p.body)] += len(res.tets) - len(p.tets)
            mmg_kept.append(_Replacement(patch=p, tets=res.tets, xyz=res.xyz, origin=res.origin))
            regions.append(_region(p))
            better += 1
            touched += len(p.tets)
            fail_before += bad_old
            fail_after += bad_new
        if mmg_kept:
            out = apply(out, mmg_kept)
        vol_after = float(tet_volume(out.xyz, out.tets).sum())
        note = f"{better} of {tried} patch(es) better, surface frozen"
        if reasons:
            note += "; not kept: " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items()))
        row = R.operator_row("mmg", "interior", touched, fail_before, fail_after, 0.0, volume_now, vol_after, bool(mmg_kept),
                             time.monotonic() - t2, note=note)
        row["steps"] = better
        operators.append(row)
        volume_now = vol_after

    changed = out is not mesh
    targets_2, after, _ = _counts(out, spec) if changed else (targets, before, [])
    if changed and after["failing"] > before["failing"]:        # never worse, whatever the single steps said
        notes.append("the repaired mesh had more targets than the original and was dropped")
        out, changed, after, operators = mesh, False, before, [dict(o, kept=False) for o in operators]
        merged, regions, largest = [], [], 0.0
    vol1 = _body_volumes(out) if changed else vol0
    rows = []
    for b in bodies:
        b = int(b)
        own_before = int((mesh.tet_body[targets] == b).sum())
        own_after = int((out.tet_body[targets_2] == b).sum()) if changed else own_before
        rows.append({"body": b, "failing": own_after, "failing_before": own_before,
                     "volume_change_percent": float((vol1[b] - vol0[b]) / vol0[b] * 100.0) if vol0[b] else 0.0,
                     "diagonal": diagonal[b]})
    faces_gone = sorted(set(np.unique(mesh.tri_face).tolist()) - set(np.unique(out.tri_face).tolist())) if changed else []
    curves_gone = sorted(set(np.unique(mesh.edge_curve).tolist()) - set(np.unique(out.edge_curve).tolist())) if changed else []
    return LoopResult(mesh=out, changed=changed, before=before, after=after, operators=operators, bodies=rows,
                      largest_node_move=largest if changed else 0.0, volume_before=volume,
                      volume_after=float(tet_volume(out.xyz, out.tets).sum()) if changed else volume, patches=patch_counts,
                      merged_corners=merged, regions=regions, absorbed_faces=[int(f) for f in faces_gone],
                      absorbed_curves=[int(c) for c in curves_gone], left=left, notes=notes, seconds=time.monotonic() - t0)


def _why_none(spec: RepairSpec, left: dict[str, int]) -> str:
    if not spec.surface_may_move:
        return "the contract allows no deviation from the CAD: collapse and snap were not tried"
    if left:
        return "no step was kept: " + ", ".join(f"{k} ({v})" for k, v in sorted(left.items()))
    return "no step was kept"

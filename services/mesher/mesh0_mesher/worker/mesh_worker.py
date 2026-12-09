"""Mesh job: geometry -> settings -> gmsh -> quality/statistics -> viewer buffers -> solver exports.

Usage: python -m mesh0_mesher.worker.mesh_worker <job_dir>
input.json: {"source_path", "filename", "settings": MeshSettings, "out_dir", "mode": "mesh"|"estimate",
             "body_names": {tag: name}, "mesh_name": str}
"""
from __future__ import annotations

import json
import math
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np

from ..models import GlobalMeshSettings, MeshSettings
from . import connections, crash_guard, hex_sweep, high_order, instancing, intersect, ipc, part_cap, repair_stage, shell_mesh, wrap_stage
from .binary import pack
from .elements import CCX_SUPPORTED, FAMILY, GMSH_TYPES, PYRAMID_TYPES, WEDGE_QUADS, bilinear_centre_equation, diagonal_rotation, face_centre_equation, face_keys, hash_keys, hex_formulation_warning, solver_type, split_pyramids_centre, split_pyramids_quadratic, to_abaqus, unsupported_types
from .geometry_io import init_gmsh, load_geometry, model_bbox
from .inp_writer import renamed, write_inp
from .quality import compute_metrics, evaluate_gates, gate_masks, gate_summary, node_checks, summarize, viewer_values, worst_elements
from .scoped_controls import resolve_scoped_controls
from .sizing import PROXIMITY_PARALLEL, _face_normal, algorithm_3d_for, apply_global, build_fields, find_proximity, layer_heights, proximity_floor_notes, PRISM_CURVATURE_LOG, PRISM_DETERMINISTIC_LOG, for_prism_layers, proximity_limit, region_boxes, resolve_sizes, runs_deterministic, size_floor, threads_for

# M3-N1: the job manager relaunches a job whose worker crashed in Blossom quad recombination with this flag set
BLOSSOM_FALLBACK_WARNING = "Blossom quad recombination crashed; meshed with simple recombination instead."
BLOSSOM_RETRY = "blossom_recombination_crash: remeshed with simple recombination"
STAGE_LABELS = {"mesh_2d": "surface meshing", "mesh_3d": "volume meshing", "high_order": "quadratic element curving",
                "recombination": "quad recombination", "inflation": "the inflation layers",
                "repair_remesh": "the repair loop's re-mesh with a finer local size", "wrap": "the watertight wrap"}
# PR-C7: what a relaunch after a second crash runs with (crash_guard.ladder), as the summary's warnings and retries say it
FALLBACK_NOTES = {
    crash_guard.ISOLATE: ("every body was meshed on its own in a child process (one thread, Delaunay)",
                          "bodies meshed on their own in child processes"),
    crash_guard.OTHER_SURFACE: ("remeshed with the MeshAdapt surface algorithm (one thread, Delaunay)",
                                "remeshed with the MeshAdapt surface algorithm"),
    crash_guard.NO_OPTIMISATION: ("remeshed without optimisation of the volume mesh (one thread, Delaunay)",
                                  "remeshed without volume optimisation"),
    crash_guard.WITHOUT_LAYERS: ("remeshed without inflation layers on any body", "remeshed without inflation layers"),
}


def announce(stage: str | None, fallback: str | None = None, budget_s: float | None = None) -> None:
    """Tell the job manager which risky stage runs now (PR-P2 crash guard): if the worker dies on a signal, or the stage
    overruns budget_s, the job is relaunched once with input.json "stage_fallback" = {"stage", "fallback", "reason"}.
    fallback None: the stage has no fallback (a crash fails the job). stage None: no risky stage is running."""
    ipc.emit("stage", stage=stage, fallback=fallback, budget_s=budget_s)

# global settings of the last _run attempt after its inflation plan (prism layers force a deterministic run only when a
# body extrudes): main() decides its retry from what actually ran
LAST_RUN: dict[str, Any] = {}
# the helper child that loads the OCP kernel for the sweep analysis of a hex job (started by main() before gmsh)
HELPER: dict[str, Any] = {}

EXPORTS = {"inp": "mesh.inp", "msh": "mesh.msh", "vtk": "mesh.vtk", "unv": "mesh.unv", "bdf": "mesh.bdf"}


# ----------------------------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------------------------
def _entity_sets():
    import gmsh

    return (
        {t for _, t in gmsh.model.getEntities(2)},
        {t for _, t in gmsh.model.getEntities(1)},
        {t for _, t in gmsh.model.getEntities(3)},
        {t for _, t in gmsh.model.getEntities(0)},
    )


MAX_LAYER_FRACTION = 0.08  # total layer thickness vs. the body's smallest extent; beyond this the offset surface self-intersects


def _outward(v: int, p: np.ndarray, n: np.ndarray, eps: float) -> np.ndarray | None:
    """n turned to point out of body v at p (material behind it), by testing the points p -/+ eps n."""
    import gmsh

    if gmsh.model.isInside(3, v, (p - eps * n).tolist()) and not gmsh.model.isInside(3, v, (p + eps * n).tolist()):
        return n
    if gmsh.model.isInside(3, v, (p + eps * n).tolist()) and not gmsh.model.isInside(3, v, (p - eps * n).tolist()):
        return -n
    return None


def convex_radius(v: int, faces: list[int]) -> float | None:
    """Smallest radius of curvature among the given faces of body v where the surface curves around the body's inside
    (an outer fillet, a boss, the outside of a tube): offset surfaces grown inward converge there and cross once the
    stack is thicker than the radius. Faces that curve away from the inside (a hole, an inner fillet) do not limit it.

    The sign of gmsh's principal curvatures does not follow the face's orientation in the body, so the side of the
    centre of curvature is found geometrically: of the two candidates p -/+ r n_out, the centre is the one that stays at
    distance r from a second point of the face along the principal direction."""
    import gmsh

    best: float | None = None
    for f in faces:
        if gmsh.model.getType(2, f) == "Plane":
            continue
        try:
            lo, hi = gmsh.model.getParametrizationBounds(2, f)
            uv = [c for i in (1, 2, 3) for j in (1, 2, 3)
                  for c in (lo[0] + (hi[0] - lo[0]) * i / 4, lo[1] + (hi[1] - lo[1]) * j / 4)]
            kmax, kmin, dmax, dmin = gmsh.model.getPrincipalCurvatures(f, uv)
            xyz = np.reshape(gmsh.model.getValue(2, f, uv), (-1, 3))
            nrm = np.reshape(gmsh.model.getNormal(f, uv), (-1, 3))
        except Exception:
            continue
        dirs = (np.reshape(dmax, (-1, 3)), np.reshape(dmin, (-1, 3)))
        for i, p in enumerate(xyz):
            for k, d in ((kmax[i], dirs[0][i]), (kmin[i], dirs[1][i])):
                if not math.isfinite(k) or abs(k) < 1e-12 or (best is not None and 1.0 / abs(k) >= best):
                    continue
                r = 1.0 / abs(k)
                n = _outward(v, p, nrm[i], 1e-3 * r)
                dl = float(np.linalg.norm(d))
                if n is None or dl == 0:
                    continue
                try:
                    q = np.array(gmsh.model.getClosestPoint(2, f, (p + 0.3 * r * d / dl).tolist())[0][:3])
                except Exception:
                    continue
                c_in, c_out = p - r * n, p + r * n
                if abs(np.linalg.norm(c_in - q) - r) < abs(np.linalg.norm(c_out - q) - r):
                    best = r
    return best


def wall_gaps(v: int, faces: list[int], proximity: list[tuple[int, int, float]]) -> list[float]:
    """Thicknesses of the walls of body v that touch a selected face: proximity pairs (find_proximity) whose faces
    face away from each other with material between them (layers grown inward from both meet in the middle). A slot
    (air between the faces) or a step (faces facing the same way) does not limit inward layers.

    The material test uses the middle of the gap between the centre of face a and its projection on face b: the
    closest points of the pair often lie on a shared rim, where an inside test is ambiguous."""
    import gmsh

    sel = set(faces)
    mine = {abs(t) for _, t in gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False)}
    out: list[float] = []
    for a, b, gap in proximity:
        if (a not in sel and b not in sel) or a not in mine or b not in mine:
            continue
        try:
            d, x1, y1, z1, x2, y2, z2 = gmsh.model.occ.getDistance(2, a, 2, b)
            na, nb = _face_normal(a, [x1, y1, z1]), _face_normal(b, [x2, y2, z2])
            if na is None or nb is None or float(np.dot(na, nb)) > -PROXIMITY_PARALLEL:
                continue  # facing the same way: a step, not a wall
            lo, hi = gmsh.model.getParametrizationBounds(2, a)
            ca = np.array(gmsh.model.getValue(2, a, [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2]))
            cb = np.array(gmsh.model.getClosestPoint(2, b, ca.tolist())[0][:3])
            mid = (ca + cb) / 2 if np.linalg.norm(cb - ca) <= 1.5 * gap else (np.array([x1, y1, z1]) + np.array([x2, y2, z2])) / 2
            if gmsh.model.isInside(3, v, mid.tolist()):
                out.append(gap)
        except Exception:
            continue
    return out


def layer_limit(v: int, faces: list[int], proximity: list[tuple[int, int, float]]) -> tuple[float, str] | None:
    """The local thickness cap of the layer stack on body v (D7), with the reason: half the thinnest wall (layers from
    both sides meet in the middle) that touches a selected face, or the smallest convex radius of a selected face."""
    out: list[tuple[float, str]] = []
    gaps = wall_gaps(v, faces, proximity)
    if gaps:
        out.append((min(gaps) / 2, f"half the thinnest wall between its faces ({min(gaps):.4g})"))
    r = convex_radius(v, faces)
    if r is not None:
        out.append((r, f"the smallest radius of a curved face the layers grow into ({r:.4g})"))
    return min(out) if out else None


# Budget of a body-scoped graded fallback (decision D4, plan 2.4): its near-wall size grows until the body's estimated
# element count fits this share of the per-part cap. Estimate: a graded band over the body surface A at wall size w
# gives ~C_S A / w^2 tets (C_S calibrated on the pilot blow-ups: 5.8 chess_clock, 15 knight, 29 gt2_pulley; the
# largest is used), plus the core at the global maximum size H, ~8.5 V / H^3 (regular tets of edge H).
FALLBACK_CAP_SHARE = 0.7
FALLBACK_C_S = 30.0
CORE_TETS_PER_H3 = 8.5


def fallback_tets(area: float, volume: float, wall: float, hmax: float) -> float:
    """Estimated tets of a body graded towards its whole surface at near-wall size wall (see FALLBACK_C_S)."""
    return FALLBACK_C_S * area / wall ** 2 + CORE_TETS_PER_H3 * volume / hmax ** 3


def fallback_wall(area: float, volume: float, hmax: float, budget: float) -> float:
    """Smallest near-wall size whose fallback_tets estimate fits budget (never above hmax)."""
    room = max(budget - CORE_TETS_PER_H3 * volume / hmax ** 3, 0.1 * budget)
    return min(hmax, math.sqrt(FALLBACK_C_S * area / room))


def _plan_inflation(settings: MeshSettings, diag: float, hmin: float, warnings: list[str], hmax: float | None = None,
                    cap_tets: int | None = None) -> tuple[dict[int, dict[str, Any]], dict[str, float | None]]:
    """Decide per body, before anything is meshed, whether its prism_layers controls are extruded or fall back to graded
    near-wall refinement (F-20: the fallbacks must exist as size fields before the surface mesh).

    Returns ({body: {faces, heights, layers, controls}}, {control id that falls back: its graded wall size}). A
    face-scoped control keeps its first-layer thickness as the wall size (None). A body-scoped one grades the whole
    body surface, which at a first-layer thickness of a few tenths of a millimetre means millions of elements, so its
    wall size is the layer stack's total height, never below the global minimum size hmin, and with hmax and cap_tets
    given, raised until the body's estimated element count fits FALLBACK_CAP_SHARE of the per-part cap (D4)."""
    import gmsh

    plan: dict[int, dict[str, Any]] = {}
    fallbacks: dict[str, float | None] = {}
    controls = [c for c in settings.inflation_controls if c.enabled and c.method == "prism_layers"]
    if not controls:
        return plan, fallbacks
    proximity: list[tuple[int, int, float]] | None = None
    scope = {c.id: c.scope for c in controls}
    stacks = {c.id: layer_heights(c.first_layer_thickness, c.growth_rate, c.num_layers)[-1] for c in controls}

    names = {c.id: c.name for c in controls}
    raises: dict[str, tuple[float, list[int]]] = {}  # control -> (requested wall size, bodies whose budget raised it)

    def budget_wall(v: int) -> float | None:
        """Near-wall size that keeps body v under the cap budget (None without a cap or when OCC has no mass)."""
        if not cap_tets or not hmax:
            return None
        try:
            V = float(gmsh.model.occ.getMass(3, v))
            A = sum(float(gmsh.model.occ.getMass(2, abs(t))) for _, t in
                    gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False))
        except Exception:
            return None
        return fallback_wall(A, V, hmax, FALLBACK_CAP_SHARE * cap_tets) if A > 0 else None

    def fall(ids: list[str], v: int) -> str:
        fit = budget_wall(v)
        raised = False
        for i in ids:
            if scope[i] != "body":
                fallbacks[i] = None
                continue
            want = max(stacks[i], hmin)
            used = max(want, fit) if fit else want
            fallbacks[i] = max(used, fallbacks.get(i) or 0.0)
            if fit and fit > want * (1 + 1e-9):
                raised = True
                raises.setdefault(i, (want, []))[1].append(v)
        walls = sorted({fallbacks[i] for i in ids if fallbacks[i] is not None})
        return (f" (near-wall size {', '.join(f'{w:.4g}' for w in walls)}: the layer stack's height or the global minimum size"
                f"{', raised to fit the per-part cap' if raised else ''})") if walls else ""

    for v in [t for _, t in gmsh.model.getEntities(3)]:
        bnd = gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False)
        vfaces = sorted({abs(t) for _, t in bnd})
        sel: list[int] = []
        first, growth, nlay = None, None, None
        used: list[str] = []
        for c in controls:
            body_scoped = c.scope == "body" and any(e.dim == 3 and e.tag == v for e in c.entities)
            face_scoped = [e.tag for e in c.entities if e.dim == 2 and e.tag in vfaces] if c.scope == "faces" else []
            if not body_scoped and not face_scoped:
                continue
            sel = vfaces if body_scoped else sel + face_scoped
            used.append(c.id)
            if first is None:
                first, growth, nlay = c.first_layer_thickness, c.growth_rate, c.num_layers
        sel = sorted(set(sel))
        if not sel or first is None:
            continue
        # faces shared with another body (conformal interfaces) cannot carry one-sided prism layers
        shared = [f for f in sel if len(gmsh.model.getAdjacencies(2, f)[0]) > 1]
        if shared:
            warnings.append(f"Body {v}: {len(shared)} interface face(s) shared with another body were excluded from the inflation layers.")
            sel = [f for f in sel if f not in shared]
            if not sel:
                fall(used, v)
                continue
        if len(sel) != len(vfaces):
            warnings.append(
                f"Body {v}: inflation on a subset of faces uses graded near-wall refinement (extruded prism layers need the whole body surface)."
            )
            fall(used, v)
            continue
        heights = layer_heights(first, growth, nlay)
        bb = gmsh.model.getBoundingBox(3, v)
        extent = min(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2])
        if heights[-1] > MAX_LAYER_FRACTION * extent:
            warnings.append(
                f"Body {v}: total inflation thickness {heights[-1]:.4g} exceeds {MAX_LAYER_FRACTION:.0%} of the body's smallest extent "
                f"({extent:.4g}); prism layers would self-intersect, so graded near-wall refinement was used instead{fall(used, v)}."
            )
            continue
        # local cap (D7): layers grown from facing walls meet in the middle of a gap, and inward offsets of a convex
        # face cross at its centre of curvature
        if proximity is None:
            proximity = find_proximity(2 * max(stacks.values()) * (1 + 1e-6), diag)
        lim = layer_limit(v, sel, proximity)
        if lim is not None and heights[-1] > lim[0]:
            warnings.append(
                f"Body {v}: total inflation thickness {heights[-1]:.4g} exceeds {lim[1]}; prism layers would collide there, "
                f"so graded near-wall refinement was used instead{fall(used, v)}."
            )
            continue
        plan[v] = {"faces": sel, "heights": heights, "layers": nlay, "controls": used}
    for i, (want, bodies) in raises.items():
        warnings.append(
            f"Inflation '{names[i]}': graded near-wall size raised from {want:.4g} to {fallbacks[i]:.4g} so that "
            f"bod{'y' if len(bodies) == 1 else 'ies'} {', '.join(map(str, bodies))} stay{'s' if len(bodies) == 1 else ''} under the "
            f"per-part cap of {cap_tets:,} elements (graded refinement covers the whole body surface at this size).")
    return plan, fallbacks


def with_graded(settings: MeshSettings, fallbacks: dict[str, float | None]) -> MeshSettings:
    """Settings whose prism_layers controls in fallbacks are converted to graded near-wall refinement; a wall size
    replaces the control's layer stack by one graded layer of that thickness (see _plan_inflation)."""
    def conv(c):
        if c.method != "prism_layers" or c.id not in fallbacks:
            return c
        wall = fallbacks[c.id]
        upd: dict[str, Any] = {"method": "graded_refinement"}
        if wall is not None:
            upd.update(first_layer_thickness=wall, num_layers=1)
        return c.model_copy(update=upd)
    return settings.model_copy(update={"inflation_controls": [conv(c) for c in settings.inflation_controls]})


def without_layers(settings: MeshSettings) -> MeshSettings:
    """Settings with every prism_layers control switched off (the no-layers retry, D7)."""
    return settings.model_copy(update={"inflation_controls": [
        c.model_copy(update={"enabled": False}) if c.method == "prism_layers" else c for c in settings.inflation_controls]})


def _prism_layers(plan: dict[int, dict[str, Any]]) -> dict[int, list[int]]:
    """Extrude true boundary layers *into* each planned body from its whole surface (needs the surface mesh).

    Returns {original volume: [replacement volumes]}. A failed extrusion raises InflationError, and main() remeshes
    once without layers."""
    import gmsh

    replaced: dict[int, list[int]] = {}
    for v, p in plan.items():
        sel, heights, nlay = p["faces"], p["heights"], p["layers"]
        try:
            # negative surface tags extrude along the inward normal (OCC solid faces point outward)
            ext = gmsh.model.geo.extrudeBoundaryLayer([(2, -f) for f in sel], [1] * nlay, heights, recombine=True)
            tops = [ext[i] for i in range(len(ext) - 1) if ext[i][0] == 2 and ext[i + 1][0] == 3]
            bl_vols = [e[1] for e in ext if e[0] == 3]
            gmsh.model.geo.synchronize()
            gmsh.model.removeEntities([(3, v)], recursive=False)
            sl = gmsh.model.geo.addSurfaceLoop([t for _, t in tops])  # whole body: the layer tops close the core
            nv = gmsh.model.geo.addVolume([sl])
            gmsh.model.geo.synchronize()
        except Exception as e:
            raise InflationError(str(e), layered=[v]) from e
        replaced[v] = bl_vols + [nv]
        ipc.log(f"Inflation: {nlay} layers on {len(sel)} face(s) of body {v} (prisms)")
    return replaced


def _physical_groups(settings: MeshSettings, body_names: dict[int, str], replaced: dict[int, list[int]], warnings: list[str]) -> dict[str, Any]:
    import gmsh

    gmsh.model.removePhysicalGroups()
    groups: dict[str, Any] = {"bodies": [], "selections": []}
    body_tags = sorted({t for _, t in gmsh.model.getEntities(3)})
    assigned: set[int] = set()
    for orig, name in body_names.items():
        tags = replaced.get(int(orig), [int(orig)])
        tags = [t for t in tags if t in body_tags]
        if not tags:
            continue
        pg = gmsh.model.addPhysicalGroup(3, tags, name=f"Body_{name}")
        groups["bodies"].append({"tag": int(orig), "name": name, "physical": pg, "volumes": tags})
        assigned.update(tags)
    for t in body_tags:
        if t not in assigned:
            pg = gmsh.model.addPhysicalGroup(3, [t], name=f"Body_{t}")
            groups["bodies"].append({"tag": t, "name": f"Body {t}", "physical": pg, "volumes": [t]})
    for sel in settings.named_selections:
        bydim: dict[int, list[int]] = {}
        for e in sel.entities:
            bydim.setdefault(e.dim, []).append(e.tag)
        for dim, tags in bydim.items():
            existing = {t for _, t in gmsh.model.getEntities(dim)}
            tags = [t for t in tags if t in existing]
            if not tags:
                warnings.append(f"Named selection '{sel.name}': entities no longer exist after healing")
                continue
            gmsh.model.addPhysicalGroup(dim, tags, name=sel.name)
            groups["selections"].append({"name": sel.name, "dim": dim, "tags": tags})
    return groups


def _tie_surfaces(ties: list[dict[str, Any]], face_elements: dict[int, np.ndarray], groups: dict[str, Any],
                  surfaces: dict[str, list[tuple[int, int]]], dim: int, warnings: list[str],
                  elem_body: np.ndarray | None = None, kind: str = "tie") -> list[dict[str, Any]]:
    """A *SURFACE for each side of every tied interface (touching bodies of different share-topology groups, and a
    swept body with each neighbour) and the *TIE that joins them. The slave is the side with the smaller area; for
    equal areas, the finer mesh. A tie marked "shared" (worker/hex_sweep.py) names faces that both bodies use: such a
    face carries the element faces of both, and elem_body (element -> index in groups["bodies"]) tells them apart.
    kind "contact" (worker/connections.py): the same two surfaces per interface, named CONTACT<k>_SLAVE / _MASTER, for
    a *CONTACT PAIR; nothing is said about ties then. Every row carries "index", its place in `ties`."""
    import gmsh

    if not ties:
        return []
    if dim != 3:
        warnings.append("Tied interfaces between body groups need a volume mesh; no *TIE was written." if kind == "tie" else
                        "Contact between bodies needs a volume mesh; no *CONTACT PAIR was written.")
        return []
    prefix, word = ("TIE", "Tie") if kind == "tie" else ("CONTACT", "Contact")
    name_of = {g["tag"]: g["name"] for g in groups["bodies"]}
    index_of = {g["tag"]: bi for bi, g in enumerate(groups["bodies"])}
    out: list[dict[str, Any]] = []
    for ti, t in enumerate(ties):
        sides = []
        for body, faces in ((t["a"], t["faces_a"]), (t["b"], t["faces_b"])):
            fl = [face_elements[f] for f in faces if f in face_elements]
            fe = np.concatenate(fl) if fl else np.zeros((0, 2), dtype=np.int64)
            fe = fe[fe[:, 0] != 0xFFFFFFFF]
            if t.get("shared") and elem_body is not None and len(fe):
                fe = fe[elem_body[fe[:, 0]] == index_of.get(body, -1)]
            area = 0.0
            for f in faces:
                try:
                    area += float(gmsh.model.occ.getMass(2, f))
                except Exception:
                    pass
            sides.append({"body": body, "faces": [(int(e) + 1, int(l) + 1) for e, l in np.unique(fe, axis=0)], "area": area})
        if not sides[0]["faces"] or not sides[1]["faces"]:
            continue  # a body that is not meshed (Bodies to mesh)
        a, b = sides
        if abs(a["area"] - b["area"]) <= 1e-6 * max(a["area"], b["area"]):
            slave, master = (a, b) if len(a["faces"]) >= len(b["faces"]) else (b, a)
        else:
            slave, master = (a, b) if a["area"] < b["area"] else (b, a)
        k = len(out) + 1
        surfaces[f"{prefix}{k}_SLAVE"] = slave["faces"]
        surfaces[f"{prefix}{k}_MASTER"] = master["faces"]
        ns, nm = name_of.get(slave["body"], f"Body {slave['body']}"), name_of.get(master["body"], f"Body {master['body']}")
        if t.get("shared"):
            why = "a swept body and its neighbour (no shared nodes)"
        elif t.get("why"):
            why = t["why"]      # worker/connections.py: an interface the user chose to tie or to put in contact
        else:
            why = "bodies in different share-topology groups"
        out.append({"name": f"{prefix}{k}", "slave": f"{prefix}{k}_SLAVE", "master": f"{prefix}{k}_MASTER", "shared": bool(t.get("shared")),
                    "comment": f"{word} {k}: {ns} (slave) to {nm} (master), {why}", "index": ti})
    if out and kind == "tie":
        n_sw = sum(1 for o in out if o["shared"])
        ipc.log(f"Tied interfaces: {len(out)} *TIE" + (f" ({n_sw} between a swept body and a neighbour)" if n_sw else " between body groups"))
    return out


def _tie_nodes(ties: list[dict[str, Any]], lut: np.ndarray) -> np.ndarray:
    """Compact ids (0-based) of the mesh nodes on both sides of every tied interface (faces with their boundary)."""
    import gmsh

    parts = []
    for t in ties:
        for f in list(t["faces_a"]) + list(t["faces_b"]):
            try:
                nt, _, _ = gmsh.model.mesh.getNodes(2, int(f), includeBoundary=True)
            except Exception:
                continue
            ids = _ids(lut, nt)
            parts.append(ids[ids >= 0])
    return np.unique(np.concatenate(parts)) if parts else np.zeros(0, dtype=np.int64)


def solver_name_warnings(names: dict[str, dict[str, str]], groups: dict[str, Any]) -> list[str]:
    """One warning listing the body and selection names the deck had to change (beyond case and spaces)."""
    changed: list[str] = []
    for g in groups["bodies"]:
        key = f"BODY_{g['name']}"
        w = names["elset"].get(key)
        if w and renamed(key, w):
            changed.append(f"body '{g['name']}' -> {w}")
    for sel in dict.fromkeys(s["name"] for s in groups["selections"]):
        for kind in ("nset", "elset", "surface"):
            w = names[kind].get(sel)
            if w:
                if renamed(sel, w):
                    changed.append(f"selection '{sel}' -> {w}")
                break
    if not changed:
        return []
    return ["Names changed for CalculiX, which takes only letters, digits, _ and - (up to 70 characters, not starting "
            "with a digit): " + "; ".join(changed) + "."]


def _dof(blocks: list[dict[str, Any]], n_nodes: int) -> int:
    """Degrees of freedom of a deck with shell elements: six at every node of a shell element, three elsewhere."""
    shell = [b["conn"].ravel() for b in blocks if b["dim"] == 2]
    n_shell = int(len(np.unique(np.concatenate(shell)))) if shell else 0
    return 3 * int(n_nodes) + 3 * n_shell


def _collect_mesh(order: int, faces: list[int] | None = None):
    """Gather nodes and element blocks (3D if present else 2D) in a compact numbering. faces (PR-D4, shells beside
    solids): surfaces whose 2D elements are elements of their own (shells), collected beside the 3D ones.

    Only nodes the collected elements use are kept (virtual-topology and inflation-layer leftovers, curve nodes of a
    surface outside every volume, ...): quality, deck and viewer never see a free node. Returns the coordinates, a
    lookup table gmsh node tag -> compact id (-1 for a dropped node, see `_ids`), the blocks and the dimension."""
    import gmsh

    ntags, coords, _ = gmsh.model.mesh.getNodes()
    ntags = np.asarray(ntags, dtype=np.int64)
    coords = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
    sorter = np.argsort(ntags)
    ntags_sorted = ntags[sorter]
    coords = coords[sorter]
    # compact id: position in sorted tags (+1 for 1-based solver ids); dense lookup table (tags are near-contiguous)
    lut = np.full(int(ntags_sorted[-1]) + 1 if len(ntags_sorted) else 1, -1, dtype=np.int64)
    lut[ntags_sorted] = np.arange(len(ntags_sorted))

    def compact(tags: np.ndarray) -> np.ndarray:
        return lut[tags]

    dim = 3 if gmsh.model.getEntities(3) and len(gmsh.model.mesh.getElements(3)[0]) else 2
    etypes, etags, enodes = gmsh.model.mesh.getElements(dim)
    blocks = []
    for et, tg, nd in zip(etypes, etags, enodes):
        et = int(et)
        if et not in GMSH_TYPES:
            continue
        ccx, _, nn, nc, _ = GMSH_TYPES[et]
        tg = np.asarray(tg, dtype=np.int64)
        conn = compact(np.asarray(nd, dtype=np.int64)).reshape(len(tg), nn)
        blocks.append({"gmsh_type": et, "ccx": ccx, "tags": tg, "conn": conn, "corners": nc, "nodes": nn, "dim": dim})
    # order: tets, hexes, wedges, pyramids, then 2D
    rank = {4: 0, 11: 0, 5: 1, 17: 1, 12: 1, 6: 2, 18: 2, 13: 2, 7: 3, 19: 3, 14: 3}
    if faces and dim == 3:
        by_type: dict[int, tuple[list[np.ndarray], list[np.ndarray]]] = {}
        for f in faces:
            for et, tg, nd in zip(*gmsh.model.mesh.getElements(2, int(f))):
                if int(et) in GMSH_TYPES and len(tg):
                    row = by_type.setdefault(int(et), ([], []))
                    row[0].append(np.asarray(tg, dtype=np.int64))
                    row[1].append(np.asarray(nd, dtype=np.int64))
        for et, (tgs, nds) in sorted(by_type.items()):
            ccx, _, nn, nc, _ = GMSH_TYPES[et]
            tg = np.concatenate(tgs)
            nd = np.concatenate(nds).reshape(len(tg), nn)
            o = np.argsort(tg, kind="stable")
            blocks.append({"gmsh_type": et, "ccx": ccx, "tags": tg[o], "conn": compact(nd[o]), "corners": nc, "nodes": nn, "dim": 2})
    blocks.sort(key=lambda b: rank.get(b["gmsh_type"], 9))
    off = 0
    for b in blocks:
        b["offset"] = off
        off += len(b["tags"])
    coords, lut = compact_nodes(coords, lut, [b["conn"] for b in blocks])
    return coords, lut, blocks, dim


def compact_nodes(coords: np.ndarray, lut: np.ndarray, conns: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Drop the nodes no connectivity uses; renumber the connectivities in place (keeping the order of the kept
    nodes) and return the kept coordinates and the lookup table composed with the renumbering (-1 = dropped)."""
    used = np.zeros(len(coords), dtype=bool)
    for c in conns:
        used[c.ravel()] = True
    if used.all():
        return coords, lut
    new_id = np.full(len(coords), -1, dtype=np.int64)
    new_id[used] = np.arange(int(used.sum()))
    for c in conns:
        c[...] = new_id[c]
    lut = np.where(lut >= 0, new_id[np.maximum(lut, 0)], -1)
    return coords[used], lut


def _ids(lut: np.ndarray, tags) -> np.ndarray:
    """Compact ids (0-based) of gmsh node tags; -1 for nodes that are not in the compact numbering."""
    tags = np.asarray(tags, dtype=np.int64)
    out = np.full(tags.shape, -1, dtype=np.int64)
    ok = (tags >= 0) & (tags < len(lut))
    out[ok] = lut[tags[ok]]
    return out


def _skin(blocks, dim: int, coords: np.ndarray, lut: np.ndarray, shell_faces: set[int] | None = None):
    """Boundary faces of the volume mesh -> triangles, parent element, local face, geometric face tag.
    shell_faces (PR-D4, shells beside solids): surfaces whose 2D elements are shell elements of the deck; they are
    drawn with their own element as parent (local face 0) and are not boundary faces of a solid (face_elements)."""
    import gmsh

    shell_index: dict[int, tuple[np.ndarray, int]] = {b["gmsh_type"]: (b["tags"], b["offset"]) for b in blocks if b["dim"] == 2} if shell_faces else {}

    if dim == 3:
        all_keys, all_local, all_parent, all_nn = [], [], [], []
        for b in blocks:
            if b["dim"] != 3:
                continue        # shell elements beside the solids (PR-D4) have no faces of a volume
            fam = FAMILY[b["gmsh_type"]]
            corners = b["conn"][:, : b["corners"]] + 1  # 1-based for hashing (0 = padding)
            keys, local = face_keys(corners, fam)
            nf = len(keys) // len(corners)
            all_keys.append(keys)
            all_local.append(local)
            all_parent.append(np.repeat(np.arange(len(corners)) + b["offset"], nf))
        keys = np.concatenate(all_keys)
        local = np.concatenate(all_local)
        parent = np.concatenate(all_parent)
        h = hash_keys(keys)
        uniq, idx, counts = np.unique(h, return_index=True, return_counts=True)
        bidx = idx[counts == 1]
        bkeys = keys[bidx]
        bparent = parent[bidx]
        blocal = local[bidx]
        bhash = h[bidx]
    else:
        bkeys = np.zeros((0, 4), dtype=np.int64)
        bparent = np.zeros(0, dtype=np.int64)
        blocal = np.zeros(0, dtype=np.int8)
        bhash = np.zeros(0, dtype=np.uint64)

    # map geometric faces -> boundary faces using the 2D elements of each surface entity
    order = np.argsort(bhash)
    bhash_sorted = bhash[order]
    tris, tri_face, tri_elem, tri_local, tri_flag = [], [], [], [], []
    surf_elem_blocks = []  # for surface-only meshes
    face_elements: dict[int, np.ndarray] = {}
    for _, f in gmsh.model.getEntities(2):
        etypes, etags, enodes = gmsh.model.mesh.getElements(2, f)
        for et, tg, nd in zip(etypes, etags, enodes):
            et = int(et)
            if et not in GMSH_TYPES:
                continue
            nn, nc = GMSH_TYPES[et][2], GMSH_TYPES[et][3]
            nd = _ids(lut, nd).reshape(-1, nn)
            corners = nd[:, :nc]
            used = (corners >= 0).all(axis=1)
            corners = corners[used]  # surface elements whose nodes no volume element uses
            if not len(corners):
                continue
            if shell_faces and f in shell_faces:
                tags, off = shell_index.get(et, (np.zeros(0, dtype=np.int64), 0))
                tg_used = np.asarray(tg, dtype=np.int64)[used]
                par = off + np.clip(np.searchsorted(tags, tg_used), 0, max(len(tags) - 1, 0))
                loc = np.zeros(len(corners), dtype=np.int8)
            elif dim == 3:
                key = np.zeros((len(corners), 4), dtype=np.int64)
                key[:, 4 - nc:] = np.sort(corners + 1, axis=1)
                hh = hash_keys(key)
                pos = np.searchsorted(bhash_sorted, hh)
                pos = np.clip(pos, 0, max(0, len(bhash_sorted) - 1))
                ok = (len(bhash_sorted) > 0) & (bhash_sorted[pos] == hh)
                if not np.any(ok):
                    continue  # interior interface between bodies: not part of the skin
                corners = corners[ok]
                par = bparent[order[pos[ok]]]
                loc = blocal[order[pos[ok]]]
            else:
                par = np.full(len(corners), 0xFFFFFFFF, dtype=np.int64)
                loc = np.zeros(len(corners), dtype=np.int8)
            if nc == 3:
                tris.append(corners)
                tri_flag.append(np.zeros(len(corners), dtype=np.uint8))
                tri_face.append(np.full(len(corners), f, dtype=np.uint32))
                tri_elem.append(par)
                tri_local.append(loc)
            else:
                q = corners
                tris.append(np.concatenate([q[:, [0, 1, 2]], q[:, [0, 2, 3]]]))
                tri_flag.append(np.concatenate([np.full(len(q), 1, np.uint8), np.full(len(q), 2, np.uint8)]))
                tri_face.append(np.full(2 * len(q), f, dtype=np.uint32))
                tri_elem.append(np.concatenate([par, par]))
                tri_local.append(np.concatenate([loc, loc]))
            if shell_faces and f in shell_faces:
                continue        # a shell face is drawn, but it is not a face of a solid element
            face_elements.setdefault(f, [])
            face_elements[f].append(np.stack([par, loc], axis=1))
    def cat(parts, dtype, shape):
        return np.concatenate(parts).astype(dtype) if parts else np.zeros(shape, dtype=dtype)
    skin = {
        "tris": cat(tris, np.uint32, (0, 3)),
        "face": cat(tri_face, np.uint32, (0,)),
        "elem": cat(tri_elem, np.uint32, (0,)),
        "flag": cat(tri_flag, np.uint8, (0,)),
    }
    face_elements = {f: np.concatenate(v) for f, v in face_elements.items()}
    return skin, face_elements


def _volume_and_area(vols, faces) -> tuple[float, float]:
    """Volume and area from OCC when available, else from the surface mesh (divergence theorem)."""
    import gmsh

    try:
        V = sum(float(gmsh.model.occ.getMass(3, v)) for _, v in vols) if vols else 0.0
        A = sum(float(gmsh.model.occ.getMass(2, f)) for _, f in faces) or 1.0
        return V, A
    except Exception:
        pass
    ntags, coords, _ = gmsh.model.mesh.getNodes()
    ntags = np.asarray(ntags, dtype=np.int64)
    coords = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
    order = np.argsort(ntags)
    V = 0.0
    A = 0.0
    for et, _, nd in zip(*gmsh.model.mesh.getElements(2)):
        nn = GMSH_TYPES.get(int(et), (None, 2, 3, 3, None))[3]
        if nn != 3:
            continue
        idx = order[np.searchsorted(ntags[order], np.asarray(nd, dtype=np.int64))].reshape(-1, GMSH_TYPES[int(et)][2])[:, :3]
        p0, p1, p2 = coords[idx[:, 0]], coords[idx[:, 1]], coords[idx[:, 2]]
        cr = np.cross(p1 - p0, p2 - p0)
        A += float(np.linalg.norm(cr, axis=1).sum() / 2)
        V += float(abs(np.einsum("ij,ij->i", p0, cr).sum() / 6))
    return V, A or 1.0


def _estimate(diag: float, hmax: float, settings: MeshSettings, inst: instancing.Plan | None = None,
              sweep: hex_sweep.Plan | None = None) -> dict[str, Any]:
    """Cheap estimate from the surface mesh: N3D ~ k * V * (T/A)^1.5 for a size-graded tet mesh.
    inst: the instancing plan; only the meshed bodies carry triangles then, and those of a body that is copied count
    once for every body that gets its mesh (volume and area are those of all bodies either way).
    sweep: the swept bodies of a hex job are left out of the estimate formula; their exact counts (source quads times
    layers) are added to it."""
    import gmsh

    etypes, etags, _ = gmsh.model.mesh.getElements(2)
    T = int(sum(len(t) for t in etags))
    if inst is not None:
        for src, copies in inst.copies.items():
            T += len(copies) * sum(len(t) for f in inst.entities[src][2] for t in gmsh.model.mesh.getElements(2, int(f))[1])
    vols = gmsh.model.getEntities(3)
    faces = gmsh.model.getEntities(2)
    V_all, A_all = V, A = _volume_and_area(vols, faces)
    if sweep is not None and sweep.swept:
        gone = sweep.swept_bodies()
        vols = [(3, v) for _, v in vols if v not in gone]
        faces = sorted({(2, abs(int(t))) for _, t in gmsh.model.getBoundary(vols, combined=False, oriented=False, recursive=False)}) if vols else []
        V, A = _volume_and_area(vols, faces) if vols else (0.0, 1.0)
    gs = settings.global_settings
    if sweep is not None and sweep.swept and not vols:
        n_el = n_nodes = 0
    elif gs.element_type.startswith("surface") or V <= 0:
        n_el = T
        n_nodes = int(T * (0.55 if gs.element_order == 1 else 2.1))
    else:
        n_tet = 1.13 * V * (T / A) ** 1.5  # calibrated on gmsh HXT meshes (bracket, housing, flange at several sizes)
        # interior coarsening: surface refinement does not extend to the core
        n_tet = max(T, int(n_tet))
        if gs.element_type == "hexahedral":
            n_el = n_tet * 4
            n_nodes = int(n_el * (1.1 if gs.element_order == 1 else 4.2))
        else:
            n_el = n_tet
            n_nodes = int(n_el * (0.27 if gs.element_order == 1 else 1.45))
    out = {"surface_elements": T, "elements": int(n_el), "nodes": int(n_nodes), "volume": V_all, "area": A_all}
    if sweep is not None:
        out["elements"] += sweep.elements()
        out["nodes"] += sweep.nodes()
        out["hex"] = {**sweep.summary(), "per_body": [sweep.rows[b] for b in sorted(sweep.rows)]}
    return out


# ----------------------------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------------------------
class VolumeMeshError(RuntimeError):
    """The 3D mesher failed; gmsh's internal lock stays set, so the whole process state must be rebuilt.

    layered: the bodies that carried extruded inflation layers in the failed attempt (main() then retries without)."""

    def __init__(self, message: str, layered: list[int] | None = None):
        super().__init__(message)
        self.layered = list(layered or [])


class InflationError(VolumeMeshError):
    """Extruding the prism layers of a body failed."""


class NonFiniteNodesError(RuntimeError):
    """The collected mesh has nodes with NaN/inf coordinates (M1-N1): nothing may be written from it."""

    def __init__(self, count: int):
        super().__init__(f"{count:,} node{'s' if count != 1 else ''} {'have' if count != 1 else 'has'} non-finite coordinates; no deck was written")
        self.count = count


class NoVolumeError(RuntimeError):
    """A solid mesh was asked of a mesh-source (STL/OBJ/OFF/PLY) import that has no closed volume (D05, D3)."""


def no_volume_message(notes: dict[str, Any]) -> str:
    """The refusal for a mesh source with no volume: what is wrong (open or non-manifold edges) and how to fix it."""
    st = (notes.get("mesh_shell") or {}).get("stats") or {}
    fmt = str(notes.get("format") or ".stl").lstrip(".").upper()
    free, nonman = int(st.get("free_edges") or 0), int(st.get("nonmanifold_edges") or 0)
    why = (f" ({free:,} open edge{'s' if free != 1 else ''})" if free
           else f" ({nonman:,} non-manifold edge{'s' if nonman != 1 else ''})" if nonman else "")
    return (f"The {fmt} surface is not closed{why}, so it has no volume to fill with solid elements. "
            "Close the holes in the source, or mesh it as a surface.")


def _owned_entities(volumes: list[tuple[int, int]]) -> set[tuple[int, int]]:
    """The volumes and every face, curve and point on their boundaries."""
    import gmsh

    out = set(volumes)
    level = list(volumes)
    while level and level[0][0] > 0:
        level = sorted({(d, abs(t)) for d, t in gmsh.model.getBoundary(level, combined=False, oriented=False, recursive=False)})
        out.update(level)
    return out


def drop_suppressed(settings: MeshSettings, suppressed: set[tuple[int, int]], warnings: list[str]) -> MeshSettings:
    """Take the entities of suppressed bodies (left out by settings.bodies) out of the sizing and inflation controls and
    the named selections, with a "applies to a suppressed body" warning, so the stale-reference check and the field
    builder do not report them as entities that no longer exist (C-8). A control left with no entity is switched off;
    a named selection left empty is not written."""
    if not suppressed:
        return settings

    def split(ents) -> tuple[list, int]:
        kept = [e for e in ents if (e.dim, e.tag) not in suppressed]
        return kept, len(ents) - len(kept)

    def note(kind: str, name: str, gone: int, left: int) -> None:
        if left:
            warnings.append(f"{kind} '{name}' partly applies to a suppressed body: {gone} entit{'y' if gone == 1 else 'ies'} skipped.")
        else:
            warnings.append(f"{kind} '{name}' applies to a suppressed body; it is skipped.")

    sizing = []
    for c in settings.sizing_controls:
        kept, gone = split(c.entities)
        if c.enabled and gone:
            note("Sizing", c.name, gone, len(kept))
            c = c.model_copy(update={"entities": kept, "enabled": bool(kept)})
        sizing.append(c)
    inflation = []
    for c in settings.inflation_controls:
        kept, gone = split(c.entities)
        if c.enabled and gone:
            note("Inflation", c.name, gone, len(kept))
            c = c.model_copy(update={"entities": kept, "enabled": bool(kept)})
        inflation.append(c)
    selections = []
    for sel in settings.named_selections:
        kept, gone = split(sel.entities)
        if gone:
            note("Named selection", sel.name, gone, len(kept))
            if not kept:
                continue
            sel = sel.model_copy(update={"entities": kept})
        selections.append(sel)
    return settings.model_copy(update={"sizing_controls": sizing, "inflation_controls": inflation, "named_selections": selections})


def non_finite_nodes(coords: np.ndarray) -> int:
    """Number of nodes with a NaN or infinite coordinate."""
    return int((~np.isfinite(coords).all(axis=1)).sum()) if len(coords) else 0


# ----------------------------------------------------------------------------------------------
# virtual topology (compounds)
# ----------------------------------------------------------------------------------------------

VT_MAX_ANGLE = 30.0  # degrees between neighbouring compound members (face normals, curve tangents) across their joint
VT_SAMPLES = 5  # points sampled along each shared curve


def _boundary_tags(dim: int, tag: int) -> set[int]:
    import gmsh

    return {abs(t) for _, t in gmsh.model.getBoundary([(dim, tag)], combined=False, oriented=False, recursive=False)}


def _direction(dim: int, tag: int, xyz: list[float]) -> np.ndarray | None:
    """Unit normal (face) or tangent (curve) of the entity at the point closest to xyz."""
    import gmsh

    try:
        par = list(gmsh.model.getParametrization(dim, tag, xyz))
        v = np.asarray(gmsh.model.getNormal(tag, par) if dim == 2 else gmsh.model.getDerivative(1, tag, par), dtype=float)[:3]
    except Exception:
        return None
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-300 else None


def compound_crease(dim: int, tags: list[int]) -> tuple[float, bool]:
    """Largest angle (degrees) between neighbouring members of a compound across the curves (faces) or points (curves)
    they share, and whether the members form one connected patch. Directions are compared without sign (the natural
    orientation of a CAD face is not its outward one), so the result is in [0, 90]: tangent members give ~0, a
    90-degree edge gives 90."""
    import gmsh

    parent = {t: t for t in tags}

    def find(t: int) -> int:
        while parent[t] != t:
            t = parent[t]
        return t

    bnd = {t: _boundary_tags(dim, t) for t in tags}
    worst = 0.0
    for i, a in enumerate(tags):
        for b in tags[i + 1:]:
            shared = sorted(bnd[a] & bnd[b])
            if not shared:
                continue
            parent[find(a)] = find(b)
            for s in shared:
                if dim == 2:
                    lo, hi = gmsh.model.getParametrizationBounds(1, s)
                    us = [lo[0] + (hi[0] - lo[0]) * (k + 0.5) / VT_SAMPLES for k in range(VT_SAMPLES)]
                    pts = np.asarray(gmsh.model.getValue(1, s, us), dtype=float).reshape(-1, 3)
                else:
                    pts = np.asarray(gmsh.model.getValue(0, s, []), dtype=float).reshape(-1, 3)
                for p in pts:
                    na, nb = _direction(dim, a, list(p)), _direction(dim, b, list(p))
                    if na is None or nb is None:
                        continue
                    worst = max(worst, float(np.degrees(np.arccos(min(1.0, abs(float(na @ nb)))))))
    connected = len({find(t) for t in tags}) == 1
    return worst, connected


def _apply_virtual_topology(settings: MeshSettings, warnings: list[str]) -> list[tuple[int, list[int]]]:
    """setCompound for every usable virtual-topology entry; returns the applied (dim, tags). Entries whose members do
    not touch, or meet at more than VT_MAX_ANGLE, are skipped with a warning: a virtual face across a sharp edge is not
    a useful simplification and crashes or stalls the mesher (F-18, F-42)."""
    import gmsh

    applied: list[tuple[int, list[int]]] = []
    for vt in settings.virtual_topology:
        existing = {t for _, t in gmsh.model.getEntities(vt.dim)}
        tags = sorted({t for t in vt.tags if t in existing})
        kind = "faces" if vt.dim == 2 else "edges"
        if len(tags) < 2:
            warnings.append(f"Virtual topology '{vt.name}' ignored: it needs at least two existing {kind}.")
            continue
        try:
            angle, connected = compound_crease(vt.dim, tags)
        except Exception as e:  # pragma: no cover - geometry queries on exotic CAD
            angle, connected = 0.0, True
            ipc.log(f"Virtual topology '{vt.name}': angle check skipped ({e})")
        if not connected:
            warnings.append(f"Virtual topology '{vt.name}' ignored: its {kind} do not form one connected patch.")
            continue
        if angle > VT_MAX_ANGLE:
            warnings.append(f"Virtual topology '{vt.name}' ignored: its {kind} meet at {angle:.0f}°, more than the "
                            f"{VT_MAX_ANGLE:.0f}° limit. A virtual {kind[:-1]} across a sharp edge distorts the mesh; "
                            "it is meshed with the edge kept.")
            continue
        try:
            gmsh.model.mesh.setCompound(vt.dim, tags)
        except Exception as e:
            warnings.append(f"Virtual topology '{vt.name}' ignored: {e}")
            continue
        applied.append((vt.dim, tags))
    return applied


def _dissolved_entities(compounds: list[tuple[int, list[int]]]) -> list[tuple[int, int]]:
    """Curves (and points) inside the compounds: every face (curve) they bound is a member of one compound."""
    import gmsh

    out: list[tuple[int, int]] = []
    for dim, tags in compounds:
        members = set(tags)
        below = sorted({t for m in tags for t in _boundary_tags(dim, m)})
        inner = [t for t in below if set(int(x) for x in gmsh.model.getAdjacencies(dim - 1, t)[0]) <= members]
        out += [(dim - 1, t) for t in inner]
        if dim == 2:
            inner_set = set(inner)
            pts = sorted({p for c in inner for p in _boundary_tags(1, c)})
            out += [(0, p) for p in pts if set(int(x) for x in gmsh.model.getAdjacencies(0, p)[0]) <= inner_set]
    return out


def _dissolve_internal_edges(compounds: list[tuple[int, list[int]]]) -> int:
    """gmsh (CompoundClassify=1) remeshes a compound as one patch and classifies the new elements back onto the original
    faces, but leaves the mesh of the curves inside the compound in place: line elements on an edge that no longer
    exists and nodes no element uses (N-2). Remove those meshes; the nodes go with `_purge_unused_gmsh_nodes`.
    Returns the number of entities cleared."""
    import gmsh

    inner = _dissolved_entities(compounds)
    for d, t in inner:
        gmsh.model.mesh.removeElements(d, t)
    return len(inner)


PURGE_BY_FILE_ABOVE = 2000   # node and element blocks: above this the mesh is put back through one MSH file


def _purge_unused_gmsh_nodes(scratch: str | None = None, by_file: bool | None = None) -> int:
    """Rebuild the gmsh mesh without the nodes no element (of any dimension) uses, so the .msh (and the vtk/unv/bdf
    derived from it) carries no orphans either. Tags of the kept nodes and of every element are unchanged, so tags
    held elsewhere (pyramid *EQUATION nodes, element-to-body maps) stay valid. Returns the number of nodes dropped.
    by_file (PR-C7; None: above PURGE_BY_FILE_ABOVE blocks): the mesh goes back as one binary MSH 4.1 file with the
    same tags. gmsh rebuilds its node index on every addNodes / addElementsByType call, which is one call per
    vertex, edge, face and volume: over half an hour on krc_actuator once the repair loop leaves unused nodes."""
    import gmsh

    all_nodes = np.asarray(gmsh.model.mesh.getNodes()[0], dtype=np.int64)
    used_parts = [np.asarray(nd, dtype=np.int64) for _, _, ndl in [gmsh.model.mesh.getElements()] for nd in ndl]
    # a mask indexed by node tag instead of np.unique / setdiff1d / isin: those sorted and hashed 10-20 M tags and took
    # ~19 s of a 105 s F03 x0.15 job (PR-20 profiling); the mask is linear and gives the same sets
    top = max([int(all_nodes.max()) if len(all_nodes) else 0] + [int(p.max()) for p in used_parts if len(p)])
    used = np.zeros(top + 1, dtype=bool)
    for part in used_parts:
        used[part] = True
    unused = np.unique(all_nodes[~used[all_nodes]])
    if not len(unused):
        return 0
    nodes, elements = [], []
    for d, t in gmsh.model.getEntities():
        nt, xyz, par = gmsh.model.mesh.getNodes(d, t, includeBoundary=False, returnParametricCoord=True)
        nt = np.asarray(nt, dtype=np.int64)
        keep = used[nt]
        xyz = np.asarray(xyz, dtype=float).reshape(-1, 3)[keep]
        par = np.asarray(par, dtype=float)
        par = par.reshape(len(nt), -1)[keep] if d in (1, 2) and len(nt) and len(par) == len(nt) * d else np.zeros((0, 0))
        nodes.append((d, t, nt[keep], xyz, par))
        elements.append((d, t, gmsh.model.mesh.getElements(d, t)))
    blocks = sum(1 for n in nodes if len(n[2])) + sum(1 for _, _, (_, etags, _) in elements for tg in etags if len(tg))
    if by_file is None:
        by_file = blocks > PURGE_BY_FILE_ABOVE
    if by_file:
        _mesh_from_file(nodes, elements, scratch)
        return int(len(unused))
    gmsh.model.mesh.clear()
    for d, t, nt, xyz, par in nodes:
        if len(nt):
            gmsh.model.mesh.addNodes(d, t, nt.tolist(), xyz.ravel().tolist(), par.ravel().tolist())
    for d, t, (etypes, etags, enodes) in elements:
        for et, tg, nd in zip(etypes, etags, enodes):
            if len(tg):
                gmsh.model.mesh.addElementsByType(t, int(et), list(tg), list(nd))
    return int(len(unused))


def _mesh_from_file(nodes: list[tuple[int, int, np.ndarray, np.ndarray, np.ndarray]],
                    elements: list[tuple[int, int, tuple[Any, Any, Any]]], scratch: str | None = None) -> None:
    """Replace the model's mesh by these nodes (entity, tags, xyz, parametric coordinates) and elements (entity, what
    getElements returned) through one binary MSH 4.1 file, tags as given. Raises RuntimeError when the model does not
    hold exactly them afterwards."""
    import os
    import tempfile

    import gmsh

    node_blocks, elem_blocks = [], []
    n_nodes = n_elems = 0
    node_lo = elem_lo = None
    node_hi = elem_hi = 0
    for d, t, nt, xyz, par in nodes:
        if not len(nt):
            continue
        with_par = d in (1, 2) and par.shape == (len(nt), d)
        node_blocks.append(instancing._msh_block((d, t, 1 if with_par else 0), len(nt), nt.astype(np.uint64),
                                                 np.ascontiguousarray(np.hstack([xyz, par]) if with_par else xyz, dtype=np.float64)))
        n_nodes += len(nt)
        node_lo, node_hi = min(int(nt.min()), node_lo if node_lo is not None else int(nt.min())), max(node_hi, int(nt.max()))
    for d, t, (etypes, etags, enodes) in elements:
        for et, tg, nd in zip(etypes, etags, enodes):
            if not len(tg):
                continue
            tg = np.asarray(tg, dtype=np.uint64)
            rows = np.empty((len(tg), len(nd) // len(tg) + 1), dtype=np.uint64)
            rows[:, 0] = tg
            rows[:, 1:] = np.asarray(nd, dtype=np.uint64).reshape(len(tg), -1)
            elem_blocks.append(instancing._msh_block((d, t, int(et)), len(tg), rows))
            n_elems += len(tg)
            elem_lo, elem_hi = min(int(tg.min()), elem_lo if elem_lo is not None else int(tg.min())), max(elem_hi, int(tg.max()))
    fd, path = tempfile.mkstemp(suffix=".msh", prefix="mesh0_purge_", dir=scratch)
    os.close(fd)
    try:
        with open(path, "wb") as f:
            f.write(b"$MeshFormat\n4.1 1 8\n" + np.array([1], dtype=np.int32).tobytes() + b"\n$EndMeshFormat\n$Nodes\n")
            f.write(np.array([len(node_blocks), n_nodes, node_lo or 0, node_hi], dtype=np.uint64).tobytes())
            f.writelines(node_blocks)
            f.write(b"\n$EndNodes\n$Elements\n")
            f.write(np.array([len(elem_blocks), n_elems, elem_lo or 0, elem_hi], dtype=np.uint64).tobytes())
            f.writelines(elem_blocks)
            f.write(b"\n$EndElements\n")
        gmsh.model.mesh.clear()
        gmsh.merge(path)
        gmsh.model.mesh.rebuildNodeCache(False)
        gmsh.model.mesh.rebuildElementCache(False)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    got = (len(gmsh.model.mesh.getNodes()[0]), sum(len(t) for t in gmsh.model.mesh.getElements()[1]))
    if got != (n_nodes, n_elems):
        raise RuntimeError(f"Putting the mesh back without its unused nodes: the model holds {got[0]:,} nodes and "
                           f"{got[1]:,} elements, not the {n_nodes:,} and {n_elems:,} written.")


def _mesh_snapshot() -> list[tuple[int, int, Any, Any, Any, Any]]:
    """Nodes (with their parametric coordinates) and elements of every entity, to put the mesh back with the same tags."""
    import gmsh

    out = []
    for d, t in gmsh.model.getEntities():
        nt, xyz, par = gmsh.model.mesh.getNodes(d, t, includeBoundary=False, returnParametricCoord=True)
        nt = np.asarray(nt, dtype=np.int64)
        xyz = np.asarray(xyz, dtype=float).reshape(-1, 3)
        par = np.asarray(par, dtype=float)
        par = par.reshape(len(nt), -1) if d in (1, 2) and len(nt) and len(par) == len(nt) * d else np.zeros((0, 0))
        out.append((d, t, nt, xyz, par, gmsh.model.mesh.getElements(d, t)))
    return out


def _mesh_restore(snapshot: list[tuple[int, int, Any, Any, Any, Any]]) -> None:
    import gmsh

    gmsh.model.mesh.clear()
    for d, t, nt, xyz, par, _ in snapshot:
        if len(nt):
            gmsh.model.mesh.addNodes(d, t, nt.tolist(), xyz.ravel().tolist(), par.ravel().tolist())
    for d, t, _, _, _, (etypes, etags, enodes) in snapshot:
        for et, tg, nd in zip(etypes, etags, enodes):
            if len(tg):
                gmsh.model.mesh.addElementsByType(t, int(et), list(tg), list(nd))


def _local_size_remesh(points: list[tuple[list[float], float, float]], check: Any, log: Any) -> Any:
    """The repair loop's last operator: re-mesh the model once with a finer size in a ball around each point
    (xyz, radius, size), on top of the job's own size fields. Returns settle(keep): with keep False the mesh is put
    back exactly as it was (same node and element tags). None when the finer mesh could not be made (a mesher error,
    the part cap, a flat element): the mesh is then already back as it was."""
    import gmsh

    field = gmsh.model.mesh.field
    before = [int(f) for f in field.list()]
    background = before[-1] if before and field.getType(before[-1]) == "Min" else None
    size_min = gmsh.option.getNumber("Mesh.MeshSizeMin")
    snapshot = _mesh_snapshot()
    added: list[int] = []

    def undo_fields() -> None:
        for f in reversed(added):
            field.remove(f)
        if background is not None:
            field.setAsBackgroundMesh(background)
        gmsh.option.setNumber("Mesh.MeshSizeMin", size_min)

    try:
        for xyz, radius, size in points:
            b = field.add("Ball")
            field.setNumber(b, "Radius", float(radius))
            field.setNumber(b, "Thickness", float(radius))
            field.setNumber(b, "XCenter", float(xyz[0]))
            field.setNumber(b, "YCenter", float(xyz[1]))
            field.setNumber(b, "ZCenter", float(xyz[2]))
            field.setNumber(b, "VIn", float(size))
            field.setNumber(b, "VOut", 1e22)
            added.append(b)
        m = field.add("Min")
        field.setNumbers(m, "FieldsList", ([background] if background is not None else []) + added)
        added.append(m)
        field.setAsBackgroundMesh(m)
        smallest = min(float(size) for _, _, size in points)
        if smallest < size_min:        # gmsh clamps every size field value to Mesh.MeshSizeMin
            gmsh.option.setNumber("Mesh.MeshSizeMin", smallest)
        gmsh.model.mesh.clear()
        gmsh.model.mesh.generate(2)
        gmsh.model.mesh.generate(3)
        check()
        if high_order.flat_tets():
            raise RuntimeError("a flat element in the finer mesh")
    except Exception as e:  # noqa: BLE001 - the finer mesh is an attempt: any failure costs this operator, not the job
        log(f"Repair: the re-mesh with a finer local size failed ({str(e)[:160]}); the mesh is put back")
        undo_fields()
        _mesh_restore(snapshot)
        return None

    def settle(keep: bool) -> None:
        undo_fields()
        if not keep:
            _mesh_restore(snapshot)

    return settle


def _failed_layered_bodies(replaced: dict[int, list[int]]) -> list[int]:
    """Bodies with inflation layers whose volumes were left without elements by a failed volume mesh (the layers meet
    there); all layered bodies when that cannot be told apart."""
    if not replaced:
        return []
    try:
        empty = set(_empty_volumes())
    except Exception:
        empty = set()
    hit = sorted(v for v, vols in replaced.items() if empty & set(vols))
    return hit or sorted(replaced)


def _inverted_layer_elements(replaced: dict[int, list[int]]) -> dict[int, int]:
    """{body: number of elements with a negative minimum scaled Jacobian} in the layer volumes of each layered body
    (the replacement volumes except the last, which is the tetrahedral core)."""
    import gmsh

    out: dict[int, int] = {}
    for v, vols in replaced.items():
        n = 0
        for vol in vols[:-1]:
            for tags in gmsh.model.mesh.getElements(3, vol)[1]:
                if len(tags):
                    n += int(np.sum(np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN")) < 0))
        if n:
            out[v] = n
    return out


SKIP_LIMIT = 0.05  # at most this share of the bodies is left out; above it the volume mesh fails as before


class CrossingBodiesError(RuntimeError):
    """More than SKIP_LIMIT of a large assembly's bodies have a surface mesh that crosses itself: nothing is retried."""


def _skip_crossing_bodies(names: dict[int, str], warnings: list[str], log, hmin: float | None = None,
                          inst: instancing.Plan | None = None) -> list[int]:
    """Large assemblies that are not fragmented: remove the bodies whose own surface mesh crosses itself before the
    volume mesh, with a warning that names them. Bodies that share a face with another body (share-topology groups)
    are kept (removing one would open its neighbour; the volume mesh then fails as before). When more than SKIP_LIMIT
    of the bodies would go, the sizes are wrong for the model, not for a few bodies: CrossingBodiesError names them
    (krc_actuator: 613 of 1,607 bodies, its 0.35 mm vias under the 0.75 minimum size). Returns the removed volumes.
    inst (instanced meshing): only the meshed bodies carry a surface mesh; one that crosses itself goes with every
    body that would get its mesh, and all of them count towards the limit and are returned."""
    t0 = time.time()
    try:
        bad = intersect.crossing_bodies()
    except Exception as e:  # a check that cannot run leaves the mesh as it was
        log(f"Self-intersection check per body skipped: {e}", "info")
        return []
    return _leave_out_crossing(bad, names, warnings, log, hmin, inst, time.time() - t0)


def _leave_out_crossing(bad: dict[int, dict[str, Any]], names: dict[int, str], warnings: list[str], log, hmin: float | None = None,
                        inst: instancing.Plan | None = None, seconds: float | None = None) -> list[int]:
    """The second half of _skip_crossing_bodies: bad = intersect.crossing_bodies() (found here, or by the forks of
    isolated meshing, PR-C7)."""
    import gmsh

    vols = [v for _, v in gmsh.model.getEntities(3)]
    placed = (lambda v: inst.count(v)) if inst is not None else (lambda v: 1)
    log(f"Self-intersection check per body: {sum(placed(v) for v in bad)} of {len(vols):,} bodies cross themselves"
        + (f" ({seconds:.1f} s)" if seconds is not None else ""))
    if not bad:
        return []
    shared: set[int] = set()
    for v in bad:
        for _, f in gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False):
            up, _ = gmsh.model.getAdjacencies(2, abs(int(f)))
            if len(up) > 1:
                shared.add(v)
    skip = sorted(v for v in bad if v not in shared)
    if not skip:
        return []
    def named(v: int) -> str:
        n = placed(v) - 1
        return f"'{names.get(v, f'Body {v}')}' (volume {v})" + (f" with the {n:,} other bod{'y' if n == 1 else 'ies'} of its shape" if n else "")

    label = ", ".join(named(v) for v in skip[:10])
    more = f" and {len(skip) - 10} more" if len(skip) > 10 else ""
    total = sum(placed(v) for v in skip)   # with the copies of every crossing body
    if total > max(1, int(SKIP_LIMIT * len(vols))):
        # too many to leave out quietly: the sizes are wrong for these bodies; stop now with the list instead of a
        # PLC error from the volume mesher minutes later
        raise CrossingBodiesError(
            f"{sum(placed(v) for v in bad):,} of {len(vols):,} bodies have a surface mesh that crosses itself at these sizes (they have "
            f"features smaller than the minimum size{f' {hmin:.4g}' if hmin else ''}), so no volume mesh can be made: "
            f"{label}{more}. Lower the minimum size (or a local size on these bodies), or leave them out with "
            "Bodies to mesh.")
    gone = instancing.drop(inst, skip) if inst is not None else skip
    gmsh.model.removeEntities([(3, v) for v in gone], recursive=True)
    warnings.append(f"{total} bod{'y was' if total == 1 else 'ies were'} left out of the volume mesh because "
                    f"{'its' if total == 1 else 'their'} surface mesh crosses itself at these sizes (features "
                    f"smaller than the minimum size): {label}{more}. Lower the minimum size or local size on "
                    f"{'it' if total == 1 else 'them'}, or leave {'it' if total == 1 else 'them'} out of the "
                    "analysis.")
    for v in skip[:10]:
        log(f"Left out of the volume mesh: volume {v}, {bad[v]['pairs']} crossing triangle pairs on surfaces "
            f"{', '.join(map(str, bad[v]['faces'][:6]))}", "warning")
    return gone


UNMESHED_WARNING = ("{n} bod{y_was} left without a mesh because the meshing engine failed on {it}: {label}{more}. Every other "
                    "body is in the mesh; its verdict is FAIL. Change the size on {it}, simplify {it}, or leave {it} out "
                    "with Bodies to mesh.")


REMESHED_WARNING = ("{n} bod{y_was} meshed again on {its} own in a child process because {its} first mesh had flat "
                    "(zero-volume) tetrahedra that the repair pass could not remove: {label}{more}. The new mesh has none.")


def _flat_after_repair(volume: int) -> str | None:
    """In the fork that meshes a body again on its own: what is still wrong with its new mesh (after the repair pass,
    if it has flat tetrahedra), or None."""
    k = sum(1 for f in high_order.flat_tets() if f["volume_entity"] == volume)
    if k:
        k = high_order._repair_pass(volume)
    return f"the new mesh has {k} flat (zero-volume) tetrahedr{'on' if k == 1 else 'a'} too" if k else None


def _leave_out_failed(failed: dict[int, str], names: dict[int, str], warnings: list[str], log,
                      inst: instancing.Plan | None = None) -> list[dict[str, Any]]:
    """PR-C7: bodies of a large assembly the meshing engine failed on (it crashed on them alone in a child process, or
    their flat tetrahedra could not be repaired) leave the model, with the bodies that would get their mesh, and are
    named with the reason: rows [{tag, name, reason, bodies}] for the summary. The rest of the assembly is delivered;
    the caller makes the verdict FAIL (crash_guard.unmeshed_gate_row)."""
    import gmsh

    rows: list[dict[str, Any]] = []
    for b, why in sorted(failed.items()):
        gone = instancing.drop(inst, [b]) if inst is not None else [int(b)]
        present = {int(t) for _, t in gmsh.model.getEntities(3)}
        gmsh.model.removeEntities([(3, v) for v in gone if v in present], recursive=True)
        rows.append({"tag": int(b), "name": names.get(int(b), f"Body {b}"), "reason": why, "bodies": [int(v) for v in gone]})
        log(f"Left without a mesh: '{rows[-1]['name']}' (volume {b}): {why}", "warning")
    if rows:
        def named(r: dict[str, Any]) -> str:
            n = len(r["bodies"]) - 1
            return (f"'{r['name']}' (volume {r['tag']}"
                    + (f", with the {n:,} other bod{'y' if n == 1 else 'ies'} of its shape" if n else "") + f"): {r['reason']}")
        total = sum(len(r["bodies"]) for r in rows)
        one = total == 1
        warnings.append(UNMESHED_WARNING.format(n=total, y_was="y was" if one else "ies were", it="it" if one else "them",
                                                label="; ".join(named(r) for r in rows[:10]),
                                                more=f"; and {len(rows) - 10} more" if len(rows) > 10 else ""))
    return rows


def _mesh_isolated(names: dict[int, str], warnings: list[str], want_volume: bool, hmin: float, inst: instancing.Plan | None,
                   skip: Any, scratch: str) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    """PR-C7, the "isolate" fallback of a large assembly: the bodies gmsh meshes are meshed in forks of this process
    (crash_guard.mesh_isolated) instead of here. A body whose own surface mesh crosses itself is left out as
    _skip_crossing_bodies does; a body that fails alone in its fork is left out by _leave_out_failed. Returns (the rows
    of the bodies left without a mesh, what the forks did, whether any body left the model)."""
    import gmsh

    hidden = skip.hidden if skip is not None else set()
    bodies = [int(v) for _, v in gmsh.model.getEntities(3) if int(v) not in hidden]
    last = [0.0]

    def tick(done: int, total: int) -> None:
        if time.time() - last[0] > 2.0 or done == total:
            last[0] = time.time()
            ipc.progress(10 + 46 * done / max(1, total), "meshing", f"Meshing bodies on their own ({done:,} of {total:,})")

    res = crash_guard.mesh_isolated(bodies, want_volume, ipc.log, scratch=scratch, progress=tick)
    gone = _leave_out_crossing(res["crossing"], names, warnings, ipc.log, hmin, inst) if res["crossing"] else []
    rows = _leave_out_failed(res["failed"], names, warnings, ipc.log, inst)
    info = {k: res[k] for k in ("forks", "crashes")} | {"seconds": round(res["seconds"], 3), "bodies": len(res["meshed"])}
    return rows, info, bool(gone or rows)


def _empty_volumes(skip: set[int] | None = None) -> list[int]:
    """Volumes that carry no 3D elements after a volume mesh (open shell, failed boundary recovery, Frontal giving up).
    skip: volumes that are not meshed by gmsh (the copies of instanced meshing, filled in afterwards)."""
    import gmsh

    return [v for _, v in gmsh.model.getEntities(3)
            if not (skip and v in skip) and len(gmsh.model.mesh.getElements(3, v)[0]) == 0]


def _split_pyramids_in_model(order: int, warnings: list[str]) -> tuple[int, list[list[tuple[int, float]]]]:
    """Replace every pyramid in the gmsh mesh by tets (CalculiX has no pyramid; a deck without them has holes).

    Works on the model itself so that quality, viewer buffers, per-body sets and the .msh all see the same elements.
    * linear: 4 tets around a new node on the base centre (split_pyramids_centre);
    * quadratic: 2 tet10s cut along one diagonal, with a mid-node on it (new, or the PYR14 base centre).
    New nodes are shared by the pyramids on the same base. Where the base is a prism's quad face, the new node is tied
    to that face by an *EQUATION (bilinear / serendipity centre value), so the deck stays conforming and passes the
    patch test. Returns (pyramid count, equations in gmsh node tags)."""
    import gmsh

    count = sum(len(t) for et, t in zip(*gmsh.model.mesh.getElements(3)[:2]) if int(et) in PYRAMID_TYPES)
    if not count:
        return 0, []
    prism_quads: set = set()
    for wt, nn in ((6, 6), (18, 15), (13, 18)):
        w = np.asarray(gmsh.model.mesh.getElementsByType(wt)[1], dtype=np.int64).reshape(-1, nn)[:, :6]
        for q in WEDGE_QUADS:
            prism_quads.update(map(tuple, np.sort(w[:, list(q)], axis=1).tolist()))
    ntags, coords, _ = gmsh.model.mesh.getNodes()
    pos = dict(zip(np.asarray(ntags, dtype=np.int64).tolist(), np.asarray(coords, dtype=np.float64).reshape(-1, 3)))
    next_tag = int(gmsh.model.mesh.getMaxElementTag()) + 1
    next_node = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    new_nodes: dict[tuple, int] = {}  # sorted base corners -> node added on that base
    equations: list[list[tuple[int, float]]] = []
    tied: set[int] = set()
    for _, v in gmsh.model.getEntities(3):
        et_v, tg_v, nd_v = gmsh.model.mesh.getElements(3, v)
        for et, tg, nd in zip(et_v, tg_v, nd_v):
            et = int(et)
            if et not in PYRAMID_TYPES:
                continue
            nn = GMSH_TYPES[et][2]
            conn = np.asarray(nd, dtype=np.int64).reshape(-1, nn)
            add_tags, add_xyz, extra = [], [], np.zeros(len(conn), dtype=np.int64)
            for e, row in enumerate(conn):
                key = tuple(sorted(row[:4].tolist()))
                if et == 14:
                    extra[e] = row[13]  # PYR14: the base centre is the diagonal mid-node
                    continue
                if key not in new_nodes:
                    new_nodes[key] = next_node
                    if et == 7:
                        p = np.mean([pos[int(n)] for n in row[:4]], axis=0)
                    else:
                        r = int(diagonal_rotation(row[None])[0])
                        p = (pos[int(row[r])] + pos[int(row[r + 2])]) / 2
                    add_tags.append(next_node)
                    add_xyz.extend(p.tolist())
                    next_node += 1
                extra[e] = new_nodes[key]
            if add_tags:
                gmsh.model.mesh.addNodes(3, v, add_tags, add_xyz)
            if et == 7:
                tets, tet_type = split_pyramids_centre(conn, extra), 4
                for e, row in enumerate(conn):
                    if tuple(sorted(row[:4].tolist())) in prism_quads and int(extra[e]) not in tied:
                        tied.add(int(extra[e]))
                        equations.append(bilinear_centre_equation(extra[e], row[:4]))
            else:
                tets, base, mids = split_pyramids_quadratic(conn, extra)
                tet_type = 11
                for e in range(len(conn)):
                    if tuple(sorted(base[e].tolist())) in prism_quads and int(extra[e]) not in tied:
                        tied.add(int(extra[e]))
                        equations.append(face_centre_equation(extra[e], base[e], mids[e]))
            gmsh.model.mesh.removeElements(3, v, [int(t) for t in tg])
            new_tags = list(range(next_tag, next_tag + len(tets)))
            next_tag += len(tets)
            gmsh.model.mesh.addElementsByType(v, tet_type, new_tags, tets.ravel().tolist())
    per = 4 if order == 1 else 2
    warnings.append(
        f"{count} pyramid element(s) from the inflation layers were split into {per} tetrahedra each (CalculiX has no pyramid element)."
        + (f" {len(equations)} node(s) added on pyramid bases are tied to the neighbouring prism faces (*EQUATION) to keep the mesh conforming."
           if equations else ""))
    ipc.log(f"Split {count} pyramid(s) into {per * count} tetrahedra for CalculiX")
    return count, equations


class _Skip:
    """What gmsh does not mesh in this job, as worker/part_cap.py asks it (`hidden`, `counts()`, `shown`): the copies
    of instanced meshing and the swept bodies. `shown`: the entities of swept bodies that stay visible because a body
    gmsh meshes uses them too."""

    def __init__(self, inst: instancing.Plan | None, sweep: hex_sweep.Plan | None):
        self.inst, self.sweep = inst, sweep

    @property
    def hidden(self) -> set[int]:
        return (set(self.inst.hidden) if self.inst is not None else set()) | (set(self.sweep.hidden) if self.sweep is not None else set())

    @property
    def shown(self) -> list[tuple[int, int]]:
        return list(self.sweep.shown) if self.sweep is not None and self.sweep.hidden else []

    def counts(self) -> dict[int, int]:
        return self.inst.counts() if self.inst is not None else {}


def _run(inp: dict[str, Any], settings: MeshSettings, mode: str, out_dir: Path, body_names: dict[int, str], warnings: list[str], t_start: float,
         retries: list[str] | None = None) -> None:
    import gmsh

    settings = resolve_scoped_controls(settings)  # controls scoped by a named selection take that set's entities
    gs = settings.global_settings
    gmsh.model.add("mesh")
    ipc.progress(2, "import", f"Importing {inp['filename']}")
    notes = load_geometry(inp["source_path"], settings.healing, operations=settings.recipe_operations(),
                          route=inp.get("route"), prepared_dir=inp.get("prepared_dir"), threads=max(1, int(gs.threads)))
    warnings += notes.get("warnings", [])
    bbox, diag = model_bbox()

    # watertight wrap (Wave C PR-C4): only when the job asks for it. The model as imported is replaced by a wrapped
    # body made by the repair engine; gmsh meshes nothing, and everything below reads the wrapped body like any mesh
    wrapped: wrap_stage.Wrapped | None = None
    if gs.wrap and mode == "estimate":
        est = wrap_stage.estimate(settings, notes, diag, warnings, ipc.log)
        ipc.progress(100, "done", "Estimate ready")
        ipc.result(estimate=est, seconds=round(time.time() - t_start, 3), warnings=warnings)
        return
    if gs.wrap:
        # PR-D7 (finding C8-4): the wrap is a stage of the containment ladder. Its source is a surface mesh by gmsh, and
        # a crash there ended the job with a bare signal (the pilot duct whose import crashed for the same reason,
        # geometry_worker.ONE_D_REPAIR_MARK); now the job is relaunched once deterministically (one thread)
        announce("wrap", None if runs_deterministic(gs) or crash_guard.DETERMINISTIC in crash_guard.used(crash_guard.fallbacks(inp))
                 else crash_guard.DETERMINISTIC)
        settings, wrapped = wrap_stage.run(settings, notes, inp, body_names, diag, warnings, ipc.log, ipc.progress, out_dir)
        announce(None)
        gs = settings.global_settings

    # connections (Wave D PR-D6): only when the settings accept a fastener or choose an interface. The accepted
    # fastener bodies leave the bodies to mesh here, by name; the bolts that replace them are written into the deck
    conn_plan: connections.Plan | None = None
    if settings.connections.active():
        if wrapped is not None:
            warnings.append("Connections are not written for a wrapped mesh: the wrap is one body, its fasteners and interfaces are gone.")
        elif settings.shell_bodies():
            # a bolt couples to rings of solid element faces and a contact pair to faces of solids: shells beside
            # solids and their interfaces are PR-D4. Nothing is left out, so no body goes missing without its bolt
            warnings.append("Connections are not written in a job with bodies set to Shell: the fasteners stay bodies of the mesh and the "
                            "interfaces stay as imported. Idealise the fasteners in a job that meshes the bodies as solids.")
        else:
            conn_plan = _plan_connections(settings, inp, body_names, warnings)
            if conn_plan is not None:
                settings = conn_plan.apply(settings, [int(t) for _, t in gmsh.model.getEntities(3)])

    solid = gs.element_type in ("tetrahedral", "hexahedral")
    if solid and notes.get("source_kind") == "mesh" and not gmsh.model.getEntities(3):
        # D05 (D3): a triangle-mesh import without a closed volume cannot give a solid deck; CAD surface models keep
        # the warned surface fallback below
        raise NoVolumeError(no_volume_message(notes))

    # instanced meshing (PR-A3): on an instanced import every repeated body is meshed once and its mesh is copied
    # onto the other bodies of its shape. Planned on the model as imported; controls move onto the meshed bodies.
    inst, inst_note = _plan_instancing(settings, notes, diag)
    if inst is not None:
        settings = instancing.map_settings(settings, inst)

    # restrict to selected bodies; controls on the bodies left out are reported as suppressed, not stale (C-8)
    if settings.bodies:
        keep = set(settings.bodies)
        drop = [(3, t) for _, t in gmsh.model.getEntities(3) if t not in keep]
        if drop:
            owned = _owned_entities(drop)
            gmsh.model.removeEntities(drop, recursive=True)
            left = {(d, t) for d, t in gmsh.model.getEntities()}
            settings = drop_suppressed(settings, owned - left, warnings)
    instancing.hide(inst)   # from here on gmsh meshes only the bodies that are not copies
    hidden = inst.hidden if inst is not None else None
    want_volume = solid and bool(gmsh.model.getEntities(3))
    if solid and not gmsh.model.getEntities(3):
        warnings.append("No solid body available; generating a surface mesh instead.")

    # shell per body (Wave D PR-D3): when every body of the job is set to "Shell" and the kernel gives each its
    # mid-surface, the model of solids is replaced by the mid-surfaces here, the settings are carried onto them, and
    # everything below meshes and writes a surface model (worker/shell_mesh.py). Otherwise the bodies are meshed as
    # the solids they are and the job says why: a choice is never dropped silently
    # PR-D4: shells beside solids, and the shells of an instanced import, stay in the model of solids (shell.mixed): the
    # solids are meshed as they are, the mid-surfaces beside them, and every place a shell touched a body gets a *TIE
    shell: shell_mesh.Plan | None = None
    if settings.shell_bodies():
        ipc.progress(4, "shell", "Extracting the mid-surface of the shell bodies")
        shell, settings = shell_mesh.prepare(settings, notes, _body_labels(body_names), diag, warnings, ipc.log, str(out_dir),
                                             instanced=inst is not None or bool(notes.get("instances")), wrapped=wrapped is not None,
                                             inst=inst)
        if shell is not None:
            gs = settings.global_settings
            if not shell.mixed or not gmsh.model.getEntities(3):
                solid = want_volume = False
            if not shell.mixed:
                hidden = None

    # swept hexahedra (Wave B PR-B2): under "Hex" every body that can be swept is swept and the others get tetrahedra,
    # with the reason per body (decision D2). gmsh is asked for tetrahedra only from here on; the swept bodies are
    # hidden from it and written into the model after it has meshed the rest. hex_method "subdivision" is the old path.
    # Assemblies (PR-B5): on an instanced import the bodies that are meshed are swept and their copies get the swept
    # mesh; a swept body that touches another body keeps its own nodes and is joined to it by a tie; settings.hex_methods
    # choose tetrahedra for single bodies of a hex job, or a swept mesh for single bodies of a tet job.
    hex_job = gs.element_type == "hexahedral"
    sweep: hex_sweep.Plan | None = None
    sweep_cands: list[hex_sweep.Topology] = []
    want, chosen = hex_sweep.wanted(settings, hex_job, [int(t) for _, t in gmsh.model.getEntities(3)],
                                    (lambda b: inst.targets(3, b)) if inst is not None else None)
    if chosen and hex_job and gs.hex_method != "auto":
        warnings.append("The mesh method chosen for single bodies acts with swept hexahedra only: it is ignored by the subdivision method.")
    if want_volume and ((hex_job and gs.hex_method == "auto") or (gs.element_type == "tetrahedral" and want)):
        entries = hex_sweep.analyse(notes, diag, HELPER.pop("sweep", None), ipc.log,
                                    only=set(inst.meshed()) if inst is not None else None, cuts=settings.recorded_cuts())
        sweep, sweep_cands = hex_sweep.decide(entries, notes, settings, diag, inst, gs.element_order, want if chosen or not hex_job else None,
                                              hex_job)
        settings = settings.model_copy(update={"global_settings": gs.model_copy(update={"element_type": "tetrahedral"})})
        gs = settings.global_settings

    compounds = _apply_virtual_topology(settings, warnings)

    # inflation: decide prism layers vs graded fallback per body before anything is sized or meshed (F-20), so that the
    # converted controls lower Mesh.MeshSizeMin and get their size fields before the surface pre-mesh
    plan: dict[int, dict[str, Any]] = {}
    if want_volume and any(c.enabled and c.method == "prism_layers" for c in settings.inflation_controls):
        if hex_job or sweep is not None:
            warnings.append("Prism inflation layers are not combined with hexahedral subdivision; layers skipped." if sweep is None
                            else "Prism inflation layers are not combined with hexahedral meshing; layers skipped.")
        else:
            hmax0, hmin0 = resolve_sizes(gs, diag)
            floor0 = size_floor(gs, diag, settings)
            if floor0 is not None:
                hmin0 = max(hmin0, min(floor0, hmax0))  # the global minimum apply_global sets
            plan, fallbacks = _plan_inflation(settings, diag, hmin0, warnings, hmax0,
                                              part_cap.tet_cap(inp.get("max_tets_per_part")))
            if fallbacks:
                settings = with_graded(settings, fallbacks)
            if plan:  # face-scoped controls that cover a whole body extrude too (main() handled body-scoped ones)
                layered = for_prism_layers(settings, force=True)
                if layered is not settings:
                    _log_prism_settings(settings.global_settings, layered.global_settings)
                    settings, gs = layered, layered.global_settings

    LAST_RUN["global_settings"] = gs
    cap_tets = part_cap.tet_cap(inp.get("max_tets_per_part"))
    fallback = bool(inp.get("recombination_fallback"))
    # crash guard (PR-P2, PR-C7): the fallbacks this launch runs with, and what each mesh stage announces next
    stage_fbs = crash_guard.fallbacks(inp)
    stage_fb = next((f for f in stage_fbs if f.get("stage") == "high_order"), {})   # the quadratic step's own
    # a large assembly's bodies are meshed independently: they can be meshed in forks, and one can be left out
    separable = bool(notes.get("large_assembly")) and want_volume and not plan
    isolate = separable and crash_guard.ISOLATE in crash_guard.used(stage_fbs) and crash_guard.can_fork()
    unmeshed: list[dict[str, Any]] = []     # bodies the meshing engine failed on, left out by name (PR-C7)
    remeshed: list[dict[str, Any]] = []     # bodies whose first mesh was replaced by one made on their own (PR-C7)
    isolated: dict[str, Any] | None = None
    sizes = apply_global(gs, diag, want_volume, settings, compounds=len(compounds), mesh_source=notes.get("source_kind") == "mesh",
                         recombination_fallback=fallback)
    if shell is not None:
        shell.set_rules(settings, sizes, ipc.log, recombination_fallback=fallback)
    if sizes["recombination"]:
        # tells the job manager that a crash from here on may be Blossom's (M3-N1): it then relaunches once with
        # recombination_fallback set
        ipc.emit("recombination", algorithm=sizes["recombination"])
    if fallback and sizes["recombination"] == "simple":
        warnings.append(BLOSSOM_FALLBACK_WARNING)
        if retries is not None and BLOSSOM_RETRY not in retries:
            retries.append(BLOSSOM_RETRY)
    if compounds and gs.element_order == 2:
        warnings.append("Quadratic elements with virtual topology use straight mid-side nodes (no curved-element "
                        "optimisation): curved mid-side nodes invert the elements that cross a dissolved edge.")
    if gs.quad_recombine_surface and want_volume:
        warnings.append("Quad surface recombination is ignored for volume meshes: it would create pyramid elements that CalculiX cannot read.")
    face_tags, edge_tags, vol_tags, vertex_tags = _entity_sets()
    ipc.log(f"Global size: max {sizes['hmax']:.4g}, min {sizes['hmin']:.4g} (model diagonal {diag:.4g})"
            + (f", curvature angle {sizes['curvature_angle']:.3g} deg{' (auto)' if gs.curvature_auto else ''}" if sizes.get("curvature_angle") else ""))
    if sizes["floor"] is not None and abs(sizes["hmin"] - sizes["floor"]) <= sizes["floor"] * 1e-9:
        ipc.log(f"Minimum size raised to the small-feature threshold {sizes['floor']:.4g}: features below it are not resolved")
    if sizes["effective_min"] < sizes["hmin"]:
        ipc.log(f"Minimum size lowered to {sizes['effective_min']:.4g} so that local controls are honoured")
    # stale references after a re-import are reported before any money is spent
    for sel in settings.named_selections:
        existing = {0: vertex_tags, 1: edge_tags, 2: face_tags, 3: vol_tags}
        missing = [e for e in sel.entities if e.tag not in existing.get(e.dim, set())]
        if missing:
            warnings.append(f"Named selection '{sel.name}': {len(missing)} entit{'y' if len(missing) == 1 else 'ies'} no longer exist (geometry was re-imported).")
    for c in settings.sizing_controls:
        existing = {0: vertex_tags, 1: edge_tags, 2: face_tags, 3: vol_tags}
        if c.enabled and any(e.tag not in existing.get(e.dim, set()) for e in c.entities):
            warnings.append(f"Sizing '{c.name}' refers to entities that no longer exist.")

    # proximity pairs are measured on the CAD faces, before inflation layers replace any of them
    proximity: list[tuple[int, int, float]] = []
    if gs.capture_proximity:
        proximity = (find_proximity(proximity_limit(gs, sizes["hmax"]), diag, skip_bodies=hidden) if hidden
                     else find_proximity(proximity_limit(gs, sizes["hmax"]), diag))
        if proximity:
            ipc.log(f"Proximity: {len(proximity)} narrow face pair(s), smallest gap {min(p[2] for p in proximity):.4g}")
            for line in proximity_floor_notes(proximity, face_tags, sizes, gs.proximity_cells_across):
                ipc.log(line)

    # swept bodies: their source faces are quad-meshed now (never by this process's gmsh), their element counts are
    # exact from here on, and they are hidden from gmsh
    if sweep is not None:
        ipc.progress(6, "sweep", "Meshing the source faces of the swept bodies")
        hex_sweep.mesh_sources(sweep, sweep_cands, settings, inp, diag, sizes["hmax"], sizes["hmin"], gs.deterministic, ipc.log,
                               scratch=str(out_dir), build=mode != "estimate", cap_tets=cap_tets, labels=_body_labels(body_names))
        if inst is not None:
            sweep.place_copies(inst)   # the copies of a swept body carry its hexahedra: their rows say so
        warnings += [w for w in sweep.warnings + sweep.fallback_warnings(_body_labels(body_names)) if w not in warnings]
        warnings += [w for w in sweep.find_ties(_body_labels(body_names)) if w not in warnings]
        if sweep.swept and gs.element_order == 2 and not gs.serendipity:
            warnings.append(hex_sweep.SERENDIPITY_WARNING)
        over = hex_sweep.cap_rows(sweep, cap_tets, sizes["hmax"], sizes["effective_min"], _body_labels(body_names))
        if over:
            err = part_cap.PartCapError(part_cap.message(over, "sweep"), over)
            if mode != "estimate":
                raise err
            warnings.append(str(err).replace(" No mesh was written.", " Meshing with these settings will stop before the mesh is built."))
        sweep.hide()
    # what gmsh does not mesh: the copies of instanced meshing and the swept bodies
    skip: Any = _Skip(inst, sweep) if inst is not None or (sweep is not None and sweep.hidden) else wrapped

    if mode == "estimate":
        notes_f = build_fields(settings, sizes["hmax"], sizes["hmin"], face_tags, edge_tags, vol_tags, vertex_tags, proximity=proximity,
                               floor=sizes["floor"], hmin_free=sizes["hmin_free"], own_bodies_only=inst is not None)
        warnings += notes_f
        ipc.progress(20, "estimate", "Surface meshing for estimate")
        gmsh.option.setNumber("Mesh.ElementOrder", 1)
        if want_volume:
            # fail fast on a large assembly: a body over the per-part cap is reported in seconds, not after the whole
            # model's surface mesh (krc_actuator: minutes)
            try:
                announce("mesh_2d", crash_guard.ladder("mesh_2d", stage_fbs, runs_deterministic(gs)))
                part_cap.precheck(cap_tets, gs.element_order, gs.element_type, sizes["hmax"], sizes["effective_min"],
                                        _body_labels(body_names), ipc.log, gs.growth_rate, instances=skip)
                announce(None)
            except part_cap.PartCapError as e:
                announce(None)
                warnings.append(str(e).replace(" No mesh was written.", " Meshing with these settings will stop before the volume mesh."))
                # the whole model has at least the elements of the parts over the cap (a lower bound: the rest was
                # not surface-meshed); a part that is placed several times counts for each placement
                est = {"surface_elements": 0, "elements": sum(r["elements"] * int(r.get("instances") or 1) for r in e.rows),
                       "nodes": sum(r["nodes"] * int(r.get("instances") or 1) for r in e.rows), "partial": True,
                       "hmax": sizes["hmax"], "hmin": sizes["hmin"]}
                if sweep is not None:
                    est["elements"] += sweep.elements()
                    est["nodes"] += sweep.nodes()
                ipc.progress(100, "done", "Estimate ready")
                ipc.result(estimate=est, seconds=round(time.time() - t_start, 3), warnings=warnings)
                return
        # the estimate's surface mesh crashes like the mesh job's (krc_actuator: SIGSEGV after 1D intersections in a
        # parallel run): same crash guard, relaunched once deterministically
        announce("mesh_2d", crash_guard.ladder("mesh_2d", stage_fbs, runs_deterministic(gs)))
        if shell is not None:
            shell.generate(settings, ipc.log, warnings, str(out_dir))
        else:
            gmsh.model.mesh.generate(2)
        est = _estimate(diag, sizes["hmax"], settings, inst, sweep)
        est["hmax"], est["hmin"] = sizes["hmax"], sizes["hmin"]
        if shell is not None and shell.mixed and want_volume:
            # the shells beside the solids: their surface mesh is their mesh (copies of instanced shells count again)
            est["shell"] = {"bodies": len(shell.bodies), "faces": len(shell.faces), "mixed": True}
            n_el, n_nd = shell.surface_counts(gs.element_order)
            est["elements"] = int(est["elements"]) + n_el
            est["nodes"] = int(est["nodes"]) + n_nd
        elif shell is not None:
            est["shell"] = {"bodies": len(shell.bodies), "faces": len(shell.faces)}
            # the shell mesh is this surface mesh: its own nodes, and for quadratic elements one more per element edge
            # (edges = nodes + elements - Euler characteristic, which is small against both)
            linear = int(len(gmsh.model.mesh.getNodes()[0]))
            est["nodes"] = linear if gs.element_order == 1 else 2 * linear + int(est["elements"])
            if shell.copies:
                n_el, n_nd = shell.surface_counts(gs.element_order)
                est["elements"], est["nodes"] = n_el, n_nd
        if want_volume:
            try:
                part_cap.check_surface(cap_tets, gs.element_order, gs.element_type, sizes["hmax"], sizes["effective_min"],
                                       _body_labels(body_names), growth=gs.growth_rate, instances=skip)
            except part_cap.PartCapError as e:
                # the suggestion is tried on the body's surface: still surface meshing for the crash guard
                e = part_cap.verify_suggestion(e, cap_tets, gs.element_order, gs.element_type, sizes["hmax"], sizes["effective_min"],
                                               _body_labels(body_names), gs.growth_rate, ipc.log, skip)
                warnings.append(str(e).replace(" No mesh was written.", " Meshing with these settings will stop before the volume mesh."))
        announce(None)
        ipc.progress(100, "done", "Estimate ready")
        ipc.result(estimate=est, seconds=round(time.time() - t_start, 3), warnings=warnings)
        return

    replaced: dict[int, list[int]] = {}
    order = gs.element_order
    if plan:
        # every size field exists before the surface pre-mesh: gmsh does not remesh meshed surfaces (F-20, F-21)
        warnings += build_fields(settings, sizes["hmax"], sizes["hmin"], face_tags, edge_tags, vol_tags, vertex_tags, proximity=proximity,
                                floor=sizes["floor"], hmin_free=sizes["hmin_free"], own_bodies_only=inst is not None)
        ipc.progress(8, "surface", "Surface meshing before inflation layers")
        gmsh.option.setNumber("Mesh.ElementOrder", 1)
        # PR-C7: a crash while the layers are made is relaunched once without layers on any body
        announce("inflation", None if crash_guard.WITHOUT_LAYERS in crash_guard.used(stage_fbs) else crash_guard.WITHOUT_LAYERS)
        gmsh.model.mesh.generate(2)
        replaced = _prism_layers(plan)
        announce(None)
        gmsh.option.setNumber("Mesh.ElementOrder", order)
        if order == 2:
            # curved mid-side nodes in thin extruded layers invert elements and stall the high-order optimiser
            gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
            gmsh.option.setNumber("Mesh.HighOrderOptimize", 0)
            warnings.append("Quadratic elements with inflation layers use straight mid-side nodes (no curved-element optimisation).")
        for f in gmsh.model.mesh.field.list():
            gmsh.model.mesh.field.remove(f)

    # size fields (rebuilt after the layer step) so that body-scoped controls follow the replacement volumes
    face_tags, edge_tags, vol_tags, vertex_tags = _entity_sets()
    notes_f = build_fields(settings, sizes["hmax"], sizes["hmin"], face_tags, edge_tags, vol_tags, vertex_tags, volume_map=replaced, proximity=proximity,
                           floor=sizes["floor"], hmin_free=sizes["hmin_free"], own_bodies_only=inst is not None)
    warnings += [n for n in notes_f if n not in warnings]

    groups = _physical_groups(settings, body_names, replaced, warnings)
    if shell is not None:
        shell.physical_groups()

    ipc.progress(10, "meshing", "Meshing")
    t_mesh = time.time()
    # PR-P2: quadratic elements are made after the linear mesh in explicit steps (high_order.make_quadratic). Inflation
    # layers keep gmsh's own order-2 pass (straight mid-side nodes, pyramids split as quadratic elements below)
    quad_steps = order == 2 and not plan
    if quad_steps:
        gmsh.option.setNumber("Mesh.ElementOrder", 1)
    # a crash (signal) or an overrun in 2D / 3D meshing is relaunched with the next fallback of the ladder (PR-P2,
    # PR-C7): deterministically, then a large assembly with every body in a fork, any other model with another surface
    # algorithm / no volume optimisation
    det = runs_deterministic(gs)
    names = _body_labels(body_names)
    try:
        if isolate:
            # no mesher runs in this process: a body that ends its fork is named and left out, the rest is delivered
            unmeshed, isolated, changed = _mesh_isolated(names, warnings, want_volume, sizes["effective_min"], inst, skip, str(out_dir))
            if changed:
                groups = _physical_groups(settings, body_names, replaced, warnings)
            part_cap.check_linear(cap_tets, order, gs.element_type, sizes["hmax"], sizes["effective_min"], names, replaced,
                                  instances=skip)
        elif not plan:  # with inflation layers the surface mesh exists already
            announce("mesh_2d", crash_guard.ladder("mesh_2d", stage_fbs, det, separable))
            if want_volume:
                # fail fast on a large assembly: the riskiest bodies are surface-meshed and checked first
                part_cap.precheck(cap_tets, order, gs.element_type, sizes["hmax"], sizes["effective_min"], names, ipc.log,
                                  gs.growth_rate, instances=skip)
            if shell is not None:
                shell.generate(settings, ipc.log, warnings, str(out_dir))
                if not want_volume:
                    shell.orient(ipc.log, warnings)     # on the linear mesh, before the quadratic step
            else:
                gmsh.model.mesh.generate(2)
        if want_volume and not isolate:
            # per-part cap (PR-P3): from the surface mesh before the volume mesh, and on the real linear count before
            # the quadratic step (the RAM-heavy setOrder(2)). Layered meshes take gmsh's own straight order-2 pass:
            # made here explicitly after the check, the same elements as generate(3) at order 2 gave.
            try:
                part_cap.check_surface(cap_tets, order, gs.element_type, sizes["hmax"], sizes["effective_min"], names, replaced,
                                       ipc.log, gs.growth_rate, instances=skip)
            except part_cap.PartCapError as e:
                if replaced:
                    raise
                # the job stops: try the suggestion on that body so that the error names what fits
                raise part_cap.verify_suggestion(e, cap_tets, order, gs.element_type, sizes["hmax"], sizes["effective_min"],
                                                 names, gs.growth_rate, ipc.log, skip) from None
            if notes.get("large_assembly") and not plan:
                # bodies meshed on their own (not fragmented): one body whose surface mesh crosses itself stops gmsh's
                # whole volume mesh (krc_actuator: a 0.35 mm via under the 0.75 minimum size); leave it out, named
                if _skip_crossing_bodies(names, warnings, ipc.log, sizes["effective_min"], inst):
                    groups = _physical_groups(settings, body_names, replaced, warnings)
            if order == 2 and plan:
                gmsh.option.setNumber("Mesh.ElementOrder", 1)
            announce("mesh_3d", crash_guard.ladder("mesh_3d", stage_fbs, det, separable))
            gmsh.model.mesh.generate(3)
            announce(None)
            if shell is not None:
                # PR-D4: gmsh turns every surface mesh to its CAD face's direction again when it meshes volumes, so the
                # shells beside solids are oriented after the volume mesh (still linear)
                shell.orient(ipc.log, warnings)
            part_cap.check_linear(cap_tets, order, gs.element_type, sizes["hmax"], sizes["effective_min"], names, replaced,
                                  instances=skip)
            if order == 2 and plan:
                gmsh.option.setNumber("Mesh.ElementOrder", 2)
                gmsh.model.mesh.setOrder(2)
        announce(None)
    except (part_cap.PartCapError, CrossingBodiesError):
        announce(None)
        raise
    except Exception as e:
        # gmsh raises a plain Exception ("HXT 3D mesh failed", PLC errors); main() rebuilds gmsh and may retry
        if want_volume:
            # name the crossing faces ourselves while the surface mesh is still in the model (F-29, M1-N3)
            intersect.report(ipc.log)
            raise VolumeMeshError(str(e), layered=_failed_layered_bodies(replaced)) from e
        raise
    if want_volume:
        # a volume without elements is a failed volume mesh, never a surface-only "success" (F-27)
        empty = _empty_volumes(skip.hidden if skip is not None else None)
        if empty:
            intersect.report(ipc.log)
            raise VolumeMeshError(
                f"Volume{'s' if len(empty) > 1 else ''} {', '.join(map(str, empty))} produced no elements "
                "(open shell or failed boundary recovery); check the geometry for gaps.")
        # folded layers (offsets crossing at a rim) give inverted prisms: a layer failure, retried without layers (D01)
        inverted = _inverted_layer_elements(replaced)
        if inverted:
            n = sum(inverted.values())
            raise VolumeMeshError(f"{n:,} inflation layer element{'s are' if n != 1 else ' is'} inverted", layered=sorted(inverted))
        _, pyramid_equations = _split_pyramids_in_model(order, warnings)
    else:
        pyramid_equations = []
    if want_volume:
        # a flat linear tet makes ccx stop with "nonpositive jacobian" whatever the mid-side nodes do (impeller, 1 run
        # in 4 with HXT): repair pass, else ZeroVolumeError (main() retries once deterministically)
        # PR-C7: the pass runs in a fork first (it can end the process: krc_actuator, B6-4); in a large assembly a body
        # whose flat tetrahedra remain is left out by name instead of failing the job
        flat_left: dict[int, str] = {}
        high_order.guard_zero_volume(ipc.log, warnings, repair=order == 1 or quad_steps,
                                     leave_out=flat_left.update if separable else None, scratch=str(out_dir))
        if flat_left:   # the second try: the body meshed again on its own in a fork, repair pass included
            again = crash_guard.remesh_alone(sorted(flat_left), _flat_after_repair, ipc.log, scratch=str(out_dir)) \
                if crash_guard.can_fork() else {"meshed": [], "failed": {}}
            for v in again["meshed"]:
                remeshed.append({"tag": int(v), "name": names.get(int(v), f"Body {v}"), "reason": flat_left.pop(v)})
            for v, why in again["failed"].items():
                flat_left[v] += f"; meshed again on its own in a child process: {why}"
            if remeshed:
                n = len(remeshed)
                warnings.append(REMESHED_WARNING.format(
                    n=n, y_was="y was" if n == 1 else "ies were", its="its" if n == 1 else "their",
                    label=", ".join(f"'{r['name']}' (volume {r['tag']})" for r in remeshed[:10]),
                    more=f" and {n - 10} more" if n > 10 else ""))
        if flat_left:
            unmeshed += _leave_out_failed(flat_left, names, warnings, ipc.log, inst)
            groups = _physical_groups(settings, body_names, replaced, warnings)
    # repair stage (Wave C): on the linear mesh, before the quadratic step. The loop repairs the tetrahedra at or below
    # the contract's target (collapse, snap, peel, MMG inside the body, one finer re-mesh as the last operator) and
    # writes what it kept into the model; a mesh without such an element is not touched. Tied faces stay bit for bit
    if wrapped is not None:
        wrapped.show()   # the repair stage, the quadratic step and everything after them take the wrapped body like a meshed one
    repair_report = None
    if want_volume:
        ipc.progress(62, "repair", "Checking and repairing failing elements")
        tied = frozenset(int(f) for t in (notes.get("ties") or []) for f in list(t.get("faces_a") or []) + list(t.get("faces_b") or []))
        remesh = None
        if (gs.repair == "auto" and wrapped is None and not plan and inst is None and sweep is None and not compounds and not notes.get("large_assembly")
                and time.time() - t_mesh <= repair_stage.LOCAL_SIZE_MAX_MESH_S
                and crash_guard.WITHOUT_LOCAL_REMESH not in crash_guard.used(stage_fbs)):
            def remesh(points: list[tuple[list[float], float, float]]) -> Any:
                # PR-C7: a second meshing pass inside the job; a crash in it relaunches the job without this operator
                announce("repair_remesh", crash_guard.WITHOUT_LOCAL_REMESH)
                try:
                    return _local_size_remesh(points, lambda: part_cap.check_linear(
                        cap_tets, order, gs.element_type, sizes["hmax"], sizes["effective_min"], names, replaced, instances=skip), ipc.log)
                finally:
                    announce(None)
        repair_report = repair_stage.run(gs.repair, gs.repair_contract, ipc.log, locked_faces=tied, cap=cap_tets,
                                         selections=groups["selections"], scratch=str(out_dir), remesh=remesh)
    ho_summary = None
    if order == 2:
        # PR-C3: with repair "auto" the quadratic step ends with the curve guard (no tetrahedron is curved to or below
        # the contract's target) and checks the mid-side nodes of repaired edges against the CAD
        guarded = want_volume and gs.repair == "auto"
        ho_summary = _quadratic_step(sizes, stage_fb, 3 if want_volume else 2, quad_steps, warnings, retries,
                                     contract=gs.repair_contract if guarded else None,
                                     repaired_nodes=repair_stage.repaired_nodes() if guarded else None)
        repair_stage.add_curve_guard(repair_report, ho_summary.get("curve_guard"))
    if want_volume:
        # what had to wait for the quadratic step: second line elements of merged edges, merged CAD vertices, and the
        # faces, edges and named selections the repair absorbed
        warnings += repair_stage.finish(ipc.log)
    if wrapped is not None:
        wrapped.finish(order, ho_summary, warnings, ipc.log)   # mid-side nodes on the source, then the banner with what was measured
    if compounds:
        _dissolve_internal_edges(compounds)
    dropped = _purge_unused_gmsh_nodes(scratch=str(out_dir))
    if dropped:
        ipc.log(f"Removed {dropped:,} node(s) no element uses (virtual topology / inflation leftovers)")
    if sweep is not None and sweep.swept:
        # the swept bodies enter the model as one merged file; the Jacobian guard then straightens what would be
        # invalid. Before the copies are made: a copy of a swept body carries its hexahedra, guard included
        ipc.progress(70, "sweep", "Writing the swept hexahedra")
        hex_sweep.write(sweep, diag, ipc.log, warnings, scratch=str(out_dir))
        n_straight = sum(int(sw.report.get("straightened") or 0) * sweep.placed.get(b, 1) for b, sw in sweep.swept.items())
        if ho_summary is not None and n_straight:
            ho_summary["straightened"] = int(ho_summary.get("straightened") or 0) + n_straight
            if not str(ho_summary.get("mode", "")).endswith("straightened") and ho_summary.get("mode") != "straight":
                ho_summary["mode"] = f"{ho_summary.get('mode', 'curved')}_straightened"
    if shell is not None and shell.copies:
        # PR-D4: the instanced shells get their copies first (their mid-surfaces are hidden from gmsh until now)
        ipc.progress(70, "instances", "Copying the shell mesh onto repeated bodies")
        shell.copy_meshes(ipc.log, scratch=str(out_dir))
    if inst is not None:
        # the meshed bodies are final (quadratic nodes placed, leftovers gone): write their copies into the model.
        # Everything below reads the model, so quality, sets, deck, .msh and viewer hold every instance.
        ipc.progress(70, "instances", "Copying the mesh onto repeated bodies")
        instancing.copy_meshes(inst, ipc.log, scratch=str(out_dir))
    guard = (ho_summary or {}).get("curve_guard")
    if guard and (guard["straightened"] or guard["left"]):
        # every copy of a meshed body carries the body's straightened elements
        guard["straightened_with_copies"] = sum(n * (inst.count(int(b)) if inst is not None else 1) for b, n in guard["by_body"].items())
        warnings += high_order.guard_warnings(guard, guard["straightened_with_copies"])
    mesh_seconds = time.time() - t_mesh
    ipc.progress(72, "quality", "Computing quality metrics")

    if shell is not None and shell.mixed:
        coords, lut, blocks, dim = _collect_mesh(order, faces=sorted(shell.faces))
    else:
        coords, lut, blocks, dim = _collect_mesh(order)
    # never write a deck, .msh or viewer buffer from NaN/inf coordinates (M1-N1); main() retries once deterministically
    bad = non_finite_nodes(coords)
    if bad:
        raise NonFiniteNodesError(bad)
    hex_warning = hex_formulation_warning([b["ccx"] for b in blocks], gs.hex_formulation, swept=sweep is not None)
    if hex_warning:
        warnings.append(hex_warning)
    for b in blocks:  # solver formulation (C3D20R / C3D8 ...) names the block everywhere: deck, counts, viewer
        b["ccx"] = solver_type(b["ccx"], gs.hex_formulation, swept=sweep is not None)
        if shell is not None and b["dim"] == 2:   # S8R / S4 ... (PR-D3)
            b["ccx"] = shell_mesh.solver_type(b["ccx"], gs.shell_formulation)
    if not blocks:
        raise RuntimeError("Mesher produced no elements")
    type_blocks = [{"gmsh_type": b["gmsh_type"], "tags": b["tags"], "dim": b["dim"], "corners": b["conn"][:, : b["corners"]]} for b in blocks]
    arrays, qwarn = compute_metrics(type_blocks, order, coords)
    warnings += qwarn
    n_elem = sum(len(b["tags"]) for b in blocks)
    # centroids on corner nodes
    cent = np.concatenate([coords[b["conn"][:, : b["corners"]]].mean(axis=1) for b in blocks])
    type_names = np.concatenate([np.full(len(b["tags"]), b["ccx"]) for b in blocks])
    quality = summarize(arrays)
    worst = worst_elements(arrays, cent, type_names)
    gate_status, gate_rows = evaluate_gates(arrays, **gate_masks(type_blocks, order))
    repair_stage.count_curved_only(repair_report, gs.repair_contract, blocks, coords, arrays["sicn"], order)

    ipc.progress(80, "skin", "Extracting surface skin")
    skin, face_elements = _skin(blocks, dim, coords, lut, shell_faces=set(shell.faces) if shell is not None and shell.mixed and dim == 3 else None)

    # element -> body index
    elem_body = np.zeros(n_elem, dtype=np.uint16)
    per_body = []
    if dim == 3:
        tag_index = {}
        for b in blocks:
            tag_index[b["gmsh_type"]] = (b["tags"], b["offset"])
        for bi, g in enumerate(groups["bodies"]):
            count = 0
            for v in g["volumes"]:
                et, tg, _ = gmsh.model.mesh.getElements(3, v)
                for e, t in zip(et, tg):
                    e = int(e)
                    if e not in tag_index:
                        continue
                    tags, off = tag_index[e]
                    pos = np.searchsorted(tags, np.asarray(t, dtype=np.int64))
                    pos = np.clip(pos, 0, len(tags) - 1)
                    ok = tags[pos] == np.asarray(t, dtype=np.int64)
                    elem_body[off + pos[ok]] = bi
                    count += int(ok.sum())
            per_body.append({"tag": g["tag"], "name": g["name"], "elements": count})
            if inst is not None and inst.source.get(g["tag"], g["tag"]) != g["tag"]:
                per_body[-1]["mesh_of"] = inst.source[g["tag"]]   # this body carries a copy of that body's mesh
    shell_deck: dict[str, Any] | None = None
    if shell is not None and shell.mixed:
        # PR-D4: the shell bodies are numbered after the solid bodies; elem_body and the body rows hold both
        shell_deck = shell.deck(blocks, coords, lut, groups, _body_labels(body_names), gs.shell_formulation,
                                base=len(groups["bodies"]) if dim == 3 else 0, elem_body=elem_body)
        per_body = (per_body if dim == 3 else []) + shell_deck["per_body"]
    elif shell is not None:
        # shell jobs (PR-D3): the body, the thickness and the section of every element, the sets and surfaces of the
        # named selections on the shell, and the rows of the bodies
        shell_deck = shell.deck(blocks, coords, lut, groups, _body_labels(body_names), gs.shell_formulation)
        elem_body = shell_deck["elem_body"]
        per_body = shell_deck["per_body"]
    # hex jobs: how every body was meshed (method, hex fraction, source rung, scaled Jacobian, or the reason)
    hex_summary: dict[str, Any] | None = {"method": "subdivision"} if hex_job and dim == 3 else None
    if sweep is not None and dim == 3:
        for bi, row in enumerate(per_body):
            r = sweep.rows.get(int(row["tag"]))
            if r is None:
                continue
            row.update({k: v for k, v in r.items() if k not in ("tag", "elements")})
            src = int(inst.source.get(row["tag"], row["tag"])) if inst is not None else int(row["tag"])
            if chosen.get(src):
                row["method_chosen"] = chosen[src]   # the method was chosen for this body (settings.hex_methods)
            if r["method"] == "sweep":
                sj = arrays["jacobian"][elem_body == bi]
                row["scaled_jacobian"] = {"min": float(sj.min()), "median": float(np.median(sj))} if len(sj) else None
        hex_summary = sweep.summary()
        hex_summary["swept_elements"] = int(sum(len(b["tags"]) for b in blocks if b["gmsh_type"] in (5, 17, 12)))
        hex_summary["hex_fraction"] = hex_summary["swept_elements"] / n_elem if n_elem else 0.0
        if not hex_job:
            hex_summary["by_choice"] = True   # a tet job in which single bodies were chosen to be swept
        hex_summary["source_rungs"] = sorted({r["source_rung"] for r in sweep.rows.values() if r["method"] == "sweep"})

    ipc.progress(86, "export", "Writing solver files")
    exports: list[str] = []
    # --- CalculiX deck ---
    inp_blocks = []
    first = 1
    for b in blocks:
        conn = to_abaqus(b["conn"], b["gmsh_type"]) + 1
        inp_blocks.append({"ccx": b["ccx"], "conn": conn, "elset": f"ALL_{b['ccx']}", "first_id": first})
        first += len(conn)
    body_elsets: dict[str, np.ndarray] = {}
    for bi, g in enumerate(groups["bodies"]):
        body_elsets[f"BODY_{g['name']}"] = np.nonzero(elem_body == bi)[0] + 1
    node_sets: dict[str, np.ndarray] = {}
    elsets: dict[str, np.ndarray] = dict(body_elsets)
    surfaces: dict[str, list[tuple[int, int]]] = {}
    # a swept body keeps its own nodes where it touches a neighbour (hex_sweep: Plan.ties): an entity the two share
    # then carries two meshes, and the nodes of a body, face or edge are those of the elements on it, not the nodes
    # of its boundary entities (which hold the neighbour's nodes too)
    # after a repair a merged node sits on one CAD edge and is used by the elements of another: by element as well;
    # a wrap's faces have no edges of their own
    by_element = (sweep is not None and bool(sweep.ties)) or repair_stage.wrote_mesh() or wrapped is not None
    for s in groups["selections"]:
        nodes_in = []
        for t in s["tags"]:
            if by_element:
                nd = gmsh.model.mesh.getElements(s["dim"], t)[2]
                nt = np.unique(np.concatenate([np.asarray(n, dtype=np.int64) for n in nd])) if len(nd) else np.zeros(0, dtype=np.int64)
            else:
                nt, _, _ = gmsh.model.mesh.getNodes(s["dim"], t, includeBoundary=True)
            ids = _ids(lut, nt)
            nodes_in.append(ids[ids >= 0] + 1)
        node_sets[s["name"]] = np.unique(np.concatenate(nodes_in)) if nodes_in else np.zeros(0, dtype=np.int64)
        if s["dim"] == 2 and dim == 3:
            fl = [face_elements[t] for t in s["tags"] if t in face_elements]
            if fl:
                fe = np.concatenate(fl)
                fe = fe[fe[:, 0] != 0xFFFFFFFF]
                surfaces[s["name"]] = [(int(e) + 1, int(l) + 1) for e, l in np.unique(fe, axis=0)]
        if s["dim"] == 3:
            tags_set = set(s["tags"])
            sel_idx = [bi for bi, g in enumerate(groups["bodies"]) if g["tag"] in tags_set or any(v in tags_set for v in g["volumes"])]
            if sel_idx:
                elsets[s["name"]] = np.nonzero(np.isin(elem_body, sel_idx))[0] + 1
    if shell_deck is not None and shell.mixed:
        # a selection with entities on solids and on shells: the solid part and the shell part side by side
        for k, v in shell_deck["element_sets"].items():
            elsets[k] = np.union1d(elsets[k], v) if k in elsets else v
        for k, v in shell_deck["node_sets"].items():
            node_sets[k] = np.union1d(node_sets[k], v) if k in node_sets else v
        for k, v in shell_deck["surfaces"].items():
            surfaces[k] = surfaces.get(k, []) + v
    elif shell_deck is not None:
        elsets.update(shell_deck["element_sets"])
        node_sets.update(shell_deck["node_sets"])
        surfaces.update(shell_deck["surfaces"])
    skipped = unsupported_types(b["ccx"] for b in blocks)
    if skipped:
        # a deck with holes is a wrong result: fail instead of writing it (C-3)
        n_skip = sum(len(b["tags"]) for b in blocks if b["ccx"] in skipped)
        raise RuntimeError(f"The CalculiX deck would leave out {n_skip:,} element(s) of type {', '.join(skipped)}, which CalculiX cannot read.")
    all_ties = list(notes.get("ties") or []) + (sweep.ties if sweep is not None else [])
    if shell is not None and not shell.mixed:
        all_ties = []       # every body a shell: the shells' own interfaces are tied below (PR-D4)
    contact_ties: list[dict[str, Any]] = []
    interface_rows: list[dict[str, Any]] = []
    if conn_plan is not None:   # which interfaces are tied, put in contact or left alone (worker/connections.py)
        all_ties, contact_ties, interface_rows = conn_plan.interface_kinds(all_ties)
    ties = _tie_surfaces(all_ties, face_elements, groups, surfaces, dim, warnings, elem_body)
    shell_ties: list[dict[str, Any]] = []
    if shell is not None and shell.interfaces:
        # PR-D4: a shell edge or face on a solid face, a shell edge on another shell's face
        shell_ties = shell.tie_interfaces(face_elements, coords, surfaces, len(ties) + 1, _body_labels(body_names), warnings, ipc.log)
        ties += shell_ties
    conn_deck: connections.Deck | None = None
    if conn_plan is not None and dim == 3:
        contacts = _tie_surfaces(contact_ties, face_elements, groups, surfaces, dim, warnings, elem_body, kind="contact")
        for c in contacts:
            c["friction"] = contact_ties[c["index"]].get("friction")
            contact_ties[c["index"]]["row"]["written"] = True
        conn_deck = conn_plan.build(coords, blocks, face_elements, elem_body, {g["tag"]: bi for bi, g in enumerate(groups["bodies"])},
                                    first, avoid=[surfaces[t["slave"]] for t in ties], contacts=contacts,
                                    interface_rows=interface_rows, tie_count=len(ties))
        surfaces.update(conn_deck.surfaces)
    if hex_summary is not None and sweep is not None and sweep.ties:
        hex_summary["ties"] = sum(1 for t in ties if t["shared"])
    # node gates after the ties are known: coincident nodes of tied surfaces are separate on purpose (F-1)
    joined = all_ties + contact_ties if conn_deck is not None and conn_deck.contacts else all_ties
    tie_nodes = _tie_nodes(joined, lut) if ties or joined is not all_ties else None
    if shell_ties:
        tie_nodes = np.union1d(tie_nodes if tie_nodes is not None else np.zeros(0, dtype=np.int64), shell.tie_nodes(surfaces, shell_ties, blocks))
    gate_rows += node_checks(coords, [b["conn"] for b in blocks], diag, tie_nodes)
    if unmeshed:   # PR-C7: a mesh that leaves bodies out because the engine failed on them is never PASS or WARN
        gate_rows.append(crash_guard.unmeshed_gate_row(sum(len(r["bodies"]) for r in unmeshed)))
    gates = gate_summary(gate_status, gate_rows)
    written = np.zeros(n_elem + 1, dtype=bool)
    for b, ib in zip(blocks, inp_blocks):
        if b["ccx"] in CCX_SUPPORTED:
            written[ib["first_id"]: ib["first_id"] + len(ib["conn"])] = True
    # elements that fail / warn the quality gates, ready to inspect in the solver pre-processor
    for name, level in (("QUALITY_FAIL", 2), ("QUALITY_WARN", 1)):
        ids = np.nonzero(gate_status == level)[0] + 1
        if len(ids):
            elsets[name] = ids
    elsets = {k: v[written[v]] for k, v in elsets.items()}
    node_sets = dict(node_sets)
    surfaces = {k: [(e, l) for e, l in v if written[e]] for k, v in surfaces.items()}
    info = write_inp(str(out_dir / EXPORTS["inp"]), heading=f"mesh0 - {inp.get('mesh_name', 'mesh')} - {inp['filename']}",
                     nodes=coords, blocks=inp_blocks, node_sets=node_sets, element_sets=elsets, surfaces=surfaces,
                     units=settings.healing.target_unit, ties=ties,
                     comments=_deck_comments(inst, guard) + (wrapped.deck_comments() if wrapped is not None else [])
                     + (conn_deck.comments() if conn_deck is not None else [])
                     + (shell_deck["comments"] if shell_deck is not None else []), connections=conn_deck,
                     equations=[[(int(_ids(lut, n)) + 1, c) for n, c in eq] for eq in pyramid_equations],
                     shell_sections=shell_deck["sections"] if shell_deck is not None else None,
                     nodal_thickness=shell_deck["nodal_thickness"] if shell_deck is not None else None)
    exports.append("inp")
    conn_report = conn_deck.report(info["names"]["surface"]) if conn_deck is not None else None
    if conn_report is not None:
        warnings += conn_plan.not_applied + connections.report_warnings(conn_report)
    warnings += solver_name_warnings(info["names"], groups)
    if info["skipped_types"]:
        raise RuntimeError(f"Element types not supported by CalculiX were left out of the .inp: {', '.join(info['skipped_types'])}")
    # --- gmsh master file (binary); vtk/unv/bdf are derived from it on demand by export_worker ---
    gmsh.option.setNumber("Mesh.SaveAll", 1)
    gmsh.option.setNumber("Mesh.Binary", 1)
    gmsh.option.setNumber("Mesh.MshFileVersion", 4.1)
    try:
        gmsh.write(str(out_dir / EXPORTS["msh"]))
        exports += ["msh", "vtk", "unv", "bdf"]
    except Exception as e:
        warnings.append(f"Export msh failed: {e}")

    ipc.progress(94, "pack", "Packing viewer buffers")
    buffers: dict[str, np.ndarray] = {"nodes": coords.astype(np.float32)}
    type_meta = []
    for b in blocks:
        name = f"conn_{b['gmsh_type']}"
        buffers[name] = b["conn"][:, : b["corners"]].astype(np.uint32)
        type_meta.append({"gmsh_type": b["gmsh_type"], "ccx": b["ccx"], "count": int(len(b["tags"])), "corners": int(b["corners"]),
                          "nodes_per_element": int(b["nodes"]), "offset": int(b["offset"]), "buffer": name, "dim": b["dim"]})
    for k, a in arrays.items():
        buffers[f"q_{k}"] = viewer_values(k, a)  # same bins as the summary histogram; NaN stays NaN (F-35)
    # gate status as a colour-by value: 1 pass, 0.5 warn, 0 fail (higher is better)
    buffers["q_gate"] = np.choose(gate_status, [1.0, 0.5, 0.0]).astype(np.float32)
    buffers["elemBody"] = elem_body
    if shell_deck is not None:
        buffers["elemThickness"] = shell_deck["elem_thickness"]   # the wall of every shell element, for the viewer
    buffers["skinTris"] = skin["tris"]
    buffers["skinFace"] = skin["face"]
    buffers["skinElem"] = skin["elem"]
    buffers["skinFlag"] = skin["flag"]
    element_counts: dict[str, int] = {}
    for b in blocks:
        element_counts[b["ccx"]] = element_counts.get(b["ccx"], 0) + int(len(b["tags"]))
    wall = time.time() - t_start
    meta = {
        "kind": "mesh", "dim": dim, "order": order, "types": type_meta, "num_nodes": int(len(coords)), "num_elements": int(n_elem),
        "bbox": [float(v) for v in bbox], "bodies": per_body, "skin_triangles": int(len(skin["tris"])),
    }
    (out_dir / "mesh.m0b").write_bytes(pack(buffers, meta))
    summary = {
        "num_nodes": int(len(coords)), "num_elements": int(n_elem), "element_counts": element_counts, "per_body": per_body,
        "quality": quality, "gates": gates, "dof": _dof(blocks, len(coords)) if shell is not None else 3 * int(len(coords)), "worst_elements": worst, "wall_seconds": round(wall, 3), "mesh_seconds": round(mesh_seconds, 3),
        "cpu_cores": threads_for(gs), "exports": exports, "warnings": warnings, "bbox": [float(v) for v in bbox],
        "dim": dim, "order": order, "sizes": sizes, "skin_triangles": int(len(skin["tris"])),
        "selections": [{"name": s["name"], "dim": s["dim"], "count": len(s["tags"])} for s in groups["selections"]],
        # what actually ran (parity metadata, F-37 / D6)
        "deterministic": _job_deterministic(gs, sweep), "threads_used": threads_for(gs),
        "algorithm_3d_used": algorithm_3d_for(gs) if dim == 3 and not (sweep is not None and hex_summary and not hex_summary["tet_bodies"]) else None,
        "gmsh_version": gmsh.__version__, "retries": list(retries or []), "high_order": ho_summary,
    }
    if stage_fbs or unmeshed or isolated or remeshed:   # PR-C7: which path produced this mesh, and what it left out
        summary["containment"] = {
            "attempts": 1 + len(stage_fbs), "fallbacks": [dict(f) for f in stage_fbs],
            "path": "isolated" if isolated else next((f["fallback"] for f in reversed(stage_fbs)), "as_asked"),
            "isolated": isolated, "remeshed": remeshed, "unmeshed": unmeshed,
            "unmeshed_bodies": sum(len(r["bodies"]) for r in unmeshed)}
    if conn_report is not None:         # only when the settings chose connections (PR-D6): bolts, bodies left out, interfaces
        summary["connections"] = conn_report
    if wrapped is not None:             # only when the job asked for a wrap (PR-C4): volume delta, distance, thin walls
        summary["wrap"] = wrapped.report
        summary["algorithm_3d_used"] = "mmg_levelset"
    if repair_report is not None:       # volume meshes (Wave C): what the repair stage measured and did
        summary["repair"] = repair_report
    if hex_summary is not None:         # hexahedral jobs only (PR-B2)
        summary["hex"] = hex_summary
    if shell_deck is not None:          # shell jobs only (PR-D3): bodies, thickness, mass delta, quad share, normals
        summary["shell"] = shell_deck["summary"]
        if shell.mixed or shell.tie_rows:   # PR-D4: solids beside the shells, the interfaces and their ties, copies
            summary["shell"].update(mixed=shell.mixed, solid_bodies=len(shell.solids), interfaces=shell.tie_rows,
                                    ties=sum(1 for r in shell.tie_rows if r["tied"]), copied=dict(shell.copied))
    if notes.get("virtual_topology"):   # only when a merge_faces / collapse_edges operation ran (PR-A5)
        summary["virtual_topology"] = notes["virtual_topology"]
    if inst is not None:                # instanced imports only (PR-A3)
        summary["instancing"] = inst.summary()
    elif inst_note:
        summary["instancing"] = {"enabled": False, "reason": inst_note}
    (out_dir / "summary.json").write_text(json.dumps(summary))
    ipc.progress(100, "done", f"{n_elem:,} elements, {len(coords):,} nodes")
    ipc.result(summary=summary, seconds=round(wall, 3))


def _job_deterministic(gs: GlobalMeshSettings, sweep: hex_sweep.Plan | None) -> bool:
    """Whether the mesh is the same on every run: what gmsh meshed is (sizing.runs_deterministic), and no swept body
    took its source from Algorithm 11 (the structured rules and full-quad recombination are repeatable)."""
    if sweep is None:
        return runs_deterministic(gs)
    rows = list(sweep.rows.values())
    swept_ok = all(r.get("source_rung") != "quasi_structured" for r in rows if r["method"] == "sweep")
    return swept_ok and (runs_deterministic(gs) or all(r["method"] == "sweep" for r in rows))


def _plan_instancing(settings: MeshSettings, notes: dict[str, Any], diag: float) -> tuple[instancing.Plan | None, str | None]:
    """The instancing plan of this job, or (None, why not). (None, None): the import was not instanced."""
    table = notes.get("instances")
    if not table:
        return None, None
    if settings.instancing.mode == "off":
        ipc.log("Instanced meshing is off in the settings: every body is meshed on its own")
        return None, "instanced meshing is off in the settings"
    gs = settings.global_settings
    hmax, hmin = resolve_sizes(gs, diag)
    layered = [(e.dim, e.tag) for c in settings.inflation_controls if c.enabled and c.method == "prism_layers" for e in c.entities]
    p = instancing.plan(table, diag, keep=settings.bodies or None, unique=[e.tag for e in settings.instancing.unique if e.dim == 3],
                        regions=region_boxes(settings, hmax, hmin), layered=layered, log=ipc.log)
    if p is None:
        ipc.log("Instanced meshing: no shape is meshed more than once with these settings; every body is meshed on its own")
        return None, "no shape is meshed more than once"
    n, meshed = len(p.source), len(p.meshed())
    ipc.log(f"Instanced meshing: {meshed:,} of {n:,} bodies are meshed, {n - meshed:,} receive a copy "
            f"({len(p.copies):,} shapes placed more than once; planned in {p.seconds['plan']:.1f} s)")
    if p.one_by_one:
        k = sum(1 for b in p.source if p.family[b] in p.one_by_one)
        ipc.log(f"Instanced meshing: {k:,} bodies of {len(p.one_by_one):,} shape(s) carry prism inflation layers and are "
                "meshed one by one (the control is applied to each)")
    reasons: dict[str, list[int]] = {}
    for d in p.detached:
        reasons.setdefault(d["reason"], []).append(d["body"])
    for why, bodies in reasons.items():
        ipc.log(f"Instanced meshing: {len(bodies):,} bod{'y is' if len(bodies) == 1 else 'ies are'} meshed on "
                f"{'its' if len(bodies) == 1 else 'their'} own ({why}): {', '.join(map(str, bodies[:12]))}"
                f"{' ...' if len(bodies) > 12 else ''}", "info" if why == instancing.REASON_UNIQUE or why.startswith(instancing.REASON_REGION) else "warning")
    return p, None


def _plan_connections(settings: MeshSettings, inp: dict[str, Any], body_names: dict[int, str], warnings: list[str]) -> connections.Plan | None:
    """The connection plan of this job (worker/connections.plan) on the model as imported: volumes of the bodies that
    leave the mesh and the reach of the bearing faces are read from the model here."""
    import gmsh

    def volume_of(tag: int) -> float | None:
        try:
            return float(gmsh.model.occ.getMass(3, tag))
        except Exception:
            return None

    def face_reach(face: int, centre: list[float]) -> float | None:
        try:
            bb = gmsh.model.getBoundingBox(2, face)
        except Exception:
            return None
        return float(max(math.dist(centre, (x, y, z)) for x in (bb[0], bb[3]) for y in (bb[1], bb[4]) for z in (bb[2], bb[5])))

    return connections.plan(settings, inp.get("connections"), _body_labels(body_names), warnings, units=settings.healing.target_unit,
                            volume_of=volume_of, face_reach=face_reach, log=ipc.log)


def _deck_comments(inst: instancing.Plan | None, guard: dict[str, Any] | None = None) -> list[str]:
    """Lines for the head of the deck that say how an instanced mesh was made and what the curve guard changed.
    CalculiX reads at most 132 characters per line."""
    lines = []
    if inst is not None and inst.copies:
        n = sum(len(c) for c in inst.copies.values())
        lines += [f"Instanced mesh: {n:,} bodies carry a copy of the mesh of one of {len(inst.copies):,} meshed bodies:",
                  "the same elements moved by a rigid motion, with their own node ids, element ids and element set."]
    if guard and guard["straightened"]:
        n = guard.get("straightened_with_copies", guard["straightened"])
        lines += [f"Curve guard: {n:,} quadratic tetrahedr{'on has' if n == 1 else 'a have'} straight edges; curved, "
                  f"{'it' if n == 1 else 'they'} would be at or below SICN {guard['line']:g}.",
                  f"Largest mid-side node move {guard['largest_move']:.6g} (on the boundary {guard['largest_boundary_move']:.6g})."]
    return lines


def _body_labels(body_names: dict[int, str]) -> dict[int, str]:
    return {int(k): str(v) for k, v in body_names.items()}


HIGH_ORDER_RETRY = {"straighten": "high_order_crash: remeshed with curved mid-side nodes and invalid elements straightened",
                    "straight": "high_order_crash: remeshed with straight mid-side nodes"}


def _quadratic_step(sizes: dict[str, Any], stage_fb: dict[str, Any], dim: int, quad_steps: bool, warnings: list[str],
                    retries: list[str] | None, contract: Any = None, repaired_nodes: Any = None) -> dict[str, Any]:
    """Quadratic elements (PR-P2): the explicit setOrder(2) / bounded optimiser / straightening step, or, when the mesh
    is already of order 2 (inflation layers: straight mid-side nodes), only its summary entry."""
    import gmsh

    ho = sizes.get("high_order") or {"straight": False, "optimiser": "none"}
    straight = bool(gmsh.option.getNumber("Mesh.SecondOrderLinear") == 1)
    optimiser = ho["optimiser"]
    fb = stage_fb.get("fallback") if stage_fb.get("stage") == "high_order" else None
    if fb:
        why = stage_fb.get("reason") or "crash"
        if fb == "straight":
            straight = True
            gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
            warnings.append(high_order.STRAIGHT_FALLBACK_WARNING)
        else:
            optimiser = "none"
            warnings.append(high_order.OPTIMISER_FALLBACK_WARNING)
        if retries is not None and HIGH_ORDER_RETRY[fb] not in retries:
            retries.append(HIGH_ORDER_RETRY[fb] + f" ({why})")
    if not quad_steps:
        return {"mode": "straight", "straightened": 0, "optimiser": None}
    ipc.progress(66, "high_order", "Quadratic elements")
    res = high_order.make_quadratic(dim, optimiser, straight, ipc.log, warnings, announce=announce,
                                    budget_s=high_order.optimiser_budget(), contract=contract, repaired_nodes=repaired_nodes)
    announce(None)
    return res


def _log_prism_settings(before: GlobalMeshSettings, after: GlobalMeshSettings) -> None:
    if after.deterministic and not before.deterministic:
        ipc.log(PRISM_DETERMINISTIC_LOG)
    if before.curvature_auto and not after.curvature_auto:
        ipc.log(PRISM_CURVATURE_LOG.format(angle=after.curvature_normal_angle))


def main(job_dir: str) -> None:
    import gmsh

    t_start = time.time()
    inp = json.loads(Path(job_dir, "input.json").read_text())
    settings = MeshSettings.model_validate(inp.get("settings", {}))
    mode = inp.get("mode", "mesh")
    out_dir = Path(inp["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    body_names = {int(k): v for k, v in (inp.get("body_names") or {}).items()}
    warnings: list[str] = []

    # At most one automatic retry per job, and it is deterministic (one thread, Delaunay; D6): for a volume failure of a
    # mesh with inflation layers (the retry has no layers on any body, PR-11 / D7), for an HXT volume failure (HXT is
    # fastest but strict) or for nodes with non-finite coordinates (M1-N1). Without layers, a deterministic run would
    # give the same result again, so it is not retried.
    # prism layers mesh deterministically (one thread, Delaunay; M2-N3) with the set curvature angle
    # (sizing.for_prism_layers), but only when the inflation plan extrudes a body: _run decides that before forcing the
    # settings (PR-P3), and LAST_RUN tells the retry below what actually ran. The layer-removal retry still applies.
    current = settings
    retries: list[str] = []
    drop_layers = False
    for stage_fb in crash_guard.fallbacks(inp):
        # the job manager relaunched this job after a crash or an overrun in an announced stage (PR-P2 crash guard);
        # PR-C7: possibly more than once, each time with the next fallback of the ladder (crash_guard.ladder)
        fb = stage_fb.get("fallback")
        why = stage_fb.get("reason") or "crash"
        what = f"The meshing engine {'ran over its time budget' if why == 'overrun' else 'crashed'} during {STAGE_LABELS.get(stage_fb.get('stage'), 'meshing')}"
        kind = f"{stage_fb.get('stage')}_{'overrun' if why == 'overrun' else 'crash'}"
        upd: dict[str, Any] = {"deterministic": True}
        if fb == crash_guard.WITHOUT_LOCAL_REMESH:
            # the repair loop's finer re-mesh crashed: the same job again, the loop without that operator (_run)
            warnings.append(f"{what}; meshed again as asked, and the repair loop ran without that operator.")
            retries.append(f"{kind}: repaired without the finer re-mesh ({why})")
            continue
        if fb == crash_guard.DETERMINISTIC:
            warnings.append(f"{what}; remeshed once deterministically (one thread, Delaunay).")
            retries.append(f"{kind}: remeshed deterministically ({why})")
        elif fb in FALLBACK_NOTES:
            warnings.append(f"{what}{' again' if len(retries) else ''}; {FALLBACK_NOTES[fb][0]}.")
            retries.append(f"{kind}: {FALLBACK_NOTES[fb][1]} ({why})")
            if fb == crash_guard.OTHER_SURFACE:
                upd["algorithm_2d"] = "meshadapt"
            elif fb == crash_guard.NO_OPTIMISATION:
                upd.update(optimize=False, optimize_netgen=False)
            elif fb == crash_guard.WITHOUT_LAYERS:
                settings = without_layers(settings)
        else:
            continue   # high_order fallbacks act in the quadratic step
        settings = settings.model_copy(update={"global_settings": settings.global_settings.model_copy(update=upd)})
        current = settings
    if ((settings.global_settings.element_type == "hexahedral" and settings.global_settings.hex_method == "auto")
            or (settings.global_settings.element_type == "tetrahedral"
                and any(h.enabled and h.method == "auto" and h.bodies for h in settings.hex_methods))):
        # the sweep analysis needs the OCP kernel: a helper child loads it now, before gmsh has a thread, so this
        # process neither waits for it nor carries its memory (as in the geometry job)
        HELPER["sweep"] = hex_sweep.start_helper(inp["source_path"])
    while True:
        gs = current.global_settings
        init_gmsh(threads=threads_for(gs), verbosity=4)
        gmsh.option.setNumber("General.Terminal", 1)  # gmsh's own log lines are relayed by the service
        LAST_RUN.clear()
        try:
            _run(inp, current, mode, out_dir, body_names, warnings, t_start, retries)
            return
        except part_cap.PartCapError as e:
            # over the per-part cap: a retry would give the same count, and the user has to change the sizes
            ipc.error(str(e), warnings=warnings, part_cap=e.rows)
            sys.exit(2)
        except VolumeMeshError as e:
            gs = LAST_RUN.get("global_settings", gs)  # what actually ran (prism settings only when a body extruded)
            can_retry = not retries and not gs.deterministic
            if not retries and e.layered:
                bodies = ", ".join(map(str, e.layered))
                msg = (f"Inflation layers removed: they intersect on body {bodies} ({e}). Remeshed once without inflation "
                       "layers on any body (one thread, Delaunay).")
                retries.append(f"inflation_layers_removed: body {bodies}: {e}")
                drop_layers = True
                warnings[:] = [msg]
                ipc.log(msg, "warning")
                ipc.progress(10, "meshing", "Retrying without inflation layers")
            elif can_retry and gs.element_type == "tetrahedral" and algorithm_3d_for(gs) == "hxt":
                msg = f"HXT could not mesh this geometry ({e}); retrying with the Delaunay algorithm on one thread (deterministic)."
                retries.append(f"hxt_volume_failure: {e}")
                warnings[:] = [msg]  # warnings of the failed attempt are collected again by the retry
                ipc.log(msg, "warning")
                ipc.progress(10, "meshing", "Retrying with Delaunay")
            else:
                ipc.error(f"Volume meshing failed: {e}", traceback=traceback.format_exc(), warnings=warnings)
                sys.exit(2)
        except (NoVolumeError, CrossingBodiesError, wrap_stage.WrapFailed) as e:
            ipc.error(str(e), warnings=warnings)
            sys.exit(2)
        except high_order.ZeroVolumeError as e:
            gs = LAST_RUN.get("global_settings", gs)
            if not retries and not gs.deterministic:
                msg = f"{e} Retrying once deterministically (one thread, Delaunay)."
                retries.append(f"zero_volume_tets: {len(e.elements)}")
                warnings[:] = [msg]
                ipc.log(msg, "warning")
                ipc.progress(10, "meshing", "Retrying deterministically")
            else:
                ipc.error(str(e), warnings=warnings)
                sys.exit(2)
        except NonFiniteNodesError as e:
            gs = LAST_RUN.get("global_settings", gs)
            if not retries and not gs.deterministic:
                msg = f"{e.count:,} node(s) came out with non-finite coordinates; retrying once deterministically (one thread, Delaunay)."
                retries.append(f"non_finite_nodes: {e.count}")
                warnings[:] = [msg]
                ipc.log(msg, "warning")
                ipc.progress(10, "meshing", "Retrying deterministically")
            else:
                ipc.error(str(e), traceback=traceback.format_exc(), warnings=warnings)
                sys.exit(2)
        except Exception as e:
            ipc.error(f"{type(e).__name__}: {e}", traceback=traceback.format_exc(), warnings=warnings)
            sys.exit(2)
        finally:
            helper = HELPER.pop("sweep", None)
            if helper is not None:
                helper.cancel()
            try:
                gmsh.finalize()
            except Exception:
                pass
        current = settings.model_copy(update={"global_settings": settings.global_settings.model_copy(update={"deterministic": True})})
        if drop_layers:
            current = without_layers(current)

if __name__ == "__main__":
    main(sys.argv[1])

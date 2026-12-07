"""Per-part element cap (pilot hardening PR-P3, plan section 2.4).

A single part meshed with millions of tetrahedra needs several GB of RAM (gt2_pulley with a graded inflation fallback:
4.66 M tets, 6.2 GB) and minutes in setOrder(2). The beta caps every part (body) at ``max_tets_per_part`` linear
tetrahedra (500,000 by default, never more than 1,000,000 whatever the environment says) and the derived node count
(1.45 x the tet cap for quadratic tets, 0.27 x for linear ones: the ratios ``mesh_worker._estimate`` uses). A hex job
subdivides every tet into 4 hexes, so its cap is 4 x the tet cap in hexahedra, and its node cap is derived from that
hex count (``NODES_PER_HEX``), not from the tets: a linear hex mesh has about 4.5 nodes per tet it came from.

The cap is checked twice:

* before the volume mesh, per body from its surface mesh, with ``_estimate``'s calibrated ``1.13 V (T/A)^1.5``;
* after the linear volume mesh and before ``setOrder(2)`` (the RAM-heavy step), on the real element count per body.

On a large assembly the first check needs the whole model's surface mesh (krc_actuator: 1,607 bodies, 1D + 2D 142 s
deterministic, two jobs and a crash relaunch made it 13 min before the cap error). :func:`precheck` (fail fast) runs it
first on the few bodies most likely to pass the cap (largest area, most faces, largest volume): it surface-meshes only
those, checks them, then clears the mesh so that the normal run is unchanged.

A body over the cap stops the job with :class:`PartCapError`; the message names the body, its count, the cap, and
the sizes that would fit. ``diagnostics`` turns that message into the failed job's diagnostics card (Locate frames the
body). The workspace limit ``max_elements`` (whole job) is unchanged.

Instanced meshing (Wave A PR-A3, worker/instancing.py): a body placed many times is meshed once, so the cap is checked
on the body that is meshed and holds for each of its copies. Every function that looks at the model takes
``instances`` (the instancing plan): the copies it hides are neither meshed nor counted, hiding and showing bodies
leaves them hidden, and a row over the cap says how many times the part is placed and what that makes in all.
"""
from __future__ import annotations

import math
import os
import re
from typing import Any, Iterable

DEFAULT_TETS_PER_PART = 500_000
TETS_PER_PART_CEILING = 1_000_000
NODES_PER_TET = {1: 0.27, 2: 1.45}  # mesh_worker._estimate
HEX_PER_TET = 4  # tet/tri subdivision: every tet becomes 4 hexes (mesh_worker._estimate)
# Nodes per hexahedron of a subdivided tet mesh, by order (C3D8, C3D20). Measured on the corpus at default sizing:
# 1.14-1.15 and 4.34-4.37 on bulky parts (A01 cube, A02 cylinder), 1.30-1.34 and 4.82-4.94 on thin ones (A04 tube, A06
# beam). Like the tet ratios (0.27 against a measured 0.21-0.34 on the same parts) they sit in between: a bulky part
# is stopped by its element count, a thin one a little earlier by its nodes. Until this existed the node cap of a hex
# job was the tets' (135,000 nodes for linear elements at the default cap), which refused a 127,000-hex cube.
NODES_PER_HEX = {1: 1.2, 2: 4.6}
EST_K = 1.13  # mesh_worker._estimate: N3D ~ 1.13 V (T/A)^1.5 for a size-graded tet mesh
# Graded-band estimate (PR-P3): N ~ CORE_K V / H^3 + BAND_K / (g - 1) * sum_f A_f (1 / h_f^2 - 1 / H^2), with h_f the
# mean edge of face f's triangles, H the global maximum size and g the growth rate. Calibrated at g = 1.5 on bracket
# (default and a 0.3 face sizing), A06, knight, gt2_pulley (real/estimate 0.95-1.1; chess_clock and impeller 0.5-0.6).
# The uniform-density formula above overestimates local refinement (bracket with one 0.3 face: 1.98 M vs 771 k real),
# the band model underestimates bodies thinner than their band (gt2_pulley hub graded at 0.15: 373 k vs 1.52 M): the
# smaller of the two is used, so that the pre-check never refuses a mesh that fits, and the real count before
# setOrder(2) catches the rest.
CORE_K = 4.0
BAND_K = 5.0
FIT_MARGIN = 1.3  # sizes suggested for a part over the cap aim ~25 % under it (the estimate is good to ~15 %)
ENV = "MESH0_MAX_TETS_PER_PART"
MARKER = "per-part element cap"
EXTEND_PHRASE = "'Extend sizes from boundary'"


def tet_cap(value: Any = None) -> int:
    """The per-part tet cap: value (the service's setting, sent in the job input), else the MESH0_MAX_TETS_PER_PART
    environment variable, else 500,000; clamped to 1..1,000,000 (the hard ceiling the environment cannot lift)."""
    if value is None:
        value = os.environ.get(ENV)
    try:
        cap = int(float(value)) if value not in (None, "") else DEFAULT_TETS_PER_PART
    except (TypeError, ValueError):
        cap = DEFAULT_TETS_PER_PART
    return max(1, min(TETS_PER_PART_CEILING, cap))


def node_cap(tets: int, order: int, element_type: str = "tetrahedral") -> int:
    """Nodes of a part meshed with ``tets`` tetrahedra of the given order (the derived max_nodes_per_part); for a hex
    job, with the ``4 x tets`` hexahedra the tets are subdivided into."""
    if element_type == "hexahedral":
        return int(tets * HEX_PER_TET * NODES_PER_HEX.get(order, NODES_PER_HEX[2]))
    return int(tets * NODES_PER_TET.get(order, NODES_PER_TET[2]))


def element_cap(tets: int, element_type: str) -> int:
    """The cap in elements of the job's type: hex subdivision turns each tet into 4 hexes, so its cap is 4x."""
    return tets * HEX_PER_TET if element_type == "hexahedral" else tets


def estimate_tets(volume: float, area: float, triangles: int, faces: list[tuple[float, int]] | None = None,
                  hmax: float | None = None, growth: float = 1.5) -> int:
    """Tet count of one body from its surface mesh (never below the triangle count): ``_estimate``'s uniform-density
    formula, or the graded-band estimate when lower (faces: (area, triangles) per face; see BAND_K)."""
    if volume <= 0 or area <= 0 or triangles <= 0:
        return max(0, int(triangles))
    n = EST_K * volume * (triangles / area) ** 1.5
    if faces and hmax and hmax > 0:
        band = 0.0
        for a, t in faces:
            if a > 0 and t > 0:
                h2 = 4 * a / (math.sqrt(3) * t)  # mean edge^2 of t equilateral triangles covering a
                band += a * max(0.0, 1 / h2 - 1 / hmax ** 2)
        n = min(n, CORE_K * volume / hmax ** 3 + BAND_K / (max(1.05, growth) - 1) * band)
    return max(int(triangles), int(n))


def fit_factor(count: int, cap: int) -> float:
    """How much coarser every size must be for count to fit under cap: counts scale with size^-3 in 3D."""
    if count <= cap or cap <= 0:
        return 1.0
    return (count * FIT_MARGIN / cap) ** (1.0 / 3.0)


class PartCapError(RuntimeError):
    """A part's mesh would exceed (or exceeds) the per-part element cap; nothing is retried."""

    def __init__(self, message: str, rows: list[dict[str, Any]]):
        super().__init__(message)
        self.rows = rows


def _fmt(x: float) -> str:
    return f"{x:.3g}"


def message(rows: list[dict[str, Any]], stage: str) -> str:
    """The job error for the bodies over the cap. stage: "estimate" (from the surface mesh), "sweep" (a swept body:
    source quads times layers, exact, before the mesh is built) or "mesh" (real count)."""
    r = rows[0]
    what = {"estimate": "estimated at", "sweep": "swept into"}.get(stage, "meshed with")
    unit = "hexahedra" if r.get("hex") else "tetrahedra"
    name = r.get("name")
    who = f"Body '{name}' (volume {r['body']})" if name and name != str(r["body"]) else f"Body {r['body']} (volume {r['body']})"
    head = (f"{who} {what} {r['elements']:,} {unit} ({r['nodes']:,} nodes) exceeds the {MARKER} of "
            f"{r['cap']:,} {unit} ({r['node_cap']:,} nodes).")
    fit = ""
    if r.get("extend_off"):
        fit = (f" Its small edges set tiny element sizes across its faces: with {EXTEND_PHRASE} off it is about "
               f"{r['extend_off_elements']:,} {unit} (maximum element size of about {_fmt(r['max_size'])} and a minimum "
               f"size of about {_fmt(r['min_size'])}, as now); or coarsen the local controls on this body.")
    elif r.get("max_size"):
        fit = (f" A maximum element size of about {_fmt(r['max_size'])} and a minimum size of about {_fmt(r['min_size'])} "
               f"({_fmt(r['factor'])}x coarser) would fit; or coarsen the local controls on this body.")
    elif r.get("no_fit"):
        fit = (" Coarser global sizes do not bring it under the cap: coarsen the local controls on this body, turn off "
               "curvature sizing, or split the part.")
    more = f" {len(rows) - 1} more bod{'y is' if len(rows) == 2 else 'ies are'} over the cap." if len(rows) > 1 else ""
    placed = ""
    if int(r.get("instances") or 1) > 1:
        k = int(r["instances"])
        placed = (f" This part is placed {k:,} times in the assembly and meshed once: {k * r['elements']:,} {unit} "
                  f"({k * r['nodes']:,} nodes) in all, and the cap applies to each placement.")
    return head + placed + fit + more + " No mesh was written."


def over_cap(counts: dict[int, int], cap_tets: int, order: int, element_type: str, hmax: float, hmin: float,
             names: dict[int, str] | None = None, nodes: dict[int, int] | None = None,
             placed: dict[int, int] | None = None) -> list[dict[str, Any]]:
    """Rows for the bodies whose element count (tets, or hexes for hex jobs) or node count passes the cap, largest
    first. nodes: real node counts per body; without it nodes are derived from the element count. placed: how many
    bodies carry the mesh of a meshed body (instanced meshing); a row of such a body gets "instances"."""
    names = names or {}
    hexes = element_type == "hexahedral"
    cap = element_cap(cap_tets, element_type)
    ncap = node_cap(cap_tets, order, element_type)
    rows: list[dict[str, Any]] = []
    for body, n in counts.items():
        per_tet = n / HEX_PER_TET if hexes else n
        nn = int(nodes[body]) if nodes and body in nodes else node_cap(int(per_tet), order, element_type)
        if n <= cap and nn <= ncap:
            continue
        f = max(fit_factor(n, cap), fit_factor(nn, ncap))
        rows.append({"body": int(body), "name": names.get(int(body)), "elements": int(n), "nodes": int(nn), "cap": cap,
                     "node_cap": ncap, "hex": hexes, "factor": f, "max_size": hmax * f, "min_size": hmin * f})
        if placed and placed.get(int(body), 1) > 1:
            rows[-1]["instances"] = int(placed[int(body)])
    rows.sort(key=lambda r: -r["elements"])
    return rows


# --------------------------------------------------------------------------------------------------------------------
# gmsh side
# --------------------------------------------------------------------------------------------------------------------
def _hidden(instances: Any) -> set[int]:
    """The volumes instanced meshing keeps out of the mesher (copies of a meshed body); empty without a plan."""
    return set(instances.hidden) if instances is not None else set()


def _placed(instances: Any) -> dict[int, int]:
    return instances.counts() if instances is not None else {}


def _volumes(instances: Any = None) -> list[int]:
    """The volumes that are meshed: all of the model, without the copies instanced meshing hides."""
    import gmsh

    skip = _hidden(instances)
    return [v for _, v in gmsh.model.getEntities(3) if v not in skip]


def _show_only(bodies: list[int]) -> list[tuple[int, int]]:
    """Hide every volume but these (with their boundaries) and mesh only what is visible. Returns all volumes."""
    import gmsh

    everything = gmsh.model.getEntities(3)
    gmsh.model.setVisibility(everything, 0, recursive=True)
    gmsh.model.setVisibility([(3, v) for v in bodies], 1, recursive=True)
    gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
    return everything


def _show_all(everything: list[tuple[int, int]], instances: Any = None) -> None:
    """Undo _show_only: everything visible again, except the copies instanced meshing keeps hidden."""
    import gmsh

    hidden = _hidden(instances)
    gmsh.model.setVisibility(everything, 1, recursive=True)
    if hidden:
        gmsh.model.setVisibility([(3, v) for v in sorted(hidden)], 0, recursive=True)
        # a hidden swept body shares these faces, edges and vertices with a body that is meshed (worker/hex_sweep.py)
        shown = list(getattr(instances, "shown", None) or [])
        if shown:
            gmsh.model.setVisibility(shown, 1)
    gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1 if hidden else 0)


def _body_of(volume_map: dict[int, list[int]] | None) -> dict[int, int]:
    """Volume -> original body (inflation layers replace a body by several volumes)."""
    out: dict[int, int] = {}
    for body, vols in (volume_map or {}).items():
        for v in vols:
            out[int(v)] = int(body)
    return out


def _mesh_volume_area(faces: list[tuple[int, int]]) -> tuple[float, float]:
    """Volume and area enclosed by the meshed faces (oriented boundary: sign = face orientation), divergence theorem."""
    import gmsh
    import numpy as np

    V = 0.0
    A = 0.0
    for sign, f in faces:
        etypes, _, enodes = gmsh.model.mesh.getElements(2, f)
        for et, nd in zip(etypes, enodes):
            props = gmsh.model.mesh.getElementProperties(int(et))
            npe, corners = int(props[3]), int(props[5]) if len(props) > 5 else 3
            if corners != 3 or len(nd) == 0:
                continue
            tri = np.asarray(nd, dtype=np.int64).reshape(-1, npe)[:, :3]
            tags, xyz, _ = gmsh.model.mesh.getNodes(2, f, includeBoundary=True)
            lut = {int(t): i for i, t in enumerate(tags)}
            p = np.asarray(xyz, dtype=float).reshape(-1, 3)
            idx = np.vectorize(lut.get)(tri)
            p0, p1, p2 = p[idx[:, 0]], p[idx[:, 1]], p[idx[:, 2]]
            cr = np.cross(p1 - p0, p2 - p0)
            A += float(np.linalg.norm(cr, axis=1).sum() / 2)
            V += sign * float(np.einsum("ij,ij->i", p0, cr).sum() / 6)
    return abs(V), A


def surface_estimates(volume_map: dict[int, list[int]] | None = None, hmax: float | None = None,
                      growth: float = 1.5, only: Iterable[int] | None = None, instances: Any = None) -> dict[int, int]:
    """Estimated linear tets per body from the current surface mesh (needs generate(2) done). Faces shared between
    bodies count for both; inflation layer volumes add to their original body. only: these volumes alone.
    instances: the instancing plan; its hidden copies have no mesh of their own and are left out."""
    import gmsh

    owner = _body_of(volume_map)
    out: dict[int, int] = {}
    vols = _volumes(instances) if only is None else sorted(set(only))
    for v in vols:
        bnd = gmsh.model.getBoundary([(3, v)], combined=False, oriented=True, recursive=False)
        faces = [(1 if t > 0 else -1, abs(t)) for _, t in bnd]
        per_face: list[tuple[float, int]] = []
        for _, f in faces:
            _, etags, _ = gmsh.model.mesh.getElements(2, f)
            per_face.append((0.0, int(sum(len(t) for t in etags))))
        T = sum(t for _, t in per_face)
        try:
            V = float(gmsh.model.occ.getMass(3, v))
            per_face = [(float(gmsh.model.occ.getMass(2, f)), t) for (_, f), (_, t) in zip(faces, per_face)]
            A = sum(a for a, _ in per_face)
        except Exception:
            V, A = _mesh_volume_area(faces)
            per_face = []  # no per-face areas: the uniform-density formula alone
        body = owner.get(v, v)
        out[body] = out.get(body, 0) + estimate_tets(V, A, T, per_face, hmax, growth)
    return out


def volume_counts(volume_map: dict[int, list[int]] | None = None, instances: Any = None) -> tuple[dict[int, int], dict[int, int]]:
    """Real (elements, nodes) per body of the current volume mesh; nodes include the body's boundary nodes.
    instances: the instancing plan; its hidden copies (not meshed yet) are left out."""
    import gmsh

    owner = _body_of(volume_map)
    elems: dict[int, int] = {}
    nodes: dict[int, set[int] | int] = {}
    for v in _volumes(instances):
        _, etags, _ = gmsh.model.mesh.getElements(3, v)
        body = owner.get(v, v)
        elems[body] = elems.get(body, 0) + int(sum(len(t) for t in etags))
        nt, _, _ = gmsh.model.mesh.getNodes(3, v, includeBoundary=True)
        nodes[body] = int(nodes.get(body, 0)) + len(nt)  # type: ignore[arg-type]
    return elems, {k: int(n) for k, n in nodes.items()}  # type: ignore[arg-type]


def check_surface(cap_tets: int, order: int, element_type: str, hmax: float, hmin: float,
                  names: dict[int, str] | None = None, volume_map: dict[int, list[int]] | None = None,
                  log=None, growth: float = 1.5, only: Iterable[int] | None = None, instances: Any = None) -> dict[int, int]:
    """Before the volume mesh: raise PartCapError when a body's estimate passes the cap. Returns the estimates.
    only: check these volumes alone (their surfaces must be meshed). instances: the instancing plan (the cap is
    checked on the bodies that are meshed; a row says how many times its part is placed)."""
    est = surface_estimates(volume_map, hmax, growth, only, instances)
    counts = {b: n * HEX_PER_TET if element_type == "hexahedral" else n for b, n in est.items()}
    rows = over_cap(counts, cap_tets, order, element_type, hmax, hmin, names, placed=_placed(instances))
    if log and counts:
        b = max(counts, key=lambda k: counts[k])
        log(f"Per-part cap: {element_cap(cap_tets, element_type):,} elements per body; largest estimate {counts[b]:,} (body {b})")
    if rows:
        raise PartCapError(message(rows, "estimate"), rows)
    return counts


# fail-fast pre-check (pilot follow-up to PR-P3): models with at least PRECHECK_MIN_BODIES bodies surface-mesh their
# riskiest bodies alone first. The candidates: the PRECHECK_TOP bodies with the largest surface area, the PRECHECK_TOP
# with the most faces (holes and fillets refine the surface) and the PRECHECK_TOP_VOLUME largest.
PRECHECK_MIN_BODIES = 50
PRECHECK_TOP = 6
PRECHECK_TOP_VOLUME = 3


def precheck_candidates(top: int = PRECHECK_TOP, top_volume: int = PRECHECK_TOP_VOLUME, instances: Any = None) -> list[int]:
    """The volumes the fail-fast pre-check meshes first (empty below PRECHECK_MIN_BODIES bodies). instances: the
    instancing plan; only the bodies that are meshed are candidates and count towards the threshold."""
    import gmsh

    vols = _volumes(instances)
    if len(vols) < PRECHECK_MIN_BODIES:
        return []
    area: dict[int, float] = {}
    nfaces: dict[int, int] = {}
    volume: dict[int, float] = {}
    for v in vols:
        faces = sorted({abs(t) for _, t in gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False)})
        nfaces[v] = len(faces)
        try:
            area[v] = sum(float(gmsh.model.occ.getMass(2, f)) for f in faces)
            volume[v] = float(gmsh.model.occ.getMass(3, v))
        except Exception:
            area[v], volume[v] = 0.0, 0.0
    picks: list[int] = []
    for key, n in ((area, top), (nfaces, top), (volume, top_volume)):
        picks += sorted(vols, key=lambda v: (-key[v], v))[:n]
    return sorted(dict.fromkeys(picks))


def precheck(cap_tets: int, order: int, element_type: str, hmax: float, hmin: float,
             names: dict[int, str] | None = None, log=None, growth: float = 1.5,
             candidates: list[int] | None = None, instances: Any = None) -> dict[int, int]:
    """Fail fast on a large assembly: surface-mesh the candidate bodies alone (size fields must exist), check them
    (PartCapError when one passes the cap), then clear the mesh so that the full run is the same as without the
    pre-check. Returns the candidates' estimates ({} when the model is too small to need it).
    instances: the instancing plan (see the module text)."""
    import time

    import gmsh

    cands = precheck_candidates(instances=instances) if candidates is None else candidates
    if not cands:
        return {}
    t0 = time.time()
    everything = _show_only(cands)
    tripped: PartCapError | None = None
    try:
        gmsh.model.mesh.generate(2)
        counts = check_surface(cap_tets, order, element_type, hmax, hmin, names, None, None, growth, only=cands, instances=instances)
    except PartCapError as e:
        tripped = e
    finally:
        _show_all(everything, instances)
        gmsh.model.mesh.clear()
    if tripped is not None:
        raise verify_suggestion(tripped, cap_tets, order, element_type, hmax, hmin, names, growth, log, instances)
    if log:
        b = max(counts, key=lambda k: counts[k]) if counts else None
        log(f"Per-part cap pre-check: {len(cands)} largest bodies surface-meshed first in {time.time() - t0:.1f} s; "
            f"largest estimate {counts.get(b, 0):,}" + (f" (body {b})" if b is not None else ""))
    return counts


def _remesh_surfaces(bodies: list[int], instances: Any = None) -> None:
    """Surface-mesh these bodies alone (the rest hidden); the caller clears the mesh."""
    import gmsh

    gmsh.model.mesh.clear()
    everything = _show_only(bodies)
    try:
        gmsh.model.mesh.generate(2)
    finally:
        _show_all(everything, instances)


def verify_suggestion(err: PartCapError, cap_tets: int, order: int, element_type: str, hmax: float, hmin: float,
                      names: dict[int, str] | None = None, growth: float = 1.5, log=None, instances: Any = None) -> PartCapError:
    """The suggestion of a surface-estimate cap error, tried on the largest body over the cap (surface mesh of that body
    alone, seconds): coarser global sizes do nothing for a body whose surface size comes from many small edges through
    'Extend sizes from boundary' (krc_actuator's board: 315 holes, 1.6 M tets at the default and at 1.6x coarser sizes,
    58 k with the option off). Tries the option off at the current sizes first, then the coarser sizes; the error names
    what fits, or that neither does. Clears the mesh. Rows of bodies that were checked without a volume (inflation
    layers) are left as they are."""
    import gmsh

    rows = [dict(r) for r in err.rows]
    r = rows[0]
    body = r["body"]
    if not any(v == body for _, v in gmsh.model.getEntities(3)):
        return err
    cap = element_cap(cap_tets, element_type)
    ncap = node_cap(cap_tets, order, element_type)

    def fits(n: int) -> bool:
        per_tet = n / HEX_PER_TET if element_type == "hexahedral" else n
        return n <= cap and node_cap(int(per_tet), order, element_type) <= ncap

    def estimate(h: float) -> int:
        n = surface_estimates(None, h, growth, only=[body]).get(body, 0)
        return n * HEX_PER_TET if element_type == "hexahedral" else n

    opts = {k: gmsh.option.getNumber(k) for k in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeMax", "Mesh.MeshSizeMin")}
    try:
        if opts["Mesh.MeshSizeExtendFromBoundary"] != 0:
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
            _remesh_surfaces([body], instances)
            n = estimate(hmax)
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", opts["Mesh.MeshSizeExtendFromBoundary"])
            if log:
                log(f"Per-part cap: body {body} with 'Extend sizes from boundary' off: about {n:,} elements")
            if fits(n):
                r.update(extend_off=True, extend_off_elements=n, max_size=hmax, min_size=hmin, factor=1.0)
                return PartCapError(message(rows, "estimate"), rows)
        if r.get("max_size"):
            gmsh.option.setNumber("Mesh.MeshSizeMax", r["max_size"])
            gmsh.option.setNumber("Mesh.MeshSizeMin", r["min_size"])
            _remesh_surfaces([body], instances)
            n = estimate(r["max_size"])
            if log:
                log(f"Per-part cap: body {body} at max {r['max_size']:.4g} / min {r['min_size']:.4g}: about {n:,} elements")
            if not fits(n):
                r.update(max_size=None, min_size=None, no_fit=True)
    except Exception as e:  # the suggestion is advice: a failed check keeps the error as it was
        if log:
            log(f"Per-part cap: could not check the suggestion ({e})")
        return err
    finally:
        for k, v in opts.items():
            gmsh.option.setNumber(k, v)
        gmsh.model.mesh.clear()
    return PartCapError(message(rows, "estimate"), rows)


def check_linear(cap_tets: int, order: int, element_type: str, hmax: float, hmin: float,
                 names: dict[int, str] | None = None, volume_map: dict[int, list[int]] | None = None,
                 instances: Any = None) -> dict[int, int]:
    """After the linear volume mesh, before setOrder(2): raise PartCapError when a body's real element count passes the
    cap (nodes are checked against the node cap of the final order: linear node count x the order's ratio).
    instances: the instancing plan (the bodies that are meshed are counted; their copies get the same mesh)."""
    elems, lin_nodes = volume_counts(volume_map, instances)
    if order == 2:
        # quadratic nodes are not there yet: derive them from the element count like the estimate does
        nodes = None
    else:
        nodes = lin_nodes
    rows = over_cap(elems, cap_tets, order, element_type, hmax, hmin, names, nodes, _placed(instances))
    if rows:
        raise PartCapError(message(rows, "mesh"), rows)
    return elems


# --------------------------------------------------------------------------------------------------------------------
# job diagnostics (service side, pure text)
# --------------------------------------------------------------------------------------------------------------------
CAP_BODY = re.compile(r"\(volume (\d+)\)")
CAP_SIZES = re.compile(r"maximum element size of about ([0-9.eE+-]+) and a minimum size of about ([0-9.eE+-]+)")


def is_cap_error(error: str | None) -> bool:
    return bool(error) and MARKER in str(error)


def diagnostics(error: str) -> dict[str, Any]:
    """The diagnostics card of a capped job: the body to Locate and the sizes that would fit."""
    entities = [{"dim": 3, "tag": int(t)} for t in dict.fromkeys(CAP_BODY.findall(error))]
    m = CAP_SIZES.search(error)
    out: dict[str, Any] = {
        "message": error,
        "category": "part_cap",
        "entities": entities,
        "point": None,
        "hint": ("Every part is limited to a number of elements that keeps the solver's memory bounded. Mesh with coarser "
                 "sizes, coarsen the local controls on this body, or split the part."),
    }
    if m:
        out["fit_sizes"] = {"max_size": float(m.group(1)), "min_size": float(m.group(2))}
        if f"with {EXTEND_PHRASE} off" in error:
            out["fit_sizes"]["extend_size_from_boundary"] = False
            out["hint"] = ("Every part is limited to a number of elements that keeps the solver's memory bounded. This "
                           "part's many small edges (holes, pads) set tiny sizes across its faces: mesh with 'Extend "
                           "sizes from boundary' off, coarsen the local controls on this body, or split the part.")
    return out


def summary(counts: Iterable[int], cap_tets: int, element_type: str) -> dict[str, Any]:
    """The cap block of a mesh summary / estimate: the cap and the largest part."""
    counts = list(counts)
    return {"max_elements_per_part": element_cap(cap_tets, element_type), "max_tets_per_part": cap_tets,
            "largest_part": max(counts) if counts else 0}

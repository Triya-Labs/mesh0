"""Quadratic elements in explicit, bounded steps (pilot hardening PR-P2).

gmsh's own quadratic pipeline (``generate(3)`` with ``Mesh.ElementOrder 2``) curves the mid-side nodes onto the CAD and
then runs the HighOrder (ScaledJac) optimiser on the elements the curving inverted. On thin curved parts that optimiser
either aborts the whole process from inside an OpenMP region ("Failed to reach critical value in pass 0 for measure(s):
ScaledJac" -> std::terminate -> signal 6) or runs for 3-20 minutes, and its "successful" output still failed
``inp_validate`` (corner Jacobians <= 0, mid-side nodes off their edges) on every pilot model.

Here the steps are run one by one so each can be bounded and replaced:

1. the linear mesh is made by the caller (``Mesh.ElementOrder 1``);
2. ``guard_zero_volume`` checks the linear tets for flat (zero-volume) ones, which ccx rejects whatever the mid-side
   nodes do, and repairs them with one Netgen + default optimisation pass;
3. ``make_quadratic`` calls ``setOrder(2)`` (curved mid-side nodes unless ``Mesh.SecondOrderLinear``), optionally runs
   the gmsh optimiser the user chose (bounded passes), and always ends with ``straighten_invalid``: the mid-side nodes of
   every element whose curved shape is invalid are reset to the straight-sided position, repeated until no curved
   element is invalid. Every other element keeps its curved, geometry-following mid-side nodes.
"""
from __future__ import annotations

import os
import time
from typing import Any, Callable

import numpy as np

# an element is "invalid" for the solver when its sampled scaled Jacobian is below this (gmsh minSJ), or a mid-side node
# sits more than MAX_OFFSET x its edge length away from the edge midpoint (the checks inp_validate and ccx apply)
MIN_SCALED_JACOBIAN = 0.1
MAX_OFFSET = 0.5
MAX_ROUNDS = 12
# a linear tet is flat when its volume is below this fraction of (longest edge)^3 (a regular tet is 0.118)
FLAT_TET = 1e-9
# gmsh optimiser bounds when the user picks one (decision D2): passes and a wall-clock budget for the whole stage
OPTIMISER_PASS_MAX = 5
OPTIMISER_BUDGET_S = 120.0  # MESH0_HIGH_ORDER_BUDGET_S overrides; the job manager kills and relaunches past it
OPTIMISER_METHODS = {
    "optimization": ["HighOrder"],
    "elastic": ["HighOrderElastic"],
    "elastic_optimization": ["HighOrderElastic", "HighOrder"],
    "fast_curving": ["HighOrderFastCurving"],
}

# the linear (corner-node) MSH element type of a shape, by (dimension, corners). Not looked up by family name: gmsh names
# its quads "Quadrilateral 8" / "Quadrilateral 9" but getElementType() only knows the family "Quadrangle" and answers 0
# for any other word ("Unknown element MSH type 0": every curved quadratic quad surface mesh failed)
LINEAR_TYPE = {(1, 2): 1, (2, 3): 2, (2, 4): 3, (3, 4): 4, (3, 8): 5, (3, 6): 6, (3, 5): 7}

STRAIGHTENED_WARNING = ("{n:,} quadratic element{s} would be invalid with curved mid-side nodes and use straight edges "
                        "instead ({pct:.2g}% of {total:,}); all other elements follow the curved geometry.")
OPTIMISER_FALLBACK_WARNING = ("The curved-element optimiser crashed or ran over its time budget; the job was remeshed "
                              "once with curved mid-side nodes and straightened invalid elements instead.")
STRAIGHT_FALLBACK_WARNING = ("Curving the quadratic elements crashed the meshing engine; the job was remeshed once with "
                             "straight mid-side nodes.")


class ZeroVolumeError(RuntimeError):
    """Linear tets with no volume remain after the repair pass; ccx would reject the deck (nonpositive jacobian)."""

    def __init__(self, elements: list[dict[str, Any]]):
        self.elements = elements
        first = elements[0]
        where = ", ".join(f"{v:.6g}" for v in first["centroid"])
        super().__init__(
            f"{len(elements)} tetrahedr{'on has' if len(elements) == 1 else 'a have'} zero volume (degenerate flat element "
            f"{first['element']} in volume {first['volume_entity']} at ({where})); CalculiX would reject the deck "
            "(nonpositive jacobian). Try a slightly different element size, or repair the thin feature there.")


def optimiser_budget() -> float:
    try:
        return max(1.0, float(os.environ.get("MESH0_HIGH_ORDER_BUDGET_S", OPTIMISER_BUDGET_S)))
    except ValueError:
        return OPTIMISER_BUDGET_S


# ----------------------------------------------------------------------------------------------
# linear guard
# ----------------------------------------------------------------------------------------------
def flat_tets() -> list[dict[str, Any]]:
    """Linear (corner) tets of the current gmsh mesh whose volume is ~0 or negative, with entity, tag and centroid."""
    import gmsh

    ntags, coords, _ = gmsh.model.mesh.getNodes()
    if len(ntags) == 0:
        return []
    ntags = np.asarray(ntags, dtype=np.int64)
    lut = np.full(int(ntags.max()) + 1, -1, dtype=np.int64)
    lut[ntags] = np.arange(len(ntags))
    xyz = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
    out: list[dict[str, Any]] = []
    for _, v in gmsh.model.getEntities(3):
        for et, tg, nd in zip(*gmsh.model.mesh.getElements(3, v)):
            et = int(et)
            if et not in (4, 11):
                continue
            nn = 4 if et == 4 else 10
            conn = lut[np.asarray(nd, dtype=np.int64).reshape(-1, nn)[:, :4]]
            p = xyz[conn]
            vol = np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), p[:, 3] - p[:, 0]) / 6.0
            edges = np.stack([np.linalg.norm(p[:, a] - p[:, b], axis=1) for a, b in ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))], axis=1)
            lmax = edges.max(axis=1)
            bad = vol <= FLAT_TET * lmax ** 3
            for i in np.nonzero(bad)[0]:
                out.append({"element": int(tg[i]), "volume_entity": int(v), "centroid": p[i].mean(axis=0).tolist(),
                            "relative_volume": float(vol[i] / lmax[i] ** 3) if lmax[i] > 0 else 0.0})
    return out


REPAIR_PASS_NOTE = ("The repair pass for flat tetrahedra ended the meshing engine with a signal on {n} bod{y}; "
                    "{it} kept {its} mesh as it was.")


def _repair_pass(volume: int) -> int:
    """One Netgen + default optimisation pass on one volume; returns the flat tets it leaves there. An optimiser
    refusing is not fatal: the re-check decides.
    gmsh's optimize() takes no entity list for these two optimisers, but both skip a transfinite volume: every other
    volume that holds only tetrahedra (or nothing) is marked transfinite for the pass and the mark removed afterwards
    (no volume of a mesh job carries a meshing constraint of its own)."""
    import gmsh

    marked = []
    for _, w in gmsh.model.getEntities(3):
        if int(w) != int(volume) and all(int(t) in (4, 11) for t in gmsh.model.mesh.getElementTypes(3, int(w))):
            gmsh.model.mesh.setTransfiniteVolume(int(w))
            marked.append((3, int(w)))
    try:
        for method in ("Netgen", ""):
            try:
                gmsh.model.mesh.optimize(method)
            except Exception:  # noqa: BLE001
                pass
    finally:
        if marked:
            gmsh.model.mesh.removeConstraints(marked)
    return sum(1 for f in flat_tets() if f["volume_entity"] == volume)


def guard_zero_volume(log: Callable[[str], None], warnings: list[str], repair: bool = True,
                      leave_out: Callable[[dict[int, str]], None] | None = None, contain: bool = True,
                      scratch: str | None = None) -> int:
    """Repair flat linear tets with one Netgen + default optimisation pass on the bodies that hold them; raises
    ZeroVolumeError when some remain.
    repair False (the mesh is quadratic already: inflation layers): no repair pass, flat tets raise at once.
    contain (PR-C7): the pass of each body is tried in a fork of the worker first (crash_guard.in_child). The Netgen
    optimiser can end the process with a signal on a mesh it cannot make legal (krc_actuator, finding B6-4); the worker
    then keeps that body's mesh as it was, and the flat tets in it are handled like any that remain. Neither optimiser
    opens an OpenMP region, so the fork is safe after a parallel mesh too; its time budget bounds it in any case.
    leave_out (large assemblies, whose bodies are meshed independently): called with {volume: reason} for the bodies
    whose flat tets remain, instead of raising: the caller leaves them out of the mesh by name.
    Returns the number of flat tets found before the repair (0 when the mesh was clean)."""
    from . import crash_guard

    flat = flat_tets()
    if not flat:
        return 0
    if not repair:
        raise ZeroVolumeError(flat)
    volumes = sorted({int(f["volume_entity"]) for f in flat})
    log(f"{len(flat)} flat (zero-volume) tetrahedr{'on' if len(flat) == 1 else 'a'} in the linear mesh (volume"
        f"{'s' if len(volumes) > 1 else ''} {', '.join(map(str, volumes[:12]))}{' ...' if len(volumes) > 12 else ''}); "
        "running a Netgen + default optimisation pass there")
    fork = contain and crash_guard.can_fork()
    crashed: dict[int, str] = {}
    for v in volumes:
        if fork:
            out = crash_guard.in_child(lambda v=v: _repair_pass(v), crash_guard.REPAIR_BUDGET_S, scratch)
            if out.status in ("signal", "timeout"):
                crashed[v] = (f"signal {out.signal}" if out.status == "signal" else f"no end within {crash_guard.REPAIR_BUDGET_S:.0f} s")
                log(f"The repair pass on volume {v} ended in its fork with {crashed[v]}; the volume keeps its mesh")
                continue
        _repair_pass(v)
    left = flat_tets()
    if crashed:
        n = len(crashed)
        warnings.append(REPAIR_PASS_NOTE.format(n=n, y="y" if n == 1 else "ies", it="it" if n == 1 else "they", its="its" if n == 1 else "their"))
    gone: dict[int, int] = {}
    if left and leave_out is not None:
        for f in left:
            gone[int(f["volume_entity"])] = gone.get(int(f["volume_entity"]), 0) + 1
        leave_out({v: (f"its mesh has {k} flat (zero-volume) tetrahedr{'on' if k == 1 else 'a'} that the repair pass "
                       + (f"could not remove: the pass crashed the meshing engine ({crashed[v]})" if v in crashed else "did not remove"))
                   for v, k in sorted(gone.items())})
        left = []
    if left:
        raise ZeroVolumeError(left)
    repaired = sum(1 for f in flat if int(f["volume_entity"]) not in gone)
    if repaired:
        warnings.append(f"{repaired} flat (zero-volume) tetrahedr{'on was' if repaired == 1 else 'a were'} repaired by an extra optimisation pass.")
    return len(flat)


# ----------------------------------------------------------------------------------------------
# straightening
# ----------------------------------------------------------------------------------------------
def _straight_weights(et: int) -> tuple[np.ndarray, int, list[tuple[int, int] | None]]:
    """(W, corners, edge): W (n x corners) gives every node's straight-sided position from the corners; edge[i] is the
    corner pair of node i when it is an edge mid-node (weights 1/2, 1/2), else None."""
    import gmsh

    _, dim, _, nn, local, nprim = gmsh.model.mesh.getElementProperties(et)
    lin = LINEAR_TYPE[(int(dim), int(nprim))]
    # local coordinates come with `dim` values per node; the basis functions want (u, v, w) triples
    uvw = np.zeros((nn, 3))
    uvw[:, :dim] = np.asarray(local, dtype=np.float64).reshape(nn, dim)
    _, bf, _ = gmsh.model.mesh.getBasisFunctions(lin, uvw.ravel().tolist(), "Lagrange")
    W = np.asarray(bf, dtype=np.float64).reshape(nn, -1)
    edge: list[tuple[int, int] | None] = []
    for i in range(nn):
        nz = np.nonzero(np.abs(W[i]) > 1e-9)[0]
        edge.append((int(nz[0]), int(nz[1])) if i >= nprim and len(nz) == 2 and np.allclose(W[i, nz], 0.5) else None)
    return W, int(nprim), edge


def straighten_invalid(dim: int, log: Callable[[str], None] | None = None, min_sj: float = MIN_SCALED_JACOBIAN,
                       max_offset: float = MAX_OFFSET, max_rounds: int = MAX_ROUNDS,
                       volumes: list[int] | None = None) -> dict[str, Any]:
    """Reset the mid-side (and face / interior) nodes of every curved element of dimension ``dim`` whose shape is invalid
    (gmsh minSJ < min_sj, or an edge mid-node off the edge midpoint by more than max_offset x the edge) to their
    straight-sided positions. Moving a shared node changes the neighbours, so this repeats on the elements touching the
    moved nodes until no curved element is invalid. Returns {"straightened", "rounds", "invalid_left", "elements", "seconds"}.
    volumes: only the elements of these entities of dimension ``dim`` (the swept bodies, worker/hex_sweep.py)."""
    import gmsh

    t0 = time.time()
    ntags, coords, _ = gmsh.model.mesh.getNodes()
    ntags = np.asarray(ntags, dtype=np.int64)
    if len(ntags) == 0:
        return {"straightened": 0, "rounds": 0, "invalid_left": 0, "elements": 0, "seconds": 0.0}
    lut = np.full(int(ntags.max()) + 1, -1, dtype=np.int64)
    lut[ntags] = np.arange(len(ntags))
    xyz = np.asarray(coords, dtype=np.float64).reshape(-1, 3).copy()

    blocks = []
    if volumes is None:
        types, tags, nodes = gmsh.model.mesh.getElements(dim)
    else:
        types, tags, nodes = [], [], []
        for v in volumes:
            for et, tg, nd in zip(*gmsh.model.mesh.getElements(dim, int(v))):
                types.append(et)
                tags.append(tg)
                nodes.append(nd)
    for et, tg, nd in zip(types, tags, nodes):
        et = int(et)
        props = gmsh.model.mesh.getElementProperties(et)
        if props[2] < 2:
            continue
        W, nc, edge = _straight_weights(et)
        conn = lut[np.asarray(nd, dtype=np.int64).reshape(-1, props[3])]
        blocks.append({"type": et, "tags": np.asarray(tg, dtype=np.int64), "conn": conn, "W": W, "nc": nc, "edge": edge})
    total = int(sum(len(b["tags"]) for b in blocks))
    if not blocks:
        return {"straightened": 0, "rounds": 0, "invalid_left": 0, "elements": 0, "seconds": 0.0}

    def straight_of(b: dict[str, Any], rows: np.ndarray) -> np.ndarray:
        corners = xyz[b["conn"][rows, : b["nc"]]]  # (e, nc, 3)
        return np.einsum("nc,ecx->enx", b["W"], corners)

    def invalid(b: dict[str, Any], rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(invalid, curved) masks over rows."""
        if len(rows) == 0:
            return np.zeros(0, bool), np.zeros(0, bool)
        pts = xyz[b["conn"][rows]]
        st = straight_of(b, rows)
        dev = np.linalg.norm(pts - st, axis=2)  # (e, n)
        corners = pts[:, : b["nc"]]
        lmin = np.full(len(rows), np.inf)
        far = np.zeros(len(rows), bool)
        for i, e in enumerate(b["edge"]):
            if e is None:
                continue
            L = np.linalg.norm(corners[:, e[0]] - corners[:, e[1]], axis=1)
            lmin = np.minimum(lmin, L)
            with np.errstate(divide="ignore", invalid="ignore"):
                far |= np.where(L > 0, dev[:, i] / L, np.inf) > max_offset
        scale = np.where(np.isfinite(lmin), lmin, 1.0)
        curved = dev[:, b["nc"]:].max(axis=1) > 1e-9 * scale if dev.shape[1] > b["nc"] else np.zeros(len(rows), bool)
        sj = np.asarray(gmsh.model.mesh.getElementQualities(b["tags"][rows].tolist(), "minSJ"), dtype=np.float64)
        return (sj < min_sj) | far | ~np.isfinite(sj), curved

    straightened: list[set[int]] = [set() for _ in blocks]
    check = [np.arange(len(b["tags"])) for b in blocks]
    rounds = 0
    invalid_left = 0
    while rounds < max_rounds:
        moved_nodes: dict[int, np.ndarray] = {}
        invalid_left = 0
        for bi, b in enumerate(blocks):
            rows = check[bi]
            bad, curved = invalid(b, rows)
            invalid_left += int(bad.sum())
            fix = rows[bad & curved]
            if len(fix) == 0:
                continue
            st = straight_of(b, fix)
            for k, r in enumerate(fix):
                straightened[bi].add(int(r))
                for j in range(b["nc"], b["conn"].shape[1]):
                    n = int(b["conn"][r, j])
                    moved_nodes[n] = st[k, j]
        if not moved_nodes:
            break
        rounds += 1
        for n, p in moved_nodes.items():
            xyz[n] = p
            gmsh.model.mesh.setNode(int(ntags[n]), p.tolist(), [])
        moved = np.fromiter(moved_nodes.keys(), dtype=np.int64)
        mark = np.zeros(len(xyz), bool)
        mark[moved] = True
        check = [np.nonzero(mark[b["conn"]].any(axis=1))[0] for b in blocks]
    # what is still invalid over the whole mesh: straight-sided slivers (a linear-mesh quality matter), or curved
    # elements left when the rounds ran out
    invalid_left = int(sum(invalid(b, np.arange(len(b["tags"])))[0].sum() for b in blocks)) if rounds else invalid_left
    n = int(sum(len(s) for s in straightened))
    res = {"straightened": n, "rounds": rounds, "invalid_left": invalid_left, "elements": total,
           "seconds": round(time.time() - t0, 3)}
    if log:
        log(f"Straightened {n:,} of {total:,} quadratic elements in {rounds} round(s) ({res['seconds']:.2f} s)"
            + (f"; {invalid_left:,} element(s) stay below the shape threshold with straight edges" if invalid_left else ""))
    return res


# ----------------------------------------------------------------------------------------------
# the quadratic step
# ----------------------------------------------------------------------------------------------
def make_quadratic(dim: int, optimiser: str, straight: bool, log: Callable[[str], None], warnings: list[str],
                   announce: Callable[[str, str, float | None], None] | None = None, budget_s: float | None = None) -> dict[str, Any]:
    """setOrder(2), then the chosen gmsh optimiser (bounded; "none" skips it), then straighten the invalid elements.

    straight: ``Mesh.SecondOrderLinear`` is set (virtual topology, mesh sources, inflation layers, hex subdivision,
    or the crash fallback): mid-side nodes are straight already and nothing is curved or optimised.
    announce(stage, fallback, budget): tells the job manager a crash or overrun from here on belongs to this stage and
    names the fallback of a relaunch. Returns the summary's ``high_order`` entry."""
    import gmsh

    if announce:
        announce("high_order", "straight" if optimiser == "none" else "straighten", budget_s if optimiser != "none" else None)
    t0 = time.time()
    gmsh.model.mesh.setOrder(2)
    log(f"Quadratic elements: setOrder(2) in {time.time() - t0:.2f} s ({'straight' if straight else 'curved'} mid-side nodes)")
    if straight:
        return {"mode": "straight", "straightened": 0, "optimiser": None, "seconds": round(time.time() - t0, 3)}
    used = None
    if optimiser != "none":
        used = optimiser
        gmsh.option.setNumber("Mesh.HighOrderPassMax", OPTIMISER_PASS_MAX)
        for method in OPTIMISER_METHODS[optimiser]:
            t1 = time.time()
            gmsh.model.mesh.optimize(method)
            log(f"High-order optimiser {method}: {time.time() - t1:.1f} s")
    res = straighten_invalid(dim, log)
    n = res["straightened"]
    if n:
        total = res["elements"]
        warnings.append(STRAIGHTENED_WARNING.format(n=n, s="" if n == 1 else "s", pct=100.0 * n / max(total, 1), total=total))
    mode = ("optimized" if used else "curved") + ("_straightened" if n else "")
    return {"mode": mode, "straightened": n, "optimiser": used, "rounds": res["rounds"],
            "invalid_left": res["invalid_left"], "seconds": round(time.time() - t0, 3)}

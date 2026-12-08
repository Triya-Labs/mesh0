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

Wave C (PR-C3) adds two steps to ``make_quadratic``, both only when the job's repair is "auto":

4. ``recurve_repaired``: the mid-side nodes of the boundary edges a repair operator wrote are checked against the CAD
   entity their edge lies on and put on it where gmsh left them off it (before the guards, so they pass both);
5. ``curve_guard``: a tetrahedron is never curved to or below the quality gate's fail line. An element whose curved
   SICN (gmsh minSICN, the number the gate reads) is at or below the repair contract's target while its
   straight-sided SICN is above it gets straight edges, repeated until none is left. An element that fails with
   straight sides too is left to the verdict, and so is one whose straightening would move a boundary node farther
   than the contract allows. Swept hexahedra and inflation layers never reach this step.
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

# curve guard (Wave C, PR-C3): quadratic tetrahedra only. gmsh tet10 mid-side nodes 4..9 sit on these corner pairs
TET10 = 11
TET10_EDGES = ((0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1))
# the guard and the Jacobian check take turns until neither moves a node: at most this many turns
GUARD_PASSES = 4
# the summary lists at most this many straightened elements (the worst first); the count is always complete
GUARD_ROWS = 100
# a mid-side node counts as on the CAD (or as straight) within this fraction of its edge
ON_CAD_RTOL = 1e-8
CURVE_GUARD_WARNING = ("{n:,} quadratic element{s} would fall to or below the quality fail line (SICN {line:g}) only "
                       "because of curved mid-side nodes and use straight edges instead ({pct:.2g}% of {total:,}); the "
                       "largest mid-side node move is {move:.3g}.")
CURVE_GUARD_LEFT_WARNING = ("{n:,} quadratic element{s} still fall{v} to or below SICN {line:g} only because of curved "
                            "mid-side nodes: {why}.")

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
# curve guard and the mid-side nodes of repaired edges (Wave C, PR-C3)
# ----------------------------------------------------------------------------------------------
def _nodes() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(tags, lookup tag -> row, coordinates) of every node of the model."""
    import gmsh

    ntags, coords, _ = gmsh.model.mesh.getNodes()
    ntags = np.asarray(ntags, dtype=np.int64)
    lut = np.full(int(ntags.max()) + 1 if len(ntags) else 1, -1, dtype=np.int64)
    lut[ntags] = np.arange(len(ntags))
    return ntags, lut, np.asarray(coords, dtype=np.float64).reshape(-1, 3).copy()


def tet10_volume(xyz: np.ndarray, conn: np.ndarray) -> np.ndarray:
    """Volume of quadratic tetrahedra with their curved edges: the Jacobian determinant integrated with a rule that
    is exact for it (gmsh's own "volume" measure reads the corners only). conn: (E, 10) rows into xyz, gmsh order."""
    import gmsh

    uvw, weights = gmsh.model.mesh.getIntegrationPoints(TET10, "Gauss3")
    _, grad, _ = gmsh.model.mesh.getBasisFunctions(TET10, uvw, "GradLagrange")
    grad = np.asarray(grad, dtype=np.float64).reshape(len(weights), 10, 3)       # (point, node, d/d(u, v, w))
    jac = np.einsum("enx,gnk->egxk", xyz[conn], grad)
    return np.einsum("eg,g->e", np.linalg.det(jac), np.asarray(weights, dtype=np.float64))


def empty_guard(line: float) -> dict[str, Any]:
    """The curve guard's entry in the summary (``high_order.curve_guard``) before anything is found."""
    return {"line": float(line), "checked": 0, "curved": 0, "curved_only": 0, "straightened": 0, "rounds": 0,
            "nodes_moved": 0, "largest_move": 0.0, "largest_boundary_move": 0.0, "over_allowed_move": 0, "left": 0,
            "straight_failing": 0, "jacobian_after": 0, "volume_before": None, "volume_after": None, "by_body": {},
            "elements": [], "truncated": False, "seconds": 0.0}


def curve_guard(line: float, allowed_move: Callable[[float, float], float] | None = None,
                log: Callable[[str], None] | None = None, max_rounds: int = MAX_ROUNDS) -> dict[str, Any]:
    """Give straight edges to every quadratic tetrahedron (tet10) whose curved SICN is at or below ``line`` while its
    straight-sided SICN is above it. A straightened mid-side node is shared, so the elements around it are measured
    again, and after every turn the Jacobian check (``straighten_invalid``) runs on what the guard moved; this
    repeats until nothing moves. The curved SICN is gmsh's minSICN (what worker/quality.py reads), the straight-sided
    one the same number of the corner tetrahedron (repair/metrics.tet_sicn).

    line: the repair contract's target minimum SICN (the gate's fail line by default).
    allowed_move(edge length, body diagonal): the farthest a boundary mid-side node may move (the contract's allowed
    deviation from the CAD); an element that needs more keeps its curved edges and is counted in "over_allowed_move".

    Nothing but tet10 elements of volume entities is read or moved. Returns the summary entry (``empty_guard``):
    "curved_only" elements found, "straightened" (complete count; "elements" lists the worst GUARD_ROWS with body,
    centroid, both SICN values and their largest node move), "left" (still failing only when curved),
    "straight_failing" (fail with straight sides too: left to the verdict), node moves and the curved volume of the
    tetrahedra before and after."""
    import gmsh

    from ..repair import metrics

    t0 = time.time()
    res = empty_guard(line)
    tags_l, conn_l, body_l, diag = [], [], [], {}
    for _, v in gmsh.model.getEntities(3):
        tg, nd = gmsh.model.mesh.getElementsByType(TET10, v)
        if len(tg):
            tags_l.append(np.asarray(tg, dtype=np.int64))
            conn_l.append(np.asarray(nd, dtype=np.int64).reshape(-1, 10))
            body_l.append(np.full(len(tg), int(v), dtype=np.int64))
            box = gmsh.model.getBoundingBox(3, v)
            diag[int(v)] = float(np.linalg.norm(np.subtract(box[3:], box[:3])))
    if not tags_l:
        return res
    ntags, lut, xyz = _nodes()
    tags, conn, body = np.concatenate(tags_l), lut[np.concatenate(conn_l)], np.concatenate(body_l)
    total = len(tags)
    ea = np.array([e[0] for e in TET10_EDGES])
    eb = np.array([e[1] for e in TET10_EDGES])
    # mid-side nodes on the boundary: those of the surface triangles
    boundary = np.zeros(len(xyz), dtype=bool)
    _, tri_nodes = gmsh.model.mesh.getElementsByType(9)
    if len(tri_nodes):
        boundary[lut[np.asarray(tri_nodes, dtype=np.int64)]] = True

    def offsets(rows: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(straight position, distance from it, edge length) of the six mid-side nodes of rows."""
        pa, pb = xyz[conn[rows][:, ea]], xyz[conn[rows][:, eb]]
        mid = 0.5 * (pa + pb)
        return mid, np.linalg.norm(xyz[conn[rows, 4:]] - mid, axis=2), np.linalg.norm(pa - pb, axis=2)

    def curved_rows() -> np.ndarray:
        _, d, length = offsets(np.arange(total))
        return np.nonzero((d > ON_CAD_RTOL * length).any(axis=1))[0]

    def measure(rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        q = np.asarray(gmsh.model.mesh.getElementQualities(tags[rows].tolist(), "minSICN"), dtype=np.float64)
        return q, metrics.tet_sicn(xyz, conn[rows, :4])

    def volume() -> float:
        return float(sum(tet10_volume(xyz, conn[i: i + 200000]).sum() for i in range(0, total, 200000)))

    res["checked"] = total
    rows = curved_rows()
    res["curved"] = int(len(rows))
    origin: dict[int, np.ndarray] = {}           # node row -> where it was before the guard
    blocked = np.zeros(total, dtype=bool)        # over the allowed move: never tried again
    found: dict[int, dict[str, Any]] = {}        # element row -> its report row
    first = True
    for _ in range(GUARD_PASSES):
        moved_in_pass = False
        while len(rows) and res["rounds"] < max_rounds:
            q, qs = measure(rows)
            low = ~(q > line) & (qs > line)
            if first:
                res["curved_only"] = int(low.sum())
                first = False
            pick = low & ~blocked[rows]
            cand, q, qs = rows[pick], q[pick], qs[pick]
            if not len(cand):
                break
            mid, d, length = offsets(cand)
            needs = (d > ON_CAD_RTOL * length).any(axis=1)      # an element that is straight already has nothing to give
            if allowed_move is not None:
                limit = np.array([[allowed_move(float(L), diag[int(b)]) for L in row] for row, b in zip(length, body[cand])])
                over = (boundary[conn[cand, 4:]] & (d > limit)).any(axis=1) & needs
                blocked[cand[over]] = True
                needs &= ~over
            if not needs.any():
                break
            if res["volume_before"] is None:
                res["volume_before"] = volume()
            moved: dict[int, np.ndarray] = {}
            for k in np.nonzero(needs)[0]:
                r = int(cand[k])
                found.setdefault(r, {"body": int(body[r]), "centroid": xyz[conn[r, :4]].mean(axis=0).tolist(),
                                     "curved_sicn": float(q[k]), "straight_sicn": float(qs[k])})
                for j in range(6):
                    if d[k, j] > 0:
                        moved[int(conn[r, 4 + j])] = mid[k, j]
            for n, p in moved.items():
                origin.setdefault(n, xyz[n].copy())
                xyz[n] = p
                gmsh.model.mesh.setNode(int(ntags[n]), p.tolist(), [])
            res["rounds"] += 1
            moved_in_pass = True
            mark = np.zeros(len(xyz), dtype=bool)
            mark[np.fromiter(moved.keys(), dtype=np.int64)] = True
            rows = np.nonzero(mark[conn].any(axis=1))[0]
        if not moved_in_pass:
            break
        # a neighbour that keeps some curved edges can turn invalid for the solver: the Jacobian check decides, and
        # what it straightens is measured by the guard once more
        again = straighten_invalid(3)
        if not again["straightened"]:
            break
        res["jacobian_after"] += int(again["straightened"])
        _, _, xyz = _nodes()
        rows = curved_rows()
    rows = curved_rows()
    if len(rows):
        q, qs = measure(rows)
        res["left"] = int((~(q > line) & (qs > line)).sum())
    res["straight_failing"] = int((~(metrics.tet_sicn(xyz, conn[:, :4]) > line)).sum())
    if origin:
        idx = np.fromiter(origin.keys(), dtype=np.int64)
        dist = np.linalg.norm(xyz[idx] - np.array([origin[int(i)] for i in idx]), axis=1)
        far = np.zeros(len(xyz))
        far[idx] = dist
        res.update(nodes_moved=int((dist > 0).sum()), largest_move=float(dist.max()),
                   largest_boundary_move=float(dist[boundary[idx]].max()) if boundary[idx].any() else 0.0,
                   volume_after=volume())
        for r, row in found.items():
            row["largest_move"] = float(far[conn[r, 4:]].max())
            res["by_body"][str(row["body"])] = res["by_body"].get(str(row["body"]), 0) + 1
    res["straightened"] = len(found)
    res["over_allowed_move"] = int(blocked.sum())
    ordered = sorted(found.values(), key=lambda row: row["curved_sicn"] if np.isfinite(row["curved_sicn"]) else -np.inf)
    res["elements"], res["truncated"] = ordered[:GUARD_ROWS], len(ordered) > GUARD_ROWS
    res["seconds"] = round(time.time() - t0, 3)
    if log and (res["curved_only"] or res["left"]):
        log(f"Curve guard: {res['curved_only']:,} of {total:,} quadratic tetrahedra were at or below SICN {line:g} only "
            f"with curved edges; {res['straightened']:,} use straight edges now ({res['nodes_moved']:,} mid-side nodes "
            f"moved, at most {res['largest_move']:.4g}, {res['rounds']} round(s), {res['seconds']:.2f} s)"
            + (f"; {res['over_allowed_move']:,} kept curved: over the allowed node move" if res["over_allowed_move"] else "")
            + (f"; {res['left']:,} still fail only when curved" if res["left"] else ""))
    return res


def guard_warnings(guard: dict[str, Any] | None, straightened: int | None = None) -> list[str]:
    """The warnings of a curve guard result. straightened: the count to show when the meshed bodies have copies
    (instanced meshing); default the guard's own."""
    if not guard:
        return []
    out = []
    n = guard["straightened"] if straightened is None else int(straightened)
    if n:
        total = max(int(guard["checked"]), 1)
        out.append(CURVE_GUARD_WARNING.format(n=n, s="" if n == 1 else "s", line=guard["line"], total=total,
                                              pct=100.0 * guard["straightened"] / total, move=guard["largest_move"]))
    if guard["left"]:
        k = guard["left"]
        why = ("straightening would move a boundary node farther than the repair contract allows"
               if guard["over_allowed_move"] else "the guard ran out of rounds")
        out.append(CURVE_GUARD_LEFT_WARNING.format(n=k, s="" if k == 1 else "s", v="s" if k == 1 else "", line=guard["line"], why=why))
    return out


def same_points(xyz: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Mask over xyz: the rows that are, bit for bit, one of points. gmsh renumbers the nodes when it raises the order
    of a mesh that was edited by hand, so a corner node is found again by its coordinates, which setOrder keeps."""
    key = np.dtype((np.void, 24))
    a = np.ascontiguousarray(xyz, dtype=np.float64).view(key).ravel()
    b = np.ascontiguousarray(np.asarray(points, dtype=np.float64).reshape(-1, 3)).view(key).ravel()
    return np.isin(a, b)


def recurve_repaired(repaired_points: Any, log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Mid-side nodes of the boundary edges a repair wrote, back on the CAD. Call it on the quadratic mesh, before the
    guards. An edge counts as repaired when both its corner nodes are among ``repaired_points`` ((N, 3) coordinates of
    every corner node of the elements a repair operator wrote or moved; `make_quadratic` reads them from the node
    tags it is given before it raises the order). Its mid-side node belongs on the curve of its line element, else on
    the face of its triangle. gmsh's setOrder(2) places it there for elements it did not make itself as long as it
    can read the corners' parameters; where the node is off its entity it is moved to the closest point of the entity,
    unless that point is farther than MAX_OFFSET x the edge from the edge's midpoint (the edge then stays as it is:
    the Jacobian check and the curve guard see it like every other edge).
    Returns {"nodes", "edges", "on_cad", "projected", "kept", "largest_distance", "seconds"}."""
    import gmsh

    t0 = time.time()
    points = np.asarray(repaired_points if repaired_points is not None else [], dtype=np.float64).reshape(-1, 3)
    res = {"nodes": 0, "edges": 0, "on_cad": 0, "projected": 0, "kept": 0, "largest_distance": 0.0, "seconds": 0.0}
    if not len(points):
        return res
    ntags, lut, xyz = _nodes()
    mark = same_points(xyz, points)
    res["nodes"] = int(mark.sum())
    seen: set[int] = set()
    # curves before faces: the mid-side node of an edge on a curve belongs to the curve
    for dim, etype, per, edges in ((1, 8, 3, ((0, 1, 2),)), (2, 9, 6, ((0, 1, 3), (1, 2, 4), (2, 0, 5)))):
        for _, ent in gmsh.model.getEntities(dim):
            _, nd = gmsh.model.mesh.getElementsByType(etype, ent)
            if not len(nd):
                continue
            c = lut[np.asarray(nd, dtype=np.int64).reshape(-1, per)]
            for a, b, m in edges:
                for row in c[mark[c[:, a]] & mark[c[:, b]]]:
                    n = int(row[m])
                    if n in seen:
                        continue
                    seen.add(n)
                    res["edges"] += 1
                    pa, pb = xyz[row[a]], xyz[row[b]]
                    length = float(np.linalg.norm(pa - pb))
                    try:
                        cp, par = gmsh.model.getClosestPoint(dim, ent, xyz[n].tolist())
                    except Exception:  # noqa: BLE001 - no projection on this entity: the edge stays as it is
                        res["kept"] += 1
                        continue
                    cp = np.asarray(cp, dtype=np.float64)
                    dist = float(np.linalg.norm(cp - xyz[n]))
                    res["largest_distance"] = max(res["largest_distance"], dist)
                    if dist <= ON_CAD_RTOL * length:
                        res["on_cad"] += 1
                    elif np.linalg.norm(cp - 0.5 * (pa + pb)) <= MAX_OFFSET * length:
                        xyz[n] = cp
                        gmsh.model.mesh.setNode(int(ntags[n]), cp.tolist(), list(par))
                        res["projected"] += 1
                    else:
                        res["kept"] += 1
    res["seconds"] = round(time.time() - t0, 3)
    if log:
        log(f"Repaired edges: {res['edges']:,} boundary edges between {res['nodes']:,} repaired nodes; mid-side nodes on "
            f"the CAD {res['on_cad']:,}, put back on it {res['projected']:,} (largest distance {res['largest_distance']:.4g}), "
            f"left as they are {res['kept']:,} ({res['seconds']:.2f} s)")
    return res


# ----------------------------------------------------------------------------------------------
# the quadratic step
# ----------------------------------------------------------------------------------------------
def make_quadratic(dim: int, optimiser: str, straight: bool, log: Callable[[str], None], warnings: list[str],
                   announce: Callable[[str, str, float | None], None] | None = None, budget_s: float | None = None,
                   contract: Any = None, repaired_nodes: Any = None) -> dict[str, Any]:
    """setOrder(2), then the chosen gmsh optimiser (bounded; "none" skips it), then straighten the invalid elements.

    contract: the job's repair contract (repair/spec.RepairSpec) when its repair is "auto", else None. With it and a
    volume mesh the curve guard runs after the Jacobian check (``curve_guard``; result in "curve_guard", its warnings
    are the caller's to write: ``guard_warnings``), and the mid-side nodes of the edges between ``repaired_nodes``
    (gmsh tags, as they are now, of the corner nodes a repair wrote) are checked against the CAD first
    (``recurve_repaired``; result in "repaired_edges"). Without it the step is the one of PR-P2.

    straight: ``Mesh.SecondOrderLinear`` is set (virtual topology, mesh sources, inflation layers, hex subdivision,
    or the crash fallback): mid-side nodes are straight already and nothing is curved or optimised.
    announce(stage, fallback, budget): tells the job manager a crash or overrun from here on belongs to this stage and
    names the fallback of a relaunch. Returns the summary's ``high_order`` entry."""
    import gmsh

    if announce:
        announce("high_order", "straight" if optimiser == "none" else "straighten", budget_s if optimiser != "none" else None)
    t0 = time.time()
    guarded = contract is not None and dim == 3
    repaired_points = None
    if guarded and not straight and repaired_nodes is not None and len(repaired_nodes):
        # node tags do not survive setOrder(2) on a mesh that was edited by hand: keep the coordinates
        _, lut, xyz = _nodes()
        wanted = np.unique(np.asarray(repaired_nodes, dtype=np.int64))
        wanted = wanted[(wanted >= 0) & (wanted < len(lut))]
        repaired_points = xyz[lut[wanted][lut[wanted] >= 0]]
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
    repaired = recurve_repaired(repaired_points, log) if repaired_points is not None else None
    res = straighten_invalid(dim, log)
    guard = curve_guard(float(contract.min_sicn), contract.allowed_move, log) if guarded else None
    # what the Jacobian check straightened after the guard moved nodes is part of its count
    n = res["straightened"] + (guard["jacobian_after"] if guard else 0)
    if n:
        total = res["elements"]
        warnings.append(STRAIGHTENED_WARNING.format(n=n, s="" if n == 1 else "s", pct=100.0 * n / max(total, 1), total=total))
    mode = ("optimized" if used else "curved") + ("_straightened" if n else "")
    out = {"mode": mode, "straightened": n, "optimiser": used, "rounds": res["rounds"],
           "invalid_left": res["invalid_left"], "seconds": round(time.time() - t0, 3)}
    if guarded:
        out["curve_guard"] = guard
    if repaired is not None:
        out["repaired_edges"] = repaired
    return out

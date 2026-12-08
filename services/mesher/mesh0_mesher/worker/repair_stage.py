"""The repair stage of a mesh job: between the linear mesh and the quadratic step (docs/qa-audit/WAVE_C_PLAN.md
section 4). It reads the tetrahedra of the gmsh model into plain arrays, hands them to the repair engine
(mesh0_mesher/repair/), writes what the loop kept back into the model and returns the report for the job summary.

What the stage does (PR-C2):
* `run` reads the model (tetrahedra, boundary triangles by CAD face, curve edges by CAD curve, CAD vertex nodes), runs
  repair/loop.py and writes the difference into the model: elements that went are removed from their entity, new
  ones are added to it (every boundary triangle on its CAD face, every curve edge on its CAD curve), new nodes
  inside a body are added to its volume. Nodes and elements the loop did not touch keep their tags.
* A mesh without a target is not touched at all: its deck is bit for bit the deck of repair "off".
* When targets are left and the caller hands over a `remesh` function, one re-mesh with a finer size around them is
  tried as the last operator and kept only when fewer elements are at or below the target, the contract's cap holds
  and it has no more elements than before that the gate fails or warns about, unless it takes the mesh from some
  elements that the gate fails to none (`keep_remesh`; else the model is put back as it was). The contract's
  `local_remesh: false` leaves this operator out, and the report says so.
* Two things wait until after the quadratic step (`finish`): a mesh edge that lies on two CAD curves after a
  collapse is written on one of them first (gmsh's setOrder refuses two line elements of different curves on the
  same nodes) and on the other afterwards, and a CAD vertex whose node was merged gets the node it became.
* A CAD face or curve that lost every element is reported like a face removed by defeaturing (`absorbed`), with the
  named selections that pointed at it.
A mesh that is quadratic at this stage (inflation layers) is measured only.

PR-C3: the curve guard is the loop's operator for elements that fail only when curved. It cannot run here (the mesh
is still linear): it runs at the end of the quadratic step (worker/high_order.py) and `add_curve_guard` writes its
row into this stage's report. `note_repaired_nodes` / `repaired_nodes` hand the nodes an operator wrote to that step,
which checks the mid-side nodes of the edges between them against the CAD.
"""
from __future__ import annotations

import time
from typing import Any, Callable

import gmsh
import numpy as np

from ..repair import loop as L, metrics, patch as P, report as R
from ..repair.spec import RepairSpec

TET_TYPES = {4: 4, 11: 10}        # gmsh type -> nodes per element (the corners are the first four)
TRI_TYPES = {2: 3, 9: 6}
LINE_TYPES = {1: 2, 8: 3}
CAUSE_LABELS = {
    "short_boundary_edge": "short boundary edge",
    "short_boundary_edge_apex_inside": "short boundary edge, one node inside",
    "overlapping_boundary_edges": "boundary edges on top of each other",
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



OPERATOR_LABELS = {"collapse": "collapse of short boundary edges", "snap": "snap of nodes onto the opposite edge",
                   "peel": "removal of flat elements on a face", "mmg": "MMG inside the body", "local_size": "finer local size"}
# the last operator (one re-mesh with a finer size around what is left) is tried only when the first mesh took at
# most this long, and refines to this fraction of the local element size within this many sizes of each target
LOCAL_SIZE_MAX_MESH_S = 120.0
LOCAL_SIZE_FACTOR = 0.5
LOCAL_SIZE_REACH = 2.0


class WriteError(RuntimeError):
    """The model does not hold the repaired mesh after writing it; the caller puts the model back."""


class _State:
    """What the stage keeps between `run` and `finish` (one job per process)."""

    def __init__(self) -> None:
        self.wrote = False
        self.twins: list[tuple[int, int, np.ndarray, np.ndarray]] = []      # (curve, curve that holds it, xyz a, xyz b)
        self.vertices: list[tuple[int, int]] = []                           # (vertex whose node went, vertex it became)
        self.repaired: np.ndarray = np.zeros(0, dtype=np.int64)            # gmsh tags: corner nodes of every element written
        self.selections: list[dict[str, Any]] = []
        self.report: dict[str, Any] | None = None


_STATE = _State()


def wrote_mesh() -> bool:
    """True when the stage changed the mesh of this job: sets are then built from the elements on an entity, not from
    the nodes gmsh classified on it (a merged node sits on one CAD curve and is used by the elements of another)."""
    return _STATE.wrote


CURVE_GUARD = "curve_guard"         # the operator's name in the report (PR-C3)


def note_repaired_nodes(tags: Any) -> None:
    """For the operators: gmsh tags of the corner nodes of every element an operator wrote into the model or moved.
    The quadratic step reads them (`repaired_nodes`) and checks the mid-side nodes of the edges between them against
    the CAD before its guards run. `run` forgets them at the start of every job."""
    _STATE.repaired = np.union1d(_STATE.repaired, np.asarray(tags, dtype=np.int64).ravel())


def repaired_nodes() -> np.ndarray:
    return _STATE.repaired


class Model:
    """The model's tetrahedra as a TetMesh, with the gmsh tags of every row."""

    def __init__(self, mesh: P.TetMesh, node_tags: np.ndarray, tet_tags: np.ndarray, tri_tags: np.ndarray,
                 edge_tags: np.ndarray, vertex_of: dict[int, int], linear: bool):
        self.mesh, self.node_tags, self.tet_tags, self.tri_tags, self.edge_tags = mesh, node_tags, tet_tags, tri_tags, edge_tags
        self.vertex_of = vertex_of          # mesh node -> CAD vertex
        self.linear = linear                # every tetrahedron, triangle and line is of order 1


def _corners_tags(dim: int, types: dict[int, int], corners: int, lut: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, bool]:
    """Like _corners, with the element tags and whether every element is of the linear type."""
    conn, owner, tags = [], [], []
    linear = True
    first = min(types)
    for _, tag in gmsh.model.getEntities(dim):
        for etype, per in types.items():
            et, nodes = gmsh.model.mesh.getElementsByType(etype, tag)
            if len(nodes):
                linear = linear and etype == first
                conn.append(lut[np.asarray(nodes, dtype=np.int64).reshape(-1, per)[:, :corners]])
                owner.append(np.full(len(et), tag, dtype=np.int64))
                tags.append(np.asarray(et, dtype=np.int64))
    if not conn:
        return np.zeros((0, corners), dtype=np.int64), np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64), True
    return np.concatenate(conn), np.concatenate(owner), np.concatenate(tags), linear


def read(locked_faces: frozenset[int] | None = None) -> Model:
    """The model with its tags. locked_faces: faces no operator may change, besides the shared ones."""
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    tags = np.asarray(tags, dtype=np.int64)
    lut = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    lut[tags] = np.arange(len(tags))
    xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
    tets, body, tet_tags, lin3 = _corners_tags(3, TET_TYPES, 4, lut)
    tris, face, tri_tags, lin2 = _corners_tags(2, TRI_TYPES, 3, lut)
    edges, curve, edge_tags, lin1 = _corners_tags(1, LINE_TYPES, 2, lut)
    vertex_of: dict[int, int] = {}
    for _, tag in gmsh.model.getEntities(0):
        _, _, nodes = gmsh.model.mesh.getElements(0, tag)
        for n in nodes:
            for node in lut[np.asarray(n, dtype=np.int64)].tolist():
                vertex_of.setdefault(int(node), int(tag))
    other = any(int(t) not in TET_TYPES for _, v in gmsh.model.getEntities(3) for t in gmsh.model.mesh.getElementTypes(3, v))
    mesh = P.TetMesh(xyz=xyz, tets=tets, tet_body=body, tris=tris, tri_face=face, edges=edges, edge_curve=curve,
                     corners=np.array(sorted(vertex_of), dtype=np.int64), locked_faces=shared_faces() | (locked_faces or frozenset()))
    return Model(mesh, tags, tet_tags, tri_tags, edge_tags, vertex_of, lin3 and lin2 and lin1 and not other)


def targets(spec: RepairSpec, sicn: np.ndarray, edge_ratio: np.ndarray | None = None) -> np.ndarray:
    """Elements the loop works on: SICN at or below the contract's minimum (or not a number), and with a maximum edge
    ratio in the contract the elements above it."""
    mask = ~(sicn > spec.min_sicn)
    if spec.max_edge_ratio is not None and edge_ratio is not None:
        mask |= edge_ratio > spec.max_edge_ratio
    return mask


# ---- writing the repaired mesh into the model ----------------------------------------------------------------------------
def _row_keys(rows: np.ndarray) -> list[tuple[int, ...]]:
    return [tuple(r) for r in np.sort(rows, axis=1).tolist()]


def _snapshot(entities: list[tuple[int, int]]) -> list[tuple[int, int, Any]]:
    return [(d, t, gmsh.model.mesh.getElements(d, t)) for d, t in entities]


def _put_back(snapshot: list[tuple[int, int, Any]]) -> None:
    for d, t, (etypes, etags, enodes) in snapshot:
        gmsh.model.mesh.removeElements(d, t)
        for et, tg, nd in zip(etypes, etags, enodes):
            if len(tg):
                gmsh.model.mesh.addElementsByType(t, int(et), list(tg), list(nd))


def _outward(mesh: P.TetMesh, face: int) -> bool:
    """True when the model's triangles of this CAD face are ordered to look out of the body (False: into it)."""
    rows = np.nonzero(mesh.tri_face == face)[0]
    if not len(rows):
        return True
    tri = mesh.tris[rows[0]]
    holders = np.nonzero(np.isin(mesh.tets, tri).sum(axis=1) == 3)[0]
    if not len(holders):
        return True
    tet = mesh.tets[holders[0]]
    apex = mesh.xyz[[n for n in tet.tolist() if n not in set(tri.tolist())][0]]
    a, b, c = mesh.xyz[tri]
    return float(np.cross(b - a, c - a) @ (apex - a)) < 0.0


def write(model: Model, result: L.LoopResult) -> dict[str, int]:
    """Write the difference between the model's mesh and the loop's result into the gmsh model. Raises WriteError
    (after putting the touched entities back) when the model does not hold the result afterwards."""
    old, new = model.mesh, result.mesh
    stats = {"nodes_added": 0, "tetrahedra_removed": 0, "tetrahedra_added": 0, "triangles_removed": 0, "triangles_added": 0,
             "edges_removed": 0, "edges_added": 0}
    bodies = sorted({int(b["body"]) for b in result.bodies})

    # what goes and what comes, per entity
    tet_out: dict[int, list[int]] = {}
    tet_in: dict[int, np.ndarray] = {}
    for b in bodies:
        rows_old, rows_new = np.nonzero(old.tet_body == b)[0], np.nonzero(new.tet_body == b)[0]
        keys_old, keys_new = _row_keys(old.tets[rows_old]), _row_keys(new.tets[rows_new])
        have, want = set(keys_old), set(keys_new)
        tet_out[b] = [int(model.tet_tags[r]) for r, k in zip(rows_old, keys_old) if k not in want]
        tet_in[b] = new.tets[[r for r, k in zip(rows_new, keys_new) if k not in have]]
    keys_old, keys_new = _row_keys(old.tris), _row_keys(new.tris)
    have = {(k, int(f)) for k, f in zip(keys_old, old.tri_face.tolist())}
    want = {(k, int(f)) for k, f in zip(keys_new, new.tri_face.tolist())}
    tri_out: dict[int, list[int]] = {}
    tri_in: dict[int, list[list[int]]] = {}
    for r, (k, f) in enumerate(zip(keys_old, old.tri_face.tolist())):
        if (k, int(f)) not in want:
            tri_out.setdefault(int(f), []).append(int(model.tri_tags[r]))
    for r, (k, f) in enumerate(zip(keys_new, new.tri_face.tolist())):
        if (k, int(f)) not in have:
            tri_in.setdefault(int(f), []).append(new.tris[r].tolist())
    for f, rows in tri_in.items():       # the loop hands every new triangle over looking out of the body
        if not _outward(old, f):
            tri_in[f] = [[t[0], t[2], t[1]] for t in rows]
    keys_old, keys_new = _row_keys(old.edges), _row_keys(new.edges)
    have_e = {(k, int(c)) for k, c in zip(keys_old, old.edge_curve.tolist())}
    want_e = {(k, int(c)) for k, c in zip(keys_new, new.edge_curve.tolist())}
    edge_out: dict[int, list[int]] = {}
    edge_in: dict[int, list[list[int]]] = {}
    twins: list[tuple[int, int, np.ndarray, np.ndarray]] = []
    for r, (k, c) in enumerate(zip(keys_old, old.edge_curve.tolist())):
        if (k, int(c)) not in want_e:
            edge_out.setdefault(int(c), []).append(int(model.edge_tags[r]))
    holder: dict[tuple[int, ...], int] = {k: int(c) for k, c in want_e & have_e}     # the curve that keeps the edge
    for r, (k, c) in sorted(enumerate(zip(keys_new, new.edge_curve.tolist())), key=lambda x: (x[1][0], x[1][1])):
        if (k, int(c)) in have_e:
            continue
        if k in holder:        # the same two nodes are on another curve already: this one waits for `finish`
            twins.append((int(c), holder[k], new.xyz[k[0]].copy(), new.xyz[k[1]].copy()))
            continue
        holder[k] = int(c)
        edge_in.setdefault(int(c), []).append(new.edges[r].tolist())

    touched = [(3, b) for b in bodies] + [(2, f) for f in sorted(set(tri_out) | set(tri_in))] \
        + [(1, c) for c in sorted(set(edge_out) | set(edge_in))]
    snapshot = _snapshot(touched)
    try:
        # new nodes (MMG inside a body) go on the volume of the first element that uses them
        tags = np.concatenate([model.node_tags, np.zeros(len(new.xyz) - len(old.xyz), dtype=np.int64)])
        if len(new.xyz) > len(old.xyz):
            fresh = np.arange(len(old.xyz), len(new.xyz))
            owner = np.full(len(new.xyz), -1, dtype=np.int64)
            for b in bodies:
                used = np.unique(tet_in[b]) if len(tet_in[b]) else np.zeros(0, dtype=np.int64)
                used = used[(used >= len(old.xyz)) & (owner[used] < 0)]
                owner[used] = b
            next_tag = int(gmsh.model.mesh.getMaxNodeTag()) + 1
            for b in bodies:
                mine = fresh[owner[fresh] == b]
                if len(mine):
                    tags[mine] = next_tag + np.arange(len(mine))
                    next_tag += len(mine)
                    gmsh.model.mesh.addNodes(3, b, tags[mine].tolist(), new.xyz[mine].ravel().tolist())
                    stats["nodes_added"] += len(mine)
        for dim, out, into, etype, removed, added in ((3, tet_out, tet_in, 4, "tetrahedra_removed", "tetrahedra_added"),
                                                      (2, tri_out, tri_in, 2, "triangles_removed", "triangles_added"),
                                                      (1, edge_out, edge_in, 1, "edges_removed", "edges_added")):
            for tag in sorted(set(out) | set(into)):
                if out.get(tag):
                    gmsh.model.mesh.removeElements(dim, tag, out[tag])
                    stats[removed] += len(out[tag])
                rows = np.asarray(into.get(tag, []), dtype=np.int64)
                if len(rows):
                    gmsh.model.mesh.addElementsByType(tag, etype, [], tags[rows].ravel().tolist())
                    stats[added] += len(rows)
        # the model must hold exactly the result
        back = read(old.locked_faces)
        for b in bodies:
            now = set(_row_keys(back.node_tags[back.mesh.tets[back.mesh.tet_body == b]]))
            if now != set(_row_keys(tags[new.tets[new.tet_body == b]])):
                raise WriteError(f"the tetrahedra of body {b} in the model are not the repaired ones")
        now_t = {(k, int(f)) for k, f in zip(_row_keys(back.node_tags[back.mesh.tris]), back.mesh.tri_face.tolist())}
        if now_t != {(k, int(f)) for k, f in zip(_row_keys(tags[new.tris]), new.tri_face.tolist())}:
            raise WriteError("the boundary triangles in the model are not the repaired ones")
    except Exception as e:
        _put_back(snapshot)
        raise e if isinstance(e, WriteError) else WriteError(f"{type(e).__name__}: {e}") from e

    _STATE.twins += twins
    vertex = model.vertex_of
    became: dict[int, int] = {}
    for gone, kept in result.merged_corners:
        if gone in vertex and kept in vertex and vertex[gone] != vertex[kept]:
            became[vertex[gone]] = vertex[kept]
    for a in list(became):                # a vertex merged into a vertex that was merged later
        b = became[a]
        seen = {a}
        while b in became and b not in seen:
            seen.add(b)
            b = became[b]
        _STATE.vertices.append((a, b))
    changed_nodes = [np.unique(tet_in[b]) for b in bodies if len(tet_in[b])]
    if changed_nodes:
        note_repaired_nodes(tags[np.unique(np.concatenate(changed_nodes))])
    _STATE.wrote = True
    return stats


def finish(log: Callable[..., None] | None = None) -> list[str]:
    """After the quadratic step (or where it would be, for linear elements): mesh edges that lie on two CAD curves get
    their second line element, merged CAD vertices get the node they became, and the faces, curves and named
    selections that lost every element are named in the report. Returns the warnings for the job summary."""
    st = _STATE
    if not st.wrote:
        return []
    warnings: list[str] = []
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    tags = np.asarray(tags, dtype=np.int64)
    xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
    at = {p.tobytes(): int(t) for p, t in zip(xyz, tags)} if st.twins else {}
    by_curve: dict[int, dict[tuple[int, int], tuple[int, list[int]]]] = {}
    added = 0
    for curve, holder, pa, pb in st.twins:
        a, b = at.get(pa.tobytes()), at.get(pb.tobytes())
        if a is None or b is None:
            continue
        if holder not in by_curve:
            rows: dict[tuple[int, int], tuple[int, list[int]]] = {}
            for et, _, nd in zip(*gmsh.model.mesh.getElements(1, holder)):
                per = LINE_TYPES.get(int(et))
                if per:
                    for row in np.asarray(nd, dtype=np.int64).reshape(-1, per).tolist():
                        rows[(min(row[0], row[1]), max(row[0], row[1]))] = (int(et), row)
            by_curve[holder] = rows
        hit = by_curve[holder].get((min(a, b), max(a, b)))
        if hit is not None:
            gmsh.model.mesh.addElementsByType(curve, hit[0], [], hit[1])
            added += 1
    moved = 0
    for gone, kept in st.vertices:
        nodes = gmsh.model.mesh.getElements(0, kept)[2]
        if len(nodes) and len(nodes[0]):
            gmsh.model.mesh.removeElements(0, gone)
            gmsh.model.mesh.addElementsByType(gone, 15, [], [int(nodes[0][0])])
            moved += 1
    if log is not None and (added or moved):
        log(f"Repair: {added:,} mesh edge(s) written on the second CAD curve they lie on, {moved:,} CAD vertex(es) "
            "moved onto the node they were merged into")
    report = st.report
    if report is not None:
        faces = [int(t) for _, t in gmsh.model.getEntities(2) if int(t) in set(report["absorbed"]["faces"])
                 and not len(gmsh.model.mesh.getElements(2, t)[1])]
        curves = [int(t) for _, t in gmsh.model.getEntities(1) if int(t) in set(report["absorbed"]["curves"])
                  and not len(gmsh.model.mesh.getElements(1, t)[1])]
        gone = {2: set(faces), 1: set(curves)}
        named = []
        for sel in st.selections:
            lost = sorted(set(sel["tags"]) & gone.get(sel["dim"], set()))
            if lost:
                what = "face" if sel["dim"] == 2 else "edge"
                named.append({"name": sel["name"], "dim": sel["dim"], "tags": lost, "all": len(lost) == len(sel["tags"])})
                warnings.append(f"Named selection '{sel['name']}': {what}{'s' if len(lost) > 1 else ''} "
                                f"{', '.join(map(str, lost))} {'were' if len(lost) > 1 else 'was'} absorbed by the mesh repair "
                                f"(every element on {'them' if len(lost) > 1 else 'it'} was collapsed into the neighbours)"
                                + ("; the selection is empty." if len(lost) == len(sel["tags"]) else "."))
        report["absorbed"] = {"faces": faces, "curves": curves, "selections": named}
        if faces:
            warnings.append(f"Mesh repair absorbed {len(faces)} CAD face{'s' if len(faces) > 1 else ''} narrower than the "
                            f"elements around ({', '.join(map(str, faces[:12]))}{', ...' if len(faces) > 12 else ''}): "
                            "their elements were collapsed into the neighbouring faces, like faces removed by defeaturing.")
    return warnings


def _flagged(mesh: P.TetMesh) -> int:
    """Elements the quality gate fails or warns about, by its rules on straight-sided tetrahedra."""
    return int(metrics.tet_flagged(mesh.xyz, mesh.tets, RepairSpec().min_sicn).sum())


def keep_remesh(targets_before: int, targets_after: int | None, gate_failed: tuple[int, int], flagged: tuple[int, int],
                elements_after: int, cap: int | None) -> tuple[bool, str]:
    """Is the mesh with the finer local size kept? (kept, why not). gate_failed and flagged are (before, after).
    Fewer elements at or below the target, inside the contract's cap, and never worse by the gate's own order: no
    more elements than before that the gate fails or warns about, unless the mesh before had elements the gate fails
    and the new one has none. That is the one trade the operator may make: warnings for the verdict FAIL, which is
    what stops the user."""
    if targets_after is None or targets_after >= targets_before:
        return False, ""
    if flagged[1] > flagged[0] and not (gate_failed[0] > 0 and gate_failed[1] == 0):
        return False, "it has more elements with a quality warning"
    if cap is not None and elements_after > cap:
        return False, "it is over the element cap of the contract"
    return True, ""


def _gate_failed(mesh: P.TetMesh) -> int:
    """Elements the quality gate fails (straight-sided SICN at or below its fail line)."""
    return int((metrics.tet_sicn(mesh.xyz, mesh.tets) <= RepairSpec().min_sicn).sum())


def _measure(mesh: P.TetMesh, spec: RepairSpec) -> tuple[np.ndarray, np.ndarray, float | None]:
    sicn = metrics.tet_sicn(mesh.xyz, mesh.tets)
    ratio = metrics.tet_edge_ratio(mesh.xyz, mesh.tets) if spec.max_edge_ratio is not None else None
    failing = np.nonzero(targets(spec, sicn, ratio))[0]
    return sicn, failing, (float(np.nanmin(sicn)) if np.isfinite(sicn).any() else None)


def _bodies_block(mesh: P.TetMesh, failing: np.ndarray, sicn: np.ndarray, names: list[str]) -> list[dict[str, Any]]:
    out = []
    body = mesh.tet_body
    for tag in np.unique(body[failing]):
        own = [n for n, b in zip(names, body[failing]) if b == tag]
        out.append({"body": int(tag), "failing": len(own), "min_sicn": float(np.nanmin(sicn[failing][body[failing] == tag])),
                    "by_cause": P.count_causes(own)})
    return out


def _loop_and_write(model: Model, spec: RepairSpec, cap: dict[int, int] | int | None, scratch: str | None,
                    log: Callable[..., None] | None) -> tuple[L.LoopResult, dict[str, int] | None, str]:
    """One pass of the loop on the model, written back. Returns (result, write statistics or None, note)."""
    result = L.run(model.mesh, spec, max_elements=cap, scratch=scratch)
    if not result.changed:
        return result, None, ""
    try:
        return result, write(model, result), ""
    except WriteError as e:
        if log is not None:
            log(f"Repair: the repaired mesh could not be written into the model ({e}); the mesh is left as it was")
        return result, None, f"The repaired mesh could not be written into the model ({e}); the mesh is left as it was."


def run(mode: str, spec: RepairSpec, log: Callable[..., None] | None = None, *, locked_faces: frozenset[int] | None = None,
        cap: dict[int, int] | int | None = None, selections: list[dict[str, Any]] | None = None, scratch: str | None = None,
        remesh: Callable[[list[tuple[list[float], float, float]]], Callable[[bool], None] | None] | None = None) -> dict[str, Any]:
    """The stage. Returns the repair report (repair/report.py).

    locked_faces: CAD faces whose triangles stay bit for bit (ties), besides the faces two bodies share.
    cap: the element cap of a body after the repair ({body: cap} or one number).
    selections: the job's named selections ({name, dim, tags}), to name those an absorbed face or curve empties.
    remesh(points): the last operator. points are (xyz, radius, size); the function re-meshes the model with those
    sizes and returns `settle(keep)`: called with False it puts the mesh back as it was. None: it could not re-mesh."""
    global _STATE
    _STATE = _State()
    _STATE.selections = list(selections or [])
    t0 = time.monotonic()
    if mode == "off":
        return R.build("off", spec, "off", message="Repair is off for this job: nothing was measured.")
    model = read(locked_faces)
    mesh = model.mesh
    if len(mesh.tets) == 0:
        return R.build(mode, spec, "no_tetrahedra", seconds=time.monotonic() - t0,
                       message="No tetrahedra at the repair stage (surface mesh or hexahedra).")
    sicn, failing, worst = _measure(mesh, spec)
    volume = float(metrics.tet_volume(mesh.xyz, mesh.tets).sum())
    if len(failing) == 0:
        return R.build(mode, spec, "clean", before=R.counts(len(mesh.tets), 0, worst), volume_before=volume,
                       seconds=time.monotonic() - t0, message="No element at or below the target: the mesh is left as it is.")
    names = P.causes(mesh, failing)
    by_cause = P.count_causes(names)
    before = R.counts(len(mesh.tets), len(failing), worst, by_cause)
    if not model.linear:
        found = P.patches(mesh, failing)
        patch_counts = {"count": len(found), "rings": P.RINGS}
        for key in ("tetrahedra", "interface_triangles", "cad_triangles", "locked_triangles"):
            patch_counts[key] = int(sum(p.counts()[key] for p in found))
        if log is not None:
            log(f"Repair check: {len(failing):,} of {len(mesh.tets):,} tetrahedra at or below SICN {spec.min_sicn:g}; "
                "measured only (the mesh is quadratic or mixed at this stage: inflation layers)")
        return R.build(mode, spec, "measured", before=before, volume_before=volume, patches=patch_counts,
                       bodies=_bodies_block(mesh, failing, sicn, names), seconds=time.monotonic() - t0,
                       message="Failing elements were counted by cause. The repair loop works on linear tetrahedra before "
                               "the quadratic step; a mesh with inflation layers is measured only.")

    result, stats, note = _loop_and_write(model, spec, cap, scratch, log)
    kept = stats is not None
    operators = [dict(o, kept=bool(o["kept"]) and kept) for o in result.operators]
    after = result.after if kept else before
    largest = result.largest_node_move if kept else 0.0
    volume_after = result.volume_after if kept else volume
    regions = result.regions if kept else []
    absorbed = {"faces": result.absorbed_faces if kept else [], "curves": result.absorbed_curves if kept else [], "selections": []}
    left = dict(result.left)
    bodies = result.bodies
    notes = list(result.notes) + ([note] if note else [])

    # the last operator: one re-mesh with a finer size around what is left, kept only when fewer elements fail
    if after["failing"] > 0 and remesh is not None and not spec.local_remesh:
        notes.append("The contract allows no new mesh with a finer local size, so that operator did not run")
    if after["failing"] > 0 and remesh is not None and spec.local_remesh:
        t1 = time.monotonic()
        now = read(locked_faces) if kept else model
        _, left_rows, _ = _measure(now.mesh, spec)
        points = []
        for e in left_rows:
            p = now.mesh.xyz[now.mesh.tets[e]]
            size = float(np.median(metrics.tet_edge_lengths(now.mesh.xyz, now.mesh.tets[[e]])[0]))
            points.append(([float(v) for v in p.mean(axis=0)], LOCAL_SIZE_REACH * size, LOCAL_SIZE_FACTOR * size))
        state = (_STATE.wrote, list(_STATE.twins), list(_STATE.vertices), _STATE.repaired)
        flagged_before, gate_failed_before = _flagged(now.mesh), _gate_failed(now.mesh)
        more_warned = 0
        settle = remesh(points)
        row_note = "the model could not be re-meshed with the finer size"
        took = False
        if settle is not None:
            _STATE.wrote, _STATE.twins, _STATE.vertices, _STATE.repaired = False, [], [], np.zeros(0, dtype=np.int64)
            again = read(locked_faces)
            second, second_stats, second_note = (_loop_and_write(again, spec, cap, scratch, log) if again.linear and len(again.mesh.tets)
                                                 else (None, None, "no linear tetrahedra after the re-mesh"))
            fail_2 = (second.after["failing"] if second_stats is not None else second.before["failing"]) if second is not None else None
            took, why_not = fail_2 is not None and fail_2 < after["failing"], ""
            if took:      # counted on the mesh the model holds now
                final = read(locked_faces).mesh
                flagged_after = _flagged(final)
                took, why_not = keep_remesh(after["failing"], fail_2, (gate_failed_before, _gate_failed(final)), (flagged_before, flagged_after),
                                            len(final.tets), spec.max_elements)
                more_warned = max(0, flagged_after - flagged_before) if took else 0
            settle(took)
            if took:
                kept = True
                row_note = f"{len(points)} place(s) refined to {LOCAL_SIZE_FACTOR:g} of the local size; the loop ran again on the new mesh"
                if more_warned:
                    said = (f"The mesh with the finer local size has {more_warned:,} more element(s) with a quality warning than the one "
                            "it replaces; it was kept because it leaves no element that fails the quality check")
                    row_note += ". " + said
                operators.append(_operator("local_size", "other", len(points), after["failing"], fail_2, 0.0, volume,
                                           second.volume_after if second_stats is not None else second.volume_before, True,
                                           time.monotonic() - t1, row_note, steps=1))
                if second_stats is not None:
                    operators += second.operators
                    largest = max(largest, second.largest_node_move)
                    regions = second.regions
                    absorbed = {"faces": second.absorbed_faces, "curves": second.absorbed_curves, "selections": []}
                else:
                    largest, regions, absorbed = 0.0, [], {"faces": [], "curves": [], "selections": []}
                    _STATE.wrote = True       # the mesh is another one than repair "off" gives
                after = second.after if second_stats is not None else second.before
                volume_after = second.volume_after if second_stats is not None else second.volume_before
                left = dict(second.left)
                bodies = second.bodies or bodies
                notes += second.notes + ([said] if more_warned else [])
            else:
                _STATE.wrote, _STATE.twins, _STATE.vertices, _STATE.repaired = state
                row_note = (f"{len(points)} place(s) refined to {LOCAL_SIZE_FACTOR:g} of the local size: "
                            + (f"{fail_2:,} element(s) at or below the target against {after['failing']:,} without it"
                               + (f", but {why_not}" if why_not else "") + "; the mesh was put back"
                               if fail_2 is not None else second_note))
        if not took:
            operators.append(_operator("local_size", "other", len(points), after["failing"], after["failing"], 0.0, volume_after,
                                       volume_after, False, time.monotonic() - t1, row_note, steps=0))

    changed = kept and any(o["kept"] for o in operators)
    status = "unchanged" if not changed else "repaired" if after["failing"] == 0 else "improved"
    seconds = time.monotonic() - t0
    used = ", ".join(f"{OPERATOR_LABELS.get(o['name'], o['name'])} ({o.get('steps', 0):,})" for o in operators if o["kept"])
    if status == "repaired":
        message = (f"{before['failing']:,} element(s) at or below the target were repaired: {used}. Largest node move "
                   f"{largest:.3g}, volume change {_percent(volume, volume_after)}.")
    elif status == "improved":
        message = (f"{before['failing'] - after['failing']:,} of {before['failing']:,} element(s) at or below the target were "
                   f"repaired ({used}); {after['failing']:,} are left ("
                   + ", ".join(f"{CAUSE_LABELS[c]} {n:,}" for c, n in after["by_cause"].items() if n) + ").")
    else:
        message = ("No repair step was kept: the mesh is the mesh of repair \"off\""
                   + (" (" + ", ".join(f"{k}: {v}" for k, v in sorted(left.items())) + ")" if left else "") + ".")
    if notes:
        message += " " + " ".join(n if n.endswith(".") else n + "." for n in notes)
    if log is not None:
        parts = ", ".join(f"{CAUSE_LABELS[c]} {n:,}" for c, n in by_cause.items() if n)
        log(f"Repair: {before['failing']:,} of {before['tetrahedra']:,} tetrahedra at or below SICN {spec.min_sicn:g} before the "
            f"quadratic step ({parts}); after the loop {after['failing']:,}"
            + (f" ({used}; largest node move {largest:.3g}, volume {_percent(volume, volume_after)}, {seconds:.2f} s)" if changed else " (nothing kept)"))
    report = R.build(mode, spec, status, before=before, after=after, operators=operators, volume_before=volume,
                     volume_after=volume_after, largest_node_move=largest, patches=result.patches, bodies=bodies,
                     seconds=seconds, message=message, absorbed=absorbed, regions=regions, left=left if after["failing"] else {})
    if stats is not None:
        report["written"] = stats
    _STATE.report = report
    return report


def _operator(name: str, cause: str, touched: int, before: int, after: int, move: float, volume_before: float,
              volume_after: float, kept: bool, seconds: float, note: str, steps: int) -> dict[str, Any]:
    row = R.operator_row(name, cause, touched, before, after, move, volume_before, volume_after, kept, seconds, note=note)
    row["steps"] = steps
    return row


def _percent(before: float, after: float) -> str:
    return f"{(after - before) / before * 100.0:+.2g} %" if before else "0 %"


def add_curve_guard(report: dict[str, Any] | None, guard: dict[str, Any] | None) -> None:
    """Write the curve guard's result (high_order.curve_guard, run at the end of the quadratic step) into the report
    as the operator row of the cause "curved_only". The row is added when the guard found such elements, kept when it
    straightened at least one; its volumes are those of the curved tetrahedra before and after (the report's own
    volumes are the corner skeleton's, which the guard does not change), its node move the largest move of a
    mid-side node on the boundary. `count_curved_only` then counts what is left in the finished mesh."""
    if report is None or not guard or not (guard["curved_only"] or guard["straightened"]):
        return
    kept = guard["straightened"] > 0
    notes = [f"{guard['nodes_moved']:,} mid-side nodes made straight in {guard['rounds']} round(s); volumes of the curved tetrahedra"]
    if guard["over_allowed_move"]:
        notes.append(f"{guard['over_allowed_move']:,} element(s) kept curved: over the allowed node move")
    volume = guard["volume_before"] if guard["volume_before"] is not None else (report.get("volume_after") or 0.0)
    report["operators"].append(R.operator_row(
        CURVE_GUARD, P.CURVED_ONLY, guard["straightened"], guard["curved_only"], guard["left"], guard["largest_boundary_move"],
        volume, guard["volume_after"] if guard["volume_after"] is not None else volume, kept, guard["seconds"], "; ".join(notes)))
    if kept:
        report["changed"] = True
        report["largest_node_move"] = max(float(report["largest_node_move"]), float(guard["largest_boundary_move"]))
        before = ("No element at or below the target before the quadratic step." if report["status"] == "clean"
                  else report["message"])
        report["message"] = (before + " " if before else "") + (
            f"After the quadratic step the curve guard gave {guard['straightened']:,} element(s) straight edges: "
            "they would have failed only because of curved mid-side nodes.")
    R.validate(report)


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

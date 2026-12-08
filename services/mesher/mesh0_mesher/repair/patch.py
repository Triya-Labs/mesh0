"""Patches: the failing tetrahedra of a mesh with the rings of elements around them, cut out so that an operator can
work on them alone and the result can be put back.

`TetMesh` is the corner skeleton of the tetrahedra of a job with the CAD classification the boundary elements carry
in the gmsh model (worker/repair_stage.py reads it): every boundary triangle knows its CAD face, every curve edge its
CAD curve. A `Patch` is a set of elements of one body in its own node numbering. Its skin is split in two:

* interface triangles: shared with the rest of the body. They are required: an operator must leave them as they
  are, or the patch does not fit back.
* CAD triangles: on the boundary of the body, each with the tag of its CAD face. Those on a locked face (shared with
  another body, tied, or the boundary of an instance prototype) are required as well.

`causes` says why each failing element fails, which decides the operator (docs/qa-audit/WAVE_C_PLAN.md section 4).
numpy only: no gmsh, no scipy, no mmgpy.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from .metrics import TET_EDGES, TET_FACES, tet_edge_lengths

RINGS = 2
# an edge is "short" when it is below this fraction of the longest edge of its element (spike C4: the tetrahedra
# standing on 0.03 mm strips under 5 mm elements are at 0.006)
SHORT_EDGE_RATIO = 0.15
# a boundary node is "on" the edge between two other boundary nodes of its element when its distance from that edge
# is below this fraction of the edge and its foot falls inside it (PR-C2 spike: two CAD edges lying on top of each
# other, each with its own row of nodes; the triangles between the rows have three nodes on one line)
ON_EDGE_RATIO = 0.05
INTERFACE = 0   # skin_face of an interface triangle (CAD face tags start at 1)

# Why a straight-sided tetrahedron fails, in the order they are tested:
#   short_boundary_edge              a short edge with both ends on the boundary, all four nodes on the boundary
#                                    (an element standing on a strip or step far smaller than itself): collapse
#   short_boundary_edge_apex_inside  a short edge with both ends on the boundary and a node inside the body: collapse
#   overlapping_boundary_edges       no short edge, but a boundary node lies on the edge between two other boundary
#                                    nodes of the element (two CAD edges on top of each other): snap
#   boundary_feature                 all four nodes on the boundary, across three or more CAD faces, no short edge
#                                    (features under the element size)
#   interior                         at most two nodes on the boundary: a sliver inside the body
#   other                            anything else (for example a flat element lying on one face)
# An element that fails only once its edges are curved is counted after the quadratic step as "curved_only".
CAUSES = ("short_boundary_edge", "short_boundary_edge_apex_inside", "overlapping_boundary_edges", "boundary_feature",
          "interior", "other")
CURVED_ONLY = "curved_only"


@dataclass(frozen=True)
class TetMesh:
    """Corner skeleton of a job's tetrahedra. Node indices are rows of `xyz`."""
    xyz: np.ndarray                    # (N, 3) float64
    tets: np.ndarray                   # (T, 4) int64, gmsh node order
    tet_body: np.ndarray               # (T,) int64: the CAD volume of each tetrahedron
    tris: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.int64))        # boundary triangles
    tri_face: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))         # their CAD face
    edges: np.ndarray = field(default_factory=lambda: np.zeros((0, 2), dtype=np.int64))       # curve edges
    edge_curve: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))       # their CAD curve
    corners: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))          # nodes on CAD vertices
    locked_faces: frozenset[int] = frozenset()   # CAD faces whose triangles no operator may change

    def boundary_nodes(self) -> np.ndarray:
        """(N,) bool: the node is on a boundary triangle."""
        mask = np.zeros(len(self.xyz), dtype=bool)
        mask[self.tris.ravel()] = True
        return mask


@dataclass(frozen=True)
class Patch:
    """Elements of one body in their own numbering. `nodes[i]` is the mesh node of patch node i."""
    body: int
    elements: np.ndarray               # (m,) element indices in the mesh, ascending
    seeds: np.ndarray                  # (k,) positions in `elements` of the elements the patch was grown from
    nodes: np.ndarray                  # (n,) mesh node indices, ascending
    xyz: np.ndarray                    # (n, 3)
    tets: np.ndarray                   # (m, 4) patch node indices
    skin: np.ndarray                   # (s, 3) patch node indices, seen from outside the patch
    skin_face: np.ndarray              # (s,) CAD face tag, INTERFACE for a triangle shared with the rest of the body
    skin_locked: np.ndarray            # (s,) bool: interface triangle, or CAD triangle on a locked face
    edges: np.ndarray                  # (e, 2) patch node indices: CAD curve edges on the patch skin
    edge_curve: np.ndarray             # (e,) CAD curve tag
    corners: np.ndarray                # (c,) patch nodes on CAD vertices

    @property
    def interface(self) -> np.ndarray:
        return self.skin_face == INTERFACE

    def counts(self) -> dict[str, int]:
        return {"tetrahedra": int(len(self.tets)), "nodes": int(len(self.nodes)), "seeds": int(len(self.seeds)),
                "interface_triangles": int(self.interface.sum()), "cad_triangles": int((~self.interface).sum()),
                "locked_triangles": int(self.skin_locked.sum())}


# ---- node to element adjacency --------------------------------------------------------------------------------------
class _Adjacency:
    """Rows of an (M, k) connectivity around every node (compressed rows), built once per mesh."""

    def __init__(self, rows: np.ndarray, n_nodes: int):
        width = rows.shape[1] if rows.ndim == 2 and rows.shape[1] else 1
        flat = rows.ravel()
        order = np.argsort(flat, kind="stable")
        self.rows = (order // width).astype(np.int64)
        self.start = np.searchsorted(flat[order], np.arange(n_nodes + 1))

    def around(self, nodes: np.ndarray) -> np.ndarray:
        """The rows that use any of the given nodes, ascending."""
        if len(nodes) == 0:
            return np.zeros(0, dtype=np.int64)
        lo, hi = self.start[nodes], self.start[nodes + 1]
        count = hi - lo
        within = np.arange(int(count.sum())) - np.repeat(np.cumsum(count) - count, count)
        return np.unique(self.rows[np.repeat(lo, count) + within])


class _Index:
    """What `extract` looks up per patch, built once per mesh: the boundary triangles and curve edges at every node."""

    def __init__(self, mesh: "TetMesh"):
        self.tris = _Adjacency(mesh.tris, len(mesh.xyz))
        self.edges = _Adjacency(mesh.edges, len(mesh.xyz))


def grow(mesh: TetMesh, seeds: np.ndarray, rings: int = RINGS, adjacency: _Adjacency | None = None) -> np.ndarray:
    """The seed elements and `rings` rings of elements around them (elements sharing a node), within the bodies of
    the seeds: a patch never crosses into another body. Ascending element indices."""
    seeds = np.unique(np.asarray(seeds, dtype=np.int64))
    if len(seeds) == 0:
        return seeds
    adj = adjacency or _Adjacency(mesh.tets, len(mesh.xyz))
    selected = seeds
    for _ in range(max(0, int(rings))):
        keep = [selected]
        for body in np.unique(mesh.tet_body[selected]):   # body by body: a shared node does not pull in the neighbour
            own = selected[mesh.tet_body[selected] == body]
            near = adj.around(np.unique(mesh.tets[own]))
            keep.append(near[mesh.tet_body[near] == body])
        selected = np.unique(np.concatenate(keep))
    return selected


def _components(tets: np.ndarray) -> np.ndarray:
    """Label per element: elements that share a node (directly or through others) get the same label."""
    n = int(tets.max()) + 1 if len(tets) else 0
    node_label = np.arange(n, dtype=np.int64)
    while True:
        element_label = node_label[tets].min(axis=1)
        new = node_label.copy()
        np.minimum.at(new, tets.ravel(), np.repeat(element_label, 4))
        if np.array_equal(new, node_label):
            return element_label
        node_label = new


def _keys(rows: np.ndarray, n: int) -> np.ndarray:
    """One integer per row of sorted node indices below n (n**width must fit in 63 bits)."""
    rows = np.sort(rows, axis=1).astype(np.int64)
    if n ** rows.shape[1] >= 2 ** 62:
        raise ValueError(f"patch too large to key ({n} nodes)")
    key = rows[:, 0]
    for c in range(1, rows.shape[1]):
        key = key * n + rows[:, c]
    return key


def extract(mesh: TetMesh, elements: np.ndarray, seeds: np.ndarray | None = None, index: _Index | None = None) -> Patch:
    """The patch of the given elements (all of one body). seeds: the elements among them it was grown from. index:
    the mesh's lookup tables when several patches are cut from one mesh (`patches` builds them once)."""
    elements = np.unique(np.asarray(elements, dtype=np.int64))
    if len(elements) == 0:
        raise ValueError("a patch needs at least one element")
    bodies = np.unique(mesh.tet_body[elements])
    if len(bodies) != 1:
        raise ValueError(f"a patch lies in one body, got elements of bodies {bodies.tolist()}")
    global_tets = mesh.tets[elements]
    nodes = np.unique(global_tets)
    local = np.full(len(mesh.xyz), -1, dtype=np.int64)
    local[nodes] = np.arange(len(nodes))
    tets = local[global_tets]
    n = len(nodes)

    # skin: the faces only one element of the patch has, each kept as its element sees it from inside out
    faces = np.concatenate([tets[:, list(f)] for f in TET_FACES])
    keys = _keys(faces, n)
    _, first, count = np.unique(keys, return_index=True, return_counts=True)
    skin_rows = np.sort(first[count == 1])
    skin, skin_keys = faces[skin_rows], keys[skin_rows]

    # CAD triangles of the mesh that lie in the patch: by node triple
    index = index or _Index(mesh)
    cad_rows = index.tris.around(nodes) if len(mesh.tris) else np.zeros(0, dtype=np.int64)
    cad_rows = cad_rows[(local[mesh.tris[cad_rows]] >= 0).all(axis=1)]
    skin_face = np.full(len(skin), INTERFACE, dtype=np.int64)
    if len(cad_rows):
        cad_keys = _keys(local[mesh.tris[cad_rows]], n)
        order = np.argsort(cad_keys, kind="stable")
        pos = np.searchsorted(cad_keys[order], skin_keys)
        pos[pos >= len(order)] = 0
        hit = cad_keys[order][pos] == skin_keys
        skin_face[hit] = mesh.tri_face[cad_rows[order[pos[hit]]]]
    locked = skin_face == INTERFACE
    if mesh.locked_faces:
        locked |= np.isin(skin_face, np.fromiter(mesh.locked_faces, dtype=np.int64))

    # CAD curve edges on the patch skin
    edges = np.zeros((0, 2), dtype=np.int64)
    edge_curve = np.zeros(0, dtype=np.int64)
    if len(mesh.edges):
        rows = index.edges.around(nodes)
        rows = rows[(local[mesh.edges[rows]] >= 0).all(axis=1)]
        if len(rows):
            cand = local[mesh.edges[rows]]
            skin_edges = np.unique(_keys(np.concatenate([skin[:, [0, 1]], skin[:, [1, 2]], skin[:, [2, 0]]]), n))
            on_skin = np.isin(_keys(cand, n), skin_edges)
            edges, edge_curve = cand[on_skin], mesh.edge_curve[rows[on_skin]]
    corners = local[mesh.corners[local[mesh.corners] >= 0]] if len(mesh.corners) else np.zeros(0, dtype=np.int64)
    corners = np.intersect1d(corners, np.unique(skin))

    if seeds is None:
        seed_pos = np.arange(len(elements), dtype=np.int64)
    else:
        seed_pos = np.nonzero(np.isin(elements, np.asarray(seeds, dtype=np.int64)))[0]
    return Patch(body=int(bodies[0]), elements=elements, seeds=seed_pos, nodes=nodes, xyz=mesh.xyz[nodes].copy(), tets=tets,
                 skin=skin, skin_face=skin_face, skin_locked=locked, edges=edges, edge_curve=edge_curve, corners=corners)


def patches(mesh: TetMesh, seeds: np.ndarray, rings: int = RINGS) -> list[Patch]:
    """One patch per body and per connected group of the seed elements with their rings, in ascending order of the
    first element. Two failing elements whose rings touch share a patch."""
    seeds = np.unique(np.asarray(seeds, dtype=np.int64))
    if len(seeds) == 0:
        return []
    adj = _Adjacency(mesh.tets, len(mesh.xyz))
    index = _Index(mesh)
    out: list[Patch] = []
    for body in np.unique(mesh.tet_body[seeds]):
        own = seeds[mesh.tet_body[seeds] == body]
        selected = grow(mesh, own, rings, adj)
        label = _components(mesh.tets[selected])
        for value in np.unique(label):
            part = selected[label == value]
            out.append(extract(mesh, part, seeds=own, index=index))
    out.sort(key=lambda p: int(p.elements[0]))
    return out


def put_back(mesh: TetMesh, patch: Patch, xyz: np.ndarray | None = None, tets: np.ndarray | None = None,
             origin: np.ndarray | None = None) -> TetMesh:
    """The mesh with the patch's elements replaced by `tets` on the nodes `xyz` (both in a numbering of the operator's
    own; default: the patch as it is).

    origin[i] is the patch node that result node i is (-1 for a new node): such a node keeps its mesh node and its
    coordinates, so everything an operator was required to leave alone stays bit for bit. Default: the result uses the
    patch's own numbering, with any further nodes new. New nodes are appended to the mesh; the first elements take the
    places of the patch's elements in order, further ones are appended, and places left over are removed. A patch put
    back unchanged gives the same arrays bit for bit.

    Only nodes and tetrahedra are rewritten here. The boundary triangles and curve edges of the result are the
    operator's to hand over (PR-C2 writes them into the model with their CAD faces)."""
    xyz = patch.xyz if xyz is None else np.asarray(xyz, dtype=np.float64)
    tets = patch.tets if tets is None else np.asarray(tets, dtype=np.int64)
    if origin is None:
        origin = np.full(len(xyz), -1, dtype=np.int64)
        origin[: len(patch.nodes)] = np.arange(min(len(patch.nodes), len(xyz)))
    origin = np.asarray(origin, dtype=np.int64)
    if len(origin) != len(xyz):
        raise ValueError("origin needs one entry per result node")
    kept = origin >= 0
    if len(np.unique(origin[kept])) != int(kept.sum()):
        raise ValueError("two result nodes claim the same patch node")
    used = np.zeros(len(xyz), dtype=bool)
    used[tets.ravel()] = True
    new = np.nonzero(~kept & used)[0]
    to_mesh = np.full(len(xyz), -1, dtype=np.int64)
    to_mesh[kept] = patch.nodes[origin[kept]]
    to_mesh[new] = len(mesh.xyz) + np.arange(len(new))
    out_xyz = np.concatenate([mesh.xyz, xyz[new]]) if len(new) else mesh.xyz.copy()
    new_tets = to_mesh[tets]
    if (new_tets < 0).any():
        raise ValueError("a result element uses a node that is neither a patch node nor a new one")

    m, k = len(patch.elements), len(new_tets)
    out_tets = mesh.tets.copy()
    out_body = mesh.tet_body.copy()
    out_tets[patch.elements[: min(m, k)]] = new_tets[: min(m, k)]
    if k > m:
        out_tets = np.concatenate([out_tets, new_tets[m:]])
        out_body = np.concatenate([out_body, np.full(k - m, patch.body, dtype=out_body.dtype)])
    elif k < m:
        keep = np.ones(len(out_tets), dtype=bool)
        keep[patch.elements[k:]] = False
        out_tets, out_body = out_tets[keep], out_body[keep]
    return replace(mesh, xyz=out_xyz, tets=out_tets, tet_body=out_body)


# ---- causes -----------------------------------------------------------------------------------------------------------
def causes(mesh: TetMesh, elements: np.ndarray, short_edge_ratio: float = SHORT_EDGE_RATIO) -> list[str]:
    """Why each of the given (failing, straight-sided) elements fails: one of CAUSES per element, in the given order."""
    elements = np.asarray(elements, dtype=np.int64)
    if len(elements) == 0:
        return []
    tets = mesh.tets[elements]
    on_boundary = mesh.boundary_nodes()[tets]                      # (k, 4)
    n_boundary = on_boundary.sum(axis=1)
    lengths = tet_edge_lengths(mesh.xyz, tets)                     # (k, 6)
    short = lengths < short_edge_ratio * lengths.max(axis=1, keepdims=True)
    both = np.stack([on_boundary[:, a] & on_boundary[:, b] for a, b in TET_EDGES], axis=1)
    short_boundary = (short & both).any(axis=1)

    # CAD faces at the nodes of the elements with all four nodes on the boundary (few: a dictionary will do)
    faces_at: dict[int, set[int]] = {}
    four = np.nonzero((n_boundary == 4) & ~short_boundary)[0]
    if len(four):
        wanted = np.zeros(len(mesh.xyz), dtype=bool)
        wanted[tets[four].ravel()] = True
        rows = np.nonzero(wanted[mesh.tris].any(axis=1))[0]
        for tri, face in zip(mesh.tris[rows].tolist(), mesh.tri_face[rows].tolist()):
            for node in tri:
                if wanted[node]:
                    faces_at.setdefault(node, set()).add(face)

    out = []
    for i in range(len(elements)):
        if short_boundary[i]:
            out.append("short_boundary_edge" if n_boundary[i] == 4 else "short_boundary_edge_apex_inside")
        elif n_boundary[i] >= 3 and _node_on_edge(mesh.xyz[tets[i][on_boundary[i]]]):
            out.append("overlapping_boundary_edges")
        elif n_boundary[i] <= 2:
            out.append("interior")
        elif n_boundary[i] == 4:
            sets = [faces_at.get(int(node), set()) for node in tets[i]]
            spread = len(set.union(*sets)) >= 3 and not set.intersection(*sets)
            out.append("boundary_feature" if spread else "other")
        else:
            out.append("other")
    return out


def _node_on_edge(p: np.ndarray, ratio: float = ON_EDGE_RATIO) -> bool:
    """True when one of the points lies on the edge between two others (within ratio x the edge, foot inside it)."""
    k = len(p)
    for b in range(k):
        for a in range(k):
            for c in range(a + 1, k):
                if a == b or c == b:
                    continue
                ac = p[c] - p[a]
                length2 = float(ac @ ac)
                if length2 <= 0:
                    continue
                s = float((p[b] - p[a]) @ ac) / length2
                if 0.0 < s < 1.0 and float(np.linalg.norm(p[a] + s * ac - p[b])) <= ratio * length2 ** 0.5:
                    return True
    return False


def count_causes(names: list[str]) -> dict[str, int]:
    """{cause: count} with every cause of CAUSES present."""
    return {c: sum(1 for n in names if n == c) for c in CAUSES}

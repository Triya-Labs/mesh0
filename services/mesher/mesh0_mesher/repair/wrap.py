"""Watertight wrap by level set (Wave C PR-C4): a closed, manifold tetrahedral body from triangles that do not close.

The source is a triangle soup with a label per triangle (the face it came from): an STL with holes, flipped or doubled
triangles, or the tessellation of every face of a B-Rep whose volume mesh fails because its faces cross or overlap.
Nothing here needs the source to be closed, oriented or free of self-intersections:

1. `WindingTree`: the generalised winding number of the soup (Jacobson et al. 2013). It is 1 inside and 0 outside a
   clean closed surface and varies smoothly through a hole, so "inside" is where it is above one half. The tree is
   exact: a cluster of triangles is replaced, for a point outside the cluster's box, by the cone over the cluster's
   boundary edges, which subtends the same solid angle (the two differ by a closed surface the point is outside of).
2. `Nearest`: the distance to the nearest source triangle and that triangle's label, exact for the triangles a
   k-d tree of surface samples proposes.
3. `kuhn_grid`: a background mesh of the padded bounding box (six tetrahedra per cell). Its nodes carry the signed
   distance: negative where the winding number says inside.
4. MMG3D discretises the zero level set of that field and remeshes to the job's sizes (`mmg.levelset`, a child
   process under a time budget). The tetrahedra on the negative side are the wrapped body.
5. Skin nodes are pulled onto the source surface where it is near (guarded: no tetrahedron may get worse than the
   fail line), every skin triangle takes the label of the nearest source triangle, and the report measures what the
   wrap did: volume, largest and mean distance of the skin from the source, quality, components.

What a wrap cannot keep: sharp edges come out rounded at about the element size, and a wall thinner than about two
elements is not resolved (`thin_walls` names such walls before the wrap runs). The wrap is a fallback the user asks
for, never a silent step: the caller reports `Result.report` with every job.

Plain arrays in and out. numpy only at import time; scipy (k-d tree, connected components) is imported inside the
functions that need it, so importing this module costs nothing in the web process.
"""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from . import metrics

WRAP_API = 1
INSIDE = 0.5                    # the winding number above which a point is inside
LEAF_TRIANGLES = 48             # triangles of a tree leaf
PAIRS_PER_CHUNK = 400_000       # point x triangle pairs evaluated at once (memory of the solid-angle kernel)
BACKGROUND_PER_SIZE = 1.0       # background cells per surface element size (the wrap resolves features of that size)
MAX_BACKGROUND_NODES = 400_000  # above it the background is coarsened and the report says so
BAND = 2.5                      # the exact winding number is taken within this many background cells of the surface
GRID_OFFSET = (0.377, 0.241, 0.619)   # the grid starts off the box by these shares of a cell: no node plane on a flat face
THIN_DEPTHS = 6                 # probe depths of the thin-wall check: the limit / 2, / 4, ... / 64
THIN_ELEMENTS = 2.0             # a wall under this many element sizes is named by thin_walls
SNAP_CELLS = 1.0                # skin nodes within this many background cells of the source are pulled onto it
MIN_SICN_AFTER_SNAP = 0.15      # a pull that takes a tetrahedron below this is not made
NEAR_NODE = 0.2                 # a grid node closer to the surface than this share of a cell is moved off it (level set only)
SMALL_COMPONENT = 1e-4          # a component under this share of the wrapped volume is dropped and reported


# ---- source triangles ---------------------------------------------------------------------------------------------------
def weld(xyz: np.ndarray, tris: np.ndarray, labels: np.ndarray | None = None, rtol: float = 1e-9
         ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Merge nodes closer than rtol of the bounding-box diagonal and drop triangles without area. Returns the nodes,
    the triangles (rows of the nodes) and their labels (zeros when none were given)."""
    xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
    tris = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    labels = np.zeros(len(tris), dtype=np.int64) if labels is None else np.asarray(labels, dtype=np.int64)
    if len(tris) == 0:
        return xyz[:0], tris, labels[:0]
    used = np.unique(tris)
    diag = float(np.linalg.norm(xyz[used].max(axis=0) - xyz[used].min(axis=0))) or 1.0
    key = np.round((xyz[used] - xyz[used].min(axis=0)) / (rtol * diag)).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    remap = np.full(len(xyz), -1, dtype=np.int64)
    remap[used] = inverse.reshape(-1)
    out_xyz = xyz[used][first]
    t = remap[tris]
    a, b, c = out_xyz[t[:, 0]], out_xyz[t[:, 1]], out_xyz[t[:, 2]]
    area2 = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    keep = (t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2]) & (area2 > 0)
    return out_xyz, t[keep], labels[keep]


def soup_stats(xyz: np.ndarray, tris: np.ndarray) -> dict[str, Any]:
    """What is wrong with a welded soup: edges used once (holes), more than twice (non-manifold) or twice in the same
    direction (flipped neighbours), and its signed volume (exact only for a closed, consistently oriented soup)."""
    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    sign = np.where(e[:, 0] < e[:, 1], 1, -1)
    key = np.sort(e, axis=1)
    _, inverse, count = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    net = np.bincount(inverse.reshape(-1), weights=sign, minlength=len(count))
    ref = xyz.mean(axis=0) if len(xyz) else np.zeros(3)
    a, b, c = (xyz[tris[:, k]] - ref for k in range(3))
    volume = float(np.einsum("ij,ij->", np.cross(a, b), c) / 6.0)
    area = float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2.0)
    open_edges, nonmanifold = int((count == 1).sum()), int((count > 2).sum())
    flipped = int(((count == 2) & (net != 0)).sum())
    return {"triangles": int(len(tris)), "open_edges": open_edges, "nonmanifold_edges": nonmanifold, "flipped_edges": flipped,
            "closed": open_edges == 0 and nonmanifold == 0 and flipped == 0, "signed_volume": volume, "area": area}


ENCLOSED_SAMPLES = 32           # nodes of an inward-facing component asked whether the other components enclose it


def orient(xyz: np.ndarray, tris: np.ndarray, labels: np.ndarray) -> tuple[np.ndarray, np.ndarray, dict[str, int]]:
    """Make a welded soup face one way, as far as its own connectivity says how. The winding number reads a triangle
    that faces the wrong way as a hole twice over, so this runs before it:
      1. a triangle given twice (a doubled patch) is kept once;
      2. across an edge used by exactly two triangles the two must run in opposite directions: patches that disagree
         with the largest patch of their component are turned;
      3. a component whose signed volume is negative faces inwards and is turned, unless the other components enclose
         it (then it is the wall of a cavity and stays).
    Returns the triangles, their labels and what was done. Holes, loose patches and edges used three times or more
    are left as they are: the winding number deals with those."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import breadth_first_order, connected_components

    info = {"duplicates_dropped": 0, "triangles_turned": 0, "components": 0, "components_turned": 0}
    _, first = np.unique(np.sort(tris, axis=1), axis=0, return_index=True)
    first.sort()
    info["duplicates_dropped"] = int(len(tris) - len(first))
    tris, labels = tris[first].copy(), labels[first]
    n = len(tris)
    if n == 0:
        return tris, labels, info
    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    owner = np.tile(np.arange(n), 3)
    forward = e[:, 0] < e[:, 1]
    _, inverse, count = np.unique(np.sort(e, axis=1), axis=0, return_inverse=True, return_counts=True)
    inverse = inverse.reshape(-1)
    order = np.argsort(inverse, kind="stable")
    pairs = order[count[inverse[order]] == 2].reshape(-1, 2)      # the two uses of every edge used twice
    a, b = owner[pairs[:, 0]], owner[pairs[:, 1]]
    agree = forward[pairs[:, 0]] != forward[pairs[:, 1]]
    n_patch, patch = connected_components(coo_matrix((np.ones(int(agree.sum())), (a[agree], b[agree])), shape=(n, n)), directed=False)
    p0, p1, p2 = xyz[tris[:, 0]], xyz[tris[:, 1]], xyz[tris[:, 2]]
    area = np.linalg.norm(np.cross(p1 - p0, p2 - p0), axis=1) / 2.0
    patch_area = np.bincount(patch, weights=area, minlength=n_patch)
    pa, pb = patch[a[~agree]], patch[b[~agree]]
    differ = pa != pb
    link = coo_matrix((np.ones(int(differ.sum())), (pa[differ], pb[differ])), shape=(n_patch, n_patch)).tocsr()
    n_comp, comp_of_patch = connected_components(link, directed=False)
    turn_patch = np.zeros(n_patch, dtype=bool)
    if n_comp < n_patch:
        by_comp = np.argsort(comp_of_patch, kind="stable")
        starts = np.searchsorted(comp_of_patch[by_comp], np.arange(n_comp + 1))
        for c in np.nonzero(np.diff(starts) > 1)[0]:
            members = by_comp[starts[c]:starts[c + 1]]
            seed = int(members[np.argmax(patch_area[members])])
            walk, before = breadth_first_order(link, seed, directed=False, return_predecessors=True)
            for node in walk[1:]:
                turn_patch[node] = not turn_patch[before[node]]
    turn = turn_patch[patch]
    tris[turn] = tris[turn][:, [0, 2, 1]]
    turned = int(turn.sum())
    comp = comp_of_patch[patch]
    info["components"] = int(n_comp)
    # 3. components that face inwards
    centroid = (xyz[tris[:, 0]] + xyz[tris[:, 1]] + xyz[tris[:, 2]]) / 3.0
    centre = np.stack([np.bincount(comp, weights=centroid[:, k] * area, minlength=n_comp) for k in range(3)], axis=1) \
        / np.maximum(np.bincount(comp, weights=area, minlength=n_comp), 1e-300)[:, None]
    q0, q1, q2 = (xyz[tris[:, k]] - centre[comp] for k in range(3))
    volume = np.bincount(comp, weights=np.einsum("ij,ij->i", np.cross(q0, q1), q2) / 6.0, minlength=n_comp)
    rng = np.random.default_rng(0)
    for c in sorted(np.nonzero(volume < 0)[0], key=lambda k: volume[k])[:200]:
        mine = comp == c
        if n_comp > 1:
            nodes = np.unique(tris[mine])
            pick = nodes if len(nodes) <= ENCLOSED_SAMPLES else rng.choice(nodes, ENCLOSED_SAMPLES, replace=False)
            if np.median(winding_exact(xyz[pick], xyz, tris[~mine])) > INSIDE:
                continue                      # inside the others: the wall of a cavity
        tris[mine] = tris[mine][:, [0, 2, 1]]
        turned += int(mine.sum())
        info["components_turned"] += 1
    info["triangles_turned"] = turned
    return tris, labels, info


# ---- winding number -----------------------------------------------------------------------------------------------------
def _solid_angle_sum(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray, weight: np.ndarray | None) -> np.ndarray:
    """Sum over the triangles (a, b, c) of the signed solid angle seen from each point of p, over 4 pi (van Oosterom
    and Strackee). weight: a multiplicity per triangle."""
    out = np.zeros(len(p))
    if len(p) == 0 or len(a) == 0:
        return out
    step = max(1, PAIRS_PER_CHUNK // len(a))
    for i in range(0, len(p), step):
        q = p[i:i + step, None, :]
        va, vb, vc = a[None] - q, b[None] - q, c[None] - q
        la, lb, lc = (np.sqrt(np.einsum("ijk,ijk->ij", v, v)) for v in (va, vb, vc))
        num = np.einsum("ijk,ijk->ij", va, np.cross(vb, vc))
        den = (la * lb * lc + np.einsum("ijk,ijk->ij", va, vb) * lc + np.einsum("ijk,ijk->ij", vb, vc) * la
               + np.einsum("ijk,ijk->ij", vc, va) * lb)
        ang = np.arctan2(num, den)
        out[i:i + step] = (ang @ weight if weight is not None else ang.sum(axis=1))
    return out / (2.0 * math.pi)


def winding_exact(points: np.ndarray, xyz: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """The generalised winding number by the plain sum over every triangle (the reference the tree is tested against)."""
    points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    return _solid_angle_sum(points, xyz[tris[:, 0]], xyz[tris[:, 1]], xyz[tris[:, 2]], None)


class WindingTree:
    """Generalised winding number of a welded triangle soup, exact, through a tree of triangle clusters.

    Every cluster keeps its box and a stand-in: the cone from the cluster's centre over its boundary edges (each with
    its net multiplicity), or the cluster's own triangles when those are fewer. For a point outside the box the
    stand-in subtends exactly the solid angle of the cluster; a point inside goes on to the two children, and at a
    leaf the triangles themselves are summed. A closed cluster has no boundary and costs nothing from outside."""

    def __init__(self, xyz: np.ndarray, tris: np.ndarray, leaf: int = LEAF_TRIANGLES):
        self.xyz = np.asarray(xyz, dtype=np.float64)
        self.tris = np.asarray(tris, dtype=np.int64)
        self.lo: list[np.ndarray] = []
        self.hi: list[np.ndarray] = []
        self.children: list[tuple[int, int]] = []
        self.proxy: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]] = []
        self.members: list[np.ndarray | None] = []
        self.stand_in_triangles = 0
        if len(self.tris):
            centroid = self.xyz[self.tris].mean(axis=1)
            self._build(np.arange(len(self.tris)), centroid, leaf)

    def _stand_in(self, ids: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None]:
        t = self.tris[ids]
        e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
        sign = np.where(e[:, 0] < e[:, 1], 1.0, -1.0)
        key = np.sort(e, axis=1)
        uniq, inverse = np.unique(key, axis=0, return_inverse=True)
        net = np.bincount(inverse.reshape(-1), weights=sign, minlength=len(uniq))
        open_ = net != 0
        if int(open_.sum()) >= len(ids):
            return self.xyz[t[:, 0]], self.xyz[t[:, 1]], self.xyz[t[:, 2]], None
        edges = uniq[open_]
        # the apex is inside the convex hull of the cluster, so the cone and the cluster close a surface inside the box
        apex = self.xyz[np.unique(t)].mean(axis=0)
        return np.broadcast_to(apex, (len(edges), 3)).copy(), self.xyz[edges[:, 0]], self.xyz[edges[:, 1]], net[open_]

    def _build(self, ids: np.ndarray, centroid: np.ndarray, leaf: int) -> int:
        node = len(self.lo)
        pts = self.xyz[self.tris[ids]].reshape(-1, 3)
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        self.lo.append(lo), self.hi.append(hi)
        self.children.append((-1, -1))
        self.members.append(None)
        stand = self._stand_in(ids)
        self.proxy.append(stand)
        self.stand_in_triangles += len(stand[0])
        if len(ids) <= leaf:
            self.members[node] = ids
            return node
        axis = int(np.argmax(hi - lo))
        order = np.argsort(centroid[ids, axis], kind="stable")
        half = len(ids) // 2
        left = self._build(ids[order[:half]], centroid, leaf)
        right = self._build(ids[order[half:]], centroid, leaf)
        self.children[node] = (left, right)
        return node

    def _evaluate(self, points: np.ndarray) -> np.ndarray:
        out = np.zeros(len(points))
        if not self.lo or len(points) == 0:
            return out
        stack: list[tuple[int, np.ndarray]] = [(0, np.arange(len(points)))]
        while stack:
            node, idx = stack.pop()
            p = points[idx]
            inside = ((p >= self.lo[node]) & (p <= self.hi[node])).all(axis=1)
            far = idx[~inside]
            if len(far):
                a, b, c, w = self.proxy[node]
                out[far] += _solid_angle_sum(points[far], a, b, c, w)
            near = idx[inside]
            if len(near) == 0:
                continue
            ids = self.members[node]
            if ids is not None:
                t = self.tris[ids]
                out[near] += _solid_angle_sum(points[near], self.xyz[t[:, 0]], self.xyz[t[:, 1]], self.xyz[t[:, 2]], None)
            else:
                stack.append((self.children[node][0], near))
                stack.append((self.children[node][1], near))
        return out

    def __call__(self, points: np.ndarray, threads: int = 1) -> np.ndarray:
        points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        if threads <= 1 or len(points) < 2000:
            return self._evaluate(points)
        # numpy releases the interpreter lock inside its array loops, so threads share the work
        parts = np.array_split(np.arange(len(points)), threads * 4)
        with ThreadPoolExecutor(max_workers=threads) as pool:
            done = list(pool.map(lambda ids: self._evaluate(points[ids]), parts))
        return np.concatenate(done)


# ---- nearest source triangle --------------------------------------------------------------------------------------------
def closest_on_triangles(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """The point of each triangle (a, b, c) nearest to p, row by row (Ericson, Real-Time Collision Detection 5.1.5)."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = np.einsum("ij,ij->i", ab, ap), np.einsum("ij,ij->i", ac, ap)
    bp = p - b
    d3, d4 = np.einsum("ij,ij->i", ab, bp), np.einsum("ij,ij->i", ac, bp)
    cp = p - c
    d5, d6 = np.einsum("ij,ij->i", ab, cp), np.einsum("ij,ij->i", ac, cp)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    with np.errstate(divide="ignore", invalid="ignore"):
        denom = va + vb + vc
        v = np.where(denom != 0, vb / denom, 0.0)
        w = np.where(denom != 0, vc / denom, 0.0)
        out = a + ab * v[:, None] + ac * w[:, None]                      # inside the face
        t = np.where(d1 - d3 != 0, d1 / (d1 - d3), 0.0)
        out = np.where(((vc <= 0) & (d1 >= 0) & (d3 <= 0))[:, None], a + ab * t[:, None], out)       # edge ab
        t = np.where(d2 - d6 != 0, d2 / (d2 - d6), 0.0)
        out = np.where(((vb <= 0) & (d2 >= 0) & (d6 <= 0))[:, None], a + ac * t[:, None], out)       # edge ac
        den = (d4 - d3) + (d5 - d6)
        t = np.where(den != 0, (d4 - d3) / den, 0.0)
        out = np.where(((va <= 0) & (d4 - d3 >= 0) & (d5 - d6 >= 0))[:, None], b + (c - b) * t[:, None], out)   # edge bc
    out = np.where(((d1 <= 0) & (d2 <= 0))[:, None], a, out)
    out = np.where(((d3 >= 0) & (d4 <= d3))[:, None], b, out)
    out = np.where(((d6 >= 0) & (d5 <= d6))[:, None], c, out)
    return out


class Nearest:
    """Nearest source triangle of a point: a k-d tree of points spread over the triangles (no farther apart than
    `spacing`) proposes `k` triangles, and the exact nearest point on each decides."""

    MAX_SAMPLES = 3_000_000

    def __init__(self, xyz: np.ndarray, tris: np.ndarray, spacing: float):
        from scipy.spatial import cKDTree

        self.xyz, self.tris = xyz, tris
        a, b, c = xyz[tris[:, 0]], xyz[tris[:, 1]], xyz[tris[:, 2]]
        longest = np.maximum(np.maximum(np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1)), np.linalg.norm(a - c, axis=1))
        while True:
            m = np.clip(np.ceil(longest / spacing), 1, 48).astype(np.int64)
            if int(((m + 1) * (m + 2) // 2).sum()) <= self.MAX_SAMPLES:
                break
            spacing *= 1.5
        self.spacing = float(spacing)
        pts, owner = [], []
        for k in np.unique(m):
            sel = np.nonzero(m == k)[0]
            i, j = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing="ij")
            ok = i + j <= k
            u, v = i[ok] / k, j[ok] / k
            p = (a[sel, None, :] * (1 - u - v)[None, :, None] + b[sel, None, :] * u[None, :, None] + c[sel, None, :] * v[None, :, None])
            pts.append(p.reshape(-1, 3))
            owner.append(np.repeat(sel, len(u)))
        self.samples = np.concatenate(pts) if pts else np.zeros((0, 3))
        self.owner = np.concatenate(owner) if owner else np.zeros(0, dtype=np.int64)
        self.tree = cKDTree(self.samples)

    def rough(self, points: np.ndarray) -> np.ndarray:
        """Distance to the nearest sample (never under the true distance, at most `spacing` over it)."""
        return self.tree.query(points, workers=-1)[0]

    def query(self, points: np.ndarray, k: int = 12) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(distance, triangle, nearest point on it) for every point."""
        points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        k = min(k, len(self.samples))
        if len(points) == 0 or k == 0:
            return np.zeros(0), np.zeros(0, dtype=np.int64), np.zeros((0, 3))
        _, idx = self.tree.query(points, k=k, workers=-1)
        cand = self.owner[idx.reshape(len(points), k)]
        t = self.tris[cand.reshape(-1)]
        p = np.repeat(points, k, axis=0)
        cp = closest_on_triangles(p, self.xyz[t[:, 0]], self.xyz[t[:, 1]], self.xyz[t[:, 2]])
        d = np.linalg.norm(cp - p, axis=1).reshape(len(points), k)
        best = np.argmin(d, axis=1)
        rows = np.arange(len(points))
        return d[rows, best], cand[rows, best], cp.reshape(len(points), k, 3)[rows, best]


# ---- background mesh ----------------------------------------------------------------------------------------------------
# the six tetrahedra of a cell along its main diagonal (Kuhn): the same in every cell, so neighbours match face to face
_KUHN = []
for _perm in ((0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)):
    _corner, _tet = [0, 0, 0], [(0, 0, 0)]
    for _axis in _perm:
        _corner[_axis] = 1
        _tet.append(tuple(_corner))
    _KUHN.append(_tet)


def kuhn_grid(lo: np.ndarray, hi: np.ndarray, spacing: float) -> tuple[np.ndarray, np.ndarray, tuple[int, int, int]]:
    """Nodes and positively oriented tetrahedra of a regular grid over the box, and its node counts per axis."""
    n = np.maximum(np.ceil((np.asarray(hi) - np.asarray(lo)) / spacing).astype(np.int64), 1) + 1
    ax = [lo[k] + spacing * np.arange(n[k]) for k in range(3)]
    gx, gy, gz = np.meshgrid(*ax, indexing="ij")
    xyz = np.stack([gx.ravel(), gy.ravel(), gz.ravel()], axis=1)
    i, j, k = np.meshgrid(np.arange(n[0] - 1), np.arange(n[1] - 1), np.arange(n[2] - 1), indexing="ij")
    i, j, k = i.ravel(), j.ravel(), k.ravel()

    def node(di: int, dj: int, dk: int) -> np.ndarray:
        return ((i + di) * n[1] + (j + dj)) * n[2] + (k + dk)

    tets = np.concatenate([np.stack([node(*corner) for corner in tet], axis=1) for tet in _KUHN])
    flip = metrics.tet_volume(xyz, tets) < 0
    tets[flip] = tets[flip][:, [0, 2, 1, 3]]
    return xyz, tets, (int(n[0]), int(n[1]), int(n[2]))


# ---- thin walls ---------------------------------------------------------------------------------------------------------
def thin_walls(xyz: np.ndarray, tris: np.ndarray, labels: np.ndarray, size: float, tree: WindingTree | None = None,
               nearest: Nearest | None = None, samples: int = 4000, threads: int = 1) -> list[dict[str, Any]]:
    """Walls of the source thinner than THIN_ELEMENTS element sizes, by label: [{"label", "thickness", "share"}]
    (thickness: the smallest found on that face; share: the part of the face's sampled area that is thin). A point of
    the surface is on a thin wall when, a little way in along its normal, another sheet of the surface that faces the
    other way is nearer than the point itself."""
    if len(tris) == 0 or size <= 0:
        return []
    tree = tree or WindingTree(xyz, tris)
    nearest = nearest or Nearest(xyz, tris, size / 2)
    a, b, c = xyz[tris[:, 0]], xyz[tris[:, 1]], xyz[tris[:, 2]]
    normal = np.cross(b - a, c - a)
    area = np.linalg.norm(normal, axis=1) / 2.0
    normal /= np.maximum(2.0 * area, 1e-300)[:, None]
    # samples spread by area, at least one per triangle of a small label; a fixed seed keeps the answer repeatable
    rng = np.random.default_rng(0)
    pick = rng.choice(len(tris), size=min(samples, max(len(tris), 1) * 4), p=area / area.sum())
    pick = np.unique(np.concatenate([pick, np.arange(len(tris))[:: max(1, len(tris) // samples)]]))
    r1, r2 = np.sqrt(rng.random(len(pick))), rng.random(len(pick))
    p = a[pick] * (1 - r1)[:, None] + b[pick] * (r1 * (1 - r2))[:, None] + c[pick] * (r1 * r2)[:, None]
    limit = THIN_ELEMENTS * size
    thickness = np.full(len(pick), np.inf)
    for depth in (limit / 2 ** k for k in range(1, THIN_DEPTHS + 1)):     # a probe finds walls from half its depth up
        for side in (-1.0, 1.0):                                 # both sides: a soup's normals may point either way
            todo = np.nonzero(~np.isfinite(thickness))[0]        # a point found thin by a deeper probe is done
            if not len(todo):
                break
            n_todo = normal[pick[todo]]
            q = p[todo] + side * depth * n_todo
            d, tri, cp = nearest.query(q)
            facing = np.abs(np.einsum("ij,ij->i", normal[tri], n_todo)) > 0.5
            other = np.linalg.norm(cp - p[todo], axis=1) > 0.5 * depth
            hit = (d < 0.9 * depth) & facing & other
            if not hit.any():
                continue
            inside = np.zeros(len(todo), dtype=bool)
            inside[hit] = tree(q[hit], threads) > INSIDE
            beyond = np.einsum("ij,ij->i", cp - q, side * n_todo) > 0           # the other sheet lies farther along the probe
            found = np.where(beyond, depth + d, depth - d)
            # past the other sheet (not `beyond`) the probe is outside again: then the wall was crossed
            thin = hit & (inside | ~beyond)
            thickness[todo[thin]] = np.maximum(found[thin], 0.0)
    rows = []
    for lab in np.unique(labels[pick][np.isfinite(thickness)]):
        of = labels[pick] == lab
        thin = of & np.isfinite(thickness)
        share = float(area[pick][thin].sum() / max(area[pick][of].sum(), 1e-300))
        rows.append({"label": int(lab), "thickness": float(thickness[thin].min()), "share": round(share, 4)})
    return sorted(rows, key=lambda r: r["thickness"])


# ---- the wrap -----------------------------------------------------------------------------------------------------------
@dataclass
class Result:
    xyz: np.ndarray                 # (n, 3) nodes of the wrapped body
    tets: np.ndarray                # (m, 4) positively oriented tetrahedra
    body: np.ndarray                # (m,) connected component of each tetrahedron, from 0 (largest first)
    skin: np.ndarray                # (s, 3) boundary triangles, seen from outside
    skin_tet: np.ndarray            # (s,) the tetrahedron behind each boundary triangle
    skin_label: np.ndarray          # (s,) label of the nearest source triangle
    report: dict[str, Any] = field(default_factory=dict)
    nearest: Nearest | None = None  # the source, for later questions about it (mid-side nodes of quadratic elements)


class WrapError(RuntimeError):
    """The wrap could not be made; the message says why and what to change."""


def tet_skin(tets: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Boundary triangles of a tetrahedral mesh (faces used once), seen from outside, and the tetrahedron of each."""
    faces = np.concatenate([tets[:, list(f)] for f in metrics.TET_FACES])
    owner = np.tile(np.arange(len(tets)), 4)
    key = np.sort(faces, axis=1)
    _, first, count = np.unique(key, axis=0, return_index=True, return_counts=True)
    once = first[count == 1]
    return faces[once], owner[once]


def components(tets: np.ndarray, n_nodes: int) -> np.ndarray:
    """Component of every tetrahedron across shared faces, numbered from 0."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    faces = np.concatenate([tets[:, list(f)] for f in metrics.TET_FACES])
    owner = np.tile(np.arange(len(tets)), 4)
    key = np.sort(faces, axis=1)
    order = np.lexsort((key[:, 2], key[:, 1], key[:, 0]))
    key, owner = key[order], owner[order]
    same = (key[1:] == key[:-1]).all(axis=1)
    a, b = owner[:-1][same], owner[1:][same]
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(tets), len(tets)))
    return connected_components(graph, directed=False)[1]


def manifold_edges(skin: np.ndarray) -> int:
    """Edges of the skin that are not used by exactly two triangles (0 for a closed, manifold skin)."""
    e = np.sort(np.concatenate([skin[:, [0, 1]], skin[:, [1, 2]], skin[:, [2, 0]]]), axis=1)
    _, count = np.unique(e, axis=0, return_counts=True)
    return int((count != 2).sum())


def signed_distance(points: np.ndarray, tree: WindingTree, nearest: Nearest, band: float, coarse: tuple[int, int, int] | None,
                    threads: int = 1) -> tuple[np.ndarray, np.ndarray, int, np.ndarray]:
    """Signed distance of the points to the soup (negative inside) and their winding numbers. coarse: the points are
    the nodes of a grid with these counts per axis; then the exact winding number is taken at every second node per
    axis, and at the others only within `band` of the surface or where the coarse values around them disagree (the
    rest takes the value of its coarse neighbour: away from the surface the winding number varies slowly). Returns
    (signed distance, winding number, exact evaluations, nearest surface point: NaN outside the band)."""
    d = nearest.rough(points)
    close = d < band + nearest.spacing
    foot = np.full((len(points), 3), np.nan)
    if close.any():
        d[close], _, foot[close] = nearest.query(points[close])
    w = np.empty(len(points))
    if coarse is None or min(coarse) < 5:
        w[:] = tree(points, threads)
        return np.where(w > INSIDE, -d, d), w, len(points), foot
    nx, ny, nz = coarse
    grid = np.arange(len(points)).reshape(nx, ny, nz)
    even = np.zeros((nx, ny, nz), dtype=bool)
    even[::2, ::2, ::2] = True
    w3 = np.full((nx, ny, nz), np.nan)
    w3[even] = tree(points[grid[even]], threads)
    # every node takes the value of the coarse node below it; a block of coarse nodes that disagrees is evaluated
    ci, cj, ck = (np.minimum(np.arange(n) // 2 * 2, (n - 1) // 2 * 2) for n in (nx, ny, nz))
    base = w3[np.ix_(ci, cj, ck)]
    cw = w3[::2, ::2, ::2]
    lo, hi = cw.copy(), cw.copy()
    for axis in range(3):                                         # min / max over the 3 x 3 x 3 coarse neighbourhood
        for shift in (1, -1):
            rolled_lo, rolled_hi = np.roll(lo, shift, axis), np.roll(hi, shift, axis)
            edge = [slice(None)] * 3
            edge[axis] = 0 if shift == 1 else -1
            rolled_lo[tuple(edge)], rolled_hi[tuple(edge)] = lo[tuple(edge)], hi[tuple(edge)]
            lo, hi = np.minimum(lo, rolled_lo), np.maximum(hi, rolled_hi)
    mixed_c = (lo < 0.75) & (hi > 0.25)
    mixed = mixed_c[np.ix_(ci // 2, cj // 2, ck // 2)]
    need = (~even) & (mixed | close.reshape(nx, ny, nz))
    w3[need] = tree(points[grid[need]], threads)
    w3 = np.where(np.isnan(w3), base, w3)
    w[:] = w3.reshape(-1)
    return np.where(w > INSIDE, -d, d), w, int(even.sum() + need.sum()), foot


def cover(winding: np.ndarray) -> dict[str, Any]:
    """How the source covers space, from the winding numbers at the nodes of the background grid: nodes inside (above
    INSIDE), nodes covered twice or more (bodies that overlap, faces that cross), nodes inside out (-1 or less),
    "depth" (the most covers of one node) and "signed_ratio": the sum of the whole winding numbers over the count of
    inside nodes. The signed volume of the source (what a CAD kernel or the triangles' own sum gives) counts space
    once per cover and inside-out space as negative; the wrap counts what is inside once. The ratio estimates signed
    volume / inside volume, 1 for bodies that do not overlap; on a coarse grid it is rough (several percent)."""
    k = np.rint(winding)
    inside = int((winding > INSIDE).sum())
    return {"inside_nodes": inside, "twice_nodes": int((k >= 2).sum()), "inside_out_nodes": int((k <= -1).sum()),
            "depth": int(k.max()) if len(k) else 0, "signed_ratio": float(k.sum() / inside) if inside else None}


def snap_to_source(xyz: np.ndarray, tets: np.ndarray, skin: np.ndarray, nearest: Nearest, reach: float, rounds: int = 3,
                   floor: float = MIN_SICN_AFTER_SNAP) -> dict[str, Any]:
    """Pull skin nodes onto the source surface where it is within `reach` (in place). A pull is made only when no
    tetrahedron at the node ends below `floor` or below what it was (whichever is lower) and none turns over; a
    refused pull is tried again at half the way. Returns counts and the largest pull."""
    nodes = np.unique(skin)
    target = nearest.query(xyz[nodes])[2]
    gap = np.linalg.norm(target - xyz[nodes], axis=1)
    todo = gap <= reach
    start = xyz[nodes].copy()
    before = metrics.tet_sicn(xyz, tets)
    limit = np.minimum(before, floor)
    # tetrahedra at each skin node
    is_skin = np.zeros(len(xyz), dtype=bool)
    is_skin[nodes] = True
    touching = np.nonzero(is_skin[tets].any(axis=1))[0]
    slot = np.full(len(xyz), -1, dtype=np.int64)
    slot[nodes] = np.arange(len(nodes))
    moved = np.zeros(len(nodes), dtype=bool)
    fraction = np.ones(len(nodes))
    for _ in range(rounds):
        want = todo & ~moved
        if not want.any():
            break
        trial = xyz.copy()
        trial[nodes[want]] = start[want] + (target[want] - start[want]) * fraction[want, None]
        after = metrics.tet_sicn(trial, tets[touching])
        bad_tet = after < limit[touching]
        bad = np.zeros(len(nodes), dtype=bool)
        hit = slot[tets[touching][bad_tet]].reshape(-1)
        bad[hit[hit >= 0]] = True
        ok = want & ~bad
        # a node may only move when every node sharing a tetrahedron with it that also moves is fine: moving the
        # accepted ones alone can only differ from the trial where a refused neighbour stays, so check once more
        xyz[nodes[ok]] = trial[nodes[ok]]
        again = metrics.tet_sicn(xyz, tets[touching]) < limit[touching]
        if again.any():
            back = np.zeros(len(nodes), dtype=bool)
            hit = slot[tets[touching][again]].reshape(-1)
            back[hit[hit >= 0]] = True
            back &= ok
            xyz[nodes[back]] = start[back]
            ok &= ~back
        moved |= ok
        fraction[want & ~ok] *= 0.5
    pull = np.linalg.norm(xyz[nodes] - start, axis=1)
    return {"skin_nodes": int(len(nodes)), "moved": int((pull > 0).sum()), "within_reach": int(todo.sum()),
            "largest_move": float(pull.max()) if len(pull) else 0.0}


# degree-5 rule on the unit triangle (Radon): points (xi, eta) and weights summing to one half
_R1, _R2 = (6.0 - math.sqrt(15.0)) / 21.0, (6.0 + math.sqrt(15.0)) / 21.0
_W1, _W2 = (155.0 - math.sqrt(15.0)) / 2400.0, (155.0 + math.sqrt(15.0)) / 2400.0
_TRI_RULE = np.array([[1 / 3, 1 / 3, 9 / 80], [_R1, _R1, _W1], [1 - 2 * _R1, _R1, _W1], [_R1, 1 - 2 * _R1, _W1],
                      [_R2, _R2, _W2], [1 - 2 * _R2, _R2, _W2], [_R2, 1 - 2 * _R2, _W2]])


def quadratic_skin_volume(xyz: np.ndarray, tri6: np.ndarray) -> float:
    """Volume enclosed by a closed skin of 6-node triangles seen from outside (corners, then the mid-side nodes of
    edges 0-1, 1-2, 2-0), with curved edges taken as they are: the divergence theorem, integrated exactly."""
    p = xyz[tri6]                                               # (t, 6, 3)
    total = 0.0
    for xi, eta, weight in _TRI_RULE:
        zeta = 1.0 - xi - eta
        shape = np.array([zeta * (2 * zeta - 1), xi * (2 * xi - 1), eta * (2 * eta - 1), 4 * zeta * xi, 4 * xi * eta, 4 * eta * zeta])
        d_xi = np.array([1 - 4 * zeta, 4 * xi - 1, 0.0, 4 * (zeta - xi), 4 * eta, -4 * eta])
        d_eta = np.array([1 - 4 * zeta, 0.0, 4 * eta - 1, -4 * xi, 4 * xi, 4 * (zeta - eta)])
        x = np.einsum("n,tnk->tk", shape, p)
        normal = np.cross(np.einsum("n,tnk->tk", d_xi, p), np.einsum("n,tnk->tk", d_eta, p))
        total += weight * float(np.einsum("ij,ij->", x, normal))
    return total / 3.0


# where the distance of a skin triangle from the source is measured, besides its nodes: (xi, eta) inside it
_PROBES = ((1 / 3, 1 / 3), (0.6, 0.2), (0.2, 0.6), (0.2, 0.2), (0.5, 0.25), (0.25, 0.5), (0.25, 0.25))


def skin_distance(xyz: np.ndarray, tri: np.ndarray, nearest: Nearest, diag: float) -> dict[str, float]:
    """Distance of a skin from the source, measured at its nodes and at seven points inside every triangle (on the
    curved triangle when tri has six nodes): {"max", "mean", "max_over_diagonal"}."""
    p = xyz[tri]
    pts = [xyz[np.unique(tri)]]
    for xi, eta in _PROBES:
        zeta = 1.0 - xi - eta
        shape = (np.array([zeta, xi, eta]) if tri.shape[1] == 3 else
                 np.array([zeta * (2 * zeta - 1), xi * (2 * xi - 1), eta * (2 * eta - 1), 4 * zeta * xi, 4 * xi * eta, 4 * eta * zeta]))
        pts.append(np.einsum("n,tnk->tk", shape, p))
    dist = nearest.query(np.concatenate(pts))[0]
    return {"max": float(dist.max()), "mean": float(dist.mean()), "max_over_diagonal": float(dist.max() / diag) if diag else 0.0}


def background_spacing(lo: np.ndarray, hi: np.ndarray, size: float, per_size: float = BACKGROUND_PER_SIZE,
                       max_nodes: int = MAX_BACKGROUND_NODES) -> tuple[float, bool]:
    """Cell size of the background grid for a surface element size, and whether the node limit made it coarser."""
    spacing = size / per_size
    box = np.asarray(hi, dtype=np.float64) - np.asarray(lo, dtype=np.float64)
    nodes = float(np.prod(box / spacing + 5.0))
    if nodes <= max_nodes:
        return spacing, False
    while float(np.prod(box / spacing + 5.0)) > max_nodes:
        spacing *= 1.05
    return spacing, True


def wrap(xyz: np.ndarray, tris: np.ndarray, labels: np.ndarray | None, size: float, min_size: float | None = None,
         growth: float = 1.3, budget_s: float = 120.0, threads: int = 1, scratch: str | None = None,
         log: Callable[[str], None] | None = None, levelset: Callable[..., Any] | None = None,
         max_elements: int | None = None, on_thin: Callable[[list[dict[str, Any]]], None] | None = None) -> Result:
    """Wrap a labelled triangle soup into a closed tetrahedral body with elements of about `size`.

    min_size: smallest element (default size / 8). growth: size ratio of neighbouring elements. budget_s: time MMG
    may take (a child process; an overrun raises WrapError). levelset: the function that runs MMG (default
    `mmg.levelset`; tests replace it). max_elements: raise WrapError when the wrap has more tetrahedra. on_thin: called
    with the thin walls found (`thin_walls`, also in the report) before MMG runs, so the caller can name them first."""
    from . import mmg

    say = log or (lambda text: None)
    t0 = time.monotonic()
    seconds: dict[str, float] = {}
    xyz, tris, labels = weld(xyz, tris, labels)
    if len(tris) == 0:
        raise WrapError("There are no triangles to wrap.")
    source = soup_stats(xyz, tris)           # the soup as given: what is wrong with it
    tris, labels, fixed = orient(xyz, tris, labels)
    source.update(fixed)
    after = soup_stats(xyz, tris) if fixed["duplicates_dropped"] or fixed["triangles_turned"] else source
    source["oriented_volume"], source["oriented_closed"] = after["signed_volume"], after["closed"]
    if fixed["duplicates_dropped"] or fixed["triangles_turned"]:
        say(f"Wrap source: {fixed['duplicates_dropped']:,} doubled triangles left out, {fixed['triangles_turned']:,} triangles turned to face "
            f"the way of their neighbours ({fixed['components_turned']} whole piece{'' if fixed['components_turned'] == 1 else 's'} faced inwards)")
    lo, hi = xyz.min(axis=0), xyz.max(axis=0)
    diag = float(np.linalg.norm(hi - lo))
    size = float(size)
    min_size = float(min_size) if min_size else size / 8.0
    spacing, coarsened = background_spacing(lo, hi, size)
    tree = WindingTree(xyz, tris)
    nearest = Nearest(xyz, tris, spacing / 2.0)
    seconds["tree"] = round(time.monotonic() - t0, 3)
    t1 = time.monotonic()
    thin = thin_walls(xyz, tris, labels, size, tree, nearest, threads=threads)
    seconds["thin_walls"] = round(time.monotonic() - t1, 3)
    if on_thin is not None:
        on_thin(thin)

    # background grid and the signed distance at its nodes
    t1 = time.monotonic()
    gx, gt, shape = kuhn_grid(lo - (2.0 + np.array(GRID_OFFSET)) * spacing, hi + 2.0 * spacing, spacing)
    phi, wn, evaluated, _ = signed_distance(gx, tree, nearest, BAND * spacing, shape, threads)
    source["cover"] = cover(wn)
    # The level set is cut only where inside meets outside: on the edges of tetrahedra with nodes on both sides.
    # Every other node is kept clear of 0: a sheet with the same side on both faces of it (an inner wall of
    # overlapping bodies, a face turned inside out) must not read as a boundary.
    inside = phi < 0
    mixed = inside[gt].any(axis=1) & ~inside[gt].all(axis=1)
    at_boundary = np.zeros(len(gx), dtype=bool)
    at_boundary[gt[mixed]] = True
    clear = ~at_boundary & (np.abs(phi) < 0.5 * spacing)
    phi[clear] = np.where(inside[clear], -0.5, 0.5) * spacing
    # ... and a node almost on the surface is moved off it in the level set (not in space): MMG cuts an edge where
    # the level set is 0, and a cut next to a node leaves an edge a hundredth of an element long (the chess bishop
    # of the pilot: 3 failing tetrahedra, all on edges of 0.008 to 0.02 at an element size of 2.4). The skin nodes
    # are pulled back onto the source afterwards (snap_to_source), so the surface does not keep the shift.
    near = np.abs(phi) < NEAR_NODE * spacing
    phi[near] = np.where(inside[near], -NEAR_NODE, NEAR_NODE) * spacing
    # tetrahedra wholly outside and away from the surface are not needed
    keep = (phi[gt] < 1.5 * spacing).any(axis=1)
    gt = gt[keep]
    used = np.unique(gt)
    remap = np.full(len(gx), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    gx, gt, phi = gx[used], remap[gt], phi[used]
    seconds["signed_distance"] = round(time.monotonic() - t1, 3)
    say(f"Wrap: background grid {shape[0]} x {shape[1]} x {shape[2]} (cell {spacing:.4g}), {len(gt):,} tetrahedra kept, "
        f"winding number at {evaluated:,} nodes")

    # MMG: the zero level set, remeshed to the job's sizes
    t2 = time.monotonic()
    run = levelset or mmg.levelset
    res = run(gx, gt, phi, budget_s=budget_s, scratch=scratch, hmax=size, hmin=min_size, hgrad=float(growth),
              hausd=0.1 * size)
    seconds["mmg"] = round(time.monotonic() - t2, 3)
    if not res.changed:
        why = {"budget": f"MMG did not finish the wrap within its {budget_s:g} s budget",
               "crashed": f"MMG crashed while wrapping ({res.message})"}.get(res.reason, f"MMG could not make the wrap ({res.message})")
        raise WrapError(why + ". Try a larger element size.")
    t3 = time.monotonic()
    out_xyz, tets = np.array(res.xyz, dtype=np.float64), np.asarray(res.tets, dtype=np.int64)
    if len(tets) == 0:
        raise WrapError("The wrap has no elements: nothing of the background mesh lies inside the surface. "
                        + (f"The part's walls are thinner than the element size (thinnest about {thin[0]['thickness']:.3g}, element size "
                           f"{size:.3g}): use an element size under about {thin[0]['thickness'] / THIN_ELEMENTS:.3g}." if thin
                           else "Check that the surface encloses a volume, or use a smaller element size."))
    flip = metrics.tet_volume(out_xyz, tets) < 0
    tets[flip] = tets[flip][:, [0, 2, 1, 3]]

    # components: debris goes, the rest is numbered by volume
    comp = components(tets, len(out_xyz))
    vol = np.abs(metrics.tet_volume(out_xyz, tets))
    comp_vol = np.bincount(comp, weights=vol)
    order = np.argsort(-comp_vol, kind="stable")
    small = comp_vol[order] < SMALL_COMPONENT * comp_vol.sum()
    dropped = {"count": int(small.sum()), "volume": float(comp_vol[order][small].sum())}
    rank = np.full(len(comp_vol), -1, dtype=np.int64)
    rank[order[~small]] = np.arange(int((~small).sum()))
    body = rank[comp]
    tets, body = tets[body >= 0], body[body >= 0]
    used = np.unique(tets)
    remap = np.full(len(out_xyz), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    out_xyz, tets = out_xyz[used], remap[tets]
    if max_elements is not None and len(tets) > max_elements:
        raise WrapError(f"The wrap has {len(tets):,} tetrahedra, over the limit of {max_elements:,} per part. Use a larger element size.")

    skin, skin_tet = tet_skin(tets)
    open_edges = manifold_edges(skin)
    snap = snap_to_source(out_xyz, tets, skin, nearest, SNAP_CELLS * spacing)
    seconds["finish"] = round(time.monotonic() - t3, 3)

    # what the wrap is, measured
    t4 = time.monotonic()
    vol = metrics.tet_volume(out_xyz, tets)
    sicn = metrics.tet_sicn(out_xyz, tets)
    skin_label = labels[nearest.query(out_xyz[skin].mean(axis=1))[1]]
    kept = np.unique(skin_label)
    all_labels = np.unique(labels)
    seconds["measure"] = round(time.monotonic() - t4, 3)
    seconds["total"] = round(time.monotonic() - t0, 3)
    report = {
        "api": WRAP_API, "size": size, "min_size": min_size, "background_cell": float(spacing), "background_coarsened": bool(coarsened),
        "background_tetrahedra": int(len(gt)), "winding_evaluations": int(evaluated), "source": source,
        "tetrahedra": int(len(tets)), "nodes": int(len(out_xyz)), "skin_triangles": int(len(skin)),
        "bodies": int(body.max()) + 1, "dropped_components": dropped,
        "closed": open_edges == 0, "skin_edges_not_used_twice": int(open_edges),
        "volume": float(vol.sum()), "body_volumes": [float(v) for v in np.bincount(body, weights=vol)],
        "distance": skin_distance(out_xyz, skin, nearest, diag), "diagonal": diag,
        "min_sicn": float(sicn.min()), "snap": snap,
        "labels": {"source": int(len(all_labels)), "on_wrap": int(len(kept)),
                   "lost": [int(v) for v in np.setdiff1d(all_labels, kept)]},
        "thin_walls": thin, "thin_limit": THIN_ELEMENTS * size,
        "seconds": seconds, "mmg": {"seconds": res.seconds, "versions": res.versions},
    }
    return Result(xyz=out_xyz, tets=tets, body=body, skin=skin, skin_tet=skin_tet, skin_label=skin_label, report=report, nearest=nearest)

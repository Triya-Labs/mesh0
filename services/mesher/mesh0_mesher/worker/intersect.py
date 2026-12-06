"""Find intersecting triangles of the surface mesh after a failed volume mesh (PR-19, F-29, M1-N3).

gmsh 4.15's tetgen (Delaunay) stops at "PLC Error: A segment and a facet intersect at point" without naming the
facet, and HXT names one only sometimes. This finder reads the 2D mesh that is still in the model when the 3D
mesher fails and looks for pairs of triangles that cross each other, so the failing faces are named for any 3D
algorithm and any gmsh version. It runs only in the failure path and stops after MAX_PAIRS pairs.

Broad phase: a uniform grid over the triangles' bounding boxes (cell = the median triangle extent), candidate pairs
per cell. Narrow phase: an edge of one triangle crossing the interior of the other (Moller-Trumbore with strict
bounds), which finds every transversal crossing. Pairs that share a node (neighbours) and pairs that only touch or
lie in one plane (coincident faces of bodies meshed without shared topology) are not reported.

Twin: apps/web/src/engine/intersect.ts (same algorithm, same order of results, same log line).
"""
from __future__ import annotations

from typing import Any

import numpy as np

MAX_PAIRS = 50
BATCH = 400_000  # grid entries per batch (bounds the memory of the candidate pairs)
EPS = 1e-9  # relative tolerance on the barycentric / edge parameters


def surface_triangles() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(xyz (n, 3, 3), face tag (n,), node tags (n, 3)) of every triangle (quads split in two) of the 2D mesh."""
    import gmsh

    tags, coord, _ = gmsh.model.mesh.getNodes(-1, -1, False, False)
    tags = np.asarray(tags, dtype=np.int64)
    coord = np.asarray(coord, dtype=float).reshape(-1, 3)
    lut = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    lut[tags] = np.arange(len(tags))
    conns: list[np.ndarray] = []
    faces: list[np.ndarray] = []
    for _, f in gmsh.model.getEntities(2):
        types, _, ntags = gmsh.model.mesh.getElements(2, f)
        for t, nt in zip(types, ntags):
            _, _, _, nn, _, nprim = gmsh.model.mesh.getElementProperties(int(t))
            arr = np.asarray(nt, dtype=np.int64).reshape(-1, nn)
            if nprim == 3:
                tri = arr[:, :3]
            elif nprim == 4:
                tri = np.concatenate([arr[:, [0, 1, 2]], arr[:, [0, 2, 3]]])
            else:
                continue
            conns.append(tri)
            faces.append(np.full(len(tri), f, dtype=np.int64))
    if not conns:
        return np.zeros((0, 3, 3)), np.zeros(0, dtype=np.int64), np.zeros((0, 3), dtype=np.int64)
    nodes = np.concatenate(conns)
    idx = lut[np.clip(nodes, 0, len(lut) - 1)]
    keep = (idx >= 0).all(axis=1) & (nodes < len(lut)).all(axis=1)
    return coord[idx[keep]], np.concatenate(faces)[keep], nodes[keep]


def _segment_hits(q0: np.ndarray, q1: np.ndarray, v0: np.ndarray, v1: np.ndarray, v2: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Does segment q0-q1 cross the interior of triangle v0 v1 v2 (vectorised)? Returns (hit mask, crossing point)."""
    e1 = v1 - v0
    e2 = v2 - v0
    d = q1 - q0
    p = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, p)
    scale = np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1) * np.linalg.norm(d, axis=1)
    ok = np.abs(det) > 1e-12 * np.maximum(scale, 1e-300)  # parallel or coplanar: not a transversal crossing
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = q0 - v0
    u = np.einsum("ij,ij->i", s, p) * inv
    q = np.cross(s, e1)
    v = np.einsum("ij,ij->i", d, q) * inv
    t = np.einsum("ij,ij->i", e2, q) * inv
    hit = ok & (u > EPS) & (v > EPS) & (u + v < 1 - EPS) & (t > EPS) & (t < 1 - EPS)
    return hit, q0 + t[:, None] * d


def _crossing(A: np.ndarray, B: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Triangles A[k] and B[k] cross: some edge of one passes through the interior of the other."""
    hit = np.zeros(len(A), dtype=bool)
    point = np.zeros((len(A), 3))
    for P, Q in ((A, B), (B, A)):
        for a, b in ((0, 1), (1, 2), (2, 0)):
            h, x = _segment_hits(P[:, a], P[:, b], Q[:, 0], Q[:, 1], Q[:, 2])
            new = h & ~hit
            point[new] = x[new]
            hit |= h
    return hit, point


def intersecting_pairs(tris: np.ndarray, nodes: np.ndarray, max_pairs: int = MAX_PAIRS,
                       group: np.ndarray | None = None) -> list[tuple[int, int, list[float]]]:
    """Pairs (i, j, point) of crossing triangles, i < j, in ascending (i, j) order within each grid batch; at most
    max_pairs. group: a label per triangle (its body); only pairs of the same label are tested."""
    n = len(tris)
    if n < 2:
        return []
    lo = tris.min(axis=1)
    hi = tris.max(axis=1)
    ext = (hi - lo).max(axis=1)
    span = float((hi.max(axis=0) - lo.min(axis=0)).max())
    h = max(float(np.median(ext)), span * 1e-6, 1e-300)
    origin = lo.min(axis=0)
    c0 = np.floor((lo - origin) / h).astype(np.int64)
    c1 = np.floor((hi - origin) / h).astype(np.int64)
    dims = c1.max(axis=0) + 1
    size = c1 - c0 + 1
    count = size.prod(axis=1)
    # one grid entry per (triangle, cell it overlaps)
    tri = np.repeat(np.arange(n, dtype=np.int64), count)
    k = np.arange(int(count.sum()), dtype=np.int64) - np.repeat(np.cumsum(count) - count, count)
    sz = size[tri]
    cx = c0[tri, 0] + k % sz[:, 0]
    cy = c0[tri, 1] + (k // sz[:, 0]) % sz[:, 1]
    cz = c0[tri, 2] + k // (sz[:, 0] * sz[:, 1])
    key = (cx * dims[1] + cy) * dims[2] + cz
    o = np.lexsort((tri, key))
    key, tri = key[o], tri[o]
    tol = h * 1e-9
    found: list[tuple[int, int, list[float]]] = []
    seen: set[tuple[int, int]] = set()
    start = 0
    total = len(key)
    while start < total and len(found) < max_pairs:
        end = min(start + BATCH, total)
        while end < total and key[end] == key[end - 1]:
            end += 1  # a batch ends at a cell boundary
        K, T = key[start:end], tri[start:end]
        pa: list[np.ndarray] = []
        pb: list[np.ndarray] = []
        idx = np.arange(len(K) - 1)
        d = 1
        while len(idx):
            idx = idx[(idx + d < len(K))]
            idx = idx[K[idx] == K[idx + d]]
            if not len(idx):
                break
            pa.append(T[idx])
            pb.append(T[idx + d])
            d += 1
        start = end
        if not pa:
            continue
        a = np.concatenate(pa)
        b = np.concatenate(pb)
        a, b = np.minimum(a, b), np.maximum(a, b)
        code = np.unique(a * n + b)
        a, b = code // n, code % n
        ov = ((lo[a] <= hi[b] + tol) & (lo[b] <= hi[a] + tol)).all(axis=1)
        a, b = a[ov], b[ov]
        if group is not None:
            same = group[a] == group[b]
            a, b = a[same], b[same]
        shared = (nodes[a][:, :, None] == nodes[b][:, None, :]).any(axis=(1, 2))
        a, b = a[~shared], b[~shared]
        for s in range(0, len(a), 100_000):
            aa, bb = a[s:s + 100_000], b[s:s + 100_000]
            hit, pt = _crossing(tris[aa], tris[bb])
            for i in np.flatnonzero(hit):
                pair = (int(aa[i]), int(bb[i]))
                if pair in seen:
                    continue
                seen.add(pair)
                found.append((pair[0], pair[1], [float(x) for x in pt[i]]))
                if len(found) >= max_pairs:
                    return found
    return found


def fmt(x: float) -> str:
    """Coordinates in the log line, rounded to 6 significant digits (the TypeScript twin may print the same number
    differently, e.g. 1e-07 vs 1e-7, but both parse to the same value)."""
    if x == 0 or not np.isfinite(x):
        return "0"
    return f"{x:.6g}"


def find_self_intersections(max_pairs: int = MAX_PAIRS) -> list[dict[str, Any]]:
    """Crossing triangle pairs of the current 2D mesh, grouped by face pair: [{faces: [a, b], pairs, point}] in the
    order the face pairs were first found."""
    tris, face, nodes = surface_triangles()
    out: dict[tuple[int, int], dict[str, Any]] = {}
    for i, j, p in intersecting_pairs(tris, nodes, max_pairs):
        fa, fb = sorted((int(face[i]), int(face[j])))
        g = out.setdefault((fa, fb), {"faces": [fa, fb], "pairs": 0, "point": p})
        g["pairs"] += 1
    return list(out.values())


def crossing_bodies(max_pairs: int = 100_000) -> dict[int, dict[str, Any]]:
    """Bodies whose own surface mesh crosses itself (pairs of triangles of the same volume): {volume: {pairs, faces,
    point}}. Crossings between two bodies (overlapping bodies of an assembly that is not fragmented) are not counted:
    each body is meshed on its own. Faces bounding several volumes are labelled by their first volume."""
    import gmsh

    tris, face, nodes = surface_triangles()
    if not len(tris):
        return {}
    owner: dict[int, int] = {}
    for _, v in gmsh.model.getEntities(3):
        for _, f in gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False):
            owner.setdefault(abs(int(f)), int(v))
    body = np.array([owner.get(int(f), -1) for f in face], dtype=np.int64)
    keep = body >= 0
    idx = np.flatnonzero(keep)
    out: dict[int, dict[str, Any]] = {}
    for i, j, p in intersecting_pairs(tris[keep], nodes[keep], max_pairs, body[keep]):
        b = int(body[idx[i]])
        g = out.setdefault(b, {"pairs": 0, "faces": set(), "point": p})
        g["pairs"] += 1
        g["faces"].update((int(face[idx[i]]), int(face[idx[j]])))
    for g in out.values():
        g["faces"] = sorted(g["faces"])
    return out


def log_lines(groups: list[dict[str, Any]], max_pairs: int = MAX_PAIRS) -> list[str]:
    """The stable lines both diagnose() twins read: "Self-intersection: surface A and surface B at (x, y, z)"."""
    if not groups:
        return ["Self-intersection check: no crossing triangles found in the surface mesh"]
    n = sum(g["pairs"] for g in groups)
    lines = [f"Self-intersection: surface {g['faces'][0]} and surface {g['faces'][1]} at "
             f"({', '.join(fmt(v) for v in g['point'])})" for g in groups]
    lines.append(f"Self-intersection check: {n} crossing triangle pair{'s' if n != 1 else ''} on {len(groups)} face "
                 f"pair{'s' if len(groups) != 1 else ''}{' (stopped at the limit)' if n >= max_pairs else ''}")
    return lines


def report(log) -> list[dict[str, Any]]:
    """Run the finder on the current model and send its lines to ``log(text, level)``; never raises."""
    try:
        groups = find_self_intersections()
    except Exception as e:  # the diagnostics must never hide the original failure
        log(f"Self-intersection check skipped: {e}", "info")
        return []
    for line in log_lines(groups):
        log(line, "warning" if line.startswith("Self-intersection: ") else "info")
    return groups

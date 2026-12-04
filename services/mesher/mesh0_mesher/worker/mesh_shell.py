"""Mesh sources (STL, OBJ, OFF, PLY): closure check, our own surface classification and mass properties (PR-06).

Twin: apps/web/src/engine/meshShell.ts. Both twins run the same plain arithmetic in the same order, so the topology
of an STL no longer depends on the gmsh version (F-17): gmsh only reads the file, everything else happens here.

* Closure: every edge of a closed shell is used by exactly two triangles, consistently oriented. A shell with free
  edges (holes) or non-manifold edges gets no volume and a "not closed" warning (F-16, F-40).
* Classification: triangles are grouped into faces across edges whose dihedral angle is below 40 degrees; a face that
  is not a topological disc or has a normal more than 60 degrees from its mean normal is split in half (bounding-box midplane),
  so gmsh can parametrise every face without its own (version-dependent) splitting.
* Curves: chains of feature edges between two faces (or along a free boundary), split at corners. Points: corners.
* Mass properties of each closed shell from the triangles (divergence theorem), OCC conventions (F-8).
"""
from __future__ import annotations

import math
from typing import Any

FEATURE_ANGLE_DEG = 40.0
# cos(40 deg) written out: libm cos may differ in the last bit between Python and JavaScript. A face whose normals
# stray more than 60 deg from their mean is split: a strongly curved discrete face (a hemisphere) is reparametrised
# with a large distortion that gmsh 4.15 and 5.0 mesh up to 10 % differently (F-39).
COS_FEATURE = 0.766044443118978
COS_NORMAL_CONE = 0.5
MAX_SPLIT_DEPTH = 24


def _sub(a: list[float], b: list[float]) -> list[float]:
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _cross(a: list[float], b: list[float]) -> list[float]:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _dot(a: list[float], b: list[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _ekey(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def build_shell(coords: list[float], tris: list[int]) -> dict[str, Any]:
    """coords: flat xyz of the input nodes; tris: flat 0-based node indices, three per triangle.

    Returns {"nodes": [[x, y, z]], "points": [node], "curves": [{"tag", "nodes", "faces"}], "faces": [{"tag", "tris",
    "curves", "area", "centroid"}], "bodies": [{"tag", "faces", "volume", "area", "centroid", "inertia"}],
    "curve_length": {tag: length}, "stats": {...}, "closed": bool}. Faces, curves and points are tagged 1, 2, ...;
    node indices are 0-based into "nodes"; face triangles are oriented outwards for closed shells."""
    # ---- merge coincident nodes (exact coordinates), numbered in order of first use by the triangles (independent
    # of the reader's node order), and drop degenerate and duplicate triangles ----
    nodes: list[list[float]] = []
    index: dict[tuple[float, float, float], int] = {}

    def node(i: int) -> int:
        key = (coords[3 * i], coords[3 * i + 1], coords[3 * i + 2])
        j = index.get(key)
        if j is None:
            j = len(nodes)
            index[key] = j
            nodes.append([key[0], key[1], key[2]])
        return j

    tri: list[list[int]] = []
    seen: set[tuple[int, ...]] = set()
    degenerate = duplicate = 0
    for t in range(len(tris) // 3):
        a, b, c = node(tris[3 * t]), node(tris[3 * t + 1]), node(tris[3 * t + 2])
        if a == b or b == c or a == c:
            degenerate += 1
            continue
        n = _cross(_sub(nodes[b], nodes[a]), _sub(nodes[c], nodes[a]))
        if n[0] == 0.0 and n[1] == 0.0 and n[2] == 0.0:
            degenerate += 1
            continue
        k = tuple(sorted((a, b, c)))
        if k in seen:
            duplicate += 1
            continue
        seen.add(k)
        tri.append([a, b, c])
    nt = len(tri)

    # ---- edge use ----
    edge_tris: dict[tuple[int, int], list[int]] = {}
    for t in range(nt):
        a, b, c = tri[t]
        for u, v in ((a, b), (b, c), (c, a)):
            edge_tris.setdefault(_ekey(u, v), []).append(t)
    free = sum(1 for ts in edge_tris.values() if len(ts) == 1)
    nonmanifold = sum(1 for ts in edge_tris.values() if len(ts) > 2)

    def direction(t: int, e: tuple[int, int]) -> int:
        a, b, c = tri[t]
        for u, v in ((a, b), (b, c), (c, a)):
            if u == e[0] and v == e[1]:
                return 1
            if u == e[1] and v == e[0]:
                return -1
        return 0

    def tri_edges(t: int) -> list[tuple[int, int]]:
        a, b, c = tri[t]
        return [_ekey(a, b), _ekey(b, c), _ekey(c, a)]

    # ---- connected components (across any shared edge) and consistent orientation (across manifold edges) ----
    comp = [-1] * nt
    flip = [False] * nt
    components: list[list[int]] = []
    comp_orientable: list[bool] = []
    for s in range(nt):
        if comp[s] >= 0:
            continue
        cid = len(components)
        comp[s] = cid
        members = [s]
        orientable = True
        stack = [s]
        while stack:
            t = stack.pop()
            for e in tri_edges(t):
                ts = edge_tris[e]
                for u in ts:
                    if u == t:
                        continue
                    if len(ts) == 2:
                        want = flip[t] != (direction(t, e) == direction(u, e))
                        if comp[u] >= 0:
                            if flip[u] != want:
                                orientable = False
                            continue
                        flip[u] = want
                    elif comp[u] >= 0:
                        continue
                    comp[u] = cid
                    members.append(u)
                    stack.append(u)
        members.sort()
        components.append(members)
        comp_orientable.append(orientable)
    for t in range(nt):
        if flip[t]:
            a, b, c = tri[t]
            tri[t] = [a, c, b]

    comp_closed = []
    comp_volume = []
    for cid, members in enumerate(components):
        closed = comp_orientable[cid] and all(len(edge_tris[e]) == 2 for t in members for e in tri_edges(t))
        vol = 0.0
        if closed:
            for t in members:
                p0, p1, p2 = nodes[tri[t][0]], nodes[tri[t][1]], nodes[tri[t][2]]
                vol += _dot(p0, _cross(p1, p2)) / 6.0
            if vol < 0:
                vol = -vol
                for t in members:
                    a, b, c = tri[t]
                    tri[t] = [a, c, b]
        comp_closed.append(closed)
        comp_volume.append(vol)

    # ---- unit normals ----
    normal: list[list[float]] = []
    for t in range(nt):
        p0, p1, p2 = nodes[tri[t][0]], nodes[tri[t][1]], nodes[tri[t][2]]
        n = _cross(_sub(p1, p0), _sub(p2, p0))
        ln = math.sqrt(_dot(n, n))
        normal.append([n[0] / ln, n[1] / ln, n[2] / ln])

    def feature(e: tuple[int, int]) -> bool:
        ts = edge_tris[e]
        if len(ts) != 2:
            return True
        return _dot(normal[ts[0]], normal[ts[1]]) < COS_FEATURE

    # ---- faces: flood fill across smooth edges, then split until every face is a disc with a bounded normal cone ----
    def flood(members: list[int], blocked) -> list[list[int]]:
        inside = set(members)
        done: set[int] = set()
        out = []
        for s in members:
            if s in done:
                continue
            done.add(s)
            region = [s]
            stack = [s]
            while stack:
                t = stack.pop()
                for e in tri_edges(t):
                    if blocked(e):
                        continue
                    for u in edge_tris[e]:
                        if u in inside and u not in done:
                            done.add(u)
                            region.append(u)
                            stack.append(u)
            region.sort()
            out.append(region)
        return out

    def is_patch(region: list[int]) -> bool:
        vs: set[int] = set()
        es: set[tuple[int, int]] = set()
        mean = [0.0, 0.0, 0.0]
        for t in region:
            vs.update(tri[t])
            es.update(tri_edges(t))
            n = normal[t]
            mean = [mean[0] + n[0], mean[1] + n[1], mean[2] + n[2]]
        if len(vs) - len(es) + len(region) != 1:
            return False
        lm = math.sqrt(_dot(mean, mean))
        if lm == 0.0:
            return False
        mean = [mean[0] / lm, mean[1] / lm, mean[2] / lm]
        return all(_dot(normal[t], mean) >= COS_NORMAL_CONE for t in region)

    def split(region: list[int], depth: int) -> list[list[int]]:
        if depth >= MAX_SPLIT_DEPTH or len(region) < 2 or is_patch(region):
            return [region]
        lo = [math.inf, math.inf, math.inf]
        hi = [-math.inf, -math.inf, -math.inf]
        for t in region:
            for v in tri[t]:
                p = nodes[v]
                for k in range(3):
                    if p[k] < lo[k]:
                        lo[k] = p[k]
                    if p[k] > hi[k]:
                        hi[k] = p[k]
        axis = 0
        for k in (1, 2):
            if hi[k] - lo[k] > hi[axis] - lo[axis]:
                axis = k
        mid = (lo[axis] + hi[axis]) / 2.0
        side: dict[int, bool] = {}
        for t in region:
            a, b, c = tri[t]
            side[t] = (nodes[a][axis] + nodes[b][axis] + nodes[c][axis]) / 3.0 < mid
        if all(side.values()) or not any(side.values()):
            return [region]

        def blocked(e: tuple[int, int]) -> bool:
            if feature(e):
                return True
            ts = edge_tris[e]
            return side.get(ts[0]) != side.get(ts[1])

        out = []
        for part in flood(region, blocked):
            out.extend(split(part, depth + 1))
        return out

    regions: list[list[int]] = []
    for members in components:
        for r in flood(members, feature):
            regions.extend(split(r, 0))
    regions.sort(key=lambda r: r[0])
    face_of = [0] * nt
    for i, r in enumerate(regions):
        for t in r:
            face_of[t] = i + 1

    # ---- curves and points ----
    fedges: list[tuple[int, int]] = []
    ekeyfaces: dict[tuple[int, int], tuple[int, ...]] = {}
    for e in sorted(edge_tris):
        fs = tuple(sorted({face_of[t] for t in edge_tris[e]}))
        if len(edge_tris[e]) != 2 or len(fs) > 1:
            fedges.append(e)
            ekeyfaces[e] = fs
    incident: dict[int, list[tuple[int, int]]] = {}
    for e in fedges:
        incident.setdefault(e[0], []).append(e)
        incident.setdefault(e[1], []).append(e)
    corner: set[int] = set()
    for v, es in incident.items():
        if len(es) != 2 or ekeyfaces[es[0]] != ekeyfaces[es[1]]:
            corner.add(v)

    def other(e: tuple[int, int], v: int) -> int:
        return e[1] if e[0] == v else e[0]

    def ordered(v: int) -> list[tuple[int, int]]:
        return sorted(incident[v], key=lambda e: other(e, v))

    visited: set[tuple[int, int]] = set()
    chains: list[list[int]] = []

    def walk(start: int, e: tuple[int, int]) -> None:
        chain = [start]
        cur = start
        while True:
            visited.add(e)
            nxt = other(e, cur)
            chain.append(nxt)
            if nxt in corner:
                break
            nexts = [f for f in ordered(nxt) if f not in visited]
            if not nexts:
                break
            e = nexts[0]
            cur = nxt
        chains.append(chain)

    for v in sorted(corner):
        for e in ordered(v):
            if e not in visited:
                walk(v, e)
    for e in fedges:
        if e not in visited:  # a closed loop without corners: its smaller node becomes one
            corner.add(e[0])
            walk(e[0], e)
    points = sorted(corner)
    curves = []
    curve_length: dict[int, float] = {}
    for i, ch in enumerate(chains):
        e = _ekey(ch[0], ch[1])
        length = 0.0
        for k in range(len(ch) - 1):
            d = _sub(nodes[ch[k + 1]], nodes[ch[k]])
            length += math.sqrt(_dot(d, d))
        curves.append({"tag": i + 1, "nodes": ch, "faces": list(ekeyfaces[e])})
        curve_length[i + 1] = length

    faces = []
    for i, r in enumerate(regions):
        tag = i + 1
        area = 0.0
        cs = [0.0, 0.0, 0.0]
        for t in r:
            p0, p1, p2 = nodes[tri[t][0]], nodes[tri[t][1]], nodes[tri[t][2]]
            n = _cross(_sub(p1, p0), _sub(p2, p0))
            a = math.sqrt(_dot(n, n)) / 2.0
            area += a
            for k in range(3):
                cs[k] += a * (p0[k] + p1[k] + p2[k]) / 3.0
        faces.append({"tag": tag, "tris": [v for t in r for v in tri[t]], "curves": [c["tag"] for c in curves if tag in c["faces"]],
                      "area": area, "centroid": [cs[k] / area if area > 0 else 0.0 for k in range(3)]})

    # ---- bodies: closed components; one inside another's bounding box is a cavity of it ----
    def bbox_of(members: list[int]) -> list[float]:
        b = [math.inf, math.inf, math.inf, -math.inf, -math.inf, -math.inf]
        for t in members:
            for v in tri[t]:
                p = nodes[v]
                for k in range(3):
                    b[k] = min(b[k], p[k])
                    b[k + 3] = max(b[k + 3], p[k])
        return b

    closed_ids = sorted((c for c in range(len(components)) if comp_closed[c]), key=lambda c: (-comp_volume[c], components[c][0]))
    boxes = {c: bbox_of(components[c]) for c in closed_ids}
    outers: list[int] = []
    holes: dict[int, list[int]] = {}
    for c in closed_ids:
        host = None
        for o in reversed(outers):  # smallest containing outer shell first
            bo, bc = boxes[o], boxes[c]
            if all(bo[k] < bc[k] and bc[k + 3] < bo[k + 3] for k in range(3)):
                host = o
                break
        if host is None:
            outers.append(c)
            holes[c] = []
        else:
            holes[host].append(c)
            for t in components[c]:
                a, b, cc = tri[t]
                tri[t] = [a, cc, b]  # a cavity's triangles point into the cavity (out of the solid)
    for f in faces:  # refresh triangle orientation after flipping cavities
        f["tris"] = [v for t in regions[f["tag"] - 1] for v in tri[t]]

    bodies = []
    for o in sorted(outers, key=lambda c: components[c][0]):
        members = [t for c in [o] + holes[o] for t in components[c]]
        props = mass_properties([nodes[v] for t in members for v in tri[t]])
        fs = sorted({face_of[t] for t in members})
        bodies.append({"tag": len(bodies) + 1, "faces": fs, "shells": [sorted({face_of[t] for t in components[c]}) for c in [o] + holes[o]], **props})

    closed = nt > 0 and free == 0 and nonmanifold == 0 and all(comp_orientable)
    stats = {"triangles": nt, "nodes": len(nodes), "free_edges": free, "nonmanifold_edges": nonmanifold,
             "degenerate_triangles": degenerate, "duplicate_triangles": duplicate,
             "non_orientable": sum(1 for o in comp_orientable if not o), "shells": len(components),
             "closed_shells": sum(1 for c in comp_closed if c)}
    return {"nodes": nodes, "points": points, "curves": curves, "faces": faces, "bodies": bodies,
            "curve_length": curve_length, "stats": stats, "closed": closed}


def mass_properties(pts: list[list[float]]) -> dict[str, Any]:
    """Volume, area, centroid and inertia (about the centroid, unit density, OCC sign convention: off-diagonal terms
    are -integral(x y)) of a closed, outward-oriented triangle shell given as consecutive vertex triples."""
    if not pts:
        return {"volume": 0.0, "area": 0.0, "centroid": [0.0, 0.0, 0.0], "inertia": []}
    lo = [min(p[k] for p in pts) for k in range(3)]
    hi = [max(p[k] for p in pts) for k in range(3)]
    r0 = [(lo[k] + hi[k]) / 2.0 for k in range(3)]  # reference point near the shell, for round-off
    vol = 0.0
    area = 0.0
    m1 = [0.0, 0.0, 0.0]
    cov = [0.0] * 9
    for i in range(0, len(pts) - 2, 3):
        a, b, c = _sub(pts[i], r0), _sub(pts[i + 1], r0), _sub(pts[i + 2], r0)
        n = _cross(_sub(b, a), _sub(c, a))
        area += math.sqrt(_dot(n, n)) / 2.0
        v = _dot(a, _cross(b, c)) / 6.0
        vol += v
        s = [a[0] + b[0] + c[0], a[1] + b[1] + c[1], a[2] + b[2] + c[2]]
        for k in range(3):
            m1[k] += v * s[k] / 4.0
        for r in range(3):
            for q in range(3):
                cov[3 * r + q] += v / 20.0 * (a[r] * a[q] + b[r] * b[q] + c[r] * c[q] + s[r] * s[q])
    if vol == 0.0:
        return {"volume": 0.0, "area": area, "centroid": r0, "inertia": []}
    g = [m1[k] / vol for k in range(3)]
    cc = [cov[3 * r + q] - vol * g[r] * g[q] for r in range(3) for q in range(3)]
    tr = cc[0] + cc[4] + cc[8]
    inertia = [(tr if r == q else 0.0) - cc[3 * r + q] for r in range(3) for q in range(3)]
    return {"volume": vol, "area": area, "centroid": [g[k] + r0[k] for k in range(3)], "inertia": inertia}


def closure_warning(stats: dict[str, Any]) -> str | None:
    """The "not closed" warning for a shell that cannot bound a volume, or None when it is closed."""
    parts = []
    if stats["free_edges"]:
        parts.append(f"{stats['free_edges']} free edge{'s' if stats['free_edges'] != 1 else ''} (holes)")
    if stats["nonmanifold_edges"]:
        parts.append(f"{stats['nonmanifold_edges']} non-manifold edge{'s' if stats['nonmanifold_edges'] != 1 else ''}")
    if stats["non_orientable"]:
        parts.append("inconsistently oriented triangles")
    if stats["triangles"] == 0:
        parts.append("no valid triangles")
    if not parts:
        return None
    return ("Surface mesh is not closed (" + ", ".join(parts) + "): no volume was created, so the part has no volume, "
            "mass or solid mesh. The surface can still be displayed and surface-meshed; close the holes in the source to "
            "get a solid.")

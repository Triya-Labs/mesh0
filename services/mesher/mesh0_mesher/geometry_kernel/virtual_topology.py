"""Virtual topology 2.0: suppress strip faces and short edges before meshing (KERNEL_API 1). Imports OCP: worker
processes only.

A strip face (2 micron wide, 17 mm long) or a 13 micron edge forces the surface mesher to make triangles as small as
the feature, and the volume mesher answers with near-degenerate tetrahedra. Nothing downstream needs those features:
they are smaller than any element. This module removes them from the topology, not from the surfaces:

* strip collapse: the strip face is taken out, its two long sides become one edge (the kept side), the short edges
  at its ends disappear and their end points become one vertex. The face that touched the removed side now ends at
  the kept side.
* short-edge collapse: the edge is taken out of every boundary loop and its two end points become one vertex.

No surface is extended, intersected or re-fitted. The surfaces and curves that stay are the original ones; the
edges and vertices at the collapse carry a tolerance equal to what was bridged (the strip width, the edge length).
That is how OpenCASCADE itself describes imprecise geometry ("tolerant modelling"), and it is what gmsh reads: the
nodes of an edge lie on its 3D curve, end nodes on its vertices, and each face is meshed in its own parameter plane
up to that boundary. The mesh therefore leaves the original CAD surfaces by at most the reported deviation, and only
in the elements that touch a collapsed edge.

Two consequences the callers must respect:

* gmsh's ShapeFix healing (healShapes) would undo the collapse: its wire fixes put an edge back wherever two
  boundary curves end further apart than its precision. The collapse therefore runs after healing, and the result is
  handed to gmsh without any fix (handoff.to_gmsh).
* The collapsed shape is closed only within its tolerances, so an exact volume integral of it is off by about
  (strip area x distance to the origin). The report gives the kernel's number and says so; the mesh volume is the
  real measure.

Nothing here trusts an OpenCASCADE status: every result is checked (BRepCheck, body count, volume change, missing
pcurves) and a candidate that breaks the body is rolled back alone and reported with the reason.
"""
from __future__ import annotations

import math
import time
from typing import Any

from . import _ocp as K
from . import shapes

MIN_ASPECT = 4.0      # a strip is at least this many times longer than it is wide
END_FACTOR = 3.0      # boundary edges shorter than END_FACTOR x (2 area / perimeter) are the ends of a strip
SAMPLES = 9           # points per side edge at which the width is measured
MAX_PASSES = 4        # strips side by side are collapsed one pass after the other
MAX_LENS_EDGES = 8    # a strip without end edges is split at two tip vertices; more edges than this is not tried
MAX_VOLUME_CHANGE_PERCENT = 0.5


def _length(edge: Any) -> float:
    g = K.GProp_GProps()
    K.BRepGProp.LinearProperties_s(edge, g)
    return float(g.Mass())


def _area(face: Any) -> tuple[float, list[float]]:
    g = K.GProp_GProps()
    K.BRepGProp.SurfaceProperties_s(face, g)
    c = g.CentreOfMass()
    return float(g.Mass()), [c.X(), c.Y(), c.Z()]


def _pnt(vertex: Any) -> tuple[float, float, float]:
    p = K.BRep_Tool.Pnt_s(K.as_vertex(vertex))
    return (p.X(), p.Y(), p.Z())


def _ends(occ: Any) -> tuple[Any, Any]:
    """(start vertex, end vertex) of an edge in the direction of its orientation."""
    e = K.as_edge(occ)
    return K.TopExp.FirstVertex_s(e, True), K.TopExp.LastVertex_s(e, True)


class _Index:
    """Indices and neighbours of the sub-shapes of one shape."""

    def __init__(self, shape: Any):
        self.shape = shape
        self.faces = shapes.subshapes(shape, "face")
        self.fmap, self.emap, self.vmap = K.shape_map(), K.shape_map(), K.shape_map()
        for f in self.faces:
            self.fmap.Add(f)
        for e in shapes.subshapes(shape, "edge"):
            self.emap.Add(e)
        for v in shapes.subshapes(shape, "vertex"):
            self.vmap.Add(v)
        self.edge_faces = K.ancestor_map()
        K.TopExp.MapShapesAndAncestors_s(shape, K.TopAbs_EDGE, K.TopAbs_FACE, self.edge_faces)
        self.vertex_edges = K.ancestor_map()
        K.TopExp.MapShapesAndAncestors_s(shape, K.TopAbs_VERTEX, K.TopAbs_EDGE, self.vertex_edges)
        self._len: dict[int, float] = {}
        self._face_bodies: dict[int, list[int]] | None = None

    def face_bodies(self, face_index: int) -> list[int]:
        """Kernel indices (from 1) of the bodies that use a face."""
        if self._face_bodies is None:
            self._face_bodies = {}
            for bi, body in enumerate(shapes.subshapes(self.shape, "body"), start=1):
                for f in shapes.subshapes(body, "face"):
                    fi = self.f(f)
                    if fi and bi not in self._face_bodies.setdefault(fi, []):
                        self._face_bodies[fi].append(bi)
        return self._face_bodies.get(int(face_index), [])

    def edge_bodies(self, edge: Any) -> list[int]:
        """Kernel indices of the bodies that use an edge."""
        if not self.edge_faces.Contains(edge):
            return []
        return sorted({b for g in self.edge_faces.FindFromKey(edge) for b in self.face_bodies(self.f(g))})

    def f(self, face: Any) -> int:
        return self.fmap.FindIndex(face)

    def e(self, edge: Any) -> int:
        return self.emap.FindIndex(edge)

    def v(self, vertex: Any) -> int:
        return self.vmap.FindIndex(vertex)

    def edge(self, i: int) -> Any:
        return self.emap.FindKey(i)

    def vertex(self, i: int) -> Any:
        return self.vmap.FindKey(i)

    def length(self, edge: Any) -> float:
        i = self.e(edge)
        if i not in self._len:
            self._len[i] = 0.0 if K.BRep_Tool.Degenerated_s(K.as_edge(edge)) else _length(edge)
        return self._len[i]

    def other_faces(self, edge: Any, face: Any) -> list[int]:
        """Indices of the faces on the edge other than `face`."""
        if not self.edge_faces.Contains(edge):
            return []
        fi = self.f(face)
        return sorted({self.f(g) for g in self.edge_faces.FindFromKey(edge)} - {fi})

    def edges_at(self, vertex_index: int) -> list[int]:
        v = self.vertex(vertex_index)
        if not self.vertex_edges.Contains(v):
            return []
        return sorted({self.e(e) for e in self.vertex_edges.FindFromKey(v)})


def _loops(face: Any) -> list[list[Any]] | None:
    """The boundary loops of a face as edge occurrences in loop order; None when a wire cannot be ordered."""
    f = K.as_face(face)
    out = []
    ex = K.TopExp_Explorer(f, K.TopAbs_WIRE)
    while ex.More():
        w = K.as_wire(ex.Current())
        raw = 0
        it = K.TopoDS_Iterator(w)
        while it.More():
            raw += 1
            it.Next()
        occ = []
        we = K.BRepTools_WireExplorer(w, f)
        while we.More():
            occ.append(we.Current())
            we.Next()
        if len(occ) != raw:   # the explorer drops what it cannot chain
            return None
        out.append(occ)
        ex.Next()
    return out


def _distance(point: tuple[float, float, float], edges: list[Any]) -> float:
    v = K.BRepBuilderAPI_MakeVertex(K.gp_Pnt(*point)).Vertex()
    best = math.inf
    for e in edges:
        d = K.BRepExtrema_DistShapeShape(v, e)
        if d.IsDone() and d.NbSolution() > 0:
            best = min(best, float(d.Value()))
    return best


def _samples(occ: Any) -> list[tuple[float, float, float]]:
    c = K.BRepAdaptor_Curve(K.as_edge(occ))
    t0, t1 = c.FirstParameter(), c.LastParameter()
    pts = []
    for k in range(SAMPLES):
        p = c.Value(t0 + (t1 - t0) * k / (SAMPLES - 1))
        pts.append((p.X(), p.Y(), p.Z()))
    return pts


def _width(side_a: list[Any], side_b: list[Any]) -> float:
    """The largest distance from one side of a strip to the other, sampled both ways."""
    w = 0.0
    for a, b in ((side_a, side_b), (side_b, side_a)):
        for occ in a:
            for p in _samples(occ):
                w = max(w, _distance(p, b))
    return w


def _balanced_split(lengths: list[float]) -> int:
    """Index j (1..n-1) that splits a chain into [0, j) and [j, n) of the most equal length."""
    total, run, best, at = sum(lengths), 0.0, math.inf, 1
    for j in range(1, len(lengths)):
        run += lengths[j - 1]
        if abs(2 * run - total) < best:
            best, at = abs(2 * run - total), j
    return at


class _Strip:
    """A strip face and how to collapse it: `keep` and `remove` are its two sides in loop order."""

    def __init__(self, face: Any, index: int, area: float, centroid: list[float]):
        self.face, self.index, self.area, self.centroid = face, index, area, centroid
        self.width = 0.0
        self.length = 0.0
        self.shape = "strip"
        self.keep: list[Any] = []
        self.remove: list[Any] = []
        self.end_edges: list[Any] = []
        self.merges: list[tuple[int, int]] = []   # (vertex index that goes, vertex index it becomes)
        self.reason = ""

    def data(self, ix: _Index, **extra: Any) -> dict[str, Any]:
        into = sorted({g for occ in self.remove for g in ix.other_faces(occ, self.face)})
        return {"kind": "strip_face", "shape": self.shape, "face": self.index, "width": self.width, "length": self.length,
                "size": self.area, "centroid": self.centroid, "into": into,
                "keep_edges": [ix.e(o) for o in self.keep], "remove_edges": [ix.e(o) for o in self.remove],
                "end_edges": sorted({ix.e(o) for o in self.end_edges}), **extra}


def _analyse_strip(ix: _Index, face: Any, max_width: float) -> _Strip | None:
    """A _Strip when the face is narrower than max_width everywhere (its `reason` is set when it cannot be collapsed);
    None when it is not a strip at all."""
    area, centroid = _area(face)
    loops = _loops(face)
    if loops is None or not loops or area <= 0:
        return None
    per = sum(ix.length(o) for loop in loops for o in loop)
    if per <= 0:
        return None
    est = 2.0 * area / per   # exact width of a long rectangle, half the base of a long triangle
    if est > max_width or per / 2.0 < MIN_ASPECT * est:
        return None
    s = _Strip(face, ix.f(face), area, centroid)
    s.length = per / 2.0
    s.width = est
    if any(K.BRep_Tool.Degenerated_s(K.as_edge(o)) for loop in loops for o in loop):
        s.reason = "its boundary has a degenerated (pole) edge"
        return s
    gaps: list[list[Any]] = [[], []]   # end edges after side 1 and after side 2, in loop order
    if len(loops) == 2:
        s.shape = "ring"
        sides = [loops[0], loops[1]]
    elif len(loops) == 1:
        loop = loops[0]
        n = len(loop)
        seen: dict[int, int] = {}
        for o in loop:
            seen[ix.e(o)] = seen.get(ix.e(o), 0) + 1
        is_end = [seen[ix.e(o)] > 1 or ix.length(o) <= END_FACTOR * est for o in loop]
        if all(is_end):
            return None   # a small face, not a strip
        if any(is_end):
            start = next(i for i in range(n) if is_end[i - 1] and not is_end[i])   # first edge of a run of side edges
            order = [(start + k) % n for k in range(n)]
            runs: list[list[Any]] = []
            ends: list[list[Any]] = []
            for i in order:
                if is_end[i]:
                    if len(ends) < len(runs):
                        ends.append([])
                    ends[-1].append(loop[i])
                else:
                    if len(runs) == len(ends):
                        runs.append([])
                    runs[-1].append(loop[i])
            if len(runs) == 2:
                sides, gaps = runs, ends
                if any(seen[ix.e(o)] > 1 for g in ends for o in g):
                    s.shape = "ring"
            elif len(runs) == 1 and len(runs[0]) >= 2:
                j = _balanced_split([ix.length(o) for o in runs[0]])
                sides, gaps = [runs[0][:j], runs[0][j:]], [[], ends[0]]
                s.shape = "wedge"
            else:
                s.reason = f"its boundary has {len(runs)} runs of long edges, not two sides"
                return s
        else:
            if n < 2 or n > MAX_LENS_EDGES:
                s.reason = "its boundary has no short end edges and too many edges to find two sides"
                return s
            lens = [ix.length(o) for o in loop]
            total, best, cut = sum(lens), math.inf, (0, 1)
            for i in range(n):
                run = 0.0
                for k in range(1, n):
                    run += lens[(i + k - 1) % n]
                    if abs(2 * run - total) < best:
                        best, cut = abs(2 * run - total), (i, k)
            i, k = cut
            rolled = [loop[(i + m) % n] for m in range(n)]
            sides = [rolled[:k], rolled[k:]]
            s.shape = "lens"
    else:
        s.reason = f"it has {len(loops)} boundary loops"
        return s

    s.width = _width(sides[0], sides[1])
    if s.width > max_width * (1 + 1e-9):
        return None   # narrow on average but wider than the limit somewhere: not a strip under this limit
    # the vertices at the two junctions of the sides (none for a ring of two loops)
    junctions: list[tuple[Any, Any, list[Any]]] = []   # (vertex ending one side, vertex starting the other, end edges)
    if len(loops) == 1:
        junctions = [(_ends(sides[0][-1])[1], _ends(sides[1][0])[0], gaps[0]),
                     (_ends(sides[1][-1])[1], _ends(sides[0][0])[0], gaps[1])]
        for a, b, gap in junctions:
            if not gap and not a.IsSame(b):
                s.reason = "its sides do not meet at a vertex"
                return s
    limit = 2.0 * max(s.width, 1e-12)
    options = []
    for keep, remove, flip in ((sides[0], sides[1], False), (sides[1], sides[0], True)):
        ok, why, merges = _plan_sides(ix, s.face, keep, remove, junctions, limit)
        if ok:
            nb = sum(_area(ix.faces[g - 1])[0] for g in {g for o in keep for g in ix.other_faces(o, face)})
            options.append((-len(keep), nb, flip, keep, remove, merges))
        else:
            s.reason = s.reason or why
    if not options:
        return s
    options.sort(key=lambda o: o[:3])
    _, _, _, s.keep, s.remove, s.merges = options[0]
    s.end_edges = [o for g in gaps for o in g]
    s.reason = ""
    return s


def _plan_sides(ix: _Index, face: Any, keep: list[Any], remove: list[Any], junctions: list[tuple[Any, Any, list[Any]]],
                limit: float) -> tuple[bool, str, list[tuple[int, int]]]:
    """Can the `remove` side be replaced by the `keep` side? Returns (ok, reason, vertex merges)."""
    fi = ix.f(face)
    keep_faces = {g for o in keep for g in ix.other_faces(o, face)}
    for o in remove:
        others = set(ix.other_faces(o, face))
        faces_on = {ix.f(g) for g in ix.edge_faces.FindFromKey(o)} if ix.edge_faces.Contains(o) else set()
        if not others or len(faces_on) < 2:
            return False, "one of its long edges is a free edge", []
        if others & keep_faces:
            return False, "the same face lies on both of its sides", []
        if fi in others:
            return False, "it touches itself along a long edge", []
    merges: list[tuple[int, int]] = []
    for a, b, gap in junctions:
        # a ends one side, b starts the other; which of them is on the kept side depends on the order
        on_keep = {ix.v(v) for o in keep for v in _ends(o)}
        target = ix.v(a) if ix.v(a) in on_keep else ix.v(b)
        if target not in on_keep:
            return False, "its sides do not meet", []
        for v in [a, b] + [x for o in gap for x in _ends(o)]:
            if ix.v(v) != target:
                merges.append((ix.v(v), target))
    if len(remove) == len(keep) and len(remove) > 1:
        # edge i of one side lies against edge n-1-i of the other: their inner vertices become one
        n = len(remove)
        for i in range(n - 1):
            v_r = _ends(remove[i])[1]
            v_k = _ends(keep[n - 1 - i])[0]
            if math.dist(_pnt(v_r), _pnt(v_k)) > limit:
                return False, "the vertices along its two sides do not face each other", []
            if ix.v(v_r) != ix.v(v_k):
                merges.append((ix.v(v_r), ix.v(v_k)))
    elif len(remove) != 1:
        return False, "its two sides are divided differently", []
    # a vertex of the removed side that is not merged into the kept side would be left hanging if other edges use it
    merged = {a for a, _ in merges}
    kept = {ix.v(v) for o in keep for v in _ends(o)}
    own = {ix.e(o) for o in remove} | {ix.e(o) for _, _, gap in junctions for o in gap}
    for o in remove:
        for v in _ends(o):
            vi = ix.v(v)
            if vi in merged or vi in kept:
                continue
            if set(ix.edges_at(vi)) - own:
                return False, "another edge ends in the middle of its removed side", []
    return True, "", sorted(set(merges))


def _short_edges(ix: _Index, max_length: float) -> list[dict[str, Any]]:
    out = []
    for i in range(1, ix.emap.Extent() + 1):
        e = ix.edge(i)
        if K.BRep_Tool.Degenerated_s(K.as_edge(e)):
            continue
        length = ix.length(e)
        if length > max_length:
            continue
        v0, v1 = _ends(e.Oriented(K.TopAbs_FORWARD))
        c = [(a + b) / 2 for a, b in zip(_pnt(v0), _pnt(v1))]
        item = {"kind": "short_edge", "edge": i, "length": length, "size": length, "centroid": c,
                "vertices": [ix.v(v0), ix.v(v1)], "reason": ""}
        if v0.IsSame(v1):
            item["reason"] = "it is a closed edge"
        out.append(item)
    return out


class _Union:
    def __init__(self) -> None:
        self.parent: dict[int, int] = {}

    def find(self, a: int) -> int:
        self.parent.setdefault(a, a)
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)   # the lowest index stays: deterministic

    def groups(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for a in self.parent:
            out.setdefault(self.find(a), []).append(a)
        return {r: sorted(m) for r, m in out.items() if len(m) > 1}


def _closes_an_edge(ix: _Index, merges: list[tuple[int, int]], gone: set[int]) -> bool:
    """Would these vertex merges leave an edge (not in `gone`) with both ends on one vertex although it had two?"""
    u = _Union()
    for a, b in merges:
        u.union(a, b)
    for members in u.groups().values():
        for vi in members:
            for ei in ix.edges_at(vi):
                if ei in gone:
                    continue
                v0, v1 = _ends(ix.edge(ei).Oriented(K.TopAbs_FORWARD))
                a, b = ix.v(v0), ix.v(v1)
                if a != b and u.find(a) == u.find(b):
                    return True
    return False


def _apply(ix: _Index, strips: list[_Strip], edges: list[dict[str, Any]]) -> tuple[Any, float]:
    """Collapse the given strips and short edges in one rebuild. Returns (new shape, largest vertex gap bridged).
    Raises ValueError with the reason when the result cannot be completed (a pcurve that cannot be built)."""
    rs = K.BRepTools_ReShape()
    u = _Union()
    bb = K.BRep_Builder()
    for s in strips:
        rs.Remove(s.face)
        for o in s.end_edges:
            rs.Remove(o.Oriented(K.TopAbs_FORWARD))
        if len(s.remove) == len(s.keep):
            n = len(s.remove)
            for i, o in enumerate(s.remove):
                rs.Replace(o, s.keep[n - 1 - i].Reversed())   # the two sides run in opposite directions round the loop
        else:
            w = K.TopoDS_Wire()
            bb.MakeWire(w)
            for k in s.keep:
                bb.Add(w, k.Reversed())
            rs.Replace(s.remove[0], w)
        for a, b in s.merges:
            u.union(a, b)
    for e in edges:
        rs.Remove(ix.edge(e["edge"]).Oriented(K.TopAbs_FORWARD))
        u.union(*e["vertices"])
    groups = u.groups()
    for root, members in groups.items():
        for m in members:
            if m != root:
                rs.Replace(ix.vertex(m).Oriented(K.TopAbs_FORWARD), ix.vertex(root).Oriented(K.TopAbs_FORWARD))
    result = rs.Apply(ix.shape)
    if result is None or result.IsNull():
        raise ValueError("the rebuilt shape is empty")

    # the kept side needs a pcurve on the face that lost the removed side (no surface changes: the 3D curve is projected)
    sae, sfe = K.ShapeAnalysis_Edge(), K.ShapeFix_Edge()
    for s in strips:
        kept = K.shape_map()
        for o in s.keep:
            kept.Add(rs.Apply(o.Oriented(K.TopAbs_FORWARD)))
        for g in {g for o in s.remove for g in ix.other_faces(o, s.face)}:
            new_face = rs.Apply(ix.faces[g - 1])
            if new_face is None or new_face.IsNull():
                raise ValueError("a face next to the strip was lost")
            f = K.as_face(new_face)
            ex = K.TopExp_Explorer(f, K.TopAbs_EDGE)
            while ex.More():
                e = K.as_edge(ex.Current())
                if kept.Contains(e):
                    if not sae.HasPCurve(e, f) and not sfe.FixAddPCurve(e, f, False, max(s.width, 1e-7)) \
                            and not sae.HasPCurve(e, f):
                        raise ValueError("the kept side could not be projected onto the neighbouring face")
                    dev = _pcurve_deviation(e, f)
                    if not math.isfinite(dev) or dev > 2.0 * s.width + 1e-7:
                        raise ValueError(f"the kept side lies {dev:.3g} away from the neighbouring face, more than "
                                         "the strip width")
                    bb.UpdateEdge(e, max(dev * 1.05, K.BRep_Tool.Tolerance_s(e)))
                ex.Next()

    # a merged vertex must reach the end of every curve that now ends in it
    gap = 0.0
    v_edges = K.ancestor_map()
    K.TopExp.MapShapesAndAncestors_s(result, K.TopAbs_VERTEX, K.TopAbs_EDGE, v_edges)
    for root in groups:
        v = K.as_vertex(ix.vertex(root))
        if not v_edges.Contains(v):
            continue
        p = _pnt(v)
        tol = K.BRep_Tool.Tolerance_s(v)
        for e in v_edges.FindFromKey(v):
            ef = K.as_edge(e.Oriented(K.TopAbs_FORWARD))
            tol = max(tol, K.BRep_Tool.Tolerance_s(ef))
            if K.BRep_Tool.Degenerated_s(ef):
                continue
            c = K.BRepAdaptor_Curve(ef)
            for vertex, t in ((K.TopExp.FirstVertex_s(ef, False), c.FirstParameter()),
                              (K.TopExp.LastVertex_s(ef, False), c.LastParameter())):
                if vertex.IsSame(v):
                    q = c.Value(t)
                    d = math.dist(p, (q.X(), q.Y(), q.Z()))
                    gap = max(gap, d)
                    tol = max(tol, d * 1.05)
        bb.UpdateVertex(v, tol)
    return result, gap


def _pcurve_deviation(edge: Any, face: Any, n: int = 23) -> float:
    """Largest distance between the edge's 3D curve and its pcurve on the face, at n points (BRepCheck's count)."""
    c = K.BRepAdaptor_Curve(edge)
    c2 = K.BRepAdaptor_Curve(edge, face)   # the curve on the surface
    t0, t1 = c.FirstParameter(), c.LastParameter()
    worst = 0.0
    for k in range(n):
        t = t0 + (t1 - t0) * k / (n - 1)
        worst = max(worst, c.Value(t).Distance(c2.Value(t)))
    return float(worst)


def _valid(before: Any, after: Any, volume_before: float, max_volume_change_percent: float) -> str:
    """"" when `after` is an acceptable replacement of `before`, else the reason."""
    if shapes.count(after, "body") != shapes.count(before, "body"):
        return "the number of bodies changed"
    if not K.BRepCheck_Analyzer(after).IsValid():
        return "OpenCASCADE's validity check (BRepCheck) fails on the result"
    v = shapes.mass_properties(after, 3)["mass"]
    if volume_before > 0 and abs(v - volume_before) / volume_before * 100.0 > max_volume_change_percent:
        return f"the volume would change by {abs(v - volume_before) / volume_before * 100.0:.3g} %"
    return ""


def find_candidates(shape: Any, max_width: float | None = None, max_length: float | None = None) -> dict[str, Any]:
    """What `collapse` would work on, without changing anything: {"strips": [...], "short_edges": [...]}.

    A strip entry: {"kind": "strip_face", "shape": "strip" | "wedge" | "ring" | "lens", "face": kernel index,
    "width": largest distance between its two sides, "length", "size": area, "centroid", "into": kernel indices of the
    faces that take its place, "keep_edges", "remove_edges", "end_edges", "reason": "" or why it cannot be collapsed}.
    A short-edge entry: {"kind": "short_edge", "edge", "length", "size", "centroid", "vertices", "reason"}; edges that
    are the end of a listed strip are not repeated."""
    ix = _Index(shape)
    strips = []
    if max_width and max_width > 0:
        for f in ix.faces:
            s = _analyse_strip(ix, f, max_width)
            if s is not None:
                strips.append(s)
    taken = {ix.e(o) for s in strips if not s.reason for o in s.end_edges + s.remove + s.keep}
    short = [e for e in _short_edges(ix, max_length) if e["edge"] not in taken] if max_length and max_length > 0 else []
    return {"strips": [s.data(ix, reason=s.reason) for s in strips], "short_edges": short}


def collapse(shape: Any, max_width: float | None = None, max_length: float | None = None,
             max_volume_change_percent: float = MAX_VOLUME_CHANGE_PERCENT) -> tuple[Any, dict[str, Any]]:
    """Collapse every strip face narrower than max_width and every edge shorter than max_length (model units; None or
    0 turns that kind off). Returns (shape, report); the shape is the input itself when nothing was collapsed.

    report: {"engine": "ocp", "max_width", "max_length", "collapsed": [entries of find_candidates plus "pass"],
    "skipped": [entries with "reason"], "max_deviation": the largest width / length / vertex gap bridged (the mesh
    leaves the original CAD by at most this, in the elements at a collapse), "body_deviation": {kernel index of a
    body something was collapsed on: the largest width / length bridged on it, or the largest vertex gap of its
    pass if that is more}, "counts_before", "counts_after",
    "volume_before", "volume_after", "volume_delta_percent", "area_before", "area_after", "passes", "seconds"}.
    Kernel indices in an entry are those of the shape of its pass (pass 1: the input shape).

    Strips come first; an edge that ends a strip goes with it. Strips that share a long edge are collapsed in later
    passes. Each pass is checked as a whole (BRepCheck, body count, volume change); when the check fails, the
    candidates are tried one after the other and the ones that break the body are skipped with the reason."""
    t0 = time.monotonic()
    counts_before = shapes.counts(shape)
    volume_before = shapes.mass_properties(shape, 3)["mass"]
    area_before = shapes.mass_properties(shape, 2)["mass"]
    collapsed: list[dict[str, Any]] = []
    skipped: dict[tuple[str, tuple[float, ...]], dict[str, Any]] = {}
    current = shape
    deviation = 0.0
    body_deviation: dict[int, float] = {}
    passes = 0

    def skip(entry: dict[str, Any], reason: str, n: int) -> None:
        key = (entry["kind"], tuple(round(c, 9) for c in entry["centroid"]))
        skipped[key] = {**entry, "reason": reason, "pass": n}

    for n in range(1, MAX_PASSES + 1):
        ix = _Index(current)
        strips: list[_Strip] = []
        deferred = 0
        if max_width and max_width > 0:
            used_sides: set[int] = set()
            used_ends: set[int] = set()
            found = [s for s in (_analyse_strip(ix, f, max_width) for f in ix.faces) if s is not None]
            for s in sorted(found, key=lambda s: (s.width, s.index)):
                if s.reason:
                    skip(s.data(ix), s.reason, n)
                    continue
                sides = {ix.e(o) for o in s.keep + s.remove}
                ends = {ix.e(o) for o in s.end_edges}
                if sides & (used_sides | used_ends) or ends & used_sides:
                    deferred += 1   # shares a long edge with a strip of this pass: next pass
                    continue
                merges = [m for t in strips for m in t.merges] + s.merges
                gone = {ix.e(o) for t in strips + [s] for o in t.remove + t.end_edges}
                if _closes_an_edge(ix, merges, gone):
                    skip(s.data(ix), "collapsing it would close a neighbouring edge onto itself", n)
                    continue
                strips.append(s)
                used_sides |= sides
                used_ends |= ends
        edges: list[dict[str, Any]] = []
        if max_length and max_length > 0 and not deferred:
            gone = {ix.e(o) for s in strips for o in s.remove + s.end_edges}
            busy = gone | {ix.e(o) for s in strips for o in s.keep}
            strip_faces = {s.index for s in strips}
            left: dict[tuple[int, int], int] = {}   # (face, loop) -> edges it still has
            loops_of: dict[int, list[tuple[int, int]]] = {}
            for fi, f in enumerate(ix.faces, start=1):
                for li, loop in enumerate(_loops(f) or []):
                    left[(fi, li)] = len(loop)
                    for o in loop:
                        loops_of.setdefault(ix.e(o), []).append((fi, li))
            for s in strips:   # the faces at the ends of a strip lose its end edges
                for ei in {ix.e(o) for o in s.end_edges}:
                    for k in loops_of.get(ei, []):
                        left[k] -= 1
            merges = [m for s in strips for m in s.merges]
            for e in _short_edges(ix, max_length):
                if e["edge"] in busy:
                    continue
                if e["reason"]:
                    skip(e, e["reason"], n)
                    continue
                where = [k for k in loops_of.get(e["edge"], []) if k[0] not in strip_faces]
                if len(where) != len(set(where)):
                    skip(e, "it is the seam of a closed face", n)
                    continue
                if any(left[k] < 4 for k in where):
                    skip(e, "a face would be left with fewer than three edges", n)
                    continue
                trial = merges + [tuple(e["vertices"])]
                if _closes_an_edge(ix, trial, gone | {x["edge"] for x in edges} | {e["edge"]}):
                    skip(e, "collapsing it would close a neighbouring edge onto itself", n)
                    continue
                edges.append(e)
                merges = trial
                for k in where:
                    left[k] -= 1
        if not strips and not edges:
            break
        passes = n

        def attempt(ss: list[_Strip], ee: list[dict[str, Any]]) -> tuple[Any, float, str]:
            try:
                res, gap = _apply(ix, ss, ee)
            except ValueError as err:
                return None, 0.0, str(err)
            return res, gap, _valid(current, res, volume_before, max_volume_change_percent)

        result, gap, why = attempt(strips, edges)
        done_s, done_e = strips, edges
        if why:
            # one candidate breaks the body: add them one at a time and keep those that leave it valid
            done_s, done_e, result, gap = [], [], None, 0.0
            for s in strips:
                res, g, bad = attempt(done_s + [s], done_e)
                if bad:
                    skip(s.data(ix), bad, n)
                else:
                    done_s, result, gap = done_s + [s], res, g
            for e in edges:
                res, g, bad = attempt(done_s, done_e + [e])
                if bad:
                    skip(e, bad, n)
                else:
                    done_e, result, gap = done_e + [e], res, g
        if result is None or not (done_s or done_e):
            break
        collapsed += [s.data(ix, **{"pass": n}) for s in done_s] + [{**e, "pass": n} for e in done_e]
        deviation = max([deviation, gap] + [s.width for s in done_s] + [e["length"] for e in done_e])
        # the bodies of this pass's collapses (body indices do not change: no body is added or removed)
        for bodies, size in ([(ix.face_bodies(s.index), s.width) for s in done_s]
                             + [(ix.edge_bodies(ix.edge(e["edge"])), e["length"]) for e in done_e]):
            for b in bodies:
                body_deviation[b] = max(body_deviation.get(b, 0.0), float(size), float(gap))
        current = result
    for c in collapsed:   # an entry skipped in one pass and collapsed in a later one is not a skip
        skipped.pop((c["kind"], tuple(round(x, 9) for x in c["centroid"])), None)
    volume_after = shapes.mass_properties(current, 3)["mass"] if collapsed else volume_before
    area_after = shapes.mass_properties(current, 2)["mass"] if collapsed else area_before
    report = {
        "engine": "ocp", "max_width": max_width or 0.0, "max_length": max_length or 0.0,
        "collapsed": collapsed, "skipped": list(skipped.values()), "max_deviation": deviation,
        "body_deviation": {int(b): float(d) for b, d in sorted(body_deviation.items())},
        "counts_before": counts_before, "counts_after": shapes.counts(current),
        "volume_before": volume_before, "volume_after": volume_after,
        "volume_delta_percent": (volume_after - volume_before) / volume_before * 100.0 if volume_before > 0 else 0.0,
        "area_before": area_before, "area_after": area_after, "passes": passes,
        "seconds": round(time.monotonic() - t0, 3),
    }
    return current, report

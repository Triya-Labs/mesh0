"""Mid-surface of a sheet body: one stitched shell with a thickness per face, or a refusal with a named reason
(KERNEL_API 5; Wave D PR-D1, general junctions PR-D2). Imports OCP: worker processes only.

Two methods. The one in this file is exact for bodies with one wall thickness whose walls meet at 90 degrees (an L, a
T, a rib, a lip, an end plate), and bodies with a single wall pair of any surface type (a plate, a tube, a spherical
cap). A body it refuses for its junctions, its thicknesses or a taper goes to the general method (junctions.py: any
angle, curved neighbours, bends, several thicknesses, tapers between two planes). A body neither takes is refused by
name and stays a solid; nothing partial is ever returned.

Method (thinwall.py finds the wall pairs first):

1. Each pair gives one piece of mid-surface: both faces are moved half the wall into the body and the piece is their
   overlap (the smaller face when one lies inside the other, a boolean common otherwise).
2. Every boundary edge of a piece is traced back to the edge of the body it came from and to the face across that
   edge. A convex edge is a free end of the wall (a rim, a hole). A concave edge to a face of another wall is a
   junction: the piece gets a strip there, the mid edge moved along that neighbour's inward normal by half the
   neighbour's wall, which lands it exactly on the neighbour's mid-surface. Where two strips meet at a corner of the
   piece a patch closes the corner. A concave edge to a face that has no partner means the wall runs into something
   that is not a wall (a boss, a thick region): the body is refused.
3. One general fuse joins and imprints all pieces, strips and patches (arguments in face order, so the result is
   repeatable), and faces of one surface are merged.
4. Checks: every face traces back to wall pairs, the faces form one connected shell, and every free edge is one that
   step 2 expected to be free. Anything else is a refusal.

Every simplification reports its delta: the report gives the area, the thickness table, the faces of the body without
a partner and the mass delta (area x thickness against the volume of the solid; a T junction counts its junction
volume twice, so a ribbed body comes out heavier).

Plain data out, local numbers from 1: `origin_faces` are faces of the body in kernel order (shapes.subshapes of the
solid); the faces of the mid-surface are numbered in the order of shapes.subshapes of the returned shape.
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes, thinwall

THICK_OVER_DIAGONAL = 0.03    # a wall above 3 % of the body's diagonal is not a shell wall
THICK_OVER_RADIUS = 0.2       # nor is a curved wall thicker than a fifth of its mid radius,
BEND_THICK_OVER_RADIUS = 1.6  # ... unless it is a bend between two walls: those carry the deflection as a shell up to here
#                               (inner radius an eighth of the wall; CalculiX S8R against C3D20R within 0.6 %, PR-D2)
PERPENDICULAR_TOL = 1e-6      # radians by which a junction may miss 90 degrees
SMOOTH_TOL = 1e-4             # radians under which two faces continue each other across an edge (a bend line)
MAX_VOLUME_MISMATCH = 0.05    # area x thickness of the shell against the volume of the solid
LENGTH_TOL = 1e-7             # coincidence of points and edges, as a fraction of the body's diagonal
FUZZY = 1e-8                  # fuzzy value of the booleans, as a fraction of the body's diagonal
BUDGET_S = 20.0               # one body; a body that needs longer is refused with reason "budget"
GENERAL_BUDGET_S = 20.0       # the general method on one body, after the rule for walls at 90 degrees refused it
MAX_LISTED = 20

REASONS = {
    "no_wall_pair": "the body is solid: no two of its faces are the opposite sides of a thin wall",
    "not_a_sheet": "the walls found are only a part of the body",
    "thick": "the wall is too thick for a shell against the size of the body",
    "thick_for_curvature": "a curved wall is too thick against its own radius (a fifth of the radius; a bend between two walls "
                           "may be as tight as an inner radius of an eighth of the wall)",
    "variable_thickness": "the thickness of a wall varies, and the wall is not a taper between two planes",
    "several_thicknesses": "the body has walls of more than one thickness, and they do not join as one shell",
    "thickness_step": "two walls of different thickness meet with one side flush: their mid-surfaces run side by side and do not meet",
    "junction_not_supported": "walls meet at a junction that is not supported (the mid-surface cannot be cut along it)",
    "attached_solid": "a wall runs into a part of the body that is not a wall (a boss or a thick region)",
    "overlap_failed": "the two sides of a wall could not be brought onto one mid-surface",
    "fuse_failed": "the pieces of the mid-surface could not be joined",
    "open_junction": "the mid-surface has an open edge where two walls should join",
    "not_one_shell": "the mid-surface does not come out as one connected shell",
    "volume_mismatch": "area x thickness of the mid-surface does not match the volume of the body",
    "budget": "the time budget of the mid-surface ran out",
    "error": "the mid-surface could not be built",
}
# refusals of the rule for walls at 90 degrees after which the general method (junctions.py, PR-D2) is tried
GENERAL_AFTER = ("junction_not_supported", "several_thicknesses", "variable_thickness", "thick_for_curvature", "overlap_failed",
                 "fuse_failed", "open_junction", "not_one_shell", "volume_mismatch")


class Refusal(Exception):
    """The body gets no mid-surface. code: a key of REASONS; faces: faces of the body to name (local numbers)."""

    def __init__(self, code: str, faces: list[int] | None = None, **numbers: Any):
        super().__init__(code)
        self.code = code
        self.faces = sorted(set(faces or []))
        self.numbers = numbers


def _xyz(v: Any) -> np.ndarray:
    return np.array([v.X(), v.Y(), v.Z()], dtype=float)


def _pnt(p: Any) -> Any:
    return K.gp_Pnt(float(p[0]), float(p[1]), float(p[2]))


def _unit(v: np.ndarray) -> np.ndarray | None:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-300 else None


def _area(shape: Any) -> float:
    return shapes.mass_properties(shape, 2)["mass"] if shapes.subshapes(shape, "face") else 0.0


class _Side:
    """A face of the body: its surface, outward normals, and its boundary edges with their boxes."""

    def __init__(self, index: int, shape: Any):
        self.index = index
        self.face = K.as_face(shape)
        self.adaptor = K.BRepAdaptor_Surface(self.face)
        self.type = K.enum_name(self.adaptor.GetType()).replace("GeomAbs_", "")
        self.flip = -1.0 if self.face.Orientation() == K.TopAbs_REVERSED else 1.0
        self.geom = K.BRep_Tool.Surface_s(self.face)
        self.plane_normal = None
        if self.type == "Plane":
            pos = self.adaptor.Plane().Position()
            self.plane_normal = _xyz(pos.Direction()) * (1.0 if pos.Direct() else -1.0) * self.flip
        self._edges: list[tuple[Any, np.ndarray]] | None = None

    def foot(self, p: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
        """(the nearest point of the face's surface to p, the outward normal there)."""
        proj = K.GeomAPI_ProjectPointOnSurf(_pnt(p), self.geom)
        if proj.NbPoints() < 1:
            return p, self.plane_normal
        q = _xyz(proj.NearestPoint())
        if self.plane_normal is not None:
            return q, self.plane_normal
        u, v = proj.LowerDistanceParameters()
        pr = K.BRepLProp_SLProps(self.adaptor, float(u), float(v), 1, 1e-9)
        return q, (_xyz(pr.Normal()) * self.flip if pr.IsNormalDefined() else None)

    def edges(self) -> list[tuple[Any, np.ndarray]]:
        """[(edge, its box [xmin .. zmax])] of the edges that bound the face (seams left out)."""
        if self._edges is None:
            seen, twice = K.shape_map(), K.shape_map()
            ex = K.TopExp_Explorer(self.face, K.TopAbs_EDGE)
            while ex.More():
                (twice if seen.Contains(ex.Current()) else seen).Add(ex.Current())
                ex.Next()
            self._edges = []
            for i in range(1, seen.Extent() + 1):
                e = K.as_edge(seen.FindKey(i))
                if twice.Contains(e) or K.BRep_Tool.Degenerated_s(e):
                    continue
                box = K.Bnd_Box()
                K.BRepBndLib.Add_s(e, box, False)
                self._edges.append((e, np.array(K.bbox_corners(box))))
        return self._edges

    def edge_at(self, p: np.ndarray, tol: float) -> Any | None:
        """The boundary edge of the face that passes through p, or None."""
        for e, box in self.edges():
            if np.any(p < box[:3] - tol) or np.any(p > box[3:] + tol):
                continue
            if _on(e, p, tol):
                return e
        return None


def _boundary_edges(face: Any) -> list[Any]:
    """The edges that bound a face, each once, seams and degenerate edges left out, in exploration order."""
    seen, twice = K.shape_map(), K.shape_map()
    ex = K.TopExp_Explorer(face, K.TopAbs_EDGE)
    while ex.More():
        (twice if seen.Contains(ex.Current()) else seen).Add(ex.Current())
        ex.Next()
    return [K.as_edge(seen.FindKey(i)) for i in range(1, seen.Extent() + 1)
            if not twice.Contains(seen.FindKey(i)) and not K.BRep_Tool.Degenerated_s(K.as_edge(seen.FindKey(i)))]


def _edge_points(edge: Any, fractions: tuple[float, ...]) -> list[np.ndarray]:
    c = K.BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()
    return [_xyz(c.Value(a + (b - a) * f)) for f in fractions]


def _state(face: Any, p: np.ndarray, tol: float) -> Any:
    """Where p lies in the face. p must be on the face's surface: the classifier projects it there without asking how far."""
    return K.BRepClass_FaceClassifier(face, _pnt(p), tol).State()


def _on(shape: Any, p: np.ndarray, tol: float) -> bool:
    """Whether the point lies on the face or edge (its distance to it is within tol)."""
    d = K.BRepExtrema_DistShapeShape(K.BRepBuilderAPI_MakeVertex(_pnt(p)).Vertex(), shape)
    return bool(d.IsDone() and d.Value() <= tol)


def _inside_points(face: Any, want: int = 2) -> list[np.ndarray]:
    """A few points strictly inside a face, from a fixed parameter lattice."""
    f = K.as_face(face)
    s = K.BRepAdaptor_Surface(f)
    u0, u1, v0, v1 = K.BRepTools.UVBounds_s(f)
    classifier = K.BRepClass_FaceClassifier()
    for m in (3, 7, 15, 31):
        out = []
        for i in range(m):
            for j in range(m):
                u, v = u0 + (u1 - u0) * (i + 0.5) / m, v0 + (v1 - v0) * (j + 0.5) / m
                classifier.Perform(f, K.gp_Pnt2d(u, v), 1e-9)
                if classifier.State() == K.TopAbs_IN:
                    out.append(_xyz(s.Value(u, v)))
        if len(out) >= want:
            # spread over the face: the first, the middle one, ...
            return [out[(k * (len(out) - 1)) // max(want - 1, 1)] for k in range(want)]
    return out


def _moved_in(side: _Side, d: float) -> Any:
    """The face moved by d into the body (against its outward normal)."""
    if side.plane_normal is not None:
        t = K.gp_Trsf()
        t.SetTranslation(K.gp_Vec(*(-side.plane_normal * d)))
        return K.as_face(K.BRepBuilderAPI_Transform(side.face, t, True).Shape())
    mk = K.BRepOffsetAPI_MakeOffsetShape()
    mk.PerformBySimple(side.face, -d)
    if not mk.IsDone():
        raise Refusal("overlap_failed", [side.index])
    got = shapes.subshapes(mk.Shape(), "face")
    if len(got) != 1:
        raise Refusal("overlap_failed", [side.index])
    return K.as_face(got[0])


def _within(inner: Any, outer: Any, tol: float) -> bool:
    """Whether face `inner` lies inside face `outer` of the same surface: no boundary point of inner is outside
    outer, and no boundary point of outer is strictly inside inner."""
    fr = (0.0, 0.17, 0.5, 0.83)
    for e in _boundary_edges(inner):
        for p in _edge_points(e, fr):
            if _state(outer, p, tol) == K.TopAbs_OUT:
                return False
    for e in _boundary_edges(outer):
        for p in _edge_points(e, fr):
            if _state(inner, p, tol) == K.TopAbs_IN:
                return False
    return True


def _overlap(a: Any, b: Any, tol: float, fuzzy: float) -> list[Any]:
    """The faces of the overlap of two faces of one surface."""
    if _within(a, b, tol):
        return [a]
    if _within(b, a, tol):
        return [b]
    args, tools = K.List_TopoDS_Shape(), K.List_TopoDS_Shape()
    args.Append(a)
    tools.Append(b)
    op = K.BRepAlgoAPI_Common()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetFuzzyValue(fuzzy)
    op.Build()
    if not op.IsDone():
        return []
    return [K.as_face(f) for f in shapes.subshapes(op.Shape(), "face")]


def _key(p: np.ndarray, tol: float) -> tuple[int, int, int]:
    return tuple(int(round(float(x) / tol)) for x in p)   # type: ignore[return-value]


def _strip(mid: Any, edge: Any, points: list[np.ndarray], vectors: list[np.ndarray], planar: bool, tol: float) -> tuple[Any, np.ndarray, np.ndarray] | None:
    """The strip swept by an edge of the piece `mid` when each of its points moves by the junction vector, with the
    vector at the edge's start and at its end. vectors: the junction vector at `points` (near the start, the middle,
    near the end of the edge). A constant vector gives a prism; on a flat piece a circle whose vector is radial gives
    a ring or a ring sector in the same plane. None when this version cannot build it."""
    vm = vectors[1]
    c = K.BRepAdaptor_Curve(edge)
    circle = K.enum_name(c.GetType()) == "GeomAbs_Circle"
    if all(np.linalg.norm(v - vm) <= tol for v in vectors):
        surface = K.BRepAdaptor_Surface(mid)
        if K.enum_name(surface.GetType()) == "GeomAbs_Cylinder":
            # a circle of a cylinder moved along the axis: a face of the same cylinder, so that the merge joins the
            # two (a prism of the circle would be a surface of extrusion, which it does not)
            cyl = surface.Cylinder()
            axis = _xyz(cyl.Axis().Direction())
            h = float(vm @ axis)
            c2 = K.BRepAdaptor_Curve2d(edge, mid)
            t0, t1 = c2.FirstParameter(), c2.LastParameter()
            uv = [c2.Value(t) for t in (t0, 0.5 * (t0 + t1), t1)]
            v0 = uv[1].Y()
            if np.linalg.norm(vm - axis * h) <= tol and all(abs(q.Y() - v0) <= tol for q in uv) and abs(uv[2].X() - uv[0].X()) > 1e-12:
                f = K.BRepBuilderAPI_MakeFace(cyl, min(uv[0].X(), uv[2].X()), max(uv[0].X(), uv[2].X()), v0 + min(0.0, h), v0 + max(0.0, h))
                if f.IsDone():
                    return f.Face(), vm, vm
        return K.BRepPrimAPI_MakePrism(edge, K.gp_Vec(*vm)).Shape(), vm, vm
    if not planar or not circle:
        return None
    circ = c.Circle()
    centre, r1 = _xyz(circ.Location()), circ.Radius()
    a, b = c.FirstParameter(), c.LastParameter()
    radii = []
    for p, v in zip(points, vectors):
        q = p + v - centre
        if np.linalg.norm(np.cross(q, p - centre)) > tol * max(r1, 1.0):   # not radial
            return None
        radii.append(float(np.linalg.norm(q)))
    r2 = radii[1]
    if max(abs(r - r2) for r in radii) > tol or r2 <= tol or abs(r2 - r1) <= tol:
        return None
    other = K.gp_Circ(circ.Position(), r2)

    def sector(t0: float, t1: float) -> Any:
        e1 = K.BRepBuilderAPI_MakeEdge(circ, t0, t1).Edge()
        e2 = K.BRepBuilderAPI_MakeEdge(other, t0, t1).Edge()
        q = [_xyz(K.BRepAdaptor_Curve(e).Value(t)) for e in (e1, e2) for t in (t0, t1)]   # e1(t0), e1(t1), e2(t0), e2(t1)
        w = K.BRepBuilderAPI_MakeWire(e1, K.BRepBuilderAPI_MakeEdge(_pnt(q[1]), _pnt(q[3])).Edge(), e2,
                                      K.BRepBuilderAPI_MakeEdge(_pnt(q[2]), _pnt(q[0])).Edge())
        if not w.IsDone():
            return None
        f = K.BRepBuilderAPI_MakeFace(w.Wire(), True)
        return f.Face() if f.IsDone() else None

    if abs((b - a) - 2.0 * math.pi) <= 1e-9:    # a full circle: two half rings
        parts = [sector(a, a + math.pi), sector(a + math.pi, b)]
    else:
        parts = [sector(a, b)]
    if any(p is None for p in parts):
        return None
    want = abs(r2 * r2 - r1 * r1) * (b - a) / 2.0
    if abs(sum(_area(p) for p in parts) - want) > 1e-6 * max(want, 1e-300):
        return None
    ends = [(_xyz(c.Value(x)) - centre) * ((r2 - r1) / r1) for x in (a, b)]
    if len(parts) == 1:
        return parts[0], ends[0], ends[1]
    comp = K.TopoDS_Compound()
    builder = K.BRep_Builder()
    builder.MakeCompound(comp)
    for p in parts:
        builder.Add(comp, p)
    return comp, ends[0], ends[1]


def _patch(o: np.ndarray, a: np.ndarray, da: np.ndarray, b: np.ndarray, db: np.ndarray, tol: float) -> Any | None:
    """The flat patch that closes the corner o of a piece between two strips: a and b are the junction vectors of
    the two edges at o, da and db the directions of those edges. Its far corner is where the two moved edges meet."""
    if np.linalg.norm(np.cross(a, b)) <= tol * max(float(np.linalg.norm(a)), float(np.linalg.norm(b))):
        return None
    den = float(da @ b)
    if abs(den) <= 1e-12 * float(np.linalg.norm(b)):
        return None
    x = o + a + da * (float(b @ b) - float(a @ b)) / den
    poly = K.BRepBuilderAPI_MakePolygon()
    for q in (o, o + a, x, o + b):
        poly.Add(_pnt(q))
    poly.Close()
    if not poly.IsDone():
        return None
    f = K.BRepBuilderAPI_MakeFace(poly.Wire(), True)
    return f.Face() if f.IsDone() else None


def check_walls(walls: dict[str, Any]) -> None:
    """Raise the Refusal that the wall report alone decides: not a sheet, thick, tapered, several thicknesses."""
    if walls["class"] == "solid":
        raise Refusal("no_wall_pair")
    if walls["class"] != "sheet":
        raise Refusal("not_a_sheet", walls["unpaired_faces"], wall_volume_share=walls["wall_volume_share"])
    thickest = max(walls["pairs"], key=lambda p: p["thickness"])
    if walls["wall_over_diagonal"] > THICK_OVER_DIAGONAL:
        raise Refusal("thick", thickest["faces"], thickness=thickest["thickness"], wall_over_diagonal=walls["wall_over_diagonal"],
                      limit=THICK_OVER_DIAGONAL)
    for p in walls["pairs"]:
        if p["radius"] is not None and p["thickness"] > THICK_OVER_RADIUS * p["radius"]:
            raise Refusal("thick_for_curvature", p["faces"], thickness=p["thickness"], radius=p["radius"], limit=THICK_OVER_RADIUS)
    for p in walls["pairs"]:
        if p["spread"] > thinwall.CONSTANT_SPREAD:
            raise Refusal("variable_thickness", p["faces"], thickness=p["thickness"], spread=p["spread"])
    if len(walls["walls"]) > 1:
        raise Refusal("several_thicknesses", [f for p in walls["pairs"] for f in p["faces"]],
                      thinnest=walls["walls"][0]["thickness"], thickest=walls["walls"][-1]["thickness"])


def _build(solid: Any, walls: dict[str, Any], budget_s: float) -> tuple[Any, dict[str, Any]]:
    t_start = time.monotonic()
    check_walls(walls)
    diag = walls["diagonal"]
    tol = LENGTH_TOL * diag
    fuzzy = FUZZY * diag
    sides = {k: _Side(k, f) for k, f in enumerate(shapes.subshapes(solid, "face"), start=1)}
    index = K.shape_map()
    for s in sides.values():
        index.Add(s.face)
    anc = K.ancestor_map()
    K.TopExp.MapShapesAndAncestors_s(solid, K.TopAbs_EDGE, K.TopAbs_FACE, anc)
    wall_of: dict[int, float] = {}
    partners: dict[int, set[int]] = {}
    for p in walls["pairs"]:
        a, b = p["faces"]
        wall_of[a] = wall_of[b] = p["thickness"]
        partners.setdefault(a, set()).add(b)
        partners.setdefault(b, set()).add(a)
    edge_faces = set(walls["edge_faces"])
    inside = K.BRepClass3d_SolidClassifier(solid)
    eps = 1e-4 * diag

    def across(side: _Side, other: int, p: np.ndarray) -> tuple[str, int | None, np.ndarray | None]:
        """What lies across the boundary of `side` at p (a point of the mid-surface edge): (kind, neighbour face,
        junction vector). kind: "none" (p is not on the boundary of this side), "free", "smooth", "abut" (the end of
        another wall stands here) or "junction"."""
        q, n_s = side.foot(p)
        e = side.edge_at(q, tol * 10.0)
        if e is None or n_s is None:
            return "none", None, None
        near = sorted({index.FindIndex(f) for f in anc.FindFromKey(e)} - {side.index})
        if not near:
            return "none", None, None
        h = sides[near[0]]
        if h.index == other:
            return "free", h.index, None
        _, n_h = h.foot(q)
        if n_h is None:
            raise Refusal("junction_not_supported", [side.index, h.index])
        dot = float(n_s @ n_h)
        if dot >= math.cos(SMOOTH_TOL):
            return "smooth", h.index, None
        out = _unit(n_s - n_h)
        inside.Perform(_pnt(q + out * eps), tol)
        if inside.State() != K.TopAbs_IN:     # a convex edge: the wall ends here
            return "free", h.index, None
        if h.index in wall_of:
            if abs(dot) > PERPENDICULAR_TOL:
                raise Refusal("junction_not_supported", [side.index, h.index], angle_degrees=math.degrees(math.acos(max(-1.0, min(1.0, -dot)))))
            return "junction", h.index, -n_h * (0.5 * wall_of[h.index])
        if h.index in edge_faces:
            return "abut", h.index, None
        raise Refusal("attached_solid", [h.index])

    def classify(a: _Side, b: _Side, p: np.ndarray) -> tuple[str, np.ndarray | None, list[int]]:
        got = [across(a, b.index, p), across(b, a.index, p)]
        got = [g for g in got if g[0] != "none"]
        if not got:
            raise Refusal("junction_not_supported", [a.index, b.index])
        junctions = [g for g in got if g[0] == "junction"]
        if junctions:
            if len(junctions) == 2 and np.linalg.norm(junctions[0][2] - junctions[1][2]) > tol:
                raise Refusal("junction_not_supported", [a.index, b.index, junctions[0][1], junctions[1][1]])
            return "junction", junctions[0][2], [junctions[0][1]]
        for kind in ("abut", "smooth", "free"):
            if any(g[0] == kind for g in got):
                return kind, None, []
        return "free", None, []

    pieces: list[tuple[Any, int]] = []          # (face or strip, index of its pair)
    expected_free: list[Any] = []               # edges that may be free in the result
    n_strips = n_patches = 0
    for k, pair in enumerate(walls["pairs"]):
        if time.monotonic() - t_start > budget_s:
            raise Refusal("budget", seconds=budget_s)
        a, b = sides[pair["faces"][0]], sides[pair["faces"][1]]
        half = 0.5 * pair["thickness"]
        mids = _overlap(_moved_in(a, half), _moved_in(b, half), tol, fuzzy)
        if not mids:
            raise Refusal("overlap_failed", [a.index, b.index])
        planar = a.type == "Plane"
        for mid in mids:
            pieces.append((mid, k))
            corners: dict[tuple[int, int, int], list[tuple[np.ndarray, np.ndarray, np.ndarray]]] = {}   # corner -> (o, vector, edge direction)
            free_at: set[tuple[int, int, int]] = set()
            sides_of_strips: list[tuple[np.ndarray, np.ndarray]] = []
            for e in _boundary_edges(mid):
                p0, pq, pm, pr, p1 = _edge_points(e, (0.0, 0.25, 0.5, 0.75, 1.0))
                kind, vm, _ = classify(a, b, pm)
                for p in (pq, pr):
                    if classify(a, b, p)[0] != kind:
                        raise Refusal("junction_not_supported", [a.index, b.index])
                if kind == "free":
                    expected_free.append(e)
                    free_at.update((_key(p0, tol * 10), _key(p1, tol * 10)))
                if kind != "junction":
                    continue
                # the junction vector near the two ends: the neighbour's normal there, by the same rule
                near = _edge_points(e, (1e-3, 0.5, 1.0 - 1e-3))
                vectors = [classify(a, b, p)[1] for p in near]
                vectors = [vm if v is None else v for v in vectors]
                made = _strip(mid, e, near, vectors, planar, tol)
                if made is None:
                    raise Refusal("junction_not_supported", [a.index, b.index])
                strip, v_start, v_end = made
                pieces.append((strip, k))
                n_strips += 1
                if np.linalg.norm(p0 - p1) <= tol:
                    continue     # a closed edge has no ends
                for p, v, inner in ((p0, v_start, pq), (p1, v_end, pr)):
                    corners.setdefault(_key(p, tol * 10), []).append((p, v, _unit(inner - p)))
                    sides_of_strips.append((p, v))
            for key, items in corners.items():
                if len(items) == 2:
                    (o, va, da), (_, vb, db) = items
                    if np.linalg.norm(np.cross(va, vb)) <= tol * float(np.linalg.norm(va)):
                        continue     # the two strips continue each other
                    patch = _patch(o, va, da, vb, db, tol) if planar else None
                    if patch is None:
                        raise Refusal("junction_not_supported", [a.index, b.index])
                    pieces.append((patch, k))
                    n_patches += 1
                elif len(items) > 2:
                    raise Refusal("junction_not_supported", [a.index, b.index])
            # the end of a strip continues a free edge of the piece: it may be free too
            for p, v in sides_of_strips:
                if _key(p, tol * 10) in free_at and np.linalg.norm(v) > tol:
                    expected_free.append(K.BRepBuilderAPI_MakeEdge(_pnt(p), _pnt(p + v)).Edge())

    marks = [(q, k) for piece, k in pieces for f in shapes.subshapes(piece, "face") for q in _inside_points(f)]
    if len(pieces) > 1:
        op = K.BOPAlgo_Builder()
        op.SetFuzzyValue(fuzzy)
        op.SetRunParallel(False)
        for piece, _ in pieces:
            op.AddArgument(piece)
        op.Perform()
        if op.HasErrors():
            raise Refusal("fuse_failed")
        # sewn into a shell first: on loose faces the merge below stops half way. Non-manifold, so that an edge
        # shared by three faces (a T junction) stays one edge
        sew = K.BRepBuilderAPI_Sewing(tol, True, True, True, True)
        sew.Add(op.Shape())
        sew.Perform()
        unify = K.ShapeUpgrade_UnifySameDomain(sew.SewedShape(), True, True, False)
        unify.AllowInternalEdges(True)    # a rib that ends inside a wall leaves its junction line inside that wall's face
        unify.SetLinearTolerance(tol)
        unify.SetAngularTolerance(1e-8)
        unify.Build()
        result = unify.Shape()
    else:
        result = pieces[0][0]
    faces = [K.as_face(f) for f in shapes.subshapes(result, "face")]
    if not faces:
        raise Refusal("fuse_failed")

    # every face traces back to wall pairs
    boxes = []
    for f in faces:
        box = K.Bnd_Box()
        K.BRepBndLib.Add_s(f, box, False)
        boxes.append(np.array(K.bbox_corners(box)))
    origin: list[set[int]] = [set() for _ in faces]
    for q, k in marks:
        for i, f in enumerate(faces):
            if np.any(q < boxes[i][:3] - tol) or np.any(q > boxes[i][3:] + tol):
                continue
            if _on(f, q, tol):
                origin[i].add(k)
    if any(not o for o in origin):
        raise Refusal("fuse_failed")

    # edges: how often faces use each (an edge inside a face, the junction line of a rib that ends there, has the
    # face on both sides and counts twice; so does a seam), which are free, and which faces hang together
    uses: dict[int, list[int]] = {}
    emap = K.shape_map()
    for i, f in enumerate(faces):
        ex = K.TopExp_Explorer(f, K.TopAbs_EDGE)
        while ex.More():
            e = ex.Current()
            twice = e.Orientation() not in (K.TopAbs_FORWARD, K.TopAbs_REVERSED)
            uses.setdefault(emap.Add(e), []).extend([i, i] if twice else [i])
            ex.Next()
    parent = list(range(len(faces)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    n_edges = n_free = n_junction = 0
    open_at: list[int] = []
    for i in sorted(uses):
        e = K.as_edge(emap.FindKey(i))
        if K.BRep_Tool.Degenerated_s(e):
            continue
        users = uses[i]
        n_edges += 1
        for u in users[1:]:
            parent[root(u)] = root(users[0])
        if len(users) >= 3:
            n_junction += 1
        if len(users) != 1:
            continue
        n_free += 1
        pm = _edge_points(e, (0.5,))[0]
        if not any(_on(x, pm, tol * 10.0) for x in expected_free):
            open_at.extend(f for k in origin[users[0]] for f in walls["pairs"][k]["faces"])
    if open_at:
        raise Refusal("open_junction", open_at)
    if len({root(i) for i in range(len(faces))}) != 1:
        raise Refusal("not_one_shell", shells=len({root(i) for i in range(len(faces))}))

    rows = []
    total = shell_volume = 0.0
    for i, f in enumerate(faces):
        ks = sorted(origin[i])
        t = walls["pairs"][ks[0]]["thickness"]
        ar = _area(f)
        total += ar
        shell_volume += ar * t
        rows.append({"index": i + 1, "type": K.enum_name(K.BRepAdaptor_Surface(f).GetType()).replace("GeomAbs_", ""), "thickness": t,
                     "origin_faces": sorted({x for k in ks for x in walls["pairs"][k]["faces"]}), "area": ar})
    delta = (shell_volume - walls["volume"]) / walls["volume"]
    if abs(delta) > MAX_VOLUME_MISMATCH:
        raise Refusal("volume_mismatch", mass_delta_percent=100.0 * delta, limit_percent=100.0 * MAX_VOLUME_MISMATCH)
    table: list[dict[str, Any]] = []
    for r in rows:
        row = next((x for x in table if x["thickness"] == r["thickness"]), None)
        if row is None:
            row = {"thickness": r["thickness"], "faces": 0, "area": 0.0}
            table.append(row)
        row["faces"] += 1
        row["area"] += r["area"]
    return result, {"status": "shell", "reason": None, "faces": rows, "face_count": len(rows), "edges": n_edges, "free_edges": n_free,
                    "junction_edges": n_junction, "area": total, "thickness": walls["thickness"], "thickness_table": table,
                    "volume": walls["volume"], "shell_volume": shell_volume, "mass_delta_percent": 100.0 * delta,
                    "edge_faces": list(walls["edge_faces"]), "unpaired_faces": list(walls["unpaired_faces"]),
                    "pairs": len(walls["pairs"]), "strips": n_strips, "patches": n_patches}


def refused(code: str, faces: list[int] | None = None, **numbers: Any) -> dict[str, Any]:
    """The report of a body without a mid-surface."""
    return {"status": "refused", "reason": {"code": code, "faces": list(faces or [])[:MAX_LISTED], "count": len(faces or []),
                                            "numbers": {k: float(v) for k, v in numbers.items() if isinstance(v, (int, float))}},
            "method": None, "faces": [], "face_count": 0, "edges": 0, "free_edges": 0, "junction_edges": 0, "area": 0.0, "thickness": None,
            "thickness_table": [], "volume": None, "shell_volume": None, "mass_delta_percent": None, "edge_faces": [],
            "unpaired_faces": [], "pairs": 0, "strips": 0, "patches": 0}


def build(solid: Any, walls: dict[str, Any] | None = None, budget_s: float = BUDGET_S,
          general_s: float | None = None) -> tuple[Any | None, dict[str, Any]]:
    """(the mid-surface of the body as a shape of faces, its report), or (None, the report of the refusal).

    walls: the body's wall report (thinwall.analyse_body); computed here when not given.
    Two methods, in this order: the exact rule for walls of one thickness that meet at 90 degrees ("square", PR-D1,
    within budget_s), and for a body that rule refuses for its junctions, its thicknesses or a taper the general
    method ("general", junctions.py, PR-D2, within general_s; None: GENERAL_BUDGET_S; 0: not tried, the answer is
    then the first method's alone and its reason says "general": "not_tried"). A body the first method takes comes
    out exactly as it did before the second existed.
    Report: {"status": "shell" | "refused",
     "reason": None | {"code" (a key of REASONS), "faces": faces of the body in the way, "count", "numbers", "first":
               the code of the square rule's refusal when the general method was tried after it},
     "method": "square" | "general" | None,
     "faces": [{"index", "type", "thickness" (on a tapered face: its mean), "origin_faces": the faces of the body it
                lies between, "area", and on a tapered face "thickness_field": {"kind": "linear", "point", "value",
                "gradient", "min", "max", "vertices": [{"point", "thickness"}]} (see thickness_at), on a bend tighter
                than a fifth of its radius "bend": {"radius", "thickness_over_radius"}}],
     "face_count", "edges", "free_edges" (used by one face), "junction_edges" (used by three or more),
     "area", "thickness" (the one wall thickness; None when there are several or a taper), "thickness_table":
     [{"thickness", "faces", "area", and "tapered": True on the row of a tapered wall (its thickness is the mean)}],
     "volume" (of the solid), "shell_volume" (sum of area x thickness), "mass_delta_percent" (shell against solid),
     "edge_faces", "unpaired_faces" (faces of the body without a partner: rims and hole walls, and all others),
     "pairs", "strips", "patches", "seconds", "seconds_general" (of them, in the general method)}"""
    t0 = time.monotonic()
    first: Refusal | None = None
    try:
        walls = walls or thinwall.analyse_body(solid)
        shape, report = _build(solid, walls, budget_s)
        report["method"] = "square"
    except Refusal as r:
        first = r
        shape, report = None, _refusal(r, walls)
    except Exception as e:   # OpenCASCADE raised: no shell, and the reason says so
        shape, report = None, refused("error")
        report["reason"]["detail"] = f"{type(e).__name__}: {e}"
    report["seconds_general"] = 0.0
    if first is not None and first.code in GENERAL_AFTER:
        allowed = GENERAL_BUDGET_S if general_s is None else general_s
        if allowed <= 0.0:
            report["reason"]["general"] = "not_tried"
        else:
            shape, report = build_general(solid, walls, allowed, first=first.code)
    report["seconds"] = round(time.monotonic() - t0, 3)
    return shape, report


def _refusal(r: Refusal, walls: dict[str, Any] | None) -> dict[str, Any]:
    report = refused(r.code, r.faces, **r.numbers)
    if walls is not None:
        report.update(volume=walls["volume"], edge_faces=list(walls["edge_faces"]), unpaired_faces=list(walls["unpaired_faces"]),
                      pairs=len(walls["pairs"]))
    return report


def build_general(solid: Any, walls: dict[str, Any], budget_s: float = GENERAL_BUDGET_S, first: str | None = None) -> tuple[Any | None, dict[str, Any]]:
    """The general method alone (junctions.py), with the report of build(). first: the code the rule for walls at 90
    degrees refused the body with, kept in the reason of a refusal."""
    from . import junctions

    t0 = time.monotonic()
    try:
        shape, report = junctions.build(solid, walls, budget_s)
    except Refusal as r:
        shape, report = None, _refusal(r, walls)
    except Exception as e:
        shape, report = None, refused("error")
        report["reason"]["detail"] = f"{type(e).__name__}: {e}"
    if first and report["reason"] is not None:
        report["reason"]["first"] = first
    report["seconds_general"] = report["seconds"] = round(time.monotonic() - t0, 3)
    return shape, report


def thickness_at(face_row: dict[str, Any], point: Any) -> float:
    """The wall thickness of a face of the mid-surface at a point of it (a node of its mesh): the face's one thickness,
    or the value of its linear field on a tapered face."""
    field = face_row.get("thickness_field")
    if not field:
        return float(face_row["thickness"])
    d = np.asarray(point, dtype=float) - np.array(field["point"], dtype=float)
    return float(field["value"] + d @ np.array(field["gradient"], dtype=float))


def brep_digest(shape: Any) -> str:
    """sha256 of the shape written as BREP (the kernel's own writer and format version): equal for equal results."""
    import hashlib
    import os
    import tempfile

    fd, path = tempfile.mkstemp(suffix=".brep", prefix="mesh0_mid_")
    os.close(fd)
    try:
        shapes.write_brep(shape, path)
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    finally:
        os.unlink(path)

"""Mid-surface with general junctions: walls that meet at any angle, against curved neighbours, with more than one
wall thickness, and tapered walls (KERNEL_API 5, Wave D PR-D2). Imports OCP: worker processes only.

midsurface.build tries its exact rule for walls that meet at 90 degrees first (PR-D1). A body that rule refuses for
its junctions, its thicknesses or a taper comes here. The answer has the same form: one stitched shell with a
thickness per face, or a refusal with a named reason; nothing partial.

Method (thinwall.py finds the wall pairs first):

1. Each pair has a mid-surface: the surface of one side moved half the wall into the body (a plane, a cylinder, a
   cone, ... where the side is one; an offset surface otherwise), or the bisecting plane of a tapered pair of planes.
   The piece of the pair is a face of that surface a few wall thicknesses larger than the wall, cut by the body. So a
   piece ends exactly on the rims of the body, and at a junction it runs on in its own surface, through the
   neighbour's wall.
2. Where a wall ends on a neighbour and its own rim starts (the tip of a rib), the piece is cut square to the junction
   line, so that it does not spread sideways inside the neighbour. Where two walls of one mid-surface meet at a step in
   thickness, both pieces are cut at the step.
3. One general fuse splits all pieces where they cross (arguments in pair order, so the result is repeatable). A
   fragment is kept when it holds a part of its own wall (a point with both sides of the pair at half the wall);
   what lies past a neighbour's mid-surface holds none and is dropped.
4. Checks: one connected shell; every free edge lies on a face of the body that is not the side of a wall (a rim, a
   hole) or on one of the cuts of step 2; no face mixes two thicknesses; area x thickness matches the volume. Anything
   else is a refusal.

Not built here (refused by name): a step in thickness with one side flush (the two mid-surfaces are parallel and do
not meet), a tapered wall that is not between two planes, a free-form wall whose surface ends at the junction.
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes, thinwall
from . import midsurface as M

EXTEND = 3.0                  # a piece reaches this many times the thickest wall past its own wall
MIN_JUNCTION_ANGLE = math.radians(5.0)    # two walls under this angle do not make a junction line
MAX_TAPER_ANGLE = math.radians(20.0)      # between the two planes of a tapered wall (the pairing allows no more)
SAMPLES = 12                  # points looked at in a fragment
MAX_TRIES = 4000              # points of the sequence tried for them
EDGE_SAMPLES = 25             # points per edge when the parameter range of a wall is measured
FUZZY_LADDER_FREE = (1e-6, M.FUZZY, 1e-7)    # fuzzy values tried on a body with a free-form wall, as fractions of the diagonal
RETRY = ("open_junction", "not_one_shell", "fuse_failed", "overlap_failed")
ELEMENTARY = ("Plane", "Cylinder", "Cone", "Sphere", "Torus")


def _span(x: np.ndarray, period: float | None) -> tuple[float, float, bool]:
    """(lowest, highest, all the way round) of parameter values; on a periodic direction the values are taken round
    the largest gap."""
    if period is None:
        return float(x.min()), float(x.max()), False
    y = np.sort(np.mod(x, period))
    gaps = np.diff(np.concatenate([y, [y[0] + period]]))
    k = int(np.argmax(gaps))
    if gaps[k] < 0.1 * period:
        return 0.0, period, True
    if k == len(y) - 1:
        return float(y[0]), float(y[-1]), False
    return float(y[k + 1]), float(y[k] + period), False


def _edge_samples(face: Any, n: int = EDGE_SAMPLES) -> list[np.ndarray]:
    fr = tuple(i / (n - 1) for i in range(n))
    return [p for e in M._boundary_edges(face) for p in M._edge_points(e, fr)]


def _offset_surface(side: M._Side, distance: float) -> Any:
    """The surface of the side moved by `distance` into the body: the equal elementary surface where there is one,
    an offset surface otherwise (of the side's own basis, so that an offset of an offset stays one step)."""
    geom = side.geom
    if geom.IsKind("Geom_RectangularTrimmedSurface"):
        geom = geom.BasisSurface()
    value = -side.flip * distance
    if geom.IsKind("Geom_OffsetSurface"):
        geom, value = geom.BasisSurface(), value + geom.Offset()
    if abs(value) <= 1e-15:
        return geom
    off = K.Geom_OffsetSurface(geom, value)
    same = off.Surface()
    return same if same is not None else off


def _room(side: M._Side) -> float:
    """How far the natural surface of a side reaches past the face, as the smallest margin in parameter space
    (infinite for a plane, a cylinder, ...): the side with more room carries the mid-surface of a free-form wall."""
    if side.type in ELEMENTARY:
        return math.inf
    geom = side.geom
    if geom.IsKind("Geom_OffsetSurface"):
        geom = geom.BasisSurface()
    n0, n1, m0, m1 = geom.Bounds()
    u0, u1, v0, v1 = K.BRepTools.UVBounds_s(side.face)
    out = []
    for lo, hi, a, b, periodic in ((n0, n1, u0, u1, geom.IsUPeriodic()), (m0, m1, v0, v1, geom.IsVPeriodic())):
        if periodic or not (math.isfinite(lo) and math.isfinite(hi)):
            continue
        out += [(a - lo) / max(b - a, 1e-300), (hi - b) / max(b - a, 1e-300)]
    return min(out) if out else math.inf


class _Wall:
    """One wall pair in the general builder: its two sides, its mid-surface and its thickness (a number, or a linear
    field on a tapered wall)."""

    def __init__(self, k: int, pair: dict[str, Any], a: M._Side, b: M._Side, diag: float):
        self.k = k
        self.a, self.b = a, b
        self.exact = bool(pair["exact"])
        self.thickness = float(pair["thickness"])
        self.radius = None if pair.get("radius") is None else float(pair["radius"])
        self.bend = False          # runs on smoothly into another wall along an edge: a bend between walls
        self.loose = M.LENGTH_TOL * diag * 10.0 if self.exact else max(M.LENGTH_TOL * diag * 10.0, 1e-3 * self.thickness)
        self.normal: np.ndarray | None = None      # tapered wall: the normal of the bisecting plane (towards side a)
        self.origin: np.ndarray | None = None      # ... and a point of it
        self.gradient = np.zeros(3)
        self.surface: Any = None
        self.ridges: list[tuple[Any, _Wall, np.ndarray]] = []    # (edge, neighbour wall, a point of this wall's bulk)
        self.cutters: list[Any] = []
        self.needs: list[tuple[np.ndarray, float]] = []     # (a point of a junction line, how far the piece must run past it)
        tapered = (a.plane_normal is not None and b.plane_normal is not None
                   and float(np.linalg.norm(np.cross(a.plane_normal, b.plane_normal))) > thinwall.PARALLEL_TOL)
        if tapered:
            angle = math.asin(min(1.0, float(np.linalg.norm(np.cross(a.plane_normal, b.plane_normal)))))
            if angle > MAX_TAPER_ANGLE or float(a.plane_normal @ b.plane_normal) > 0:
                raise M.Refusal("variable_thickness", [a.index, b.index], thickness=self.thickness, spread=pair["spread"])
            n = M._unit(a.plane_normal - b.plane_normal)
            pa, pb = M._xyz(a.adaptor.Plane().Location()), M._xyz(b.adaptor.Plane().Location())
            # from a point of side a along -n to side b: the middle of that segment lies on the bisecting plane
            reach = float((pb - pa) @ b.plane_normal) / float(-n @ b.plane_normal)
            self.normal, self.origin = n, pa - n * (0.5 * reach)
            self.surface = K.Geom_Plane(M._pnt(self.origin), K.gp_Dir(*n))
            g = -2.0 * a.plane_normal / float(n @ a.plane_normal)
            self.gradient = g - n * float(g @ n)        # in the mid-surface: the same values on it
        elif pair["spread"] > thinwall.CONSTANT_SPREAD:
            raise M.Refusal("variable_thickness", [a.index, b.index], thickness=self.thickness, spread=pair["spread"])
        else:
            base = a if _room(a) >= _room(b) else b
            self.surface = _offset_surface(base, 0.5 * self.thickness)

    @property
    def tapered(self) -> bool:
        return self.normal is not None

    def mid_points(self) -> list[np.ndarray]:
        """A few points of the wall's mid-surface: points of side a, moved half the wall into the body."""
        out = []
        for p in M._inside_points(self.a.face, 3):
            if self.normal is None:
                _, n = self.a.foot(p)
                if n is not None:
                    out.append(p - n * (0.5 * self.thickness))
            else:
                out.append(p - self.normal * float((p - self.origin) @ self.normal))
        return out

    def thickness_at(self, q: np.ndarray) -> float:
        """The wall thickness at a point of the mid-surface (measured along the mid-surface's normal on a taper)."""
        if self.normal is None:
            return self.thickness
        pa = M._xyz(self.a.adaptor.Plane().Location())
        return 2.0 * float((pa - q) @ self.a.plane_normal) / float(self.normal @ self.a.plane_normal)

    def feet(self, q: np.ndarray) -> list[tuple[M._Side, np.ndarray, float]]:
        """[(side, the point of the side's surface straight across the wall from q, its distance from q)]."""
        out = []
        for s, sign in ((self.a, 1.0), (self.b, -1.0)):
            if self.normal is None:
                foot, _ = s.foot(q)
            else:
                d = self.normal * sign
                den = float(d @ s.plane_normal)
                if abs(den) < 1e-12:
                    return []
                foot = q + d * (float((M._xyz(s.adaptor.Plane().Location()) - q) @ s.plane_normal) / den)
            out.append((s, foot, float(np.linalg.norm(foot - q))))
        return out

    def side_of(self, q: np.ndarray) -> float:
        """Signed distance of q from this wall's mid-surface (the sign is the surface's own, the same for every q)."""
        proj = K.GeomAPI_ProjectPointOnSurf(M._pnt(q), self.surface)
        if proj.NbPoints() < 1:
            return 0.0
        foot = M._xyz(proj.NearestPoint())
        u, v = proj.LowerDistanceParameters()
        p, du, dv = K.gp_Pnt(), K.gp_Vec(), K.gp_Vec()
        self.surface.D1(u, v, p, du, dv)
        n = M._unit(np.cross(M._xyz(du), M._xyz(dv)))
        return float((q - foot) @ n) if n is not None else 0.0

    def holds(self, q: np.ndarray, reach: float) -> bool:
        """Whether q, a point of the mid-surface, is a point of this wall: both sides lie straight across, half the
        wall away, and q is not past the mid-surface of a wall this one meets at a ridge."""
        feet = self.feet(q)
        if len(feet) != 2:
            return False
        if self.normal is None:
            if any(abs(d - 0.5 * self.thickness) > self.loose for _, _, d in feet):
                return False
        elif abs(feet[0][2] - feet[1][2]) > self.loose or feet[0][2] <= 0.0:
            return False
        if not all(M._on(s.face, foot, self.loose) for s, foot, _ in feet):
            return False
        for edge, other, bulk in self.ridges:
            if not M._on(edge, q, reach):
                continue
            s0, s1 = other.side_of(bulk), other.side_of(q)
            if abs(s1) > self.loose and s0 * s1 < 0.0:
                return False
        return True

    def piece(self, margin: float, tol: float) -> Any:
        """A face of the wall's mid-surface that covers the wall, `margin` more on every side, and at every junction
        line of the wall what it takes to reach the neighbour's mid-surface (self.needs)."""
        surf = self.surface
        u_period = surf.UPeriod() if surf.IsUPeriodic() else None
        v_period = surf.VPeriod() if surf.IsVPeriodic() else None

        def params(p: np.ndarray) -> tuple[float, float] | None:
            proj = K.GeomAPI_ProjectPointOnSurf(M._pnt(p), surf)
            return proj.LowerDistanceParameters() if proj.NbPoints() >= 1 else None

        uv = [x for s in (self.a, self.b) for p in _edge_samples(s.face) if (x := params(p)) is not None]
        if len(uv) < 3:
            raise M.Refusal("overlap_failed", [self.a.index, self.b.index])
        uv = np.array(uv)
        u0, u1, u_all = _span(uv[:, 0], u_period)
        v0, v1, v_all = _span(uv[:, 1], v_period)
        # length per unit of parameter, at its smallest over the wall
        su = sv = math.inf
        p, du, dv = K.gp_Pnt(), K.gp_Vec(), K.gp_Vec()
        for u in np.linspace(u0, u1, 5):
            for v in np.linspace(v0, v1, 5):
                surf.D1(float(u), float(v), p, du, dv)
                if du.Magnitude() > 0.0:
                    su = min(su, du.Magnitude())
                if dv.Magnitude() > 0.0:
                    sv = min(sv, dv.Magnitude())
        if not (math.isfinite(su) and math.isfinite(sv)):
            raise M.Refusal("overlap_failed", [self.a.index, self.b.index])
        lo = [u0 - margin / su, v0 - margin / sv]
        hi = [u1 + margin / su, v1 + margin / sv]
        for q, need in self.needs:
            x = params(q)
            if x is None:
                continue
            for k, (value, scale, period, a0) in enumerate(((x[0], su, u_period, u0), (x[1], sv, v_period, v0))):
                if period is not None:      # the value in the turn of the wall's own range
                    value = a0 + math.remainder(value - a0, period) if abs(math.remainder(value - a0, period)) < 0.5 * period else value
                    if value < lo[k] - 0.5 * period:
                        value += period
                    elif value > hi[k] + 0.5 * period:
                        value -= period
                lo[k] = min(lo[k], value - need / scale)
                hi[k] = max(hi[k], value + need / scale)
        n0, n1, m0, m1 = surf.Bounds()
        if u_all or (u_period is not None and hi[0] - lo[0] >= u_period):
            lo[0], hi[0] = (n0, n1) if math.isfinite(n0) and math.isfinite(n1) else (0.0, u_period)
        elif u_period is None:
            lo[0], hi[0] = max(lo[0], n0), min(hi[0], n1)
        if v_all or (v_period is not None and hi[1] - lo[1] >= v_period):
            lo[1], hi[1] = (m0, m1) if math.isfinite(m0) and math.isfinite(m1) else (0.0, v_period)
        elif v_period is None:
            lo[1], hi[1] = max(lo[1], m0), min(hi[1], m1)
        mk = K.BRepBuilderAPI_MakeFace(surf, lo[0], hi[0], lo[1], hi[1], tol)
        if not mk.IsDone():
            raise M.Refusal("overlap_failed", [self.a.index, self.b.index])
        return mk.Face()


def _halton(i: int, base: int) -> float:
    f, r = 1.0, 0.0
    while i > 0:
        f /= base
        r += f * (i % base)
        i //= base
    return r


def _inside(face: Any, want: int = SAMPLES) -> list[np.ndarray]:
    """Up to `want` points strictly inside a face, spread evenly over it: the first points of a fixed low-discrepancy
    sequence in the face's parameter box that fall inside. (A regular lattice puts all its points of a frame-shaped
    face at one distance from the frame's edges.)"""
    f = K.as_face(face)
    s = K.BRepAdaptor_Surface(f)
    u0, u1, v0, v1 = K.BRepTools.UVBounds_s(f)
    classifier = K.BRepClass_FaceClassifier()
    out: list[np.ndarray] = []
    for i in range(1, MAX_TRIES + 1):
        u, v = u0 + (u1 - u0) * _halton(i, 2), v0 + (v1 - v0) * _halton(i, 3)
        classifier.Perform(f, K.gp_Pnt2d(u, v), 1e-9)
        if classifier.State() == K.TopAbs_IN:
            out.append(M._xyz(s.Value(u, v)))
            if len(out) >= want:
                break
    return out


def _quad(o: np.ndarray, a: np.ndarray, b: np.ndarray) -> Any | None:
    """The flat face o, o + a, o + a + b, o + b."""
    poly = K.BRepBuilderAPI_MakePolygon()
    for q in (o, o + a, o + a + b, o + b):
        poly.Add(M._pnt(q))
    poly.Close()
    if not poly.IsDone():
        return None
    f = K.BRepBuilderAPI_MakeFace(poly.Wire(), True)
    return f.Face() if f.IsDone() else None


def _split(faces: list[Any], cutters: list[Any], fuzzy: float) -> list[Any]:
    args, tools = K.List_TopoDS_Shape(), K.List_TopoDS_Shape()
    for f in faces:
        args.Append(f)
    for c in cutters:
        tools.Append(c)
    op = K.BRepAlgoAPI_Splitter()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetFuzzyValue(fuzzy)
    op.SetRunParallel(False)
    op.Build()
    if not op.IsDone():
        raise M.Refusal("fuse_failed")
    return [K.as_face(f) for f in shapes.subshapes(op.Shape(), "face")]


def check_walls(walls: dict[str, Any]) -> None:
    """Raise the Refusal that the wall report alone decides for the general builder: not a sheet, or too thick. (Thick
    against its own curve is decided in _build, which knows the bends.)"""
    if walls["class"] == "solid":
        raise M.Refusal("no_wall_pair")
    if walls["class"] != "sheet":
        raise M.Refusal("not_a_sheet", walls["unpaired_faces"], wall_volume_share=walls["wall_volume_share"])
    thickest = max(walls["pairs"], key=lambda p: p["thickness"])
    if walls["wall_over_diagonal"] > M.THICK_OVER_DIAGONAL:
        raise M.Refusal("thick", thickest["faces"], thickness=thickest["thickness"], wall_over_diagonal=walls["wall_over_diagonal"],
                        limit=M.THICK_OVER_DIAGONAL)


def build(solid: Any, walls: dict[str, Any], budget_s: float) -> tuple[Any, dict[str, Any]]:
    """(the mid-surface, its report) by the general method; raises midsurface.Refusal.

    A body with a free-form wall is tried again with a wider fuzzy value when its pieces do not join: the kernel finds
    the line where two offset surfaces cross at one tolerance and misses it at another."""
    t_start = time.monotonic()
    free_form = any(t not in ELEMENTARY for p in walls["pairs"] for t in p["surface"].split("/")) or any(p["surface"] == "Mixed" for p in walls["pairs"])
    last: M.Refusal | None = None
    for fuzzy in (FUZZY_LADDER_FREE if free_form else (M.FUZZY,)):
        try:
            shape, report = _build(solid, walls, budget_s - (time.monotonic() - t_start), fuzzy * walls["diagonal"], free_form)
            report["fuzzy"] = fuzzy
            return shape, report
        except M.Refusal as r:
            if last is None or r.code == "budget":
                last = r
            if r.code not in RETRY:
                break
    assert last is not None
    raise last


def _build(solid: Any, walls: dict[str, Any], budget_s: float, fuzzy: float, grow_rims: bool) -> tuple[Any, dict[str, Any]]:
    t_start = time.monotonic()

    def clock() -> None:
        if time.monotonic() - t_start > budget_s:
            raise M.Refusal("budget", seconds=budget_s)

    check_walls(walls)
    diag = walls["diagonal"]
    tol = M.LENGTH_TOL * diag
    eps = 1e-4 * diag
    sides = {k: M._Side(k, f) for k, f in enumerate(shapes.subshapes(solid, "face"), start=1)}
    index = K.shape_map()
    for s in sides.values():
        index.Add(s.face)
    anc = K.ancestor_map()
    K.TopExp.MapShapesAndAncestors_s(solid, K.TopAbs_EDGE, K.TopAbs_FACE, anc)
    wall_list = [_Wall(k, p, sides[p["faces"][0]], sides[p["faces"][1]], diag) for k, p in enumerate(walls["pairs"])]
    walls_of: dict[int, list[_Wall]] = {}
    for w in wall_list:
        walls_of.setdefault(w.a.index, []).append(w)
        walls_of.setdefault(w.b.index, []).append(w)
    edge_faces = set(walls["edge_faces"])
    reach = EXTEND * max(w.thickness for w in wall_list)
    inside = K.BRepClass3d_SolidClassifier(solid)

    # ---- the edges of the body between a side of a wall and what lies across: junction, ridge, rim, step
    def kind_of(s: M._Side, h: M._Side, e: Any) -> tuple[str, np.ndarray, np.ndarray, np.ndarray] | None:
        """(smooth | concave | convex, the middle of the edge, the normals of s and h there)."""
        pm = M._edge_points(e, (0.5,))[0]
        _, n_s = s.foot(pm)
        _, n_h = h.foot(pm)
        if n_s is None or n_h is None:
            return None
        if float(n_s @ n_h) >= math.cos(M.SMOOTH_TOL):
            return "smooth", pm, n_s, n_h
        out = M._unit(n_s - n_h)
        inside.Perform(M._pnt(pm + out * eps), tol)
        return ("concave" if inside.State() == K.TopAbs_IN else "convex"), pm, n_s, n_h

    def across_of(s: M._Side, e: Any) -> M._Side | None:
        near = sorted({index.FindIndex(f) for f in anc.FindFromKey(e)} - {s.index})
        return sides[near[0]] if near else None

    def same_surface(w1: _Wall, w2: _Wall) -> bool | None:
        """True: the mid-surface of w2 is the mid-surface of w1; None: the two run side by side at one distance (a
        step with one side flush); False: neither."""
        gaps = [abs(w2.side_of(q)) for q in w1.mid_points()]
        if not gaps:
            return False
        if max(gaps) <= w1.loose + w2.loose:
            return True
        return None if max(gaps) - min(gaps) <= w1.loose + w2.loose else False

    def through_wall(s: M._Side, e: Any, n_mid: np.ndarray, depth: float) -> list[Any]:
        """The edge e of side s swept along the side's normal through a wall of thickness `depth` (from a quarter above
        the side to a quarter below the other side), and the same run on straight past both ends of the edge: the
        faces a piece is cut with."""
        c = K.BRepAdaptor_Curve(e)
        ends = []
        for t, sign in ((c.FirstParameter(), -1.0), (c.LastParameter(), 1.0)):
            p, d = K.gp_Pnt(), K.gp_Vec()
            c.D1(t, p, d)
            ends.append((M._xyz(p), M._unit(M._xyz(d) * sign)))
        out = []
        if np.linalg.norm(ends[0][0] - ends[1][0]) > tol:
            for p, tangent in ends:
                _, n = s.foot(p)
                quad = _quad(p + n * (0.25 * depth), tangent * reach, -n * (1.5 * depth)) if n is not None and tangent is not None else None
                if quad is not None:
                    out.append(quad)
        normals = [s.foot(p)[1] for p in M._edge_points(e, (0.0, 0.25, 0.5, 0.75, 1.0))]
        if all(n is not None and np.linalg.norm(n - n_mid) <= 1e-9 for n in normals):
            top = K.BRepBuilderAPI_Transform(e, _shift(n_mid * (0.25 * depth)), True).Shape()
            return out + [K.BRepPrimAPI_MakePrism(top, K.gp_Vec(*(-n_mid * (1.5 * depth)))).Shape()]
        if K.enum_name(c.GetType()) == "GeomAbs_Circle" and normals[0] is not None:
            # a circle whose normals turn with it: the through-wall segment at its start, turned about the circle's axis
            p0 = M._xyz(c.Value(c.FirstParameter()))
            seg = K.BRepBuilderAPI_MakeEdge(M._pnt(p0 + normals[0] * (0.25 * depth)), M._pnt(p0 - normals[0] * (1.25 * depth))).Edge()
            rev = K.BRepPrimAPI_MakeRevol(seg, c.Circle().Axis(), c.LastParameter() - c.FirstParameter())
            if rev.IsDone():
                return out + [rev.Shape()]
        raise M.Refusal("junction_not_supported", [s.index])

    junction_edges: dict[int, list[tuple[Any, M._Side, np.ndarray, np.ndarray]]] = {}     # side -> [(edge, neighbour, n_s, n_h)]
    rim_edges: dict[int, list[Any]] = {}
    for s in sides.values():
        if s.index not in walls_of:
            continue
        for e, _ in s.edges():
            clock()
            h = across_of(s, e)
            if h is None or any(w.a is h or w.b is h for w in walls_of[s.index]):
                continue
            got = kind_of(s, h, e)
            if got is None:
                raise M.Refusal("junction_not_supported", [s.index, h.index])
            kind, pm, n_s, n_h = got
            if kind == "smooth":
                # two walls that run on into each other (a bend line, two faces of one plane): each piece ends there
                others = [w for w in walls_of.get(h.index, []) if w not in walls_of[s.index]]
                for w in walls_of[s.index]:
                    w.bend = w.bend or any(abs(o.thickness - w.thickness) <= w.loose + o.loose for o in others)
                if others and s.index < h.index:
                    cutter = through_wall(s, e, n_s, max(w.thickness for w in walls_of[s.index] + others))
                    for w in walls_of[s.index] + others:
                        w.cutters += cutter
                continue
            h_walls = [w for w in walls_of.get(h.index, []) if w not in walls_of[s.index]]
            if kind == "concave" and h_walls:
                angle = math.acos(max(-1.0, min(1.0, float(n_s @ n_h))))
                if angle < MIN_JUNCTION_ANGLE:
                    continue
                junction_edges.setdefault(s.index, []).append((e, h, n_s, n_h))
                for q in M._edge_points(e, (0.0, 0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0)):
                    _, ns = s.foot(q)
                    _, nh = h.foot(q)
                    if ns is None or nh is None:
                        continue
                    cos = max(-1.0, min(1.0, float(ns @ nh)))
                    sin = max(math.sqrt(1.0 - cos * cos), math.sin(MIN_JUNCTION_ANGLE))
                    for w in walls_of[s.index]:
                        # along the wall from under the junction line to the neighbour's mid-surface, and half as much again
                        run = abs(0.5 * max(o.thickness for o in h_walls) - cos * 0.5 * w.thickness) / sin
                        w.needs.append((q - ns * (0.5 * w.thickness), min(1.5 * run + 0.5 * w.thickness, reach)))
            elif kind == "convex" and h_walls:
                # a ridge: the two mid-surfaces cross under it, and each wall's own region reaches a little past the
                # crossing. `bulk` is a point of this wall well away from the ridge
                tangent = M._unit(np.cross(n_s, np.cross(n_s, n_h)))     # in s, across the edge
                if tangent is None:
                    continue
                if s.plane_normal is None:
                    inward = None
                else:
                    step = 2.0 * reach
                    inward = tangent if M._state(s.face, pm + tangent * eps, tol) == K.TopAbs_IN else -tangent
                for w in walls_of[s.index]:
                    for o in h_walls:
                        bulk = pm - n_s * (0.5 * w.thickness) + (inward * step if inward is not None else 0.0)
                        w.ridges.append((e, o, bulk))
                rim_edges.setdefault(s.index, []).append(e)
            elif kind == "convex":
                rim_edges.setdefault(s.index, []).append(e)
            elif h.index in edge_faces or h.index in walls["unpaired_faces"]:
                # concave, to a face that is not the side of a wall: the rim of a wall that stands here (nothing to
                # do), a step up to a thicker wall of the same mid-surface (cut there), or a part that is not a wall
                risen = []
                for e2, _ in h.edges():
                    s2 = across_of(h, e2)
                    if s2 is None or s2 is s or s2.index not in walls_of:
                        continue
                    k2 = kind_of(h, s2, e2)
                    if k2 is not None and k2[0] == "convex":
                        risen += [o for o in walls_of[s2.index] if o not in walls_of[s.index]]
                verdicts = [(o, same_surface(w, o)) for w in walls_of[s.index] for o in risen]
                steps = [(o, v) for o, v in verdicts if v is not False]
                if any(v is None for _, v in steps):
                    raise M.Refusal("thickness_step", [s.index, h.index])
                if steps:
                    # the cut: the edge of the step swept through the wall
                    depth = max(max(o.thickness for o, _ in steps), max(w.thickness for w in walls_of[s.index]))
                    cutter = through_wall(s, e, n_s, depth)
                    for w in walls_of[s.index] + [o for o, _ in steps]:
                        w.cutters += cutter
                elif h.index not in edge_faces:
                    raise M.Refusal("attached_solid", [h.index])

    # ---- thin against its own curve: a curved wall carries as a shell up to a fifth of its radius; a bend between two
    # walls much further (measured), and says so on its faces
    for w in wall_list:
        if w.radius is not None and w.thickness > (M.BEND_THICK_OVER_RADIUS if w.bend else M.THICK_OVER_RADIUS) * w.radius:
            raise M.Refusal("thick_for_curvature", [w.a.index, w.b.index], thickness=w.thickness, radius=w.radius,
                            limit=M.BEND_THICK_OVER_RADIUS if w.bend else M.THICK_OVER_RADIUS, bend=1.0 if w.bend else 0.0)

    # ---- where a junction line ends and the rim of the same side starts, the piece must not spread sideways inside
    # the neighbour. Where the rim is the neighbour's rim too (both walls end there), the cut continues the rim; where
    # the neighbour runs on (the tip of a rib), the cut is square to the junction line
    def grows(w: _Wall) -> bool:
        """Whether the piece of the wall is cut by the whole surface of each rim, not by the rim face alone (free-form walls)."""
        return grow_rims and not (w.a.type in ELEMENTARY and w.b.type in ELEMENTARY)

    def end_points(e: Any) -> list[np.ndarray]:
        return M._edge_points(e, (0.0, 1.0))

    cut_lines: list[Any] = []
    for si, items in junction_edges.items():
        s = sides[si]
        rims = [(p, e) for e in rim_edges.get(si, []) for p in end_points(e)]
        for e, h, n_s, n_h in items:
            p0, p1 = end_points(e)
            if np.linalg.norm(p0 - p1) <= tol:
                continue
            for v in (p0, p1):
                rim = next((r for p, r in rims if np.linalg.norm(v - p) <= tol * 10.0), None)
                if rim is None:
                    continue
                _, ns = s.foot(v)
                _, nh = h.foot(v)
                if ns is None or nh is None:
                    continue
                into = M._unit(-nh + ns * float(nh @ ns))     # in the side, square to the junction line, into the neighbour
                if into is None:
                    continue
                down = -ns
                flush = False
                r = across_of(s, rim)
                if r is not None and any(across_of(r, e2) is h and (k2 := kind_of(r, h, e2)) is not None and k2[0] == "convex" for e2, _ in r.edges()):
                    _, nr = r.foot(v)
                    a, b = (M._unit(x - nr * float(x @ nr)) for x in (into, down)) if nr is not None else (None, None)
                    if a is not None and b is not None:
                        into, down = a, b
                        flush = True
                for w in walls_of[si]:
                    if flush and grows(w):
                        continue      # the piece is cut by the whole rim surface there
                    thick_h = max(o.thickness for o in walls_of[h.index])
                    sin = max(math.sin(math.acos(max(-1.0, min(1.0, float(ns @ nh))))), 0.2)
                    # it starts a quarter of the wall back from the junction line: against a curved neighbour the rim
                    # of the wall ends on an arc, a little above the ends of the line
                    back = 0.25 * w.thickness
                    quad = _quad(v - down * (0.25 * w.thickness) - into * back, into * ((thick_h + w.thickness) / sin + back), down * (1.5 * w.thickness))
                    if quad is not None:
                        w.cutters.append(quad)
                        cut_lines.append(quad)

    # ---- the pieces: the face of each wall's mid-surface, cut by the faces of the body next to the wall that are not
    # sides of a wall (rims, hole walls) and by the wall's cuts; the fragments that hold a part of the wall
    wall_faces = set(walls_of)
    pieces: list[tuple[Any, _Wall]] = []
    for w in wall_list:
        clock()
        tools = list(w.cutters)
        seen = set()
        for s in (w.a, w.b):
            for e, _ in s.edges():
                h = across_of(s, e)
                if h is not None and h.index not in wall_faces and h.index not in seen:
                    seen.add(h.index)
                    tools.append(_grown(h, reach, tol) if grows(w) else h.face)
        face = w.piece(0.5 * w.thickness + 10.0 * tol, tol)
        got = _split([face], tools, fuzzy) if tools else [face]
        got = [f for f in got if any(w.holds(q, reach) for q in _inside(f))]
        if not got:
            raise M.Refusal("overlap_failed", [w.a.index, w.b.index])
        pieces += [(f, w) for f in got]

    # ---- one fuse; a fragment is kept by the wall it holds a part of
    kept: list[tuple[Any, _Wall, list[np.ndarray]]] = []
    if len(pieces) > 1:
        op = K.BOPAlgo_Builder()
        op.SetFuzzyValue(fuzzy)
        op.SetRunParallel(False)
        for f, _ in pieces:
            op.AddArgument(f)
        op.Perform()
        if op.HasErrors():
            raise M.Refusal("fuse_failed")
        clock()
        fragments = K.shape_map()
        owners: dict[int, list[_Wall]] = {}
        for f, w in pieces:
            images = list(op.Modified(f))
            if not images and not op.IsDeleted(f):
                images = [f]
            for g in images:
                for x in shapes.subshapes(g, "face"):
                    got = owners.setdefault(fragments.Add(x), [])
                    if w not in got:
                        got.append(w)
        for i in sorted(owners):
            clock()
            f = K.as_face(fragments.FindKey(i))
            points = _inside(f)
            holders = [(w, [q for q in points if w.holds(q, reach)]) for w in owners[i]]
            holders = [(w, qs) for w, qs in holders if qs]
            if not holders:
                continue
            if len({round(w.thickness / tol) for w, _ in holders}) > 1 or (len(holders) > 1 and any(w.tapered for w, _ in holders)):
                raise M.Refusal("thickness_step", [x for w, _ in holders for x in (w.a.index, w.b.index)])
            kept.append((f, holders[0][0], holders[0][1]))
    else:
        f, w = pieces[0]
        kept.append((f, w, [q for q in _inside(f) if w.holds(q, reach)]))
    if not kept:
        raise M.Refusal("fuse_failed")

    marks = [(q, w) for _, w, qs in kept for q in qs]
    if len(kept) > 1:
        comp = K.TopoDS_Compound()
        builder = K.BRep_Builder()
        builder.MakeCompound(comp)
        for f, _, _ in kept:
            builder.Add(comp, f)
        sew = K.BRepBuilderAPI_Sewing(tol, True, True, True, True)
        sew.Add(comp)
        sew.Perform()
        sewn = sew.SewedShape()
        result = _unified(sewn, tol)
        if _mixed(result, marks, tol):
            result = sewn       # faces of one surface with two thicknesses would have been merged: keep them apart
    else:
        result = kept[0][0]
    faces = [K.as_face(f) for f in shapes.subshapes(result, "face")]
    if not faces:
        raise M.Refusal("fuse_failed")

    origin = _origins(faces, marks, tol)
    if any(not o for o in origin):
        raise M.Refusal("fuse_failed")
    if any(len({round(w.thickness / tol) for w in o}) > 1 for o in origin):
        raise M.Refusal("thickness_step", [x for o in origin for w in o for x in (w.a.index, w.b.index)])

    # ---- edges: free ones must be rims of the body or the cuts at the tips of junction lines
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

    not_walls = [s for s in sides.values() if s.index not in wall_faces]
    n_edges = n_free = n_junction = 0
    open_at: list[int] = []
    where: np.ndarray | None = None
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
        clock()
        if not all(any(M._on(x.face, q, tol * 100.0) for x in not_walls) or any(M._on(c, q, tol * 100.0) for c in cut_lines)
                   for q in M._edge_points(e, (0.25, 0.5, 0.75))):
            open_at.extend(x for w in origin[users[0]] for x in (w.a.index, w.b.index))
            where = where if where is not None else M._edge_points(e, (0.5,))[0]
    if open_at:
        raise M.Refusal("open_junction", open_at, x=float(where[0]), y=float(where[1]), z=float(where[2]), open_edges=float(len(open_at) // 2))
    if len({root(i) for i in range(len(faces))}) != 1:
        raise M.Refusal("not_one_shell", shells=len({root(i) for i in range(len(faces))}))

    rows = []
    total = shell_volume = 0.0
    for i, f in enumerate(faces):
        w = sorted(origin[i], key=lambda x: x.k)[0]
        props = shapes.mass_properties(f, 2)
        ar = props["mass"]
        centre = np.array(props["centroid"], dtype=float)
        t = w.thickness_at(centre)      # a linear field: its value at the centroid is its mean over the face
        total += ar
        shell_volume += ar * t
        row = {"index": i + 1, "type": K.enum_name(K.BRepAdaptor_Surface(f).GetType()).replace("GeomAbs_", ""), "thickness": t,
               "origin_faces": sorted({x for o in origin[i] for x in (o.a.index, o.b.index)}), "area": ar}
        if w.tapered:
            at = [M._xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v))) for v in shapes.subshapes(f, "vertex")]
            values = [w.thickness_at(p) for p in at]
            row["thickness_field"] = {"kind": "linear", "point": [float(x) for x in centre], "value": t, "gradient": [float(x) for x in w.gradient],
                                      "min": float(min(values)), "max": float(max(values)),
                                      "vertices": [{"point": [float(x) for x in p], "thickness": float(v)} for p, v in zip(at, values)]}
        if w.radius is not None and w.thickness > M.THICK_OVER_RADIUS * w.radius:
            row["bend"] = {"radius": w.radius, "thickness_over_radius": w.thickness / w.radius}
        rows.append(row)
    delta = (shell_volume - walls["volume"]) / walls["volume"]
    if abs(delta) > M.MAX_VOLUME_MISMATCH:
        raise M.Refusal("volume_mismatch", mass_delta_percent=100.0 * delta, limit_percent=100.0 * M.MAX_VOLUME_MISMATCH)
    table: list[dict[str, Any]] = []
    for r in sorted(rows, key=lambda r: (r["thickness"], r["index"])):
        tapered = "thickness_field" in r
        row = next((x for x in table if abs(x["thickness"] - r["thickness"]) <= 1e-9 * max(x["thickness"], r["thickness"])
                    and bool(x.get("tapered")) == tapered), None)
        if row is None:
            row = {"thickness": r["thickness"], "faces": 0, "area": 0.0, **({"tapered": True} if tapered else {})}
            table.append(row)
        row["faces"] += 1
        row["area"] += r["area"]
        if not tapered:
            r["thickness"] = row["thickness"]       # one number per row: walls measured 1e-13 apart share a shell section
    one = len(table) == 1 and not table[0].get("tapered")
    return result, {"status": "shell", "reason": None, "method": "general", "faces": rows, "face_count": len(rows), "edges": n_edges,
                    "free_edges": n_free, "junction_edges": n_junction, "area": total, "thickness": table[0]["thickness"] if one else None,
                    "thickness_table": table, "volume": walls["volume"], "shell_volume": shell_volume, "mass_delta_percent": 100.0 * delta,
                    "edge_faces": list(walls["edge_faces"]), "unpaired_faces": list(walls["unpaired_faces"]),
                    "pairs": len(walls["pairs"]), "strips": 0, "patches": 0, "cuts": len(cut_lines)}


def _shift(v: np.ndarray) -> Any:
    t = K.gp_Trsf()
    t.SetTranslation(K.gp_Vec(*v))
    return t


def _unified(shape: Any, tol: float) -> Any:
    unify = K.ShapeUpgrade_UnifySameDomain(shape, True, True, False)
    unify.AllowInternalEdges(True)
    unify.SetLinearTolerance(tol)
    unify.SetAngularTolerance(1e-8)
    unify.Build()
    return unify.Shape()


def _origins(faces: list[Any], marks: list[tuple[np.ndarray, _Wall]], tol: float) -> list[list[_Wall]]:
    boxes = []
    for f in faces:
        box = K.Bnd_Box()
        K.BRepBndLib.Add_s(f, box, False)
        boxes.append(np.array(K.bbox_corners(box)))
    out: list[list[_Wall]] = [[] for _ in faces]
    for q, w in marks:
        for i, f in enumerate(faces):
            if w in out[i] or np.any(q < boxes[i][:3] - tol * 10.0) or np.any(q > boxes[i][3:] + tol * 10.0):
                continue
            if M._on(f, q, tol * 10.0):
                out[i].append(w)
    return out


def _mixed(shape: Any, marks: list[tuple[np.ndarray, _Wall]], tol: float) -> bool:
    faces = [K.as_face(f) for f in shapes.subshapes(shape, "face")]
    return any(len({(round(w.thickness / tol), w.k if w.tapered else -1) for w in o}) > 1 for o in _origins(faces, marks, tol))


def _grown(side: M._Side, by: float, tol: float) -> Any:
    """The face of a side's own surface that covers the side and `by` more on every side of its parameter box."""
    surf = side.geom
    u0, u1, v0, v1 = K.BRepTools.UVBounds_s(side.face)
    p, du, dv = K.gp_Pnt(), K.gp_Vec(), K.gp_Vec()
    su = sv = math.inf
    for u in np.linspace(u0, u1, 5):
        for v in np.linspace(v0, v1, 5):
            surf.D1(float(u), float(v), p, du, dv)
            if du.Magnitude() > 0.0:
                su = min(su, du.Magnitude())
            if dv.Magnitude() > 0.0:
                sv = min(sv, dv.Magnitude())
    if not (math.isfinite(su) and math.isfinite(sv)):
        return side.face
    n0, n1, m0, m1 = surf.Bounds()
    a0, a1, b0, b1 = u0 - by / su, u1 + by / su, v0 - by / sv, v1 + by / sv
    if surf.IsUPeriodic():
        if a1 - a0 >= surf.UPeriod():
            a0, a1 = n0, n1
    else:
        a0, a1 = max(a0, n0), min(a1, n1)
    if surf.IsVPeriodic():
        if b1 - b0 >= surf.VPeriod():
            b0, b1 = m0, m1
    else:
        b0, b1 = max(b0, m0), min(b1, m1)
    mk = K.BRepBuilderAPI_MakeFace(surf, a0, a1, b0, b1, tol)
    return mk.Face() if mk.IsDone() else side.face

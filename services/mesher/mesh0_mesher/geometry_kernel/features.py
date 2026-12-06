"""Recognise small features that can be removed before meshing: holes, fillets, chamfers and engraved or embossed
text (KERNEL_API 1). Imports OCP: worker processes only.

Recognition is strict on purpose. A face is only offered for removal when its geometry matches one of the four
patterns below exactly; everything else stays. (Removing "every small face and its neighbours" fills real features:
on the pilot impeller that changed the volume by +2.06 % and left an invalid solid.)

hole     a closed loop of inward-facing cylinder (or cone) faces about one axis, with everything it encloses
         (a flat or conical bottom, a counterbore shoulder, a countersink). Every rim is a hole loop inside one
         neighbouring face. Size: the largest diameter.
fillet   a constant-radius blend: a cylinder, torus or sphere patch whose long edges ("rails") are tangent to the
         faces on both sides, spanning less than half a turn. Size: the radius.
chamfer  a narrow planar strip between two straight parallel sharp edges, or a cone band between two sharp circles,
         that leans between its two neighbours (the three normals lie in one plane, the strip's between the other
         two). Size: the width of the strip.
text     a connected cluster of small faces whose only other neighbours are one base face and caps (floors of an
         engraving, tops of an embossing) that touch nothing but the cluster. Size: the largest face of the cluster,
         as the square root of its area.

Each feature carries the kernel indices of its faces (shapes.subshapes order), its body, its size, a bounding box and
an upper estimate of the volume its removal changes. Features never share a face: text wins over a fillet or chamfer
inside a glyph, a hole wins over a text cluster that is exactly that hole.
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes, signature

KINDS = ("holes", "fillets", "chamfers", "text")
SIZE_LABEL = {"holes": "diameter", "fillets": "radius", "chamfers": "width", "text": "face size"}
# two faces meet smoothly when their normals differ by less than this along the whole edge
SMOOTH_ANGLE = math.radians(3.0)
# a blend spans less than half a turn (a half cylinder between two parallel walls is the end of a slot or a rib)
MAX_BLEND_SPAN = math.pi - 0.05
# a chamfer leans between its neighbours: the angle to each lies in this range, and they add up to the neighbours' angle
CHAMFER_ANGLES = (math.radians(15.0), math.radians(75.0))
CHAMFER_SUM_TOL = math.radians(1.0)
FULL_TURN_TOL = 1e-6
# a text or logo feature is no larger than this many times the size limit of its faces
TEXT_EXTENT_FACTOR = 25.0


def _v(p: Any) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()], dtype=float)


def _unit(v: np.ndarray) -> np.ndarray | None:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-300 else None


class _Model:
    """Faces, edges and their adjacency for one shape, computed once."""

    def __init__(self, shape: Any):
        self.shape = shape
        self.faces = [K.as_face(f) for f in shapes.subshapes(shape, "face")]
        self.edges = [K.as_edge(e) for e in shapes.subshapes(shape, "edge")]
        self.face_index = K.shape_map()
        for f in self.faces:
            self.face_index.Add(f)
        self.edge_index = K.shape_map()
        for e in self.edges:
            self.edge_index.Add(e)
        box = shapes.bbox(shape)
        self.diag = math.dist(box[:3], box[3:]) or 1.0
        n = len(self.faces)
        self.body = [0] * (n + 1)          # kernel body index of each face (0: in no body), -1: in more than one
        for b, solid in enumerate(shapes.subshapes(shape, "body"), start=1):
            for f in shapes.subshapes(solid, "face"):
                k = self.face_index.FindIndex(f)
                self.body[k] = b if self.body[k] in (0, b) else -1
        self.surf: list[Any] = [None] * (n + 1)
        self.type = [""] * (n + 1)
        self.area = np.zeros(n + 1)
        self.centroid = np.zeros((n + 1, 3))
        self.uv = np.zeros((n + 1, 4))
        self.reversed = [False] * (n + 1)
        self.face_edges: list[list[int]] = [[] for _ in range(n + 1)]       # unique edge ids of each face
        self.edge_sign: dict[tuple[int, int], int] = {}                     # (face, edge) -> +1 / -1, 0 for a seam
        self.edge_faces: dict[int, list[int]] = {}
        for k, f in enumerate(self.faces, start=1):
            self.surf[k] = K.BRepAdaptor_Surface(f)
            self.type[k] = signature.surface_type(f)
            mp = shapes.mass_properties(f, 2)
            self.area[k] = mp["mass"]
            self.centroid[k] = mp["centroid"]
            self.uv[k] = K.BRepTools.UVBounds_s(f)
            self.reversed[k] = f.Orientation() == K.TopAbs_REVERSED
            ex = K.TopExp_Explorer(f.Oriented(K.TopAbs_FORWARD), K.TopAbs_EDGE)
            while ex.More():
                e = ex.Current()
                i = self.edge_index.FindIndex(e)
                sign = -1 if e.Orientation() == K.TopAbs_REVERSED else 1
                if (k, i) in self.edge_sign:
                    self.edge_sign[(k, i)] = 0      # met twice on one face: a seam
                else:
                    self.edge_sign[(k, i)] = sign
                    self.face_edges[k].append(i)
                    self.edge_faces.setdefault(i, []).append(k)
                ex.Next()
        self._rel: dict[int, dict[str, Any] | None] = {}
        self._outer: dict[int, set[int]] = {}
        self._curve: dict[int, Any] = {}
        self._length: dict[int, float] = {}

    # ---- faces ----
    def neighbours(self, k: int) -> set[int]:
        out: set[int] = set()
        for e in self.face_edges[k]:
            out.update(self.edge_faces[e])
        out.discard(k)
        return out

    def own_normal(self, k: int, u: float, v: float) -> np.ndarray | None:
        """The surface's own unit normal (du x dv) at (u, v); None at a singular point."""
        p, du, dv = K.gp_Pnt(), K.gp_Vec(), K.gp_Vec()
        self.surf[k].D1(u, v, p, du, dv)
        return _unit(np.cross(_v(du), _v(dv)))

    def outward(self, k: int, u: float, v: float) -> np.ndarray | None:
        n = self.own_normal(k, u, v)
        return None if n is None else (-n if self.reversed[k] else n)

    def mid_uv(self, k: int) -> tuple[float, float]:
        u0, u1, v0, v1 = self.uv[k]
        return 0.5 * (u0 + u1), 0.5 * (v0 + v1)

    def point(self, k: int, u: float, v: float) -> np.ndarray:
        return _v(self.surf[k].Value(u, v))

    def outer_edges(self, k: int) -> set[int]:
        """Edge ids of the outer boundary loop of a face."""
        if k not in self._outer:
            wire = K.BRepTools.OuterWire_s(self.faces[k - 1])
            self._outer[k] = set() if wire.IsNull() else {self.edge_index.FindIndex(e) for e in shapes.subshapes(wire, "edge")}
        return self._outer[k]

    def bbox(self, faces: list[int]) -> list[float]:
        box = K.Bnd_Box()
        for k in faces:
            K.BRepBndLib.Add_s(self.faces[k - 1], box, False)
        return K.bbox_corners(box)

    # ---- edges ----
    def curve(self, e: int) -> Any:
        if e not in self._curve:
            self._curve[e] = None if K.BRep_Tool.Degenerated_s(self.edges[e - 1]) else K.BRepAdaptor_Curve(self.edges[e - 1])
        return self._curve[e]

    def length(self, e: int) -> float:
        if e not in self._length:
            self._length[e] = 0.0 if self.curve(e) is None else shapes.mass_properties(self.edges[e - 1], 1)["mass"]
        return self._length[e]

    def curve_kind(self, e: int) -> str:
        return signature.curve_type(self.edges[e - 1])

    def relation(self, e: int) -> dict[str, Any] | None:
        """How the two faces of an edge meet: {"faces": (a, b), "kind": "smooth" | "convex" | "concave", "angle":
        the largest angle between the two outward normals along the edge (radians)}. None for a seam, a degenerated
        edge, a free edge or an edge of more than two faces."""
        if e in self._rel:
            return self._rel[e]
        out = None
        fs = self.edge_faces.get(e, [])
        c = self.curve(e)
        if len(fs) == 2 and c is not None and self.edge_sign[(fs[0], e)] and self.edge_sign[(fs[1], e)]:
            a, b = fs
            t0, t1 = c.FirstParameter(), c.LastParameter()
            angles, sides = [], []
            try:
                ca = K.BRepAdaptor_Curve2d(self.edges[e - 1], self.faces[a - 1])
                cb = K.BRepAdaptor_Curve2d(self.edges[e - 1], self.faces[b - 1])
                for s in (0.25, 0.5, 0.75):
                    t = t0 + s * (t1 - t0)
                    pa, pb = ca.Value(t), cb.Value(t)
                    na_own = self.own_normal(a, pa.X(), pa.Y())
                    nb_own = self.own_normal(b, pb.X(), pb.Y())
                    if na_own is None or nb_own is None:
                        continue
                    na = -na_own if self.reversed[a] else na_own
                    nb = -nb_own if self.reversed[b] else nb_own
                    p, d = K.gp_Pnt(), K.gp_Vec()
                    c.D1(t, p, d)
                    tan = _unit(_v(d))
                    if tan is None:
                        continue
                    into_a = np.cross(na_own, self.edge_sign[(a, e)] * tan)   # in the tangent plane of a, pointing into a
                    angles.append(math.atan2(float(np.linalg.norm(np.cross(na, nb))), float(np.dot(na, nb))))
                    sides.append(float(np.dot(nb, into_a)))
            except Exception:  # pragma: no cover - an edge without a usable parametric curve: unknown, never "smooth"
                angles = []
            if angles:
                worst = max(angles)
                if worst < SMOOTH_ANGLE:
                    kind = "smooth"
                else:
                    s = sides[int(np.argmax(angles))]
                    kind = "convex" if s < 0 else "concave"
                out = {"faces": (a, b), "kind": kind, "angle": worst}
        self._rel[e] = out
        return out

    def other(self, e: int, k: int) -> int | None:
        fs = self.edge_faces.get(e, [])
        return next((f for f in fs if f != k), None) if len(fs) == 2 else None


# ---- analytic surface data ----
def _axis(ax: Any) -> tuple[np.ndarray, np.ndarray]:
    return _v(ax.Location()), _v(ax.Direction())


def _coaxial(p1: np.ndarray, d1: np.ndarray, p2: np.ndarray, d2: np.ndarray, tol: float) -> bool:
    if abs(abs(float(np.dot(d1, d2))) - 1.0) > 1e-9:
        return False
    w = p2 - p1
    return float(np.linalg.norm(w - np.dot(w, d1) * d1)) <= tol


def _surface_data(m: _Model, k: int) -> dict[str, Any]:
    """{"axis": (point, direction), "radius", ...} of a cylinder, cone, torus or sphere face; {"normal"} of a plane."""
    s = m.surf[k]
    t = m.type[k]
    u0, u1, v0, v1 = m.uv[k]
    if t == "Plane":
        return {"normal": m.outward(k, *m.mid_uv(k))}
    if t == "Cylinder":
        g = s.Cylinder()
        p, d = _axis(g.Axis())
        return {"axis": (p, d), "radius": float(g.Radius()), "rmax": float(g.Radius()), "span": u1 - u0, "height": abs(v1 - v0)}
    if t == "Cone":
        g = s.Cone()
        p, d = _axis(g.Axis())
        sa = float(g.SemiAngle())
        r0, r1 = abs(g.RefRadius() + v0 * math.sin(sa)), abs(g.RefRadius() + v1 * math.sin(sa))
        return {"axis": (p, d), "radius": None, "rmin": min(r0, r1), "rmax": max(r0, r1), "span": u1 - u0,
                "slant": abs(v1 - v0), "height": abs(v1 - v0) * abs(math.cos(sa))}
    if t == "Torus":
        g = s.Torus()
        p, d = _axis(g.Axis())
        return {"axis": (p, d), "radius": float(g.MinorRadius()), "major": float(g.MajorRadius()), "span": v1 - v0, "major_span": u1 - u0}
    if t == "Sphere":
        g = s.Sphere()
        return {"centre": _v(g.Location()), "radius": float(g.Radius())}
    return {}


def _inward(m: _Model, k: int, data: dict[str, Any]) -> bool:
    """Whether a cylinder or cone face looks at its own axis (the wall of a hole, not of a pin)."""
    u, v = m.mid_uv(k)
    n = m.outward(k, u, v)
    p, d = data["axis"]
    w = m.point(k, u, v) - p
    radial = w - np.dot(w, d) * d
    return n is not None and float(np.dot(n, radial)) < 0


def _components(items: list[int], linked) -> list[list[int]]:
    """Connected components of items under the symmetric relation linked(a) -> iterable of items."""
    todo = set(items)
    out = []
    for start in items:
        if start not in todo:
            continue
        todo.discard(start)
        comp, stack = [], [start]
        while stack:
            x = stack.pop()
            comp.append(x)
            for y in linked(x):
                if y in todo:
                    todo.discard(y)
                    stack.append(y)
        out.append(sorted(comp))
    return out


# ---- holes ----
def _holes(m: _Model, data: dict[int, dict[str, Any]], limit: float) -> list[dict[str, Any]]:
    walls = [k for k in range(1, len(m.faces) + 1)
             if m.type[k] in ("Cylinder", "Cone") and m.body[k] > 0 and _inward(m, k, data[k])]
    wall_set = set(walls)
    tol = 1e-7 * m.diag

    def linked(k: int):
        p, d = data[k]["axis"]
        return [j for j in m.neighbours(k) if j in wall_set and _coaxial(p, d, *data[j]["axis"], tol)]

    out = []
    for comp in _components(walls, linked):
        # every station of the hole is a full turn: cylinders of one radius, and each cone, close around the axis
        spans: dict[str, float] = {}
        for k in comp:
            key = f"c{data[k]['radius']:.9e}" if m.type[k] == "Cylinder" else f"k{k}"
            if m.type[k] == "Cone":
                # the pieces of one cone band share their radius range
                key = f"k{data[k]['rmin']:.9e}/{data[k]['rmax']:.9e}"
            spans[key] = spans.get(key, 0.0) + data[k]["span"]
        if any(abs(s / (2 * math.pi) - round(s / (2 * math.pi))) > FULL_TURN_TOL or s < 2 * math.pi - FULL_TURN_TOL for s in spans.values()):
            continue
        if not any(m.type[k] == "Cylinder" for k in comp):
            continue
        diameter = 2.0 * max(data[k]["rmax"] for k in comp)
        if diameter > limit:
            continue
        group = set(comp)
        # what the walls enclose: faces all of whose neighbours already belong to the hole (bottom, shoulder)
        grew = True
        while grew:
            grew = False
            for k in list(group):
                for j in m.neighbours(k):
                    if j not in group and m.body[j] > 0 and m.neighbours(j) <= group:
                        group.add(j)
                        grew = True
        # rims: every boundary edge of the hole is on an inner loop of the face outside
        rim_faces: set[int] = set()
        ok = True
        for k in group:
            for e in m.face_edges[k]:
                o = m.other(e, k)
                if o is None:
                    if m.edge_sign[(k, e)] != 0 and len(m.edge_faces.get(e, [])) != 2:
                        ok = False      # a free or non-manifold edge
                    continue
                if o in group:
                    continue
                if e in m.outer_edges(o):
                    ok = False
                rim_faces.add(o)
        if not ok or not rim_faces:
            continue
        faces = sorted(group)
        volume = 0.0
        for k in comp:
            d = data[k]
            frac = d["span"] / (2 * math.pi)
            if m.type[k] == "Cylinder":
                volume += frac * math.pi * d["radius"] ** 2 * d["height"]
            else:
                volume += frac * math.pi * d["height"] / 3.0 * (d["rmin"] ** 2 + d["rmin"] * d["rmax"] + d["rmax"] ** 2)
        through = len(group) == len(comp) and len(rim_faces) >= 1 and _open_ends(m, comp, group) == 2
        out.append({"kind": "holes", "size": diameter, "faces": faces, "volume_estimate": volume,
                    "detail": {"through": bool(through), "depth": float(sum(data[k]["height"] * data[k]["span"] for k in comp) / (2 * math.pi))}})
    return out


def _open_ends(m: _Model, walls: list[int], group: set[int]) -> int:
    """Number of rim loops of a hole (2: through, 1: blind), counted as connected sets of boundary edges."""
    rim = [e for k in group for e in m.face_edges[k] if (o := m.other(e, k)) is not None and o not in group]
    verts: dict[int, set[int]] = {}
    vmap = K.shape_map()
    for e in rim:
        verts[e] = {vmap.Add(v) for v in shapes.subshapes(m.edges[e - 1], "vertex")}
    return len(_components(rim, lambda a: [b for b in rim if b != a and verts[a] & verts[b]]))


# ---- fillets ----
def _is_rail(m: _Model, k: int, e: int, data: dict[str, Any]) -> bool:
    """Whether edge e of blend face k runs along the blend: a straight line parallel to a cylinder's axis, or a
    circle about a torus's axis."""
    c = m.curve(e)
    if c is None:
        return False
    kind = m.curve_kind(e)
    p, d = data["axis"]
    if m.type[k] == "Cylinder":
        return kind == "Line" and abs(abs(float(np.dot(_v(c.Line().Direction()), d))) - 1.0) < 1e-9
    if m.type[k] == "Torus":
        if kind != "Circle":
            return False
        ax = c.Circle().Axis()
        return _coaxial(p, d, _v(ax.Location()), _v(ax.Direction()), 1e-7 * m.diag)
    return False


def _fillets(m: _Model, data: dict[int, dict[str, Any]], limit: float, taken: set[int]) -> list[dict[str, Any]]:
    blends: dict[int, float] = {}       # face -> estimated volume between the blend and the sharp corner
    tol = 1e-7 * m.diag
    for k in range(1, len(m.faces) + 1):
        if k in taken or m.body[k] <= 0 or m.type[k] not in ("Cylinder", "Torus"):
            continue
        d = data[k]
        r, span = d["radius"], d["span"]
        if r > limit or not (0.05 < span < MAX_BLEND_SPAN):
            continue
        rails = [e for e in m.face_edges[k] if _is_rail(m, k, e, d)]
        sides: set[int] = set()
        ok = len(rails) >= 2
        for e in rails:
            rel = m.relation(e)
            o = m.other(e, k)
            if rel is None or rel["kind"] != "smooth" or o is None:
                ok = False
                break
            # the same cylinder continuing on the other side: a split cylinder, not a blend between two faces
            if m.type[o] == m.type[k] and "axis" in data[o] and abs((data[o]["radius"] or 0.0) - r) <= 1e-9 * max(r, 1.0) \
                    and _coaxial(*d["axis"], *data[o]["axis"], tol):
                ok = False
                break
            sides.add(o)
        if not ok or len(sides) < 2:
            continue
        section = r * r * (math.tan(span / 2.0) - span / 2.0)
        length = m.area[k] / (r * span)
        blends[k] = section * length
    # corner patches: a sphere that only touches blends, smoothly
    grew = True
    while grew:
        grew = False
        for k in range(1, len(m.faces) + 1):
            if k in blends or k in taken or m.body[k] <= 0 or m.type[k] != "Sphere" or data[k]["radius"] > limit:
                continue
            rels = [m.relation(e) for e in m.face_edges[k] if m.curve(e) is not None]
            nb = m.neighbours(k)
            if nb and nb <= set(blends) and all(r is not None and r["kind"] == "smooth" for r in rels):
                blends[k] = data[k]["radius"] ** 3
                grew = True
    out = []
    for comp in _components(sorted(blends), lambda k: [j for j in m.neighbours(k) if j in blends]):
        out.append({"kind": "fillets", "size": max(data[k]["radius"] for k in comp), "faces": comp,
                    "volume_estimate": sum(blends[k] for k in comp), "detail": {}})
    return out


# ---- chamfers ----
def _lean(m: _Model, k: int, e1: int, e2: int) -> tuple[float, float] | None:
    """The angles a chamfer face makes with its two neighbours across rails e1, e2, when it is a chamfer between
    them: both edges sharp and of the same convexity, two different neighbours, both angles in CHAMFER_ANGLES and
    adding up to the angle between the neighbours."""
    r1, r2 = m.relation(e1), m.relation(e2)
    if r1 is None or r2 is None or r1["kind"] != r2["kind"] or r1["kind"] == "smooth":
        return None
    n1, n2 = m.other(e1, k), m.other(e2, k)
    if n1 is None or n2 is None or n1 == n2:
        return None
    a1, a2 = r1["angle"], r2["angle"]
    lo, hi = CHAMFER_ANGLES
    if not (lo <= a1 <= hi and lo <= a2 <= hi):
        return None
    # the neighbours' normals where they meet the chamfer
    na = _edge_normal(m, n1, e1)
    nb = _edge_normal(m, n2, e2)
    if na is None or nb is None:
        return None
    a12 = math.atan2(float(np.linalg.norm(np.cross(na, nb))), float(np.dot(na, nb)))
    if abs(a1 + a2 - a12) > CHAMFER_SUM_TOL:
        return None
    return a1, a2


def _edge_normal(m: _Model, k: int, e: int) -> np.ndarray | None:
    c = m.curve(e)
    try:
        c2 = K.BRepAdaptor_Curve2d(m.edges[e - 1], m.faces[k - 1])
        p = c2.Value(0.5 * (c.FirstParameter() + c.LastParameter()))
        return m.outward(k, p.X(), p.Y())
    except Exception:  # pragma: no cover
        return None


def _chamfers(m: _Model, data: dict[int, dict[str, Any]], limit: float, taken: set[int]) -> list[dict[str, Any]]:
    found: dict[int, tuple[float, float]] = {}      # face -> (width, volume estimate)
    for k in range(1, len(m.faces) + 1):
        if k in taken or m.body[k] <= 0:
            continue
        edges = [e for e in m.face_edges[k] if m.curve(e) is not None]
        if m.type[k] == "Plane":
            if set(m.face_edges[k]) != m.outer_edges(k):
                continue        # a face with holes in it is not a strip
            lines = [e for e in edges if m.curve_kind(e) == "Line"]
            best = None
            for i, e1 in enumerate(lines):
                l1 = m.curve(e1).Line()
                d1, p1 = _v(l1.Direction()), _v(l1.Location())
                for e2 in lines[i + 1:]:
                    l2 = m.curve(e2).Line()
                    if abs(abs(float(np.dot(d1, _v(l2.Direction())))) - 1.0) > 1e-9:
                        continue
                    w = _v(l2.Location()) - p1
                    width = float(np.linalg.norm(w - np.dot(w, d1) * d1))
                    longest = max(m.length(e1), m.length(e2))
                    if width <= 1e-9 * m.diag or width > limit or min(m.length(e1), m.length(e2)) < width:
                        continue
                    if m.area[k] > 1.001 * width * longest:
                        continue        # not a strip between these two edges
                    lean = _lean(m, k, e1, e2)
                    if lean and (best is None or longest > best[0]):
                        best = (longest, width, lean)
            if best:
                _, width, (a1, a2) = best
                section = width * width * math.sin(a1) * math.sin(a2) / (2.0 * math.sin(a1 + a2))
                found[k] = (width, section * m.area[k] / width)
        elif m.type[k] == "Cone":
            d = data[k]
            width = d["slant"]
            if width > limit or width <= 1e-9 * m.diag:
                continue
            circles = []
            for e in edges:
                if m.curve_kind(e) != "Circle":
                    continue
                ax = m.curve(e).Circle().Axis()
                if _coaxial(*d["axis"], _v(ax.Location()), _v(ax.Direction()), 1e-7 * m.diag):
                    circles.append(e)
            # one rail at each end of the band
            ends: dict[int, list[int]] = {}
            for e in circles:
                ends.setdefault(round(m.curve(e).Circle().Radius() / max(d["rmax"], 1e-300) * 1e9), []).append(e)
            if len(ends) != 2:
                continue
            (g1, g2) = ends.values()
            leans = [_lean(m, k, e1, e2) for e1 in g1 for e2 in g2]
            if not leans or any(x is None for x in leans):
                continue
            a1, a2 = leans[0]
            section = width * width * math.sin(a1) * math.sin(a2) / (2.0 * math.sin(a1 + a2))
            found[k] = (width, section * m.area[k] / width)
    out = []
    for comp in _components(sorted(found), lambda k: [j for j in m.neighbours(k) if j in found]):
        out.append({"kind": "chamfers", "size": max(found[k][0] for k in comp), "faces": comp,
                    "volume_estimate": sum(found[k][1] for k in comp), "detail": {}})
    return out


# ---- text ----
def _text(m: _Model, limit: float) -> list[dict[str, Any]]:
    n = len(m.faces)
    small = {k for k in range(1, n + 1) if m.body[k] > 0 and math.sqrt(max(m.area[k], 0.0)) <= limit}
    # caps: larger faces that touch nothing but small faces and other caps (the floor of an engraving, the top of an
    # embossing). Start from every face next to a small one and drop those with another neighbour until none is left.
    caps = {j for k in small for j in m.neighbours(k) if j not in small and m.body[j] > 0}
    shrunk = True
    while shrunk:
        shrunk = False
        for c in list(caps):
            if not (m.neighbours(c) <= small | caps):
                caps.discard(c)
                shrunk = True
    members = small | caps
    out = []
    for comp in _components(sorted(members), lambda k: [j for j in m.neighbours(k) if j in members]):
        cluster = set(comp)
        outside: set[int] = set()
        for k in comp:
            outside |= m.neighbours(k) - cluster
        # exactly one base face, of the same body; a cluster of caps alone is not text
        if len(outside) != 1 or not (cluster & small):
            continue
        base = next(iter(outside))
        if m.body[base] != m.body[comp[0]] or any(m.body[k] != m.body[comp[0]] for k in comp):
            continue
        bb = m.bbox(comp)
        extent = [max(bb[i + 3] - bb[i], 0.0) for i in range(3)]
        if max(extent) > TEXT_EXTENT_FACTOR * limit:
            continue
        out.append({"kind": "text", "size": max(math.sqrt(m.area[k]) for k in comp if k in small), "faces": comp,
                    "volume_estimate": extent[0] * extent[1] * extent[2],
                    "detail": {"base": int(base), "caps": len(cluster & caps)}})
    return out


def recognize(shape: Any, limits: dict[str, float]) -> dict[str, Any]:
    """Features of the given kinds whose size is at most limits[kind] (model units). Kinds without a limit are not
    looked for.

    Returns {"features": [{"id", "kind", "size", "size_label", "body" (kernel body index), "faces" (kernel face
    indices), "bbox", "centroid" (area-weighted, of its faces), "area", "volume_estimate", "detail"}], "counts":
    {kind: n}, "limits", "faces": number of faces analysed, "seconds"}. Features are ordered by kind, then by their
    first face, and numbered per kind ("holes-1", ...), so the same file always gives the same ids."""
    t0 = time.monotonic()
    bad = sorted(set(limits) - set(KINDS))
    if bad:
        raise shapes.KernelError(f"Unknown feature kind {bad[0]!r}; the kernel recognises {', '.join(KINDS)}.")
    limits = {k: float(v) for k, v in limits.items() if v is not None and float(v) > 0}
    m = _Model(shape)
    data = {k: _surface_data(m, k) for k in range(1, len(m.faces) + 1)}
    holes = _holes(m, data, limits["holes"]) if "holes" in limits else []
    text = _text(m, limits["text"]) if "text" in limits else []
    # a text cluster that lies inside a hole is (part of) that hole; a hole inside a larger glyph belongs to the glyph
    hole_sets = [set(h["faces"]) for h in holes]
    text = [t for t in text if not any(set(t["faces"]) <= hs for hs in hole_sets)]
    text_faces = {k for t in text for k in t["faces"]}
    holes = [h for h in holes if not (set(h["faces"]) & text_faces)]
    taken = text_faces | {k for h in holes for k in h["faces"]}
    fillets = _fillets(m, data, limits["fillets"], taken) if "fillets" in limits else []
    taken |= {k for f in fillets for k in f["faces"]}
    chamfers = _chamfers(m, data, limits["chamfers"], taken) if "chamfers" in limits else []
    features = []
    for kind, found in (("holes", holes), ("fillets", fillets), ("chamfers", chamfers), ("text", text)):
        for n, f in enumerate(sorted(found, key=lambda f: f["faces"][0]), start=1):
            faces = f["faces"]
            area = float(sum(m.area[k] for k in faces))
            centroid = (m.centroid[faces] * m.area[faces][:, None]).sum(axis=0) / area if area > 0 else m.centroid[faces].mean(axis=0)
            features.append({"id": f"{kind}-{n}", "kind": kind, "size": float(f["size"]), "size_label": SIZE_LABEL[kind],
                             "body": m.body[faces[0]], "faces": faces, "bbox": m.bbox(faces),
                             "centroid": [float(c) for c in centroid], "area": area,
                             "volume_estimate": float(f["volume_estimate"]), "detail": f["detail"]})
    counts = {kind: sum(1 for f in features if f["kind"] == kind) for kind in KINDS if kind in limits}
    return {"features": features, "counts": counts, "limits": limits, "faces": len(m.faces),
            "seconds": round(time.monotonic() - t0, 3)}


def auto_limit(diagonal: float, small_feature_fraction: float) -> float:
    """The automatic size limit for every kind: the small-feature size of the model (the fraction of the bounding-box
    diagonal below which the mesher does not resolve geometry anyway)."""
    return float(small_feature_fraction) * float(diagonal)

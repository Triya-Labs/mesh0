"""Plane sections of sweepable bodies (Wave B PR-B3): what a stacked or a revolved hex sweep moves. New plain data;
KERNEL_API stays 2 (the topology report does not change). Imports OCP: worker processes only.

  stacked(solid, report)    the cap arrangement of a stacked body: every cap face (a plane normal to the sweep axis,
                            at three or more levels) is moved onto the lowest level and the copies are intersected
                            into one planar arrangement (a general fuse). Each face of the arrangement is a column:
                            between two cap levels it is all solid or all void.
  meridian(solid, report)   the meridian section of a body of revolution: the body cut by a half-plane through its
                            axis. Turning the section about the axis gives the body back.

Both return the same plain data, a "section": vertices, edges (straight, circular or other) and faces with their
loops in plane coordinates, the section as BREP for a quad mesher, and the classification of every section entity
at every station of the sweep onto the body's own B-Rep. A stacked sweep has a station at every cap level and one
inside every interval between two levels; a revolve has one at every angle where the body has a vertex and one
inside every interval between two such angles. The class of a section entity at a station is the lowest-dimension
entity of the body that holds it there: a vertex, an edge or a face of the body (local numbers from 1, kernel
order), the inside of the body, or nothing (outside). One point per entity and station is classified against the
trimmed faces and edges (BRepExtrema), never against untrimmed surfaces, and inside or outside with
BRepClass3d_SolidClassifier. Everything the sweeper needs follows from that table: which column is solid in which
interval, which cap or wall a boundary quad lies on, which edge carries a line of nodes.

The class of an entity is taken to be the same along the whole entity. That holds when every edge of the body lies
at a station or runs along the sweep; the mesher checks it afterwards (every face and edge of the body must be
covered by its elements) and refuses the body otherwise.
"""
from __future__ import annotations

import math
import os
import tempfile
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes
from .sweep import LENGTH_TOL

OUTSIDE = (-1, 0)        # the class of a point that is not in the body
INSIDE = (3, 0)
MAX_POINTS = 200_000     # section entities times stations: above this the section is refused (never seen)


class SectionError(ValueError):
    """The section could not be built; the message says why (the body then keeps tetrahedra)."""


def _xyz(p: Any) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()], dtype=float)


def _frame(en: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(eu, ev): unit vectors with eu x ev = en (the frame worker/quad_source.py builds for a sweep direction)."""
    k = int(np.argmin(np.abs(en)))
    eu = np.cross(en, np.eye(3)[k])
    eu /= np.linalg.norm(eu)
    return eu, np.cross(en, eu)


class _Locator:
    """Finds the lowest-dimension entity of a solid that holds a point."""

    def __init__(self, solid: Any, tol: float):
        self.tol = float(tol)
        self.solid = solid
        self.vertices = np.array([_xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v))) for v in shapes.subshapes(solid, "vertex")]).reshape(-1, 3)
        self.edges = [K.as_edge(e) for e in shapes.subshapes(solid, "edge")]
        self.faces = [K.as_face(f) for f in shapes.subshapes(solid, "face")]
        self.edge_ok = np.array([not K.BRep_Tool.Degenerated_s(e) for e in self.edges], dtype=bool)
        self.edge_box = np.array([self._box(e) for e in self.edges]).reshape(-1, 6)
        self.face_box = np.array([self._box(f) for f in self.faces]).reshape(-1, 6)
        self.classifier = K.BRepClass3d_SolidClassifier(solid)

    def _box(self, shape: Any) -> list[float]:
        box = K.Bnd_Box()
        K.BRepBndLib.Add_s(shape, box, False)
        if box.IsVoid():
            return [0.0] * 6
        b = K.bbox_corners(box)
        pad = 10.0 * self.tol
        return [b[0] - pad, b[1] - pad, b[2] - pad, b[3] + pad, b[4] + pad, b[5] + pad]

    def _on(self, vertex: Any, shape: Any) -> bool:
        d = K.BRepExtrema_DistShapeShape(vertex, shape)
        return bool(d.IsDone()) and d.NbSolution() > 0 and d.Value() <= self.tol

    def locate(self, p: np.ndarray) -> tuple[int, int]:
        """(0, vertex) | (1, edge) | (2, face) with local numbers from 1, INSIDE or OUTSIDE."""
        if len(self.vertices):
            d = np.linalg.norm(self.vertices - p, axis=1)
            k = int(np.argmin(d))
            if d[k] <= self.tol:
                return 0, k + 1
        pnt = K.gp_Pnt(float(p[0]), float(p[1]), float(p[2]))
        vertex = K.BRepBuilderAPI_MakeVertex(pnt).Vertex()
        for dim, boxes, items, ok in ((1, self.edge_box, self.edges, self.edge_ok), (2, self.face_box, self.faces, None)):
            near = np.nonzero(np.all(boxes[:, :3] <= p, axis=1) & np.all(boxes[:, 3:] >= p, axis=1))[0]
            for j in near:
                if (ok is None or ok[j]) and self._on(vertex, items[j]):
                    return dim, int(j) + 1
        self.classifier.Perform(pnt, self.tol)
        state = self.classifier.State()
        if state == K.TopAbs_IN:
            return INSIDE
        if state == K.TopAbs_OUT:
            return OUTSIDE
        raise SectionError("a point of the section lies on the body's boundary but on none of its faces")


def _curve_points(edge: Any, n: int) -> np.ndarray:
    c = K.BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()
    return np.array([_xyz(c.Value(a + (b - a) * i / (n - 1))) for i in range(n)])


def _interior_point(face: Any, linear: float) -> np.ndarray:
    """A point strictly inside a planar face: the centre of the largest triangle of its triangulation."""
    par = K.IMeshTools_Parameters()
    par.Deflection = float(linear)
    par.Angle = 0.3
    par.InParallel = False
    K.BRepMesh_IncrementalMesh(face, par)
    loc = K.TopLoc_Location()
    tri = K.BRep_Tool.Triangulation_s(face, loc)
    if tri is None or tri.NbTriangles() == 0:
        raise SectionError("a face of the section could not be triangulated")
    pts = np.array([tri.Node(i).Coord() for i in range(1, tri.NbNodes() + 1)], dtype=float).reshape(-1, 3)
    if not loc.IsIdentity():
        t = loc.Transformation()
        a = np.array([[t.Value(i, j) for j in (1, 2, 3, 4)] for i in (1, 2, 3)], dtype=float)
        pts = pts @ a[:, :3].T + a[:, 3]
    idx = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], dtype=np.int64).reshape(-1, 3) - 1
    p = pts[idx]
    area = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
    return p[int(np.argmax(area))].mean(axis=0)


def _plane_data(shape: Any, origin: np.ndarray, eu: np.ndarray, ev: np.ndarray, tol: float, diag: float) -> dict[str, Any]:
    """Vertices, edges and faces of a planar compound of faces in the plane frame (origin, eu, ev)."""
    def uv(p: np.ndarray) -> np.ndarray:
        d = np.asarray(p, dtype=float) - origin
        return np.stack([d @ eu, d @ ev], axis=-1)

    v_shapes = shapes.subshapes(shape, "vertex")
    e_shapes = [K.as_edge(e) for e in shapes.subshapes(shape, "edge")]
    f_shapes = [K.as_face(f) for f in shapes.subshapes(shape, "face")]
    if not f_shapes:
        raise SectionError("the section has no face")
    vxyz = np.array([_xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v))) for v in v_shapes]).reshape(-1, 3)
    en = np.cross(eu, ev)
    if len(vxyz) and np.abs((vxyz - origin) @ en).max() > 10.0 * tol:
        raise SectionError("the section is not plane")

    def vertex_at(p: np.ndarray) -> int:
        d = np.linalg.norm(vxyz - p, axis=1)
        k = int(np.argmin(d))
        if d[k] > 100.0 * tol:
            raise SectionError("an edge of the section does not end in a vertex")
        return k

    edge_index = K.shape_map()
    for e in e_shapes:
        edge_index.Add(e)
    edges: list[dict[str, Any]] = []
    for e in e_shapes:
        if K.BRep_Tool.Degenerated_s(e):
            raise SectionError("the section has a degenerate edge")
        c = K.BRepAdaptor_Curve(e)
        a, b = c.FirstParameter(), c.LastParameter()
        p0, p1 = _xyz(c.Value(a)), _xyz(c.Value(b))
        row: dict[str, Any] = {"v": [vertex_at(p0), vertex_at(p1)], "p0": uv(p0).tolist(), "p1": uv(p1).tolist()}
        row["closed"] = row["v"][0] == row["v"][1] and np.linalg.norm(p1 - p0) <= 100.0 * tol
        kind = K.enum_name(c.GetType())
        mid = _xyz(c.Value(0.5 * (a + b)))
        row["mid"] = uv(mid).tolist()
        if kind == "GeomAbs_Line":
            row["kind"] = "line"
        elif kind == "GeomAbs_Circle":
            circ = c.Circle()
            centre = uv(_xyz(circ.Location()))
            q0, qm = uv(p0) - centre, uv(mid) - centre
            turn = abs(b - a)
            # counter-clockwise about en when the quarter point is to the left of the start
            quarter = uv(_xyz(c.Value(a + 0.25 * (b - a)))) - centre
            ccw = (q0[0] * quarter[1] - q0[1] * quarter[0]) > 0
            row.update(kind="circle", centre=centre.tolist(), radius=float(circ.Radius()), a0=math.atan2(q0[1], q0[0]),
                       turn=turn if ccw else -turn)
            # the analytic arc must reproduce the curve
            am = row["a0"] + 0.5 * row["turn"]
            if np.linalg.norm(centre + row["radius"] * np.array([math.cos(am), math.sin(am)]) - (centre + qm)) > 100.0 * tol:
                raise SectionError("a circular edge of the section could not be read")
        else:
            row["kind"] = "curve"
            row["points"] = uv(_curve_points(e, 65)).tolist()
            row["curve_type"] = kind.replace("GeomAbs_", "")
        edges.append(row)

    faces: list[dict[str, Any]] = []
    for f in f_shapes:
        outer = K.BRepTools.OuterWire_s(f)
        wires = [outer]
        it = K.TopoDS_Iterator(f)
        while it.More():
            w = it.Value()
            if w.ShapeType() == K.TopAbs_WIRE and not w.IsSame(outer):
                wires.append(w)
            it.Next()
        loops = []
        for w in wires:
            loop = []
            ex = K.BRepTools_WireExplorer(K.as_wire(w), f)
            while ex.More():
                e = K.as_edge(ex.Current())
                j = edge_index.FindIndex(e) - 1
                start = vertex_at(_xyz(K.BRep_Tool.Pnt_s(ex.CurrentVertex())))
                loop.append([j, bool(edges[j]["closed"] or edges[j]["v"][0] == start)])
                ex.Next()
            if not loop:
                raise SectionError("a loop of the section could not be followed")
            loops.append(loop)
        m = shapes.mass_properties(f, 2)
        faces.append({"loops": loops, "area": m["mass"], "point": uv(_interior_point(f, 0.01 * diag)).tolist()})
    return {"vertices": uv(vxyz).tolist() if len(vxyz) else [], "edges": edges, "faces": faces}


def _brep_bytes(shape: Any) -> bytes:
    fd, path = tempfile.mkstemp(suffix=".brep", prefix="mesh0_section_")
    os.close(fd)
    try:
        shapes.write_brep(shape, path)
        with open(path, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _classify(data: dict[str, Any], place: Any, stations: int, locator: _Locator) -> None:
    """Fill vertex_class / edge_class / face_class: [[(dim, number) per station] per entity]. place(uv, station)
    gives the point of the body's space where plane point uv is at that station."""
    n = (len(data["vertices"]) + len(data["edges"]) + len(data["faces"])) * stations
    if n > MAX_POINTS:
        raise SectionError(f"the section has too many entities to classify ({n:,} points)")
    data["vertex_class"] = [[list(locator.locate(place(np.asarray(v), s))) for s in range(stations)] for v in data["vertices"]]
    data["edge_class"] = [[list(locator.locate(place(np.asarray(e["mid"]), s))) for s in range(stations)] for e in data["edges"]]
    data["face_class"] = [[list(locator.locate(place(np.asarray(f["point"]), s))) for s in range(stations)] for f in data["faces"]]
    used = sorted({c[1] for rows in data["vertex_class"] for c in rows if c[0] == 0})
    data["body_vertices"] = {int(k): [float(x) for x in locator.vertices[k - 1]] for k in used}


def stacked(solid: Any, report: dict[str, Any]) -> dict[str, Any]:
    """The cap arrangement of a body the analyser calls stacked (or one_to_one). Returns
    {"kind": "stacked", "origin", "eu", "ev", "en": the plane frame (en = the sweep axis; the plane is the lowest cap
     level), "levels": [height of every cap level above the lowest], "stations": 2 * levels - 1 (level 0, interval 0,
     level 1, ...), "vertices": [[u, v]], "edges": [{"kind": "line" | "circle" | "curve", "v": [start, end vertex],
     "closed", "p0", "p1", "mid", circle: "centre", "radius", "a0", "turn" (signed, counter-clockwise positive),
     curve: "points", "curve_type"}], "faces": [{"loops": [[[edge, forward]]] outer loop first, "area", "point"}],
     "vertex_class", "edge_class", "face_class": [[[dim, number] per station] per entity] (see the module text),
     "body_vertices": {local vertex number: [x, y, z]}, "brep": the arrangement as BREP bytes, faces in this order}.
    Indices of vertices, edges and faces count from 0; numbers of the body's own entities from 1."""
    en = np.asarray(report["axis"], dtype=float)
    en = en / np.linalg.norm(en)
    rows = report["cap_levels"]
    if len(rows) < 2:
        raise SectionError("the body has fewer than two cap levels")
    box = shapes.bbox(solid)
    diag = float(np.linalg.norm(np.array(box[3:]) - np.array(box[:3])))
    tol = LENGTH_TOL * diag
    faces = shapes.subshapes(solid, "face")
    base = float(rows[0]["position"])
    builder = K.BOPAlgo_Builder()
    builder.SetRunParallel(False)
    n = 0
    first = None
    for row in rows:
        shift = -(float(row["position"]) - base) * en
        for j in list(row["faces_down"]) + list(row["faces_up"]):
            t = K.gp_Trsf()
            t.SetTranslation(K.gp_Vec(float(shift[0]), float(shift[1]), float(shift[2])))
            moved = K.BRepBuilderAPI_Transform(faces[j - 1], t, True).Shape()
            builder.AddArgument(moved)
            first = first if first is not None else moved
            n += 1
    if n == 1:
        result = first
    else:
        builder.Perform()
        if builder.HasErrors():
            raise SectionError("the cap faces could not be intersected into one arrangement")
        result = builder.Shape()
    if result is None or result.IsNull():
        raise SectionError("the cap arrangement is empty")
    v0 = shapes.subshapes(result, "vertex")
    if not v0:
        raise SectionError("the cap arrangement has no vertex")
    origin = _xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v0[0])))
    eu, ev = _frame(en)
    data = _plane_data(result, origin, eu, ev, tol, diag)
    levels = [float(r["position"]) - base for r in rows]
    stations = 2 * len(levels) - 1

    def place(uv: np.ndarray, s: int) -> np.ndarray:
        z = levels[s // 2] if s % 2 == 0 else 0.5 * (levels[s // 2] + levels[s // 2 + 1])
        return origin + uv[0] * eu + uv[1] * ev + z * en

    _classify(data, place, stations, _Locator(solid, tol))
    data.update(kind="stacked", origin=origin.tolist(), eu=eu.tolist(), ev=ev.tolist(), en=en.tolist(), levels=levels,
                stations=stations, diag=diag, brep=_brep_bytes(result))
    return data


def meridian(solid: Any, report: dict[str, Any]) -> dict[str, Any]:
    """The meridian section of a body the analyser calls revolve. The same data as stacked() with
    {"kind": "revolve", "origin": a point of the axis, "eu": the axis, "ev": the radial direction at the first break
     angle, "en": the direction of the turn there (u is the position along the axis, v the distance from it),
     "ex", "ey": the directions angles are measured from and towards, "breaks": [the angles (radians, ascending) at
     which the body has vertices; the section is given at the first], "full": whether the turn is complete,
     "stations": 2 * breaks (full turn: break 0, interval 0, break 1, ..., the last interval closing the turn) or
     2 * breaks - 1 (partial turn: the first and the last break are its two ends)}."""
    d = np.asarray(report["axis"], dtype=float)
    d = d / np.linalg.norm(d)
    p0 = np.asarray(report["axis_point"], dtype=float)
    box = shapes.bbox(solid)
    diag = float(np.linalg.norm(np.array(box[3:]) - np.array(box[:3])))
    tol = LENGTH_TOL * diag
    locator = _Locator(solid, tol)
    ex, ey = _frame(d)
    rel = locator.vertices - p0
    u = rel @ d
    rx, ry = rel @ ex, rel @ ey
    radius = np.hypot(rx, ry)
    if not len(radius) or radius.min() <= 100.0 * tol:
        raise SectionError("the body touches its axis of revolution")
    full = report.get("angle") is None or float(report["angle"]) >= 360.0 - 1e-9
    angles = np.arctan2(ry, rx)
    atol = max(1e-9, 10.0 * tol / float(radius.max()))
    if full:
        start = float(angles.min())
    else:
        # the turn runs from one end face to the other through the material: unwrap about the middle of the body
        m = shapes.mass_properties(solid, 3)["centroid"]
        mid = math.atan2((np.asarray(m) - p0) @ ey, (np.asarray(m) - p0) @ ex)
        start = mid - math.pi
    two_pi = 2.0 * math.pi
    unwrapped = np.sort(start + ((angles - start) % two_pi))
    breaks = [float(unwrapped[0])]
    for a in unwrapped[1:]:
        if a - breaks[-1] > atol:
            breaks.append(float(a))
    if full and len(breaks) > 1 and breaks[-1] - breaks[0] > two_pi - atol:
        breaks.pop()
    if not full:
        want = math.radians(float(report["angle"]))
        if len(breaks) < 2 or abs((breaks[-1] - breaks[0]) - want) > 1e-6:
            raise SectionError("the ends of the partial turn could not be found")
    # cut where no vertex of the body lies: the middle of the first interval
    width = (breaks[1] - breaks[0]) if len(breaks) > 1 else two_pi
    cut = breaks[0] + 0.5 * width
    er = math.cos(cut) * ex + math.sin(cut) * ey
    et = np.cross(d, er)
    margin = 0.05 * diag + 1.0
    pln = K.gp_Pln(K.gp_Ax3(K.gp_Pnt(*map(float, p0)), K.gp_Dir(*map(float, et)), K.gp_Dir(*map(float, d))))
    half = K.BRepBuilderAPI_MakeFace(pln, float(u.min() - margin), float(u.max() + margin), 0.0, float(radius.max() + margin)).Face()
    # in the plane's own frame X = d and Y = et x d = the radial direction: the half-plane v >= 0
    section = K.BRepAlgoAPI_Common(solid, half).Shape()   # judged by its result: the volume check below
    if section is None or section.IsNull() or not shapes.subshapes(section, "face"):
        raise SectionError("the meridian section is empty")
    area = shapes.mass_properties(section, 2)
    # Pappus: the volume of the turned section is its area times the path of its centroid
    r_c = float(np.hypot((np.asarray(area["centroid"]) - p0) @ ex, (np.asarray(area["centroid"]) - p0) @ ey))
    turn = two_pi if full else breaks[-1] - breaks[0]
    volume = shapes.mass_properties(solid, 3)["mass"]
    if abs(area["mass"] * r_c * turn - volume) > 1e-6 * volume:
        raise SectionError("the meridian section does not turn into the body (its volume differs)")
    # the section at the first break: turn it back by half an interval
    back = K.gp_Trsf()
    back.SetRotation(K.gp_Ax1(K.gp_Pnt(*map(float, p0)), K.gp_Dir(*map(float, d))), breaks[0] - cut)
    section = K.BRepBuilderAPI_Transform(section, back, True).Shape()
    ev = math.cos(breaks[0]) * ex + math.sin(breaks[0]) * ey
    data = _plane_data(section, p0, d, ev, tol, diag)
    stations = 2 * len(breaks) if full else 2 * len(breaks) - 1

    def place(uv: np.ndarray, s: int) -> np.ndarray:
        k = s // 2
        if s % 2 == 0:
            a = breaks[k]
        else:
            nxt = breaks[k + 1] if k + 1 < len(breaks) else breaks[0] + two_pi
            a = 0.5 * (breaks[k] + nxt)
        return p0 + uv[0] * d + uv[1] * (math.cos(a) * ex + math.sin(a) * ey)

    _classify(data, place, stations, locator)
    data.update(kind="revolve", origin=p0.tolist(), eu=d.tolist(), ev=ev.tolist(), en=np.cross(d, ev).tolist(), ex=ex.tolist(),
                ey=ey.tolist(), breaks=breaks, full=bool(full), stations=stations, diag=diag, brep=_brep_bytes(section))
    return data


def in_report_tags(data: dict[str, Any], face_tag: Any, edge_tag: Any) -> dict[str, Any]:
    """The section with the body's faces and edges in the caller's tags (face_tag(local) / edge_tag(local), None when
    the entity was not found: SectionError). Vertices stay local: `body_vertices` gives their coordinates."""
    out = dict(data)
    for key in ("vertex_class", "edge_class", "face_class"):
        rows = []
        for row in data[key]:
            new = []
            for dim, num in row:
                if dim in (1, 2):
                    tag = (edge_tag if dim == 1 else face_tag)(num)
                    if tag is None:
                        raise SectionError(f"{'an edge' if dim == 1 else 'a face'} of the body was not found again in the model")
                    num = tag
                new.append([dim, num])
            rows.append(new)
        out[key] = rows
    return out

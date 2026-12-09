"""What the shell mesher needs to know of a mid-surface beside its faces (KERNEL_API 4, Wave D PR-D3; tapered faces PR-D2). Imports OCP:
worker processes only.

midsurface.build gives the mid-surface of a sheet body and, per mid face, its thickness and the faces of the body it
lies between. A shell mesh also needs

* a proof that gmsh numbers the faces, edges and vertices of the mid-surface as the kernel does: the size and the
  centre of every entity in kernel order (`measures`), which the mesh job compares with gmsh's after the import
  (the rule of handoff.to_gmsh, with the two halves in two processes);
* which side of every mid face each of its origin faces lies on, so that a pressure on the outside of the solid lands
  on the right side of the shell (`sides`, against the mid face's own normal at `point`), and which side is the
  larger of the two (`outer`: the default direction of the shell normal);
* where the other entities of the body went: a rim or a hole wall (a face of the body that joins the two sides of a
  wall) becomes mid edges, an edge of the body becomes the mid edge half a wall away from it, a vertex the nearest
  mid vertex. That is how named selections and sizing controls made on the solid reach the shell.

Plain data out, local numbers from 1 in kernel order: faces, edges and vertices of the body are those of
shapes.subshapes(solid, ...), those of the mid-surface are those of shapes.subshapes(mid, ...).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from . import _ocp as K
from . import midsurface, shapes

FRACTIONS = (0.17, 0.5, 0.83)   # where an edge is sampled
EDGE_REACH = 0.72               # a mid edge belongs to an edge of the body within this many wall thicknesses (a corner: 0.707)
VERTEX_REACH = 0.9              # a mid vertex to a vertex of the body (a corner of three walls: 0.866)
RIM_REACH = 0.51                # a mid edge to a rim face it does not lie on exactly (a rim that is not square to the wall)
PARALLEL = 0.9                  # cosine between a mid edge and the edge of the body it came from


def _dist(shape: Any, p: np.ndarray) -> tuple[float, np.ndarray]:
    """(distance from p to the shape, the nearest point of the shape)."""
    d = K.BRepExtrema_DistShapeShape(K.BRepBuilderAPI_MakeVertex(midsurface._pnt(p)).Vertex(), shape)
    if not d.IsDone() or d.NbSolution() < 1:
        return math.inf, p
    return float(d.Value()), midsurface._xyz(d.PointOnShape2(1))


def _box(shape: Any) -> np.ndarray:
    box = K.Bnd_Box()
    K.BRepBndLib.Add_s(shape, box, False)
    return np.array(K.bbox_corners(box))


def _measure(sub: Any, dim: int, zero: float) -> list[float]:
    """[size, x, y, z] of an entity as handoff.to_gmsh measures it: an entity without extent (a vertex, a pole edge)
    has size 0 and the position of its vertex."""
    if dim == 0:
        p = K.BRep_Tool.Pnt_s(K.as_vertex(sub))
        return [0.0, p.X(), p.Y(), p.Z()]
    mp = shapes.mass_properties(sub, dim)
    if dim == 1 and (mp["mass"] <= zero or K.BRep_Tool.Degenerated_s(K.as_edge(sub))):
        p = K.BRep_Tool.Pnt_s(K.as_vertex(shapes.subshapes(sub, "vertex")[0]))
        return [0.0, p.X(), p.Y(), p.Z()]
    return [float(mp["mass"]), *[float(c) for c in mp["centroid"]]]


def measures(shape: Any) -> dict[str, list[list[float]]]:
    """{"face": [[area, x, y, z]], "edge": [[length, x, y, z]], "vertex": [[0, x, y, z]]} in kernel order."""
    box = shapes.bbox(shape)
    diag = math.dist(box[:3], box[3:]) or 1.0
    return {kind: [_measure(s, dim, 1e-12 * diag ** dim) for s in shapes.subshapes(shape, kind)]
            for kind, dim in (("face", 2), ("edge", 1), ("vertex", 0))}


def describe(solid: Any, mid: Any, report: dict[str, Any], walls: dict[str, Any]) -> dict[str, Any]:
    """The map from the body to its mid-surface:

    {"measures": see measures(mid),
     "faces": [{"index", "point": a point inside the mid face, "normal": the face's own normal there (the direction
         gmsh's CAD normal is compared with), "sides": {origin face: +1 | -1, the side of that normal the face of
         the body lies on}, "outer": +1 | -1, the side of the larger origin face (the lower number when they are
         equal), "thickness", "origin_faces"}],
     "edges": [{"index", "faces": the mid faces that use it, "uses" (1: a free edge, 3 or more: a junction),
         "length"}],
     "edge_faces": {face of the body (a rim, a hole wall): [mid edges on it]},
     "body_edges": {edge of the body: [mid edges it became]},
     "body_vertices": {vertex of the body: mid vertex},
     "unmapped": {"edge_faces": [...], "edges": [...], "vertices": [...]} entities of the body with no counterpart}
    """
    box = shapes.bbox(solid)
    diag = math.dist(box[:3], box[3:]) or 1.0
    tol = max(midsurface.LENGTH_TOL * diag * 10.0, 1e-9)
    s_faces = shapes.subshapes(solid, "face")
    s_edges = [K.as_edge(e) for e in shapes.subshapes(solid, "edge")]
    s_vertices = shapes.subshapes(solid, "vertex")
    m_faces = shapes.subshapes(mid, "face")
    m_edges = [K.as_edge(e) for e in shapes.subshapes(mid, "edge")]
    m_vertices = shapes.subshapes(mid, "vertex")
    out: dict[str, Any] = {"measures": measures(mid)}
    t_max = max((float(r["thickness"]) for r in report["faces"]), default=0.0)

    # ---- faces: a point, the normal there, and the side of every origin face ----
    s_area = [midsurface._area(f) for f in s_faces]
    s_inside: dict[int, np.ndarray | None] = {}

    def inside(o: int) -> np.ndarray | None:
        if o not in s_inside:
            pts = midsurface._inside_points(s_faces[o - 1], 1)
            s_inside[o] = pts[0] if pts else None
        return s_inside[o]

    rows = []
    for i, f in enumerate(m_faces):
        r = report["faces"][i]
        side = midsurface._Side(i + 1, f)
        pts = midsurface._inside_points(f, 1)
        point = pts[0] if pts else np.array(shapes.mass_properties(f, 2)["centroid"])
        point, normal = side.foot(point)
        sides: dict[int, int] = {}
        for o in r["origin_faces"]:
            q = inside(int(o))
            if q is None:
                continue
            foot, n = side.foot(q)
            if n is None:
                continue
            d = float(np.dot(q - foot, n))
            # the face of the body is half a wall from the mid-surface; anything else is another sheet of the surface.
            # On a tapered face (PR-D2) the wall is the field's value at that foot, not the mean of the face
            t_here = midsurface.thickness_at(r, foot) if r.get("thickness_field") else float(r["thickness"])
            if abs(abs(d) - 0.5 * t_here) <= 0.1 * t_here + tol:
                sides[int(o)] = 1 if d > 0 else -1
        ranked = sorted(sides, key=lambda o: (-round(s_area[o - 1] / max(diag * diag, 1e-300), 9), o))
        rows.append({"index": i + 1, "point": [float(x) for x in point], "normal": [float(x) for x in normal] if normal is not None else None,
                     "sides": sides, "outer": sides[ranked[0]] if ranked else 1, "thickness": float(r["thickness"]),
                     "origin_faces": [int(o) for o in r["origin_faces"]]})
    out["faces"] = rows

    # ---- edges of the mid-surface: who uses them, sample points ----
    emap = K.shape_map()
    for e in m_edges:
        emap.Add(e)
    users: dict[int, list[int]] = {}
    for i, f in enumerate(m_faces):
        ex = K.TopExp_Explorer(f, K.TopAbs_EDGE)
        while ex.More():
            e = ex.Current()
            k = emap.FindIndex(e)
            twice = e.Orientation() not in (K.TopAbs_FORWARD, K.TopAbs_REVERSED)
            users.setdefault(k, []).extend([i + 1, i + 1] if twice else [i + 1])
            ex.Next()
    samples: dict[int, list[np.ndarray]] = {}
    boxes: dict[int, np.ndarray] = {}
    edges = []
    for j, e in enumerate(m_edges, start=1):
        if K.BRep_Tool.Degenerated_s(e):
            continue
        samples[j] = midsurface._edge_points(e, FRACTIONS)
        boxes[j] = _box(e)
        edges.append({"index": j, "faces": sorted(set(users.get(j, []))), "uses": len(users.get(j, [])),
                      "length": float(shapes.mass_properties(e, 1)["mass"])})
    out["edges"] = edges
    free = [row["index"] for row in edges if row["uses"] == 1]

    def near(box_a: np.ndarray, box_b: np.ndarray, reach: float) -> bool:
        return not (np.any(box_a[:3] > box_b[3:] + reach) or np.any(box_b[:3] > box_a[3:] + reach))

    # ---- rims and hole walls: the free mid edges that lie on them ----
    edge_faces: dict[int, list[int]] = {}
    unmapped: dict[str, list[int]] = {"edge_faces": [], "edges": [], "vertices": []}
    for o in sorted({int(x) for x in list(walls.get("edge_faces") or []) + list(walls.get("unpaired_faces") or [])}):
        face = s_faces[o - 1]
        fbox = _box(face)
        exact, loose = [], []
        for j in free:
            if not near(fbox, boxes[j], RIM_REACH * t_max + tol):
                continue
            d = max(_dist(face, p)[0] for p in samples[j])
            if d <= tol:
                exact.append(j)
            elif d <= RIM_REACH * t_max + tol:
                loose.append(j)
        if exact or loose:
            edge_faces[o] = exact or loose
        else:
            unmapped["edge_faces"].append(o)
    out["edge_faces"] = edge_faces

    # ---- edges of the body: the mid edge half a wall away, running the same way ----
    body_edges: dict[int, list[int]] = {}
    for k, e in enumerate(s_edges, start=1):
        if K.BRep_Tool.Degenerated_s(e):
            continue
        ebox = _box(e)
        reach = EDGE_REACH * t_max + tol
        got = []
        for j, pts in samples.items():
            if not near(ebox, boxes[j], reach):
                continue
            feet = [_dist(e, p) for p in pts]
            if max(d for d, _ in feet) > reach:
                continue
            a, b = pts[2] - pts[0], feet[2][1] - feet[0][1]
            la, lb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
            if la <= tol or (lb > 0.5 * la and abs(float(np.dot(a, b))) >= PARALLEL * la * lb):
                got.append(j)
        if got:
            body_edges[k] = got
        else:
            unmapped["edges"].append(k)
    out["body_edges"] = body_edges

    # ---- vertices of the body: the nearest mid vertex ----
    mv = np.array([midsurface._xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v))) for v in m_vertices]) if m_vertices else np.zeros((0, 3))
    body_vertices: dict[int, int] = {}
    for k, v in enumerate(s_vertices, start=1):
        p = midsurface._xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v)))
        if len(mv):
            d = np.linalg.norm(mv - p, axis=1)
            j = int(np.argmin(d))
            if d[j] <= VERTEX_REACH * t_max + tol:
                body_vertices[k] = j + 1
                continue
        unmapped["vertices"].append(k)
    out["body_vertices"] = body_vertices
    out["unmapped"] = unmapped
    return out

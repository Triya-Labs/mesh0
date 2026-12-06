"""Entity rows of one body for the topology report, measured in the kernel. Imports OCP: worker
processes only.

The instanced import (large assemblies) never loads the model into gmsh before "geometry ready", so the numbers the
report used to read from gmsh come from here, prototype by prototype: types, sizes, centres, boxes and adjacency of
the faces, edges and vertices of one solid. They are the numbers gmsh reports for the same shape: the type names
follow gmsh's own rule (the class of the underlying OpenCASCADE curve or surface), sizes and centres are
OpenCASCADE's mass properties, boxes are OpenCASCADE's bounding boxes, and the two vertices of an edge come in gmsh's
order. tests/test_wa2_assembly_instancing.py compares them entity by entity with a gmsh import.

Indices are local to the body, from 1, in kernel order (TopExp.MapShapes of the solid): face j of the k-th body of an
assembly whose bodies share no faces is kernel face (faces of the bodies before it) + j.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes

# gmsh's GEntity type names by the class of the OpenCASCADE geometry (OCCFace::geomType, OCCEdge::geomType); any
# other class, a trimmed surface included, is "Unknown" there
_SURFACE_NAMES = {"Geom_Plane": "Plane", "Geom_CylindricalSurface": "Cylinder", "Geom_ConicalSurface": "Cone",
                  "Geom_SphericalSurface": "Sphere", "Geom_ToroidalSurface": "Torus",
                  "Geom_BSplineSurface": "BSpline surface", "Geom_BezierSurface": "Bezier surface",
                  "Geom_SurfaceOfRevolution": "Surface of Revolution",
                  "Geom_SurfaceOfLinearExtrusion": "Surface of Extrusion"}
_CURVE_NAMES = {"Geom_Line": "Line", "Geom_Circle": "Circle", "Geom_Ellipse": "Ellipse", "Geom_Parabola": "Parabola",
                "Geom_Hyperbola": "Hyperbola", "Geom_TrimmedCurve": "TrimmedCurve", "Geom_OffsetCurve": "OffsetCurve",
                "Geom_BSplineCurve": "BSpline", "Geom_BezierCurve": "Bezier"}


def gmsh_face_type(face: Any) -> str:
    surf = K.BRep_Tool.Surface_s(K.as_face(face))
    if surf is None:
        return "Unknown"
    return _SURFACE_NAMES.get(str(surf.DynamicType().Name()), "Unknown")


def gmsh_edge_type(edge: Any) -> str:
    e = K.as_edge(edge)
    if K.BRep_Tool.Degenerated_s(e):
        return "Unknown"
    curve = K.BRep_Tool.Curve_s(e, 0.0, 0.0)
    if curve is None:
        return "Unknown"
    return _CURVE_NAMES.get(str(curve.DynamicType().Name()), "Unknown")


def _index_map(items: list[Any]) -> Any:
    m = K.shape_map()
    for s in items:
        m.Add(s)
    return m


def body_rows(solid: Any, face_props: list[dict[str, Any]] | None = None, volume: dict[str, Any] | None = None) -> dict[str, Any]:
    """Rows of one body. face_props / volume: shapes.mass_properties of its faces (in order) and of the body, when the
    caller has them already.

    {"body": {"volume", "area", "centroid", "inertia" (9, row-major, about the centroid), "bbox"},
     "faces": {"type": [...], "area": (n,), "centroid": (n, 3), "bbox": (n, 6), "edges": [[local edge indices]]},
     "edges": {"type", "length", "centroid", "bbox", "faces": [[local face indices]], "vertices": [[first, last]]},
     "vertices": {"xyz": (n, 3), "edges": [[local edge indices]]}}"""
    faces = shapes.subshapes(solid, "face")
    edges = shapes.subshapes(solid, "edge")
    verts = shapes.subshapes(solid, "vertex")
    edge_index, vert_index = _index_map(edges), _index_map(verts)
    if face_props is None:
        face_props = [shapes.mass_properties(f, 2) for f in faces]
    if volume is None:
        volume = shapes.mass_properties(solid, 3)

    face_edges: list[list[int]] = []
    edge_faces: list[set[int]] = [set() for _ in edges]
    for j, f in enumerate(faces, start=1):
        m = K.shape_map()
        K.TopExp.MapShapes_s(f, K.TopAbs_EDGE, m)
        own = sorted({edge_index.FindIndex(m.FindKey(i)) for i in range(1, m.Extent() + 1)})
        face_edges.append(own)
        for e in own:
            edge_faces[e - 1].add(j)

    e_type, e_len, e_cen, e_box, e_verts = [], [], [], [], []
    vert_edges: list[set[int]] = [set() for _ in verts]
    for k, sub in enumerate(edges, start=1):
        e = K.as_edge(sub)
        first, last = K.TopExp.FirstVertex_s(e, False), K.TopExp.LastVertex_s(e, False)
        ends = [vert_index.FindIndex(v) for v in (first, last) if v is not None and not v.IsNull()]
        for v in ends:
            if v:
                vert_edges[v - 1].add(k)
        e_verts.append([v for v in ends if v])
        e_type.append(gmsh_edge_type(e))
        if K.BRep_Tool.Degenerated_s(e):
            # a pole edge has no 3D curve: no length, and it sits on its vertex
            p = K.BRep_Tool.Pnt_s(K.as_vertex(first))
            xyz = [p.X(), p.Y(), p.Z()]
            e_len.append(0.0)
            e_cen.append(xyz)
            e_box.append(xyz + xyz)
            continue
        mp = shapes.mass_properties(e, 1)
        e_len.append(mp["mass"])
        e_cen.append(mp["centroid"])
        e_box.append(shapes.bbox(e))

    pts = [K.BRep_Tool.Pnt_s(K.as_vertex(v)) for v in verts]
    return {
        "body": {"volume": float(volume["mass"]), "area": float(sum(p["mass"] for p in face_props)),
                 "centroid": [float(v) for v in volume["centroid"]], "inertia": [float(v) for v in volume["inertia"]],
                 "bbox": shapes.bbox(solid)},
        "faces": {"type": [gmsh_face_type(f) for f in faces],
                  "area": np.array([p["mass"] for p in face_props], dtype=float),
                  "centroid": np.array([p["centroid"] for p in face_props], dtype=float).reshape(-1, 3),
                  "bbox": np.array([shapes.bbox(f) for f in faces], dtype=float).reshape(-1, 6), "edges": face_edges},
        "edges": {"type": e_type, "length": np.array(e_len, dtype=float),
                  "centroid": np.array(e_cen, dtype=float).reshape(-1, 3),
                  "bbox": np.array(e_box, dtype=float).reshape(-1, 6),
                  "faces": [sorted(s) for s in edge_faces], "vertices": e_verts},
        "vertices": {"xyz": np.array([[p.X(), p.Y(), p.Z()] for p in pts], dtype=float).reshape(-1, 3),
                     "edges": [sorted(s) for s in vert_edges]},
    }


def shape_boxes(solid: Any) -> dict[str, Any]:
    """Axis-aligned boxes of a body and of its faces and edges, as body_rows gives them: {"body": [6], "faces": (n, 6),
    "edges": (n, 6)}. For a copy placed by a rotation that is not a quarter turn, where the box of the prototype's
    rotated box would be too large (moved_boxes)."""
    e_box = []
    for sub in shapes.subshapes(solid, "edge"):
        e = K.as_edge(sub)
        if K.BRep_Tool.Degenerated_s(e):
            p = K.BRep_Tool.Pnt_s(K.as_vertex(K.TopExp.FirstVertex_s(e, False)))
            e_box.append([p.X(), p.Y(), p.Z()] * 2)
        else:
            e_box.append(shapes.bbox(e))
    return {"body": shapes.bbox(solid),
            "faces": np.array([shapes.bbox(f) for f in shapes.subshapes(solid, "face")], dtype=float).reshape(-1, 6),
            "edges": np.array(e_box, dtype=float).reshape(-1, 6)}


def is_quarter_turn(matrix: list[float], tol: float = 1e-12) -> bool:
    """Whether the rotation of a rigid 3x4 matrix maps the coordinate axes onto coordinate axes (identity, quarter and
    half turns about them): moved_boxes is then exact."""
    r = np.abs(np.array(matrix, dtype=float).reshape(3, 4)[:, :3])
    return bool(np.all(np.minimum(r, np.abs(r - 1.0)) <= tol))


def moved_boxes(boxes: np.ndarray, matrix: list[float]) -> np.ndarray:
    """Axis-aligned boxes (n, 6) of entities moved by a rigid 3x4 matrix: the box of the eight moved corners. Exact
    for a translation or a quarter turn; for any other rotation it is the box of the rotated box, so it can be
    larger than the entity's own box and is never smaller."""
    a = np.array(matrix, dtype=float).reshape(3, 4)
    r, t = a[:, :3], a[:, 3]
    b = np.asarray(boxes, dtype=float).reshape(-1, 6)
    centre = 0.5 * (b[:, :3] + b[:, 3:])
    half = 0.5 * (b[:, 3:] - b[:, :3])
    c = centre @ r.T + t
    h = half @ np.abs(r).T
    return np.hstack([c - h, c + h])


def moved_points(points: np.ndarray, matrix: list[float]) -> np.ndarray:
    a = np.array(matrix, dtype=float).reshape(3, 4)
    return np.asarray(points, dtype=float).reshape(-1, 3) @ a[:, :3].T + a[:, 3]


def moved_inertia(inertia: list[float], matrix: list[float]) -> list[float]:
    r = np.array(matrix, dtype=float).reshape(3, 4)[:, :3]
    return [float(v) for v in (r @ np.array(inertia, dtype=float).reshape(3, 3) @ r.T).ravel()]

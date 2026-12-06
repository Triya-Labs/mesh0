"""Topology signatures: what a body, face or edge looks like, as plain numbers, so it can be found again without
its tag (KERNEL_API 1). Imports OCP: worker processes only.

Two uses:

* Recipe references (recipe.py): a face is referenced by its surface type, area, centroid, mean normal, bounding
  box and adjacency hash, never by its tag alone, so a step replays on revised CAD.
* Instancing (PR-A2): two bodies with the same `shape_key` are candidates for "the same part placed twice". The key
  holds only quantities a rigid motion keeps (volume, area, principal moments of inertia, face and edge counts) and a
  chirality number that changes sign under a mirror. Equal keys are a candidate, never a proof: the caller still has
  to find the rigid transform and compare the copies face by face.
"""
from __future__ import annotations

import hashlib
import math
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes

# Gauss-Legendre nodes and weights on [-1, 1] (8 points), for the boundary integral of the mean normal
_GAUSS_X, _GAUSS_W = np.polynomial.legendre.leggauss(8)
_CURVE_PIECES = 8
# quantities in a key are rounded to this many significant digits (the plan's "to 6 digits")
KEY_DIGITS = 6


def _q(v: float, digits: int = KEY_DIGITS) -> str:
    """v rounded to `digits` significant digits, as text; values within round-off of zero print as 0."""
    if not math.isfinite(v):
        return "nan"
    s = f"{v:.{digits - 1}e}"
    return "0" if float(s) == 0.0 else s


def _digest(parts: list[str]) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def surface_type(face: Any) -> str:
    """"Plane", "Cylinder", "Cone", "Sphere", "Torus", "BSplineSurface", ... (the names gmsh's getType uses)."""
    name = K.enum_name(K.BRepAdaptor_Surface(K.as_face(face)).GetType())
    return {"GeomAbs_Plane": "Plane", "GeomAbs_Cylinder": "Cylinder", "GeomAbs_Cone": "Cone", "GeomAbs_Sphere": "Sphere",
            "GeomAbs_Torus": "Torus", "GeomAbs_BezierSurface": "BezierSurface", "GeomAbs_BSplineSurface": "BSplineSurface",
            "GeomAbs_SurfaceOfRevolution": "SurfaceOfRevolution", "GeomAbs_SurfaceOfExtrusion": "SurfaceOfExtrusion",
            "GeomAbs_OffsetSurface": "OffsetSurface"}.get(name, "Surface")


def curve_type(edge: Any) -> str:
    """"Line", "Circle", "Ellipse", "BSplineCurve", ...; "Degenerated" for a pole edge without a 3D curve."""
    e = K.as_edge(edge)
    if K.BRep_Tool.Degenerated_s(e):
        return "Degenerated"
    name = K.enum_name(K.BRepAdaptor_Curve(e).GetType())
    return {"GeomAbs_Line": "Line", "GeomAbs_Circle": "Circle", "GeomAbs_Ellipse": "Ellipse",
            "GeomAbs_Hyperbola": "Hyperbola", "GeomAbs_Parabola": "Parabola", "GeomAbs_BezierCurve": "BezierCurve",
            "GeomAbs_BSplineCurve": "BSplineCurve", "GeomAbs_OffsetCurve": "OffsetCurve"}.get(name, "Curve")


def _edge_moment(edge: Any) -> np.ndarray:
    """Integral of r x dr along the edge, in the direction of its orientation."""
    e = K.as_edge(edge)
    if K.BRep_Tool.Degenerated_s(e):
        return np.zeros(3)
    c = K.BRepAdaptor_Curve(e)
    t0, t1 = c.FirstParameter(), c.LastParameter()
    if K.enum_name(c.GetType()) == "GeomAbs_Line":
        a, b = c.Value(t0), c.Value(t1)
        out = np.cross([a.X(), a.Y(), a.Z()], [b.X(), b.Y(), b.Z()])   # exact for a straight segment
    else:
        out = np.zeros(3)
        p, d = K.gp_Pnt(), K.gp_Vec()
        h = (t1 - t0) / _CURVE_PIECES
        for k in range(_CURVE_PIECES):
            mid = t0 + (k + 0.5) * h
            for x, w in zip(_GAUSS_X, _GAUSS_W):
                c.D1(mid + 0.5 * h * x, p, d)
                out += 0.5 * h * w * np.cross([p.X(), p.Y(), p.Z()], [d.X(), d.Y(), d.Z()])
    return -out if e.Orientation() == K.TopAbs_REVERSED else out


def mean_normal(face: Any, area: float | None = None) -> list[float]:
    """The area-weighted mean of the face's outward unit normal: (integral of n dA) / area.

    A unit vector for a planar face, shorter the more the face curves (zero for a full cylinder, sphere or torus).
    It depends on the face alone, not on how its surface is parametrised: by Stokes' theorem the integral of n dA
    equals half the integral of r x dr around the boundary loops, so only the edges are evaluated. "Outward" is the
    face's own orientation (pointing out of the body it was explored from)."""
    f = K.as_face(face)
    total = np.zeros(3)
    # explored as a FORWARD face, the edges run counter-clockwise around the surface's own normal
    ex = K.TopExp_Explorer(f.Oriented(K.TopAbs_FORWARD), K.TopAbs_EDGE)
    while ex.More():
        total += _edge_moment(ex.Current())
        ex.Next()
    total *= 0.5
    if f.Orientation() == K.TopAbs_REVERSED:
        total = -total
    if area is None:
        area = shapes.mass_properties(f, 2)["mass"]
    if area <= 0:
        return [0.0, 0.0, 0.0]
    return [float(v) for v in total / area]


def _neighbours(shape: Any, sub: int, sup: int) -> Any:
    m = K.ancestor_map()
    K.TopExp.MapShapesAndAncestors_s(shape, sub, sup, m)
    return m


def _unique(items: Any) -> list[Any]:
    m = K.shape_map()
    for s in items:
        m.Add(s)
    return [m.FindKey(i) for i in range(1, m.Extent() + 1)]


def face_signatures(shape: Any, indices: list[int] | None = None) -> list[dict[str, Any]]:
    """Signatures of the faces with the given kernel indices (all faces when None), in that order.

    {"kind": "face", "index", "type", "size" (area), "centroid", "normal" (mean_normal), "bbox", "edges" (count),
    "adjacency"}. adjacency hashes what the face touches: for every boundary edge its length and the type and area of
    the faces on its other side, sorted. It does not change under a rigid motion."""
    faces = shapes.subshapes(shape, "face")
    edge_faces = _neighbours(shape, K.TopAbs_EDGE, K.TopAbs_FACE)
    index_of = K.shape_map()   # face -> kernel index
    for f in faces:
        index_of.Add(f)
    area_cache: dict[int, float] = {}

    def area_of(f: Any) -> float:
        k = index_of.FindIndex(f)
        if k not in area_cache:
            area_cache[k] = shapes.mass_properties(f, 2)["mass"]
        return area_cache[k]

    out = []
    for i in (indices if indices is not None else range(1, len(faces) + 1)):
        if not 1 <= i <= len(faces):
            raise shapes.KernelError(f"The shape has no face with kernel index {i}.")
        f = faces[i - 1]
        mp = shapes.mass_properties(f, 2)
        area_cache[i] = mp["mass"]
        ring = []
        edges = _unique(shapes.subshapes(f, "edge"))
        for e in edges:
            length = shapes.mass_properties(e, 1)["mass"]
            others = [g for g in (edge_faces.FindFromKey(e) if edge_faces.Contains(e) else []) if not g.IsSame(f)]
            ring.append(_q(length) + ":" + ",".join(sorted(surface_type(g) + "/" + _q(area_of(g)) for g in _unique(others))))
        out.append({"kind": "face", "index": i, "type": surface_type(f), "size": mp["mass"], "centroid": mp["centroid"],
                    "normal": mean_normal(f, mp["mass"]), "bbox": shapes.bbox(f), "edges": len(edges),
                    "adjacency": _digest(sorted(ring))})
    return out


def edge_signatures(shape: Any, indices: list[int] | None = None) -> list[dict[str, Any]]:
    """Signatures of the edges with the given kernel indices (all edges when None), in that order.

    {"kind": "edge", "index", "type", "size" (length), "centroid", "normal" (the chord from start to end divided by
    the length: a unit vector for a straight edge, zero for a closed one; its sign follows the edge's orientation, so
    compare it up to sign), "bbox", "adjacency" (types and areas of the faces that meet at the edge)}."""
    edges = shapes.subshapes(shape, "edge")
    edge_faces = _neighbours(shape, K.TopAbs_EDGE, K.TopAbs_FACE)
    face_key: dict[int, str] = {}   # face (by its index in a local map) -> "type/area", computed once per face
    seen = K.shape_map()

    def key_of(g: Any) -> str:
        k = seen.Add(g)
        if k not in face_key:
            face_key[k] = surface_type(g) + "/" + _q(shapes.mass_properties(g, 2)["mass"])
        return face_key[k]

    out = []
    for i in (indices if indices is not None else range(1, len(edges) + 1)):
        if not 1 <= i <= len(edges):
            raise shapes.KernelError(f"The shape has no edge with kernel index {i}.")
        e = K.as_edge(edges[i - 1])
        kind = curve_type(e)
        mp = shapes.mass_properties(e, 1)
        chord = [0.0, 0.0, 0.0]
        if kind == "Degenerated":
            # a pole edge has no 3D curve: it sits on its vertex
            pt = K.BRep_Tool.Pnt_s(K.as_vertex(shapes.subshapes(e, "vertex")[0]))
            mp = {"mass": 0.0, "centroid": [pt.X(), pt.Y(), pt.Z()]}
        elif mp["mass"] > 0:
            c = K.BRepAdaptor_Curve(e)
            a, b = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
            sign = -1.0 if e.Orientation() == K.TopAbs_REVERSED else 1.0
            chord = [sign * (b.X() - a.X()) / mp["mass"], sign * (b.Y() - a.Y()) / mp["mass"], sign * (b.Z() - a.Z()) / mp["mass"]]
        around = _unique(edge_faces.FindFromKey(e) if edge_faces.Contains(e) else [])
        ring = sorted(key_of(g) for g in around)
        out.append({"kind": "edge", "index": i, "type": kind, "size": mp["mass"], "centroid": mp["centroid"],
                    "normal": chord, "bbox": shapes.bbox(e) if kind != "Degenerated" else mp["centroid"] * 2,
                    "adjacency": _digest(ring)})
    return out


def chirality(points: np.ndarray, weights: np.ndarray, centre: np.ndarray) -> float:
    """A number in [-1, 1] that a rotation keeps and a mirror negates, from weighted points around a centre.

    With d the offsets from the centre, S = sum w d d^T (second moments) and t = sum w |d|^2 d (a third moment), it
    is the triple product of the unit vectors along t, S t and S^2 t. Zero for a set with a mirror plane, and also
    for some sets without one (when t vanishes or is an eigenvector of S): then it simply tells nothing."""
    d = np.asarray(points, dtype=float).reshape(-1, 3) - np.asarray(centre, dtype=float)
    w = np.asarray(weights, dtype=float)
    if len(d) == 0:
        return 0.0
    scale = float(np.sqrt((w[:, None] * d * d).sum() / max(w.sum(), 1e-300))) or 1.0
    d = d / scale
    w = w / max(w.sum(), 1e-300)
    s = (w[:, None, None] * d[:, :, None] * d[:, None, :]).sum(axis=0)
    t = (w[:, None] * (d * d).sum(axis=1)[:, None] * d).sum(axis=0)
    vecs = [t, s @ t, s @ s @ t]
    norms = [float(np.linalg.norm(v)) for v in vecs]
    # below 1e-9 of the (unit) scale a vector is round-off: no direction, no handedness
    if min(norms[0], norms[1] / max(np.trace(s), 1e-300), norms[2] / max(np.trace(s) ** 2, 1e-300)) < 1e-9:
        return 0.0
    return float(np.linalg.det(np.array([v / n for v, n in zip(vecs, norms)])))


def body_signature(body: Any, index: int = 0) -> dict[str, Any]:
    """Signature of one body (or of any shape taken as one part).

    {"kind": "body", "index", "type": "Solid", "size" (volume), "area", "centroid", "bbox", "moments" (principal
    moments of inertia about the centroid, ascending), "faces", "edges" (counts), "chirality", "shape_key"}.
    size, area, moments, the counts, chirality and shape_key are the same for a rigidly moved copy; shape_key (their
    digest at 6 significant digits) differs for a mirrored copy of a handed part and for a copy scaled by 1e-3."""
    vol = shapes.mass_properties(body, 3)
    faces = shapes.subshapes(body, "face")
    n_edges = shapes.count(body, "edge")
    props = [shapes.mass_properties(f, 2) for f in faces]
    area = float(sum(p["mass"] for p in props))
    inertia = np.array(vol["inertia"], dtype=float).reshape(3, 3)
    moments = [float(v) for v in np.sort(np.linalg.eigvalsh(0.5 * (inertia + inertia.T)))] if vol["mass"] > 0 else [0.0, 0.0, 0.0]
    chi = chirality(np.array([p["centroid"] for p in props]), np.array([p["mass"] for p in props]),
                    np.array(vol["centroid"])) if props else 0.0
    chi = 0.0 if abs(chi) < 1e-6 else chi
    chi_key = round(chi, 3) + 0.0   # + 0.0: no "-0.0"
    key = _digest([_q(vol["mass"]), _q(area), *(_q(m) for m in moments), str(len(faces)), str(n_edges), f"{chi_key:.3f}"])
    return {"kind": "body", "index": index, "type": "Solid", "size": vol["mass"], "area": area,
            "centroid": vol["centroid"], "bbox": shapes.bbox(body), "moments": moments, "faces": len(faces),
            "edges": n_edges, "chirality": chi, "shape_key": key}


def body_signatures(shape: Any) -> list[dict[str, Any]]:
    """body_signature of every body of the shape, in kernel-index order."""
    return [body_signature(b, i + 1) for i, b in enumerate(shapes.subshapes(shape, "body"))]


def same_shape(a: dict[str, Any], b: dict[str, Any], rtol: float = 1e-6) -> bool:
    """Whether two body signatures can be the same part placed twice: counts equal, volume, area and principal
    moments within rtol, chirality within 1e-3. Use it instead of comparing shape_key when a value may sit on a
    rounding boundary. True is a candidate, not a proof (see the module docstring)."""
    if a["faces"] != b["faces"] or a["edges"] != b["edges"]:
        return False
    pairs = [(a["size"], b["size"]), (a["area"], b["area"]), *zip(a["moments"], b["moments"])]
    if any(abs(x - y) > rtol * max(abs(x), abs(y), 1e-300) for x, y in pairs):
        return False
    return abs(a["chirality"] - b["chirality"]) <= 1e-3

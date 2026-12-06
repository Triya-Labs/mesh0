"""Display triangles of bodies from OpenCASCADE's BRepMesh. Imports OCP: worker processes only.

Used by the instanced import: every prototype is triangulated once and worker/instanced.py copies the triangles to
each instance by its rigid transform, in the layout of the viewer's tessellation file. The nodes BRepMesh creates lie
on the faces (they are surface points), and neighbouring faces share the points of their common edge, so there are
no cracks. Normals are the area-weighted triangle normals at each node within a face, pointing out of the body.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes


def mesh(shape: Any, linear: float, angular: float, threads: int = 1, algorithm: str = "delabella") -> float:
    """Triangulate every face of the shape (the triangulation is stored on the shape). linear: largest distance
    between a triangle and its face, in model units; angular: largest angle between neighbouring segments along a
    curve, in radians. algorithm: "delabella" (OpenCASCADE's fast 2D Delaunay: a plate with 315 holes takes 0.6 s
    instead of 4.4 s and a fifth of the memory) or "watson" (the classic one). threads > 1 meshes faces in parallel;
    the first parallel call of a process fixes the size of OpenCASCADE's thread pool. Returns the seconds spent."""
    t0 = time.monotonic()
    par = K.IMeshTools_Parameters()
    par.Deflection = float(linear)
    par.Angle = float(angular)
    par.InParallel = threads > 1
    if algorithm == "delabella":
        par.MeshAlgo = K.IMeshTools_MeshAlgoType.IMeshTools_MeshAlgoType_Delabella
    if threads > 1:
        K.OSD_ThreadPool.DefaultPool_s(int(threads))
    K.BRepMesh_IncrementalMesh(shape, par)
    return time.monotonic() - t0


def _moved(points: np.ndarray, loc: Any) -> tuple[np.ndarray, bool]:
    """Points of a triangulation (stored in the frame of the underlying shape) in the located shape's frame, and
    whether the location mirrors."""
    if loc.IsIdentity():
        return points, False
    t = loc.Transformation()
    a = np.array([[t.Value(i, j) for j in (1, 2, 3, 4)] for i in (1, 2, 3)], dtype=float)
    return points @ a[:, :3].T + a[:, 3], bool(t.IsNegative())


def body_triangles(solid: Any) -> dict[str, Any]:
    """The display data of one meshed body (call mesh() on it, or on a shape that holds it, first).

    {"positions": (nv, 3) float64, "normals": (nv, 3), "indices": (3 nt,) int64 into positions,
     "faces": [(local face index from 1, first vertex, vertex count, first index, index count)],
     "edge_positions": (ne, 3) float64, two points per segment, "edges": [(local edge index, first point, count)],
     "missing": local indices of the faces BRepMesh left without triangles}."""
    faces = shapes.subshapes(solid, "face")
    edge_index = K.shape_map()
    K.TopExp.MapShapes_s(solid, K.TopAbs_EDGE, edge_index)
    positions, tris, face_rows, missing = [], [], [], []
    edge_pts: dict[int, np.ndarray] = {}
    nv = ni = 0
    loc = K.TopLoc_Location()
    for j, sub in enumerate(faces, start=1):
        face = K.as_face(sub)
        tri = K.BRep_Tool.Triangulation_s(face, loc)
        if tri is None or tri.NbTriangles() == 0 or tri.NbNodes() == 0:
            missing.append(j)
            continue
        pts = np.array([tri.Node(i).Coord() for i in range(1, tri.NbNodes() + 1)], dtype=float).reshape(-1, 3)
        idx = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], dtype=np.int64).reshape(-1, 3) - 1
        pts, mirrored = _moved(pts, loc)
        if (face.Orientation() == K.TopAbs_REVERSED) != mirrored:
            idx = idx[:, [0, 2, 1]]   # triangles follow the surface's own normal: make them face out of the body
        positions.append(pts)
        tris.append(idx + nv)
        face_rows.append((j, nv, len(pts), ni, idx.size))
        nv += len(pts)
        ni += idx.size
        # the boundary polylines of this face, for the edges not drawn yet
        ex = K.TopExp_Explorer(face, K.TopAbs_EDGE)
        while ex.More():
            cur = ex.Current()
            ex.Next()
            k = edge_index.FindIndex(cur)
            if not k or k in edge_pts:
                continue
            edge = K.as_edge(cur)
            if K.BRep_Tool.Degenerated_s(edge):
                continue
            poly = K.BRep_Tool.PolygonOnTriangulation_s(edge, tri, loc)
            if poly is None or poly.NbNodes() < 2:
                continue
            chain = pts[np.array([poly.Node(i) for i in range(1, poly.NbNodes() + 1)], dtype=np.int64) - 1]
            seg = np.empty((2 * (len(chain) - 1), 3), dtype=float)
            seg[0::2], seg[1::2] = chain[:-1], chain[1:]
            edge_pts[k] = seg
    if positions:
        pos = np.concatenate(positions, axis=0)
        idx = np.concatenate(tris, axis=0)
        a, b = pos[idx[:, 1]] - pos[idx[:, 0]], pos[idx[:, 2]] - pos[idx[:, 0]]
        fn = np.stack([a[:, 1] * b[:, 2] - a[:, 2] * b[:, 1], a[:, 2] * b[:, 0] - a[:, 0] * b[:, 2],
                       a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]], axis=1)
        nrm = np.zeros_like(pos)     # nodes are per face, so normals never blend across an edge of the body
        for k in range(3):
            np.add.at(nrm, idx[:, k], fn)
        length = np.sqrt((nrm * nrm).sum(axis=1))
        length[length == 0] = 1.0
        nrm /= length[:, None]
        indices = idx.ravel()
    else:
        pos, nrm, indices = np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=np.int64)
    edge_rows, parts, ne = [], [], 0
    for k in sorted(edge_pts):
        edge_rows.append((k, ne, len(edge_pts[k])))
        parts.append(edge_pts[k])
        ne += len(edge_pts[k])
    return {"positions": pos, "normals": nrm, "indices": indices, "faces": face_rows,
            "edge_positions": np.concatenate(parts, axis=0) if parts else np.zeros((0, 3)), "edges": edge_rows,
            "missing": missing}


def tessellate_bodies(solids: list[Any], linear: float, angular: float, threads: int = 1) -> dict[str, Any]:
    """mesh() and body_triangles() for a list of bodies: {"bodies": [body_triangles per solid], "seconds": {"mesh",
    "extract"}, "retried": number of bodies meshed again with the classic algorithm because the fast one left a
    face without triangles}."""
    from .instancing import compound

    t_mesh = mesh(compound(solids), linear, angular, threads)
    t0 = time.monotonic()
    out = [body_triangles(s) for s in solids]
    retried = 0
    for k, s in enumerate(solids):
        if out[k]["missing"]:
            retried += 1
            K.BRepTools.Clean_s(s)
            t_mesh += mesh(s, linear, angular, 1, algorithm="watson")
            out[k] = body_triangles(s)
    return {"bodies": out, "seconds": {"mesh": round(t_mesh, 3), "extract": round(time.monotonic() - t0, 3)}, "retried": retried}


def distance_to_face(solid: Any, face_index: int, points: np.ndarray) -> float:
    """The largest distance from the points to face `face_index` (local, from 1) of the body: how far display
    vertices are from the CAD face they claim (tests)."""
    face = shapes.subshapes(solid, "face")[face_index - 1]
    worst = 0.0
    for p in np.asarray(points, dtype=float).reshape(-1, 3):
        v = K.BRepBuilderAPI_MakeVertex(K.gp_Pnt(float(p[0]), float(p[1]), float(p[2]))).Vertex()
        d = K.BRepExtrema_DistShapeShape(v, face)
        worst = max(worst, float(d.Value()) if d.IsDone() else float("inf"))
    return worst

"""Instancing: find the bodies of an assembly that are the same part placed more than once, with a verified rigid
transform for every copy. Imports OCP: worker processes only.

A body becomes an instance of a prototype (the first body of its family, in body order) only when one of these holds:

* File instance: the STEP file itself places one solid twice (same underlying shape, two locations) and the motion
  between the two locations is rigid (no scale, no mirror). Nothing to verify: it is the same geometry.
* Geometric instance: a different solid with the same signature (volume, area, principal moments of inertia within
  1e-6 relative, same face / edge / vertex counts) for which a proper rotation R and translation t exist such that
  R p + t reproduces the candidate: every face centroid and every vertex within the tolerance, every face area
  within 1e-6 relative plus what the position tolerance allows (tolerance x perimeter), the same surface types, and
  the inertia tensor R I R^T within 1e-5. The signature only proposes; this check decides. A mirrored copy has the same signature but no proper rotation passes, so it stays its
  own prototype, and so does a near-copy (one hole moved).

The tolerance on positions is min(1e-6 of the model diagonal, 1e-5 of the body diagonal).

An accepted geometric instance is replaced by the prototype's own shape moved by (R, t): downstream (tessellation,
BREP hand-off, meshing in PR-A3) every instance of a family is exactly the same geometry.
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes
from .signature import surface_type

SIGNATURE_RTOL = 1e-6
INERTIA_RTOL = 1e-5        # of the largest entry of the inertia tensor, after the rotation
POSITION_TOL_MODEL = 1e-6   # of the model diagonal
POSITION_TOL_BODY = 1e-5    # of the body diagonal
IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0]
# the unordered search (a copy whose faces are listed in another order) compares all point pairs: not above this
UNORDERED_MAX_POINTS = 4000


def measure(solid: Any) -> dict[str, Any]:
    """What instancing compares of one body: volume, centroid, inertia tensor (3x3 about the centroid), principal
    moments, total area, per face area / centroid / surface type (in the body's own face order), vertex points and the
    counts. Plain numbers and numpy arrays; "raw" keeps the mass properties as shapes.mass_properties returned them
    (topology.body_rows reuses them)."""
    vol = shapes.mass_properties(solid, 3)
    faces = shapes.subshapes(solid, "face")
    props = [shapes.mass_properties(f, 2) for f in faces]
    verts = shapes.subshapes(solid, "vertex")
    pts = [K.BRep_Tool.Pnt_s(K.as_vertex(v)) for v in verts]
    inertia = np.array(vol["inertia"], dtype=float).reshape(3, 3)
    inertia = 0.5 * (inertia + inertia.T)
    return {"volume": float(vol["mass"]), "centroid": np.array(vol["centroid"], dtype=float), "inertia": inertia,
            "moments": np.sort(np.linalg.eigvalsh(inertia)), "area": float(sum(p["mass"] for p in props)),
            "face_area": np.array([p["mass"] for p in props], dtype=float),
            "face_centroid": np.array([p["centroid"] for p in props], dtype=float).reshape(-1, 3),
            "face_type": [surface_type(f) for f in faces],
            "vertex": np.array([[p.X(), p.Y(), p.Z()] for p in pts], dtype=float).reshape(-1, 3),
            "faces": len(faces), "edges": shapes.count(solid, "edge"), "vertices": len(verts),
            "raw": {"volume": vol, "faces": props}}


def _close(a: float, b: float, rtol: float = SIGNATURE_RTOL) -> bool:
    return abs(a - b) <= rtol * max(abs(a), abs(b), 1e-300)


def same_signature(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Candidates only: counts equal; volume, area and the principal moments within SIGNATURE_RTOL."""
    if (a["faces"], a["edges"], a["vertices"]) != (b["faces"], b["edges"], b["vertices"]):
        return False
    if not _close(a["volume"], b["volume"]) or not _close(a["area"], b["area"]):
        return False
    scale = max(float(a["moments"][-1]), float(b["moments"][-1]), 1e-300)
    return bool(np.all(np.abs(a["moments"] - b["moments"]) <= SIGNATURE_RTOL * scale))


def body_extent(m: dict[str, Any]) -> float:
    """A length for the body's own tolerance: the diagonal of the box of its vertices and face centroids, or the
    cube root of the volume when that box is empty (a sphere)."""
    pts = np.vstack([m["face_centroid"], m["vertex"]]) if len(m["vertex"]) or len(m["face_centroid"]) else np.zeros((0, 3))
    d = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) if len(pts) else 0.0
    return max(d, abs(m["volume"]) ** (1.0 / 3.0))


def _kabsch(x: np.ndarray, y: np.ndarray, w: np.ndarray) -> tuple[np.ndarray, int]:
    """The proper rotation R minimising sum w |R x - y|^2, and the rank of the point set (0: all points at the
    origin, 1: on a line, 2 or 3: the rotation is determined)."""
    h = (x * w[:, None]).T @ y
    u, s, vt = np.linalg.svd(h)
    d = np.sign(np.linalg.det(vt.T @ u.T)) or 1.0
    r = vt.T @ np.diag([1.0, 1.0, d]) @ u.T
    sx = np.linalg.svd(x * np.sqrt(w)[:, None], compute_uv=False) if len(x) else np.zeros(3)
    top = float(sx[0]) if len(sx) else 0.0
    rank = 0 if top <= 1e-12 else int(np.sum(sx > 1e-7 * top))
    return r, rank


def _rotation_about(axis: np.ndarray, angle: float) -> np.ndarray:
    a = axis / np.linalg.norm(axis)
    k = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)


def _align(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The smallest rotation taking direction a onto direction b."""
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    axis = np.cross(a, b)
    s, c = float(np.linalg.norm(axis)), float(a @ b)
    if s < 1e-14:
        if c > 0:
            return np.eye(3)
        other = np.cross(a, [1.0, 0.0, 0.0])
        if np.linalg.norm(other) < 1e-6:
            other = np.cross(a, [0.0, 1.0, 0.0])
        return _rotation_about(other, math.pi)
    return _rotation_about(axis, math.atan2(s, c))


def _frame(q1: np.ndarray, q2: np.ndarray) -> np.ndarray:
    e1 = q1 / np.linalg.norm(q1)
    e2 = q2 - (q2 @ e1) * e1
    e2 = e2 / np.linalg.norm(e2)
    return np.column_stack([e1, e2, np.cross(e1, e2)])


def _about_line(r0: np.ndarray, line: np.ndarray, p: dict[str, Any], b: dict[str, Any]) -> list[np.ndarray]:
    """r0 already takes the line the points of p lie on onto b's. What is left is a rotation about that line, which
    the points cannot give: the rotations that also take a principal axis of p's inertia onto b's (a torus, an
    elliptic cylinder), and r0 itself (a sphere, a round bar)."""
    out = [r0]
    line = line / np.linalg.norm(line)
    wp, vp = np.linalg.eigh(r0 @ p["inertia"] @ r0.T)
    wb, vb = np.linalg.eigh(b["inertia"])
    for k in range(3):
        a = vp[:, k] - (vp[:, k] @ line) * line
        c = vb[:, k] - (vb[:, k] @ line) * line
        if np.linalg.norm(a) < 0.5 or np.linalg.norm(c) < 0.5:
            continue   # (nearly) along the line: tells nothing about the angle
        angle = math.atan2(float(np.cross(a, c) @ line), float(a @ c))
        out += [_rotation_about(line, angle) @ r0, _rotation_about(line, angle + math.pi) @ r0]
        break
    return out


def _points(m: dict[str, Any]) -> tuple[np.ndarray, list[str]]:
    """Face centroids then vertices, about the centre of mass, with a label each (surface type, or "v")."""
    pts = np.vstack([m["face_centroid"], m["vertex"]]) - m["centroid"]
    return pts, list(m["face_type"]) + ["v"] * len(m["vertex"])


MAX_CANDIDATES = 256


def _candidates(p: dict[str, Any], b: dict[str, Any], tol: float, ordered: bool) -> list[np.ndarray]:
    """Proper rotations that could take p onto b, from two reference points of p (the one farthest from the centre
    of mass and the one farthest from the line through it) and every pair of points of b that sits the same way
    (same labels, same distances). ordered: only the pair with the same indices."""
    q, lq = _points(p)
    u, lu = _points(b)
    if len(q) == 0:
        return [np.eye(3)]
    rq = np.linalg.norm(q, axis=1)
    i1 = int(rq.argmax())
    if rq[i1] <= 10 * tol:
        return _about_line(np.eye(3), np.array([0.0, 0.0, 1.0]), p, b) + _about_line(np.eye(3), np.array([1.0, 0.0, 0.0]), p, b)
    e1 = q[i1] / rq[i1]
    off = np.linalg.norm(q - np.outer(q @ e1, e1), axis=1)
    i2 = int(off.argmax())
    collinear = off[i2] <= 10 * tol
    ru = np.linalg.norm(u, axis=1)
    first = [i1] if ordered else [j for j in range(len(u)) if lu[j] == lq[i1] and abs(ru[j] - rq[i1]) <= tol]
    out: list[np.ndarray] = []
    for j1 in first:
        if ru[j1] <= 10 * tol:
            continue
        if collinear:
            out += _about_line(_align(q[i1], u[j1]), u[j1], p, b)
        else:
            d12 = float(np.linalg.norm(q[i2] - q[i1]))
            second = [i2] if ordered else [j for j in range(len(u)) if lu[j] == lq[i2] and abs(ru[j] - rq[i2]) <= tol
                                           and abs(float(np.linalg.norm(u[j] - u[j1])) - d12) <= 2 * tol]
            for j2 in second:
                e = u[j1] / ru[j1]
                if np.linalg.norm(u[j2] - (u[j2] @ e) * e) <= 5 * tol:
                    continue
                out.append(_frame(u[j1], u[j2]) @ _frame(q[i1], q[i2]).T)
        if len(out) >= MAX_CANDIDATES:
            break
    return out[:MAX_CANDIDATES]


def _check(p: dict[str, Any], b: dict[str, Any], r: np.ndarray, tol: float, order: np.ndarray | None,
           vorder: np.ndarray | None) -> float | None:
    """The largest position error of p moved by r onto b (face centroids and vertices), or None when the copy is not
    proven. order / vorder: which face / vertex of b each face / vertex of p lands on (None: the same index)."""
    t = b["centroid"] - r @ p["centroid"]
    if abs(np.linalg.det(r) - 1.0) > 1e-9:
        return None
    scale = max(float(np.abs(b["inertia"]).max()), 1e-300)
    if float(np.abs(r @ p["inertia"] @ r.T - b["inertia"]).max()) > INERTIA_RTOL * scale:
        return None
    fb = b["face_centroid"] if order is None else b["face_centroid"][order]
    ab = b["face_area"] if order is None else b["face_area"][order]
    tb = b["face_type"] if order is None else [b["face_type"][i] for i in order]
    vb = b["vertex"] if vorder is None else b["vertex"][vorder]
    if tb != p["face_type"]:
        return None
    # a boundary that moves by the position tolerance changes the area of a face of area A by about tol x perimeter
    big = np.maximum(np.abs(ab), np.abs(p["face_area"]))
    if np.any(np.abs(ab - p["face_area"]) > SIGNATURE_RTOL * big + 8.0 * tol * np.sqrt(big)):
        return None
    worst = 0.0
    for src, dst in ((p["face_centroid"], fb), (p["vertex"], vb)):
        if len(src):
            err = float(np.linalg.norm(src @ r.T + t - dst, axis=1).max())
            if not err <= tol:
                return None
            worst = max(worst, err)
    return worst


def _nearest(src: np.ndarray, dst: np.ndarray, tol: float) -> np.ndarray | None:
    """For every point of src the index of a distinct point of dst within tol (a one-to-one map), or None."""
    if len(src) != len(dst):
        return None
    if len(src) == 0:
        return np.zeros(0, dtype=int)
    d = np.linalg.norm(src[:, None, :] - dst[None, :, :], axis=2)
    idx = d.argmin(axis=1)
    if np.any(d[np.arange(len(src)), idx] > tol) or len(set(idx.tolist())) != len(idx):
        return None
    return idx


def position_tolerance(p: dict[str, Any], b: dict[str, Any], model_diagonal: float) -> float:
    return min(POSITION_TOL_MODEL * model_diagonal, POSITION_TOL_BODY * max(body_extent(p), body_extent(b)))


def rigid_transform(p: dict[str, Any], b: dict[str, Any], model_diagonal: float) -> dict[str, Any] | None:
    """The rigid motion that makes body b a copy of body p, proven as the module docstring says, or None.

    Returns {"matrix": 12 numbers, row-major 3x4 [R | t] with x_b = R x_p + t, "deviation": largest position error
    found, "method": "ordered" (faces and vertices of the copy are listed in the prototype's order, the usual case
    for patterned parts) or "unordered", "face_order": for every face of p the index of the face of b it lands on
    (unordered only)}."""
    if not same_signature(p, b):
        return None
    tol = position_tolerance(p, b, model_diagonal)
    # 1. same order: Kabsch on the face centroids and vertices about the centres of mass
    x, _ = _points(p)
    y, _ = _points(b)
    w = np.concatenate([np.maximum(p["face_area"], 1e-300) / max(p["area"], 1e-300), np.full(len(p["vertex"]), 1.0 / max(len(p["vertex"]), 1))])
    r, rank = _kabsch(x, y, w)
    # points on a line or at the centre (round bar, sphere, torus) leave a rotation open: see _candidates
    for cand in ([r] if rank >= 2 else _candidates(p, b, tol, ordered=True)):
        dev = _check(p, b, cand, tol, None, None)
        if dev is not None:
            return {"matrix": _matrix(cand, b["centroid"] - cand @ p["centroid"]), "deviation": dev, "method": "ordered"}
    # 2. another order (the same part written twice with its faces listed differently): points matched by position
    if len(x) > UNORDERED_MAX_POINTS:
        return None
    for cand in _candidates(p, b, tol, ordered=False):
        t = b["centroid"] - cand @ p["centroid"]
        order = _nearest(p["face_centroid"] @ cand.T + t, b["face_centroid"], tol)
        if order is None:
            continue
        vorder = _nearest(p["vertex"] @ cand.T + t, b["vertex"], tol)
        if vorder is None:
            continue
        dev = _check(p, b, cand, tol, order, vorder)
        if dev is not None:
            return {"matrix": _matrix(cand, t), "deviation": dev, "method": "unordered", "face_order": [int(i) for i in order]}
    return None


def _matrix(r: np.ndarray, t: np.ndarray) -> list[float]:
    return [float(v) for row, tr in zip(r, t) for v in (*row, tr)]


def _trsf(matrix: list[float]) -> Any:
    t = K.gp_Trsf()
    t.SetValues(*[float(v) for v in matrix])
    return t


def _location_matrix(loc: Any) -> tuple[list[float], bool]:
    """(3x4 matrix, rigid) of a location: rigid means no scale and no mirror."""
    t = loc.Transformation()
    m = [float(t.Value(i, j)) for i in (1, 2, 3) for j in (1, 2, 3, 4)]
    rigid = abs(t.ScaleFactor() - 1.0) <= 1e-12 and not t.IsNegative()
    return m, rigid


def moved_measure(m: dict[str, Any], matrix: list[float]) -> dict[str, Any]:
    """The measure of a body moved by a rigid 3x4 matrix."""
    a = np.array(matrix, dtype=float).reshape(3, 4)
    r, t = a[:, :3], a[:, 3]
    return {**m, "centroid": r @ m["centroid"] + t, "inertia": r @ m["inertia"] @ r.T,
            "face_centroid": m["face_centroid"] @ r.T + t, "vertex": m["vertex"] @ r.T + t}


def find_instances(solids: list[Any], model_diagonal: float, workers: int = 1) -> dict[str, Any]:
    """Group the bodies into prototypes and instances.

    solids: the bodies in kernel-index order. workers: measure the bodies in that many forked processes
    (parallel.fork_map; the result does not depend on it). Returns {
      "prototype": for every body the index (from 0) of its prototype body (itself for a prototype),
      "matrix": for every body the 3x4 row-major rigid matrix taking the prototype onto it (identity for a prototype),
      "kind": for every body "prototype", "file" or "geometric",
      "deviation": for every body the largest position error of the copy (0 for prototypes and file instances),
      "face_order": {body index: for every prototype face the body's own face it replaces} for geometric instances
                    found in another face order (names and colours of faces follow it),
      "shapes": for every body the shape to use (the prototype's shape moved, for geometric instances),
      "measures": {prototype body index: measure()},
      "stats": {"bodies", "prototypes", "file_instances", "geometric_instances", "candidates_rejected",
                "max_deviation", "seconds"}}."""
    t0 = time.monotonic()
    n = len(solids)
    proto = list(range(n))
    matrix: list[list[float]] = [list(IDENTITY) for _ in range(n)]
    kind = ["prototype"] * n
    deviation = [0.0] * n
    out_shapes = list(solids)
    face_order: dict[int, list[int]] = {}

    # 1. file instances: one underlying shape under several locations
    bare = K.shape_map()
    first_of: dict[int, int] = {}
    reps: list[int] = []
    empty = K.TopLoc_Location()
    for i, s in enumerate(solids):
        k = bare.Add(s.Located(empty))
        if k not in first_of:
            first_of[k] = i
            reps.append(i)
            continue
        j = first_of[k]
        rel = s.Location().Multiplied(solids[j].Location().Inverted())
        m, rigid = _location_matrix(rel)
        if rigid:
            proto[i], matrix[i], kind[i] = j, m, "file"
        else:
            reps.append(i)   # a scaled or mirrored placement is a different part

    # 2. geometric instances among the remaining bodies
    from .parallel import fork_map

    measured = fork_map(lambda k: measure(solids[reps[k]]), len(reps), workers)
    measures: dict[int, dict[str, Any]] = {}
    buckets: dict[tuple[int, int, int], list[int]] = {}
    rejected = 0
    for i, mi in zip(reps, measured):
        key = (mi["faces"], mi["edges"], mi["vertices"])
        hit = None
        for j in buckets.get(key, []):
            hit = rigid_transform(measures[j], mi, model_diagonal)
            if hit is not None:
                proto[i], matrix[i], kind[i], deviation[i] = j, hit["matrix"], "geometric", hit["deviation"]
                out_shapes[i] = solids[j].Moved(K.TopLoc_Location(_trsf(hit["matrix"])))
                if hit.get("face_order") is not None:
                    face_order[i] = hit["face_order"]
                break
            if same_signature(measures[j], mi):
                rejected += 1
        if hit is None:
            measures[i] = mi
            buckets.setdefault(key, []).append(i)

    # a file instance of a body that became a geometric instance: chain the two motions onto the final prototype
    for i in range(n):
        j = proto[i]
        if kind[i] == "file" and kind[j] == "geometric":
            a = np.vstack([np.array(matrix[i]).reshape(3, 4), [0, 0, 0, 1]])
            b = np.vstack([np.array(matrix[j]).reshape(3, 4), [0, 0, 0, 1]])
            c = a @ b
            proto[i], matrix[i], deviation[i] = proto[j], [float(v) for v in c[:3].ravel()], deviation[j]
            kind[i] = "geometric"
            out_shapes[i] = solids[proto[i]].Moved(K.TopLoc_Location(_trsf(matrix[i])))
            if j in face_order:
                face_order[i] = face_order[j]
    stats = {"bodies": n, "prototypes": sum(1 for k in kind if k == "prototype"),
             "file_instances": sum(1 for k in kind if k == "file"),
             "geometric_instances": sum(1 for k in kind if k == "geometric"), "candidates_rejected": rejected,
             "max_deviation": max(deviation) if deviation else 0.0, "seconds": round(time.monotonic() - t0, 3)}
    return {"prototype": proto, "matrix": matrix, "kind": kind, "deviation": deviation, "face_order": face_order,
            "shapes": out_shapes, "measures": measures, "stats": stats}


def compound(solids: list[Any]) -> Any:
    """One compound holding the given bodies in order (kernel body k is solids[k - 1])."""
    comp = K.TopoDS_Compound()
    builder = K.BRep_Builder()
    builder.MakeCompound(comp)
    for s in solids:
        builder.Add(comp, s)
    return comp


def is_translation(matrix: list[float]) -> bool:
    a = np.array(matrix, dtype=float).reshape(3, 4)[:, :3]
    return bool(np.abs(a - np.eye(3)).max() <= 1e-14)

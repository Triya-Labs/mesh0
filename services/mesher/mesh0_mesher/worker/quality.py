"""Element quality metrics in the vocabulary engineers expect (Ansys / HyperMesh style)."""
from __future__ import annotations

import math
import warnings
from typing import Any

import gmsh
import numpy as np

from .elements import HEX_CORNER_STENCIL

# metric name -> (label, higher_is_better, histogram range, threshold drawn on the histogram = the gate's WARN level)
METRICS: dict[str, tuple[str, bool, tuple[float, float], float]] = {
    "element_quality": ("Element quality (Ansys)", True, (0.0, 1.0), 0.05),
    "sicn": ("SICN (gmsh)", True, (0.0, 1.0), 0.1),
    "gamma": ("Gamma (radius ratio)", True, (0.0, 1.0), 0.15),
    "aspect": ("Edge ratio (max/min edge)", False, (1.0, 30.0), 10.0),
    "skewness": ("Skewness", False, (0.0, 1.0), 0.9),
    "jacobian": ("Jacobian (min/max det J)", True, (0.0, 1.0), 0.1),
    "min_angle": ("Min angle (dihedral / corner)", True, (0.0, 90.0), 10.0),
    "max_angle": ("Max angle (dihedral / corner)", False, (60.0, 180.0), 160.0),
    "shape_factor": ("Tet shape factor (Abaqus)", True, (0.0, 1.0), 1e-4),
}

# ClearFEA gate table (spec 4.3): FAIL blocks a run, WARN needs acknowledgement. Angle limits follow Abaqus:
# simplices (tet, tri) 5-170 degrees, hexes / wedges / quads 10-160 degrees.
JACOBIAN_FAIL = 0.025
JACOBIAN_WARN = 0.1
ASPECT_WARN = 10.0
ASPECT_HARD = 30.0
ANGLE_LIMITS = {True: (5.0, 170.0), False: (10.0, 160.0)}  # simplex? -> (min, max)
SHAPE_FACTOR_WARN = 1e-4
SKEWNESS_WARN = 0.9
NODE_TOL = 1e-9  # coincident-node tolerance as a fraction of the bounding-box diagonal
# the worst-element list reports 1-based ids matching the .inp numbering
BINS = 20


def _safe(tags: np.ndarray, name: str) -> np.ndarray:
    if len(tags) == 0:
        return np.zeros(0)
    try:
        return np.asarray(gmsh.model.mesh.getElementQualities(tags, name), dtype=np.float64)
    except Exception:
        return np.full(len(tags), np.nan)


# Ansys Element Quality: 2D  C * area / sum(L^2);  3D  C * volume / sqrt(sum(L^2))^3
_EQ_CONST = {2: 6.92820323, 3: 4.0, 9: 6.92820323, 16: 4.0, 10: 4.0, 4: 124.70765802, 11: 124.70765802, 5: 41.56921938, 17: 41.56921938,
             12: 41.56921938, 6: 62.35382905, 18: 62.35382905, 13: 62.35382905, 7: 96.0, 19: 96.0, 14: 96.0}
_EDGES = {
    "tet": [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],
    "hex": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
    "wedge": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
    "pyr": [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)],
    "tri": [(0, 1), (1, 2), (2, 0)],
    "quad": [(0, 1), (1, 2), (2, 3), (3, 0)],
}
# faces as corner loops (for corner angles) and the tet's edges with the two vertices opposite them (dihedrals)
_FACES = {
    "hex": [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
    "wedge": [(0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)],
    "tri": [(0, 1, 2)],
    "quad": [(0, 1, 2, 3)],
}
_TET_DIHEDRAL = [(0, 1, 2, 3), (0, 2, 1, 3), (0, 3, 1, 2), (1, 2, 0, 3), (1, 3, 0, 2), (2, 3, 0, 1)]
_FAMILY = {4: "tet", 11: "tet", 5: "hex", 17: "hex", 12: "hex", 6: "wedge", 18: "wedge", 13: "wedge", 7: "pyr", 19: "pyr", 14: "pyr",
           2: "tri", 9: "tri", 3: "quad", 16: "quad", 10: "quad"}


def ansys_element_quality(gmsh_type: int, corners: np.ndarray, coords: np.ndarray, measure: np.ndarray) -> np.ndarray:
    """corners: (E, c) 0-based node indices; measure: element area (2D) or volume (3D) from gmsh."""
    fam = _FAMILY.get(gmsh_type)
    if fam is None or corners.size == 0:
        return np.full(len(corners), np.nan)
    sum_l2 = np.zeros(len(corners))
    for a, b in _EDGES[fam]:
        d = coords[corners[:, a]] - coords[corners[:, b]]
        sum_l2 += np.einsum("ij,ij->i", d, d)
    c = _EQ_CONST[gmsh_type]
    with np.errstate(divide="ignore", invalid="ignore"):
        if fam in ("tri", "quad"):
            q = c * np.abs(measure) / sum_l2
        else:
            q = c * np.abs(measure) / np.sqrt(sum_l2) ** 3
    return np.clip(np.nan_to_num(q, nan=0.0), 0.0, 1.0)


def _angle(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Angle in degrees between row vectors (NaN for zero-length vectors)."""
    nu = np.linalg.norm(u, axis=1)
    nv = np.linalg.norm(v, axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        c = np.einsum("ij,ij->i", u, v) / (nu * nv)
    return np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))


def element_angles(gmsh_type: int, corners: np.ndarray, coords: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(min, max) angle per element in degrees: dihedral angles for tets, face corner angles for every other shape
    (Abaqus' definition). NaN where not defined (pyramids)."""
    fam = _FAMILY.get(gmsh_type)
    n = len(corners)
    if fam is None or n == 0 or fam == "pyr":
        return np.full(n, np.nan), np.full(n, np.nan)
    angles = []
    if fam == "tet":
        for i, j, k, l in _TET_DIHEDRAL:
            pi, pj, pk, pl = (coords[corners[:, x]] for x in (i, j, k, l))
            e = pj - pi
            angles.append(_angle(np.cross(e, pk - pi), np.cross(e, pl - pi)))
    else:
        for face in _FACES[fam]:
            m = len(face)
            for a in range(m):
                p = coords[corners[:, face[a]]]
                angles.append(_angle(coords[corners[:, face[a - 1]]] - p, coords[corners[:, face[(a + 1) % m]]] - p))
    A = np.vstack(angles)
    with warnings.catch_warnings():  # all-NaN columns (degenerate elements) stay NaN
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmin(A, axis=0), np.nanmax(A, axis=0)


def hex_corner_scaled_jacobian(corners: np.ndarray, coords: np.ndarray) -> np.ndarray:
    """Min over the 8 corners of the scaled Jacobian: the triple product of the three edges leaving each corner divided
    by their lengths (1 = right angles, <= 0 = folded or inverted). (E, 8) gmsh-ordered corner indices; 0 for an element
    with a zero-length edge. gmsh's minSJ is a constant 0.2327 on subdivision hexes (C-1), so it is not used."""
    if len(corners) == 0:
        return np.zeros(0)
    out = np.full(len(corners), np.inf)
    for c, a, b, d in HEX_CORNER_STENCIL:
        p = coords[corners[:, c]]
        u, v, w = coords[corners[:, a]] - p, coords[corners[:, b]] - p, coords[corners[:, d]] - p
        det = np.einsum("ij,ij->i", np.cross(u, v), w)
        scale = np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1) * np.linalg.norm(w, axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            out = np.minimum(out, np.where(scale > 0, det / scale, 0.0))
    return out


def compute_metrics(type_blocks: list[dict[str, Any]], order: int, coords: np.ndarray | None = None) -> tuple[dict[str, np.ndarray], list[str]]:
    """type_blocks: [{gmsh_type, tags(np.ndarray), dim, corners?}]. Returns per-element arrays in global order."""
    warnings: list[str] = []
    out = {k: [] for k in METRICS}
    for blk in type_blocks:
        tags = blk["tags"]
        measure = _safe(tags, "volume")
        if coords is not None and "corners" in blk:
            eq = ansys_element_quality(blk["gmsh_type"], blk["corners"], coords, measure)
        else:
            eq = np.full(len(tags), np.nan)
        sicn = _safe(tags, "minSICN")
        gamma = _safe(tags, "gamma")
        emin = _safe(tags, "minEdge")
        emax = _safe(tags, "maxEdge")
        sj = _safe(tags, "minSJ")
        with np.errstate(divide="ignore", invalid="ignore"):
            aspect = np.where(emin > 0, emax / emin, np.inf)
        is_tet = blk["gmsh_type"] in (4, 11)
        is_tri = blk["gmsh_type"] in (2, 9)
        if is_tet:  # tets: equivolume skewness (Ansys/Fluent definition)
            vol = measure
            rout = _safe(tags, "outerRadius")
            with np.errstate(divide="ignore", invalid="ignore"):
                videal = (8.0 * math.sqrt(3.0) / 27.0) * rout ** 3
                skew = np.clip(1.0 - np.abs(vol) / videal, 0.0, 1.0)
        elif is_tri:  # triangles: equiarea skewness
            area = measure
            rout = _safe(tags, "outerRadius")
            with np.errstate(divide="ignore", invalid="ignore"):
                aideal = (3.0 * math.sqrt(3.0) / 4.0) * rout ** 2
                skew = np.clip(1.0 - np.abs(area) / aideal, 0.0, 1.0)
        else:  # no equivolume definition for hex/prism/quad: not reported
            skew = np.full(len(tags), np.nan)
        if not (is_tet or is_tri):
            gamma = np.full(len(tags), np.nan)  # gmsh's gamma is only meaningful for simplices
        if order == 2 and (is_tet or is_tri):
            # Jacobian ratio of the curved element (1 = straight-sided ideal; inverse of Ansys' >=1 ratio)
            dmin = _safe(tags, "minDetJac")
            dmax = _safe(tags, "maxDetJac")
            with np.errstate(divide="ignore", invalid="ignore"):
                jac = np.where(dmax > 0, dmin / dmax, 0.0)
        elif is_tet or is_tri:
            jac = np.full(len(tags), np.nan)  # identically 1 for straight-sided simplices: not informative
        elif _FAMILY.get(blk["gmsh_type"]) == "hex" and coords is not None and "corners" in blk:
            jac = hex_corner_scaled_jacobian(blk["corners"], coords)  # min corner scaled Jacobian (C-1)
        else:
            jac = sj  # scaled Jacobian of prisms / quads
        out["element_quality"].append(eq)
        out["sicn"].append(sicn)
        out["gamma"].append(gamma)
        out["aspect"].append(aspect)
        out["skewness"].append(skew)
        out["jacobian"].append(jac)
        if coords is not None and "corners" in blk:
            amin, amax = element_angles(blk["gmsh_type"], blk["corners"], coords)
        else:
            amin = amax = np.full(len(tags), np.nan)
        out["min_angle"].append(amin)
        out["max_angle"].append(amax)
        # Abaqus tet shape factor = volume / volume of the equilateral tet with the same circumradius = 1 - skewness
        out["shape_factor"].append(1.0 - skew if is_tet else np.full(len(tags), np.nan))
    arrays = {k: (np.concatenate(v) if v else np.zeros(0)) for k, v in out.items()}
    n_inv = int(np.sum(arrays["sicn"] < 0)) if arrays["sicn"].size else 0
    if n_inv:
        warnings.append(f"{n_inv} inverted element(s) (negative SICN). Re-mesh with a smaller size or enable Netgen optimisation.")
    return arrays, warnings


def summarize(arrays: dict[str, np.ndarray]) -> list[dict[str, Any]]:
    result = []
    for key, (label, hib, (lo, hi), thr) in METRICS.items():
        a = arrays.get(key)
        if a is None or a.size == 0:
            continue
        finite = a[np.isfinite(a)]
        if finite.size == 0:
            continue
        clipped = np.clip(finite, lo, hi)
        counts, _ = np.histogram(clipped, bins=BINS, range=(lo, hi))
        below = int(np.sum(finite < thr)) if hib else int(np.sum(finite > thr))
        tail = float(np.percentile(finite, 0.1 if hib else 99.9))
        entry = {
            "name": key, "label": label, "min": float(finite.min()), "max": float(finite.max()), "mean": float(finite.mean()),
            "std": float(finite.std()), "tail": tail,
            "range_min": lo, "range_max": hi, "counts": [int(c) for c in counts], "threshold": thr,
            "below_threshold": below, "higher_is_better": hib,
        }
        if key == "skewness":  # official Ansys/Fluent bands
            edges = [0, 0.25, 0.5, 0.75, 0.9, 1.0001]
            names = ["excellent", "good", "fair", "poor", "bad"]
            entry["bands"] = [{"label": n, "lo": edges[i], "hi": edges[i + 1], "count": int(np.sum((finite >= edges[i]) & (finite < edges[i + 1])))} for i, n in enumerate(names)]
        result.append(entry)
    return result


def worst_elements(arrays: dict[str, np.ndarray], centroids: np.ndarray, type_names: np.ndarray, k: int = 25) -> list[dict[str, Any]]:
    s = arrays.get("sicn")
    if s is None or s.size == 0:
        return []
    order = np.argsort(np.nan_to_num(s, nan=1.0))[:k]
    return [
        {"index": int(i), "id": int(i) + 1, "type": str(type_names[i]), "sicn": float(s[i]), "aspect": float(arrays["aspect"][i]) if np.isfinite(arrays["aspect"][i]) else None,
         "skewness": float(arrays["skewness"][i]), "centroid": [float(v) for v in centroids[i]]}
        for i in order
    ]


def simplex_mask(type_blocks: list[dict[str, Any]]) -> np.ndarray:
    """Per element (global order): True for tets / triangles, which use the simplex angle limits."""
    parts = [np.full(len(b["tags"]), b["gmsh_type"] in (4, 11, 2, 9)) for b in type_blocks]
    return np.concatenate(parts) if parts else np.zeros(0, dtype=bool)


def evaluate_gates(arrays: dict[str, np.ndarray], simplex: np.ndarray) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Per-element gate status (0 pass, 1 warn, 2 fail) and one row per rule with its element count (spec 4.3)."""
    n = len(simplex)

    def arr(k: str) -> np.ndarray:
        a = arrays.get(k)
        return a if a is not None and len(a) == n else np.full(n, np.nan)

    with np.errstate(invalid="ignore"):
        sicn, jac, aspect, skew = arr("sicn"), arr("jacobian"), arr("aspect"), arr("skewness")
        amin, amax, shape = arr("min_angle"), arr("max_angle"), arr("shape_factor")
        lo = np.where(simplex, ANGLE_LIMITS[True][0], ANGLE_LIMITS[False][0])
        hi = np.where(simplex, ANGLE_LIMITS[True][1], ANGLE_LIMITS[False][1])
        rules = [
            ("inverted", "Inverted or degenerate (SICN <= 0)", "fail", sicn <= 0),
            ("jacobian_fail", f"Jacobian < {JACOBIAN_FAIL}", "fail", jac < JACOBIAN_FAIL),
            ("jacobian_warn", f"Jacobian < {JACOBIAN_WARN}", "warn", (jac >= JACOBIAN_FAIL) & (jac < JACOBIAN_WARN)),
            ("aspect_warn", f"Edge ratio > {ASPECT_WARN:g}", "warn", aspect > ASPECT_WARN),
            ("aspect_hard", f"Edge ratio > {ASPECT_HARD:g} (hard warning)", "warn", aspect > ASPECT_HARD),
            ("min_angle_warn", "Min angle < 5 deg (tet, tri) / 10 deg (hex, wedge, quad)", "warn", amin < lo),
            ("max_angle_warn", "Max angle > 170 deg (tet, tri) / 160 deg (hex, wedge, quad)", "warn", amax > hi),
            ("shape_factor_warn", f"Tet shape factor < {SHAPE_FACTOR_WARN:g}", "warn", shape < SHAPE_FACTOR_WARN),
            ("skewness_warn", f"Skewness > {SKEWNESS_WARN}", "warn", skew > SKEWNESS_WARN),
        ]
    status = np.zeros(n, dtype=np.uint8)
    rows = []
    for rid, label, level, mask in rules:
        mask = np.asarray(mask, dtype=bool)
        status[mask] = np.maximum(status[mask], 2 if level == "fail" else 1)
        rows.append({"id": rid, "label": label, "level": level, "count": int(mask.sum()), "unit": "elements"})
    return status, rows


def node_checks(coords: np.ndarray, conns: list[np.ndarray], diag: float) -> list[dict[str, Any]]:
    """Mesh-level gate rows: nodes no element uses, and coincident nodes that were not merged."""
    used = np.zeros(len(coords), dtype=bool)
    for c in conns:
        used[np.asarray(c, dtype=np.int64).ravel()] = True
    free = int(len(coords) - used.sum())
    dup = 0
    if len(coords):
        tol = max(diag, 1e-300) * NODE_TOL
        keys = np.floor(coords / tol + 0.5).astype(np.int64)
        dup = int(len(keys) - len(np.unique(keys, axis=0)))
    return [
        {"id": "free_nodes", "label": "Free nodes (not used by any element)", "level": "fail", "count": free, "unit": "nodes"},
        {"id": "duplicate_nodes", "label": "Coincident unmerged nodes", "level": "fail", "count": dup, "unit": "nodes"},
    ]


def gate_summary(status: np.ndarray, rows: list[dict[str, Any]]) -> dict[str, Any]:
    failed = int(np.sum(status == 2))
    warned = int(np.sum(status == 1))
    any_fail = failed > 0 or any(r["count"] > 0 for r in rows if r["level"] == "fail")
    verdict = "fail" if any_fail else "warn" if warned > 0 else "pass"
    return {"verdict": verdict, "failed_elements": failed, "warned_elements": warned, "rules": rows}

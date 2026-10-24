"""Element quality metrics in the vocabulary engineers expect (Ansys / HyperMesh style)."""
from __future__ import annotations

import math
from typing import Any

import gmsh
import numpy as np

# metric name -> (label, higher_is_better, range, acceptance threshold)
METRICS: dict[str, tuple[str, bool, tuple[float, float], float]] = {
    "element_quality": ("Element quality (Ansys)", True, (0.0, 1.0), 0.05),
    "sicn": ("SICN (gmsh)", True, (0.0, 1.0), 0.1),
    "gamma": ("Gamma (radius ratio)", True, (0.0, 1.0), 0.15),
    "aspect": ("Edge ratio (max/min edge)", False, (1.0, 10.0), 8.0),
    "skewness": ("Skewness", False, (0.0, 1.0), 0.95),
    "jacobian": ("Jacobian (min/max det J)", True, (0.0, 1.0), 0.2),
}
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
        else:
            jac = sj  # scaled Jacobian of hexes / prisms / quads
        out["element_quality"].append(eq)
        out["sicn"].append(sicn)
        out["gamma"].append(gamma)
        out["aspect"].append(aspect)
        out["skewness"].append(skew)
        out["jacobian"].append(jac)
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
        entry = {
            "name": key, "label": label, "min": float(finite.min()), "max": float(finite.max()), "mean": float(finite.mean()),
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

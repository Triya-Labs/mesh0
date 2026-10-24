"""Element quality metrics in the vocabulary engineers expect (Ansys / HyperMesh style)."""
from __future__ import annotations

import math
from typing import Any

import gmsh
import numpy as np

# metric name -> (label, higher_is_better, range, acceptance threshold)
METRICS: dict[str, tuple[str, bool, tuple[float, float], float]] = {
    "sicn": ("Element quality (SICN)", True, (0.0, 1.0), 0.1),
    "gamma": ("Gamma (radius ratio)", True, (0.0, 1.0), 0.15),
    "aspect": ("Aspect ratio", False, (1.0, 10.0), 8.0),
    "skewness": ("Skewness", False, (0.0, 1.0), 0.95),
    "jacobian": ("Scaled Jacobian", True, (0.0, 1.0), 0.2),
}
BINS = 20


def _safe(tags: np.ndarray, name: str) -> np.ndarray:
    if len(tags) == 0:
        return np.zeros(0)
    try:
        return np.asarray(gmsh.model.mesh.getElementQualities(tags, name), dtype=np.float64)
    except Exception:
        return np.full(len(tags), np.nan)


def compute_metrics(type_blocks: list[dict[str, Any]], order: int) -> tuple[dict[str, np.ndarray], list[str]]:
    """type_blocks: [{gmsh_type, tags(np.ndarray), dim}]. Returns per-element arrays in global order."""
    warnings: list[str] = []
    out = {k: [] for k in METRICS}
    for blk in type_blocks:
        tags = blk["tags"]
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
            vol = _safe(tags, "volume")
            rout = _safe(tags, "outerRadius")
            with np.errstate(divide="ignore", invalid="ignore"):
                videal = (8.0 * math.sqrt(3.0) / 27.0) * rout ** 3
                skew = np.clip(1.0 - np.abs(vol) / videal, 0.0, 1.0)
        elif is_tri:  # triangles: equiarea skewness
            area = _safe(tags, "volume")
            rout = _safe(tags, "outerRadius")
            with np.errstate(divide="ignore", invalid="ignore"):
                aideal = (3.0 * math.sqrt(3.0) / 4.0) * rout ** 2
                skew = np.clip(1.0 - np.abs(area) / aideal, 0.0, 1.0)
        else:  # no equivolume definition for hex/prism/quad: not reported
            skew = np.full(len(tags), np.nan)
        if not (is_tet or is_tri):
            gamma = np.full(len(tags), np.nan)  # gmsh's gamma is only meaningful for simplices
        if order == 2 and (is_tet or is_tri):
            # Jacobian ratio of the curved element (1 = straight-sided ideal)
            dmin = _safe(tags, "minDetJac")
            dmax = _safe(tags, "maxDetJac")
            with np.errstate(divide="ignore", invalid="ignore"):
                jac = np.where(dmax > 0, dmin / dmax, 0.0)
        else:
            jac = sj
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
        result.append({
            "name": key, "label": label, "min": float(finite.min()), "max": float(finite.max()), "mean": float(finite.mean()),
            "range_min": lo, "range_max": hi, "counts": [int(c) for c in counts], "threshold": thr,
            "below_threshold": below, "higher_is_better": hib,
        })
    return result


def worst_elements(arrays: dict[str, np.ndarray], centroids: np.ndarray, type_names: np.ndarray, k: int = 25) -> list[dict[str, Any]]:
    s = arrays.get("sicn")
    if s is None or s.size == 0:
        return []
    order = np.argsort(np.nan_to_num(s, nan=1.0))[:k]
    return [
        {"index": int(i), "type": str(type_names[i]), "sicn": float(s[i]), "aspect": float(arrays["aspect"][i]) if np.isfinite(arrays["aspect"][i]) else None,
         "skewness": float(arrays["skewness"][i]), "centroid": [float(v) for v in centroids[i]]}
        for i in order
    ]

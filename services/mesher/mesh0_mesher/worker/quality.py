"""Element quality metrics in the vocabulary engineers expect (Ansys / HyperMesh style)."""
from __future__ import annotations

import math
import os
import warnings
from concurrent.futures import ThreadPoolExecutor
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
# PR-10 (plan section 5): a near-degenerate element FAILs, not only an inverted one (C-6). No default tet mesh of the
# corpus is below 0.0137; the D04 sliver triangle (3.3e-7) and the C02 subdivision hex (8.9e-4) are.
SICN_FAIL = 0.01
# wedges come only from inflation layers, which are thin by design (C-7): they warn above this edge ratio, no hard level
LAYER_ASPECT_WARN = 100.0
# the verdict is WARN only when more than this fraction of the elements warns (F-37: one borderline element flipped it);
# under 2,000 elements that is any warned element. FAIL rules stay absolute.
WARN_FRACTION = 0.0005
NODE_TOL = 1e-9  # coincident-node tolerance as a fraction of the bounding-box diagonal
# the worst-element list reports 1-based ids matching the .inp numbering
BINS = 20


# gmsh's getElementQualities is single threaded; on large blocks we split it with its task/numTasks
# arguments (ctypes releases the GIL), so 127k hex20 volumes take ~6 s instead of ~23 s. Only "volume" is split:
# it is the only costly measure, and the Jacobian-bound measures (minDetJac, ...) share static buffers in gmsh
# and fail or crash when called from several threads.
_PARALLEL_MIN = 20000
_PARALLEL_SAFE = {"volume"}


def _quality_tasks(n: int, name: str) -> int:
    return max(1, min(4, os.cpu_count() or 1)) if n >= _PARALLEL_MIN and name in _PARALLEL_SAFE else 1


def _safe(tags: np.ndarray, name: str) -> np.ndarray:
    n = len(tags)
    if n == 0:
        return np.zeros(0)
    try:
        k = _quality_tasks(n, name)
        if k == 1:
            return np.asarray(gmsh.model.mesh.getElementQualities(tags, name), dtype=np.float64)
        # one serial call first: gmsh builds its per-type Jacobian/basis caches lazily, and that is not thread safe
        gmsh.model.mesh.getElementQualities(tags[:1], name)
        with ThreadPoolExecutor(k) as ex:
            parts = list(ex.map(lambda t: gmsh.model.mesh.getElementQualities(tags, name, t, k), range(k)))
        out = np.empty(n, dtype=np.float64)
        for t, part in enumerate(parts):  # each task fills its own [t*n/k, (t+1)*n/k) slice
            lo, hi = t * n // k, (t + 1) * n // k
            out[lo:hi] = np.asarray(part, dtype=np.float64)[lo:hi]
        return out
    except Exception:
        return np.full(n, np.nan)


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


# gmsh corner order (0-3 bottom, 4-7 top, counter-clockwise) -> the binary labels of Grandy's closed form (label
# i + 2j + 4k is the corner at parametric (i, j, k))
_HEX_BINARY = (0, 1, 3, 2, 4, 5, 7, 6)


def hex_volume(corners: np.ndarray, coords: np.ndarray) -> np.ndarray:
    """Exact volume of trilinear hexes from their 8 corners (M1-N4): the closed form of the integral of det J that
    Grandy 1997 ("Efficient computation of volume of hexahedral cells") gives after Davies & Salmond 1985. Exact for
    linear hexes and for quadratic hexes with straight mid-side nodes (all of mesh0's), so it replaces gmsh's
    "volume", which integrates the hex20/hex27 Jacobian numerically and dominates quality time on hex2 meshes.
    (E, >=8) gmsh-ordered corner indices; signed (negative for an inverted element). Twin of quality.ts hexVolume."""
    if len(corners) == 0:
        return np.zeros(0)
    x = [coords[corners[:, g]] for g in _HEX_BINARY]

    def triple(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
        return np.einsum("ij,ij->i", a, np.cross(b, c))

    return (triple(x[7] - x[1] + x[6] - x[0], x[7] - x[2], x[3] - x[0])
            + triple(x[6] - x[0], x[7] - x[2] + x[5] - x[0], x[7] - x[4])
            + triple(x[7] - x[1], x[5] - x[0], x[7] - x[4] + x[3] - x[0])) / 12.0


def compute_metrics(type_blocks: list[dict[str, Any]], order: int, coords: np.ndarray | None = None) -> tuple[dict[str, np.ndarray], list[str]]:
    """type_blocks: [{gmsh_type, tags(np.ndarray), dim, corners?}]. Returns per-element arrays in global order."""
    warnings: list[str] = []
    out = {k: [] for k in METRICS}
    for blk in type_blocks:
        tags = blk["tags"]
        is_hex = _FAMILY.get(blk["gmsh_type"]) == "hex" and coords is not None and "corners" in blk
        # hexes: exact corner formula (M1-N4, D8); every other type keeps gmsh's measure
        measure = hex_volume(blk["corners"], coords) if is_hex else _safe(tags, "volume")
        if coords is not None and "corners" in blk:
            eq = ansys_element_quality(blk["gmsh_type"], blk["corners"], coords, measure)
        else:
            eq = np.full(len(tags), np.nan)
        sicn = _safe(tags, "minSICN")
        emin = _safe(tags, "minEdge")
        emax = _safe(tags, "maxEdge")
        with np.errstate(divide="ignore", invalid="ignore"):
            aspect = np.where(emin > 0, emax / emin, np.inf)
        is_tet = blk["gmsh_type"] in (4, 11)
        is_tri = blk["gmsh_type"] in (2, 9)
        # gamma only means something for simplices; skip the gmsh call otherwise (it is costly on hex20)
        gamma = _safe(tags, "gamma") if (is_tet or is_tri) else np.full(len(tags), np.nan)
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
            jac = _safe(tags, "minSJ")  # scaled Jacobian of prisms / quads (only fetched when used)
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


def _bin_index(v: np.ndarray, lo: float, hi: float, bins: int) -> np.ndarray:
    """Bin of each value under the UI's isolation rule (apps/web/src/lib/gates.ts binRange / inRange): bin i is
    [lo + i*w, lo + (i+1)*w) on float64 edges, the first and last bins are open-ended. NaN gets -1 (in no bin)."""
    v = np.asarray(v, dtype=np.float64)
    w = (hi - lo) / bins
    inner = np.array([lo + i * w for i in range(1, bins)], dtype=np.float64)  # the expression binRange evaluates
    idx = np.searchsorted(inner, v, side="right")  # v >= edge -> next bin
    return np.where(np.isnan(v), -1, idx)


def bin_counts(values: np.ndarray, lo: float, hi: float, bins: int = BINS) -> list[int]:
    """Histogram counts under the UI's isolation rule; NaN is in no bin."""
    idx = _bin_index(values, lo, hi, bins)
    return [int(c) for c in np.bincount(idx[idx >= 0], minlength=bins)]


def viewer_values(key: str, a: np.ndarray) -> np.ndarray:
    """The per-element q_* buffer the viewer colours and isolates on (F-35).

    float32, with every value kept in the same histogram bin as its float64 metric: a value that float32 rounding
    carries across a bin edge (e.g. a 44.99999999 degree angle that rounds to 45.0) is moved one float32 step back
    toward the true value, so clicking a bin isolates exactly the elements the float64 histogram counts in it.
    NaN stays NaN (inRange excludes it, the histogram does not count it, the viewer draws it in the base colour);
    +-inf is written as +-1e6."""
    a64 = np.asarray(a, dtype=np.float64)
    buf = np.nan_to_num(a64, nan=np.nan, posinf=1e6, neginf=-1e6).astype(np.float32)
    spec = METRICS.get(key)
    if spec is None or buf.size == 0:
        return buf
    lo, hi = spec[2]
    want = _bin_index(a64, lo, hi, BINS)
    for _ in range(2):  # one step always suffices (the float64 value lies between the edge and the next float32)
        off = np.isfinite(a64) & (_bin_index(buf, lo, hi, BINS) != want)
        if not off.any():
            break
        toward = np.where(a64[off] < buf[off], -np.inf, np.inf).astype(np.float32)
        buf[off] = np.nextafter(buf[off], toward)
    return buf


def summarize(arrays: dict[str, np.ndarray]) -> list[dict[str, Any]]:
    result = []
    for key, (label, hib, (lo, hi), thr) in METRICS.items():
        a = arrays.get(key)
        if a is None or a.size == 0:
            continue
        finite = a[np.isfinite(a)]
        if finite.size == 0:
            continue
        # float64 bins under the UI's isolation rule; viewer_values keeps the float32 buffer in the same bins (F-35)
        counts = bin_counts(finite, lo, hi)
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


def _block_mask(type_blocks: list[dict[str, Any]], pred) -> np.ndarray:
    parts = [np.full(len(b["tags"]), bool(pred(b))) for b in type_blocks]
    return np.concatenate(parts) if parts else np.zeros(0, dtype=bool)


def gate_masks(type_blocks: list[dict[str, Any]], order: int) -> dict[str, np.ndarray]:
    """Element classes the gate rules need, per element in global order:
    simplex (angle limits), layer (inflation-layer wedges: the only wedges mesh0 writes), volume (3D elements) and
    jacobian (elements whose Jacobian metric is defined: everything but straight-sided simplices)."""
    simplex = simplex_mask(type_blocks)
    return {
        "simplex": simplex,
        "layer": _block_mask(type_blocks, lambda b: _FAMILY.get(b["gmsh_type"]) == "wedge"),
        "volume": _block_mask(type_blocks, lambda b: _FAMILY.get(b["gmsh_type"]) in ("tet", "hex", "wedge", "pyr")),
        "jacobian": (~simplex) | (order == 2),
    }


def evaluate_gates(arrays: dict[str, np.ndarray], simplex: np.ndarray, layer: np.ndarray | None = None,
                   volume: np.ndarray | None = None, jacobian: np.ndarray | None = None) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Per-element gate status (0 pass, 1 warn, 2 fail) and one row per rule with its element count (spec 4.3).
    layer / volume / jacobian are the masks of `gate_masks` (default: no layer elements, nothing checked for
    non-finite metrics)."""
    n = len(simplex)
    none = np.zeros(n, dtype=bool)
    layer = none if layer is None else np.asarray(layer, dtype=bool)
    volume = none if volume is None else np.asarray(volume, dtype=bool)
    jac_defined = none if jacobian is None else np.asarray(jacobian, dtype=bool)

    def arr(k: str) -> np.ndarray:
        a = arrays.get(k)
        return a if a is not None and len(a) == n else np.full(n, np.nan)

    with np.errstate(invalid="ignore"):
        sicn, jac, aspect, skew = arr("sicn"), arr("jacobian"), arr("aspect"), arr("skewness")
        amin, amax, shape = arr("min_angle"), arr("max_angle"), arr("shape_factor")
        lo = np.where(simplex, ANGLE_LIMITS[True][0], ANGLE_LIMITS[False][0])
        hi = np.where(simplex, ANGLE_LIMITS[True][1], ANGLE_LIMITS[False][1])
        aspect_warn = np.where(layer, LAYER_ASPECT_WARN, ASPECT_WARN)
        rules = [
            ("inverted", "Inverted or degenerate (SICN <= 0)", "fail", sicn <= 0),
            ("sicn_fail", f"Near-degenerate (0 < SICN <= {SICN_FAIL:g})", "fail", (sicn > 0) & (sicn <= SICN_FAIL)),
            ("non_finite", "Volume element with undefined SICN or Jacobian (NaN)", "fail",
             volume & (~np.isfinite(sicn) | (jac_defined & ~np.isfinite(jac)))),
            ("jacobian_fail", f"Jacobian < {JACOBIAN_FAIL}", "fail", jac < JACOBIAN_FAIL),
            ("jacobian_warn", f"Jacobian < {JACOBIAN_WARN}", "warn", (jac >= JACOBIAN_FAIL) & (jac < JACOBIAN_WARN)),
            ("aspect_warn", f"Edge ratio > {ASPECT_WARN:g} (> {LAYER_ASPECT_WARN:g} for inflation-layer wedges)", "warn", aspect > aspect_warn),
            ("aspect_hard", f"Edge ratio > {ASPECT_HARD:g} (hard warning; not for inflation-layer wedges)", "warn", ~layer & (aspect > ASPECT_HARD)),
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


# neighbour cells of a spatial hash (the cell size equals the tolerance, so a partner is at most one cell away)
_NEIGHBOURS = np.array([(i, j, k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)], dtype=np.int64)


def coincident_groups(coords: np.ndarray, tol: float) -> np.ndarray:
    """Group id per node: nodes closer than `tol` (max-norm, chained) share a group, the smallest node index of the
    group. A spatial hash with cell size `tol`, so nodes on either side of a cell boundary are still found."""
    n = len(coords)
    parent = np.arange(n, dtype=np.int64)
    if n < 2:
        return parent
    cells = np.floor((coords - coords.min(axis=0)) / tol).astype(np.int64)

    def key(c: np.ndarray) -> np.ndarray:
        # wrapping hash of the cell: a collision only adds candidate pairs, which the distance test below rejects
        with np.errstate(over="ignore"):
            return (c[:, 0] * np.int64(73856093)) ^ (c[:, 1] * np.int64(19349663)) ^ (c[:, 2] * np.int64(83492791))
    keys = key(cells)
    order = np.argsort(keys, kind="stable")
    sk = keys[order]
    pairs_a, pairs_b = [], []
    for off in _NEIGHBOURS:
        if tuple(off) < (0, 0, 0):
            continue  # each unordered cell pair once
        nk = key(cells + off)
        lo = np.searchsorted(sk, nk, side="left")
        hi = np.searchsorted(sk, nk, side="right")
        cnt = hi - lo
        has = np.nonzero(cnt > 0)[0]
        if not len(has):
            continue
        a = np.repeat(has, cnt[has])
        starts = np.repeat(lo[has], cnt[has])
        within = np.arange(len(a)) - np.repeat(np.cumsum(cnt[has]) - cnt[has], cnt[has])
        b = order[starts + within]
        keep = (a < b) if not off.any() else np.ones(len(a), dtype=bool)
        a, b = a[keep], b[keep]
        close = np.all(np.abs(coords[a] - coords[b]) <= tol, axis=1)
        pairs_a.append(a[close])
        pairs_b.append(b[close])
    if not pairs_a:
        return parent
    a, b = np.concatenate(pairs_a), np.concatenate(pairs_b)
    # union-find, iterated to a fixed point (pairs are few: only coincident nodes)
    while len(a):
        ra, rb = parent[a], parent[b]
        lo_r, hi_r = np.minimum(ra, rb), np.maximum(ra, rb)
        changed = lo_r != hi_r
        if not changed.any():
            break
        np.minimum.at(parent, hi_r[changed], lo_r[changed])
        while True:  # path compression
            pp = parent[parent]
            if np.array_equal(pp, parent):
                break
            parent = pp
    return parent


def node_checks(coords: np.ndarray, conns: list[np.ndarray], diag: float, tie_nodes: np.ndarray | None = None) -> list[dict[str, Any]]:
    """Mesh-level gate rows: nodes no element uses, coincident nodes that were not merged, and (info) the coincident
    nodes of tied interfaces, which are separate on purpose (*TIE joins them). A coincident group counts as tie nodes
    when every node in it lies on a tie surface. tie_nodes: 0-based node indices on tie surfaces."""
    used = np.zeros(len(coords), dtype=bool)
    for c in conns:
        used[np.asarray(c, dtype=np.int64).ravel()] = True
    free = int(len(coords) - used.sum())
    dup = tie = 0
    if len(coords):
        group = coincident_groups(coords, max(diag, 1e-300) * NODE_TOL)
        size = np.bincount(group, minlength=len(coords))
        if (size > 1).any():
            on_tie = np.zeros(len(coords), dtype=bool)
            if tie_nodes is not None and len(tie_nodes):
                on_tie[np.asarray(tie_nodes, dtype=np.int64)] = True
            all_tie = np.ones(len(coords), dtype=bool)
            np.logical_and.at(all_tie, group, on_tie)
            roots = np.nonzero(size > 1)[0]
            dup = int(np.sum(size[roots][~all_tie[roots]] - 1))
            tie = int(np.sum(size[roots][all_tie[roots]] - 1))
    return [
        {"id": "free_nodes", "label": "Free nodes (not used by any element)", "level": "fail", "count": free, "unit": "nodes"},
        {"id": "duplicate_nodes", "label": "Coincident unmerged nodes", "level": "fail", "count": dup, "unit": "nodes"},
        {"id": "tie_nodes", "label": "Coincident nodes on tied surfaces (joined by *TIE)", "level": "info", "count": tie, "unit": "nodes"},
    ]


def gate_summary(status: np.ndarray, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Verdict: FAIL on any failing element or fail-level row; WARN when more than WARN_FRACTION of the elements warn;
    otherwise PASS (warnings below the threshold are still counted and reported)."""
    failed = int(np.sum(status == 2))
    warned = int(np.sum(status == 1))
    n = int(len(status))
    any_fail = failed > 0 or any(r["count"] > 0 for r in rows if r["level"] == "fail")
    over = warned > WARN_FRACTION * n
    verdict = "fail" if any_fail else "warn" if over else "pass"
    return {"verdict": verdict, "failed_elements": failed, "warned_elements": warned, "rules": rows,
            "warn_fraction": WARN_FRACTION, "warnings_below_threshold": bool(warned > 0 and not over)}

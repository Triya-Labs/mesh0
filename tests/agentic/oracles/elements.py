"""Element-level geometry of a parsed deck: corner coordinates, volumes, quality metrics and the ClearFEA gate rules
(spec 4.3) re-evaluated independently of the service. gmsh is used only as a calculator for SICN and Jacobian
bounds of the deck's own elements (loaded as a discrete model); everything else is numpy."""
from __future__ import annotations

import math
import warnings
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .common import (ELEMENTS, EDGES, GMSH_TYPE, LINE_CORNERS, abaqus_to_gmsh_perm, corner_jacobians, linear_volume)
from .inp_parse import Deck

# ClearFEA quality gate table (spec 4.3). Mirrors the documented thresholds, not the service's constants.
THRESHOLDS = {
    "jacobian_fail": 0.025, "jacobian_warn": 0.1, "aspect_warn": 10.0, "aspect_hard": 30.0,
    "simplex_min_angle": 5.0, "simplex_max_angle": 170.0, "other_min_angle": 10.0, "other_max_angle": 160.0,
    "shape_factor_warn": 1e-4, "skewness_warn": 0.9,
    # PR-10 spec (plan section 5, D1/D3): near-degenerate FAIL floor, inflation-layer wedge edge ratio, and the verdict
    # WARNs only when more than this fraction of the elements warns (FAIL stays absolute)
    "sicn_fail": 0.01, "layer_aspect_warn": 100.0, "warn_fraction": 0.0005,
}

_FACE_LOOPS = {
    "hex": [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
    "wedge": [(0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)],
    "tri": [(0, 1, 2)],
    "quad": [(0, 1, 2, 3)],
}
_TET_DIHEDRAL = [(0, 1, 2, 3), (0, 2, 1, 3), (0, 3, 1, 2), (1, 2, 0, 3), (1, 3, 0, 2), (2, 3, 0, 1)]


@dataclass
class ElementTable:
    """All elements of the deck in deck order (blocks concatenated)."""
    ids: np.ndarray
    types: np.ndarray            # Abaqus type names
    family: np.ndarray           # tet / hex / wedge / tri / quad / line
    dim: np.ndarray
    corners: list[np.ndarray]    # per block (E, c) node indices (0-based into deck.coords)
    full: list[np.ndarray]       # per block (E, n) node indices
    block_of: np.ndarray         # block index per element
    row_of: np.ndarray
    missing_nodes: int
    metrics: dict[str, np.ndarray] = field(default_factory=dict)
    gmsh_ok: bool = False
    gmsh_error: str = ""


def build(deck: Deck) -> ElementTable:
    index = {int(n): i for i, n in enumerate(deck.node_ids)}
    corners, full = [], []
    ids, types, fam, dims, bof, rof = [], [], [], [], [], []
    missing = 0
    for bi, b in enumerate(deck.blocks):
        f, n, c, d = ELEMENTS[b.type]
        idx = np.vectorize(lambda v: index.get(int(v), -1), otypes=[np.int64])(b.conn) if b.conn.size else b.conn.astype(np.int64)
        missing += int(np.sum(idx < 0))
        idx = np.where(idx < 0, 0, idx)
        full.append(idx)
        corners.append(idx[:, LINE_CORNERS[n]] if f == "line" else idx[:, :c])
        ids.append(b.ids)
        types.append(np.full(len(b.ids), b.type))
        fam.append(np.full(len(b.ids), f))
        dims.append(np.full(len(b.ids), d))
        bof.append(np.full(len(b.ids), bi))
        rof.append(np.arange(len(b.ids)))
    cat = lambda xs, dt: np.concatenate(xs) if xs else np.zeros(0, dtype=dt)  # noqa: E731
    return ElementTable(cat(ids, np.int64), cat(types, object), cat(fam, object), cat(dims, np.int64), corners, full,
                        cat(bof, np.int64), cat(rof, np.int64), missing)


def _angles(family: str, xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    def ang(u: np.ndarray, v: np.ndarray) -> np.ndarray:
        with np.errstate(divide="ignore", invalid="ignore"):
            c = np.einsum("ij,ij->i", u, v) / (np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1))
        return np.degrees(np.arccos(np.clip(c, -1, 1)))
    A = []
    if family == "tet":
        for i, j, k, l in _TET_DIHEDRAL:
            e = xyz[:, j] - xyz[:, i]
            A.append(ang(np.cross(e, xyz[:, k] - xyz[:, i]), np.cross(e, xyz[:, l] - xyz[:, i])))
    elif family in _FACE_LOOPS:
        for loop in _FACE_LOOPS[family]:
            m = len(loop)
            for a in range(m):
                p = xyz[:, loop[a]]
                A.append(ang(xyz[:, loop[a - 1]] - p, xyz[:, loop[(a + 1) % m]] - p))
    else:
        nan = np.full(len(xyz), np.nan)
        return nan, nan
    M = np.vstack(A)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmin(M, axis=0), np.nanmax(M, axis=0)


def _gmsh_metrics(deck: Deck, t: ElementTable) -> dict[str, np.ndarray]:
    import gmsh

    names = ["minSICN", "minSJ", "minDetJac", "maxDetJac", "volume", "outerRadius"]
    out = {k: np.full(len(t.ids), np.nan) for k in names}
    was = gmsh.isInitialized()
    if not was:
        gmsh.initialize(readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("oracle_deck")
    try:
        maxdim = int(t.dim.max()) if len(t.dim) else 3
        ents = {d: gmsh.model.addDiscreteEntity(d) for d in sorted(set(t.dim.tolist()))}
        gmsh.model.mesh.addNodes(maxdim, ents[maxdim], deck.node_ids.tolist(), deck.coords.ravel().tolist())
        offset = 0
        for bi, b in enumerate(deck.blocks):
            f, n, _, d = ELEMENTS[b.type]
            gt = GMSH_TYPE[(f, n)]
            perm = abaqus_to_gmsh_perm(f, n)
            conn = b.conn[:, perm]
            gmsh.model.mesh.addElementsByType(ents[d], gt, b.ids.tolist(), conn.ravel().tolist())
            for k in names:
                try:
                    out[k][offset:offset + len(b.ids)] = gmsh.model.mesh.getElementQualities(b.ids.tolist(), k)
                except Exception:  # noqa: BLE001 - metric not defined for this type
                    pass
            offset += len(b.ids)
        # isoparametric (curved) volume: sum of w * det J over a Gauss rule, per element; gmsh's "volume" quality
        # uses the straight-sided corners only, which hides the chord error of quadratic meshes
        pos = {int(e): i for i, e in enumerate(t.ids)}
        out["volume_iso"] = np.full(len(t.ids), np.nan)
        for d, ent in ents.items():
            for gt in gmsh.model.mesh.getElementTypes(d, ent):
                lc, w = gmsh.model.mesh.getIntegrationPoints(gt, "Gauss6")
                _, det, _ = gmsh.model.mesh.getJacobians(gt, lc, ent)
                tags, _ = gmsh.model.mesh.getElementsByType(gt, ent)
                det = np.asarray(det, dtype=float).reshape(len(tags), len(w))
                vals = det @ np.asarray(w, dtype=float)
                out["volume_iso"][[pos[int(x)] for x in tags]] = vals
    finally:
        gmsh.model.remove()
        if not was:
            gmsh.finalize()
    return out


def compute_metrics(deck: Deck, t: ElementTable, use_gmsh: bool = True) -> dict[str, np.ndarray]:
    n = len(t.ids)
    m = {k: np.full(n, np.nan) for k in ("volume_linear", "corner_jac_min", "aspect", "min_angle", "max_angle", "min_edge", "max_edge")}
    pos = 0
    for bi, b in enumerate(deck.blocks):
        f = ELEMENTS[b.type][0]
        cn = t.corners[bi]
        sl = slice(pos, pos + len(cn))
        pos += len(cn)
        if len(cn) == 0:
            continue
        xyz = deck.coords[cn]
        if f in ("tet", "hex", "wedge"):
            m["volume_linear"][sl] = linear_volume(f, xyz)
            m["corner_jac_min"][sl] = corner_jacobians(f, xyz).min(axis=1)
        L = np.column_stack([np.linalg.norm(xyz[:, a] - xyz[:, b_], axis=1) for a, b_ in EDGES[f]])
        m["min_edge"][sl], m["max_edge"][sl] = L.min(axis=1), L.max(axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            m["aspect"][sl] = np.where(L.min(axis=1) > 0, L.max(axis=1) / L.min(axis=1), np.inf)
        m["min_angle"][sl], m["max_angle"][sl] = _angles(f, xyz)
    if use_gmsh and t.missing_nodes == 0 and len(np.unique(t.ids)) == len(t.ids) and len(np.unique(deck.node_ids)) == len(deck.node_ids):
        try:
            g = _gmsh_metrics(deck, t)
            m.update({"sicn": g["minSICN"], "min_sj": g["minSJ"], "min_det": g["minDetJac"], "max_det": g["maxDetJac"],
                      "volume": g["volume"], "volume_iso": g["volume_iso"], "outer_radius": g["outerRadius"]})
            t.gmsh_ok = True
        except Exception as e:  # noqa: BLE001
            t.gmsh_error = f"{type(e).__name__}: {e}"
    elif use_gmsh:
        t.gmsh_error = "deck has duplicate ids or missing nodes; gmsh metrics not computed"
    t.metrics = m
    return m


def order_of(t: ElementTable) -> int:
    quad_types = {"C3D10", "C3D10T", "C3D20", "C3D20R", "C3D15", "S6", "S8", "S8R", "CPS6", "CPS8", "T3D3", "B32"}
    vol = [ty for ty, d in zip(t.types, t.dim) if d == t.dim.max()] if len(t.types) else []
    return 2 if any(ty in quad_types for ty in vol) else 1


def gate_status(t: ElementTable, thresholds: dict[str, float] | None = None, rel_band: float = 1e-3) -> dict[str, Any]:
    """Per element: 0 pass, 1 warn, 2 fail, plus a `borderline` mask (a metric within rel_band of a threshold)."""
    th = {**THRESHOLDS, **(thresholds or {})}
    m = t.metrics
    n = len(t.ids)
    simplex = np.isin(t.family, ["tet", "tri"])
    tet = t.family == "tet"
    order = order_of(t)
    nan = np.full(n, np.nan)
    sicn = m.get("sicn", nan)
    # hexes: min corner scaled Jacobian (gmsh minSJ is a constant 0.2327 on subdivision hexes, C-1); prisms/quads: minSJ
    jac_other = np.where(t.family == "hex", m["corner_jac_min"], m.get("min_sj", nan))
    if order == 2:
        with np.errstate(divide="ignore", invalid="ignore"):
            jac_s = np.where(m.get("max_det", nan) > 0, m.get("min_det", nan) / m.get("max_det", nan), 0.0)
        jac = np.where(simplex, jac_s, jac_other)
    else:
        jac = np.where(simplex, np.nan, jac_other)
    vol = np.abs(m.get("volume", m["volume_linear"]))
    rout = m.get("outer_radius", nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        skew_tet = np.clip(1.0 - vol / ((8.0 * math.sqrt(3.0) / 27.0) * rout ** 3), 0.0, 1.0)
        tri = t.family == "tri"
        skew_tri = np.clip(1.0 - vol / ((3.0 * math.sqrt(3.0) / 4.0) * rout ** 2), 0.0, 1.0)
    # triangles (shell decks): equi-area skewness, as the service grades S3 / S6 (PR-D4)
    skew = np.where(tet, skew_tet, np.where(tri, skew_tri, np.nan))
    shape = np.where(tet, 1.0 - skew_tet, np.nan)
    lo = np.where(simplex, th["simplex_min_angle"], th["other_min_angle"])
    hi = np.where(simplex, th["simplex_max_angle"], th["other_max_angle"])
    amin, amax, aspect = m["min_angle"], m["max_angle"], m["aspect"]
    # wedges come only from inflation layers: their own edge-ratio limit (PR-10)
    layer = t.family == "wedge"
    aspect_thr = np.where(layer, th["layer_aspect_warn"], th["aspect_warn"])
    volume = np.isin(t.family, ["tet", "hex", "wedge", "pyr"])
    jac_defined = ~simplex | (order == 2)
    with np.errstate(invalid="ignore"):
        rules = {
            "inverted": (2, sicn <= 0, sicn, 0.0),
            "sicn_fail": (2, (sicn > 0) & (sicn <= th["sicn_fail"]), sicn, th["sicn_fail"]),
            "non_finite": (2, volume & (~np.isfinite(sicn) | (jac_defined & ~np.isfinite(jac))), nan, 0.0),
            "jacobian_fail": (2, jac < th["jacobian_fail"], jac, th["jacobian_fail"]),
            "jacobian_warn": (1, (jac >= th["jacobian_fail"]) & (jac < th["jacobian_warn"]), jac, th["jacobian_warn"]),
            "aspect_warn": (1, aspect > aspect_thr, aspect, aspect_thr),
            "min_angle_warn": (1, amin < lo, amin, lo),
            "max_angle_warn": (1, amax > hi, amax, hi),
            "shape_factor_warn": (1, shape < th["shape_factor_warn"], shape, th["shape_factor_warn"]),
            "skewness_warn": (1, skew > th["skewness_warn"], skew, th["skewness_warn"]),
        }
        status = np.zeros(n, dtype=np.int8)
        border = np.zeros(n, dtype=bool)
        counts = {}
        for name, (level, mask, val, thr) in rules.items():
            mask = np.asarray(mask, dtype=bool)
            status[mask] = np.maximum(status[mask], level)
            counts[name] = int(mask.sum())
            thr_a = np.broadcast_to(np.asarray(thr, dtype=float), val.shape)
            band = np.maximum(np.abs(thr_a) * rel_band, 1e-9 if name != "inverted" else 1e-6)
            border |= np.isfinite(val) & (np.abs(val - thr_a) <= band)
    warned = int(np.sum(status == 1))
    return {"status": status, "borderline": border, "rule_counts": counts,
            "warned_elements": warned, "elements": int(n), "warn_fraction": th["warn_fraction"],
            "verdict_warn": bool(warned > th["warn_fraction"] * n),
            "gmsh_dependent": ["inverted", "sicn_fail", "non_finite", "jacobian_fail", "jacobian_warn", "shape_factor_warn", "skewness_warn"]}


def face_keys(deck: Deck, t: ElementTable) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For every face of every solid element: (sorted corner node ids padded to 4 with -1, element id, face number 1-based)."""
    from .common import FACES
    keys, eids, fnum = [], [], []
    for bi, b in enumerate(deck.blocks):
        f = ELEMENTS[b.type][0]
        if f not in FACES:
            continue
        cn = t.corners[bi]
        for k, face in enumerate(FACES[f]):
            sub = np.sort(cn[:, list(face)], axis=1)
            pad = np.full((len(cn), 4), -1, dtype=np.int64)
            pad[:, 4 - sub.shape[1]:] = sub
            keys.append(pad)
            eids.append(b.ids)
            fnum.append(np.full(len(cn), k + 1))
    if not keys:
        return np.zeros((0, 4), dtype=np.int64), np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
    return np.concatenate(keys), np.concatenate(eids), np.concatenate(fnum)

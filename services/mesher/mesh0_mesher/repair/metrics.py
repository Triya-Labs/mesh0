"""The product's tetrahedron metrics on arrays. The repair engine measures a patch before and after every operator
with the same numbers the quality gate uses, without a gmsh model: `tet_sicn` equals gmsh's "minSICN" of a
straight-sided tetrahedron (test_wc1_repair_foundation.py compares the two on every element of A03 and G03).

All functions take the coordinates (N, 3) and the corner connectivity (T, 4) in gmsh's node order and return one
value per tetrahedron.
"""
from __future__ import annotations

import numpy as np

# the six edges in the order of worker/quality.py
TET_EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
# the four faces, each seen from outside a positively oriented tetrahedron (the node opposite is the index)
TET_FACES = ((1, 2, 3), (0, 3, 2), (0, 1, 3), (0, 2, 1))

# edges of the regular tetrahedron with unit edge as columns, inverted: J = A W^-1 maps the ideal element onto the real
_W_INV = np.linalg.inv(np.array([[1.0, 0.5, 0.5],
                                 [0.0, np.sqrt(3.0) / 2.0, np.sqrt(3.0) / 6.0],
                                 [0.0, 0.0, np.sqrt(6.0) / 3.0]]))


def _edge_matrix(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """(T, 3, 3): the three edges leaving node 0 as columns."""
    p = np.asarray(xyz, dtype=np.float64)[np.asarray(tets, dtype=np.int64)]
    return np.stack([p[:, 1] - p[:, 0], p[:, 2] - p[:, 0], p[:, 3] - p[:, 0]], axis=2)


def tet_volume(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """Signed volume (negative for an inverted element)."""
    a = _edge_matrix(xyz, tets)
    return np.einsum("ij,ij->i", np.cross(a[:, :, 0], a[:, :, 1]), a[:, :, 2]) / 6.0


def tet_sicn(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """Signed inverse condition number, gmsh's minSICN of a straight-sided tetrahedron: 3 det J / (|J| |adj J|) in the
    Frobenius norm, J being the map from the regular tetrahedron. 1 for the regular element, 0 for a flat one,
    negative for an inverted one."""
    if len(tets) == 0:
        return np.zeros(0)
    j = _edge_matrix(xyz, tets) @ _W_INV
    c0, c1, c2 = j[:, :, 0], j[:, :, 1], j[:, :, 2]
    k01, k12, k20 = np.cross(c0, c1), np.cross(c1, c2), np.cross(c2, c0)
    det = np.einsum("ij,ij->i", k01, c2)
    norm2 = np.einsum("ijk,ijk->i", j, j)
    adj2 = np.einsum("ij,ij->i", k01, k01) + np.einsum("ij,ij->i", k12, k12) + np.einsum("ij,ij->i", k20, k20)
    den = np.sqrt(norm2 * adj2)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(den > 0, 3.0 * det / den, 0.0)


def tet_edge_lengths(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """(T, 6) edge lengths in the order of TET_EDGES."""
    x = np.asarray(xyz, dtype=np.float64)
    t = np.asarray(tets, dtype=np.int64)
    return np.stack([np.linalg.norm(x[t[:, a]] - x[t[:, b]], axis=1) for a, b in TET_EDGES], axis=1)


def tet_edge_ratio(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """Longest edge over shortest edge (the gate's "aspect"); inf for a zero-length edge."""
    lengths = tet_edge_lengths(xyz, tets)
    if len(lengths) == 0:
        return np.zeros(0)
    lo, hi = lengths.min(axis=1), lengths.max(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(lo > 0, hi / lo, np.inf)


# ---- what the quality gate warns about, on straight-sided tetrahedra ------------------------------------------------------------
# worker/quality.py: ASPECT_WARN, SKEWNESS_WARN and ANGLE_LIMITS for simplices (that module imports gmsh;
# tests/test_wc2_sliver_repair.py keeps the two equal)
GATE_EDGE_RATIO_WARN = 10.0
GATE_SKEWNESS_WARN = 0.9
GATE_ANGLE_MIN, GATE_ANGLE_MAX = 5.0, 170.0


def tet_skewness(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """Equivolume skewness: 1 - volume / volume of the regular tetrahedron with the same circumsphere (1 for a flat
    element)."""
    if len(tets) == 0:
        return np.zeros(0)
    a = _edge_matrix(xyz, tets)
    u, v, w = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    det = np.einsum("ij,ij->i", np.cross(u, v), w)
    num = (np.einsum("ij,ij->i", u, u)[:, None] * np.cross(v, w) + np.einsum("ij,ij->i", v, v)[:, None] * np.cross(w, u)
           + np.einsum("ij,ij->i", w, w)[:, None] * np.cross(u, v))
    with np.errstate(divide="ignore", invalid="ignore"):
        radius = np.linalg.norm(num, axis=1) / (2.0 * np.abs(det))
        ideal = 8.0 * np.sqrt(3.0) / 27.0 * radius ** 3
        skew = 1.0 - np.abs(det) / 6.0 / ideal
    return np.clip(np.where(np.isfinite(skew), skew, 1.0), 0.0, 1.0)


def tet_dihedral_angles(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """(T, 6) dihedral angles in degrees, one per edge (the angle between the two faces that meet at it)."""
    if len(tets) == 0:
        return np.zeros((0, 6))
    p = np.asarray(xyz, dtype=np.float64)[np.asarray(tets, dtype=np.int64)]
    out = []
    for a, b in TET_EDGES:
        c, d = (k for k in range(4) if k not in (a, b))
        e = p[:, b] - p[:, a]
        n1, n2 = np.cross(e, p[:, c] - p[:, a]), np.cross(e, p[:, d] - p[:, a])
        with np.errstate(divide="ignore", invalid="ignore"):
            cos = np.einsum("ij,ij->i", n1, n2) / (np.linalg.norm(n1, axis=1) * np.linalg.norm(n2, axis=1))
        out.append(np.degrees(np.arccos(np.clip(np.where(np.isfinite(cos), cos, 1.0), -1.0, 1.0))))
    return np.stack(out, axis=1)


def tet_gate_warned(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """True for the straight-sided tetrahedra the quality gate warns about by a rule that needs no curved edge: edge
    ratio, skewness, smallest and largest dihedral angle. The loop uses it so that a repair never trades a failing
    element for more elements with a warning."""
    if len(tets) == 0:
        return np.zeros(0, dtype=bool)
    angles = tet_dihedral_angles(xyz, tets)
    return ((tet_edge_ratio(xyz, tets) > GATE_EDGE_RATIO_WARN) | (tet_skewness(xyz, tets) > GATE_SKEWNESS_WARN)
            | (angles.min(axis=1) < GATE_ANGLE_MIN) | (angles.max(axis=1) > GATE_ANGLE_MAX))


def tet_flagged(xyz: np.ndarray, tets: np.ndarray, fail_sicn: float) -> np.ndarray:
    """True for the tetrahedra the gate fails (SICN at or below `fail_sicn`) or warns about (`tet_gate_warned`)."""
    return ~(tet_sicn(xyz, tets) > fail_sicn) | tet_gate_warned(xyz, tets)

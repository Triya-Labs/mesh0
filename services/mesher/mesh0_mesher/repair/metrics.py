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

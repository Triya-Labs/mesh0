"""Element type tables: gmsh ids, CalculiX/Abaqus names, node permutations and face numbering."""
from __future__ import annotations

import numpy as np

# gmsh type -> (ccx name, dim, nodes, corner nodes, permutation gmsh->abaqus (None = identity))
GMSH_TYPES = {
    1: ("T3D2", 1, 2, 2, None),
    8: ("T3D3", 1, 3, 2, None),
    2: ("S3", 2, 3, 3, None),
    9: ("S6", 2, 6, 3, None),
    3: ("S4", 2, 4, 4, None),
    16: ("S8", 2, 8, 4, None),
    10: ("S8", 2, 9, 4, [0, 1, 2, 3, 4, 5, 6, 7]),  # drop centre node of quad9
    4: ("C3D4", 3, 4, 4, None),
    11: ("C3D10", 3, 10, 4, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]),
    5: ("C3D8", 3, 8, 8, None),
    17: ("C3D20", 3, 20, 8, [0, 1, 2, 3, 4, 5, 6, 7, 8, 11, 13, 9, 16, 18, 19, 17, 10, 12, 14, 15]),
    12: ("C3D20", 3, 27, 8, [0, 1, 2, 3, 4, 5, 6, 7, 8, 11, 13, 9, 16, 18, 19, 17, 10, 12, 14, 15]),  # hex27 -> drop face/centre nodes
    6: ("C3D6", 3, 6, 6, None),
    18: ("C3D15", 3, 15, 6, [0, 1, 2, 3, 4, 5, 6, 9, 7, 12, 14, 13, 8, 10, 11]),
    13: ("C3D15", 3, 18, 6, [0, 1, 2, 3, 4, 5, 6, 9, 7, 12, 14, 13, 8, 10, 11]),
    7: ("PYR5", 3, 5, 5, None),      # not supported by CalculiX
    19: ("PYR13", 3, 13, 5, None),   # not supported by CalculiX
    14: ("PYR13", 3, 14, 5, None),
}

# CalculiX local face numbering (0-based corner positions in Abaqus node order)
FACES = {
    "tet": [(0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0)],
    "hex": [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)],
    "wedge": [(0, 1, 2), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)],
    "pyr": [(0, 1, 2, 3), (0, 4, 1), (1, 4, 2), (2, 4, 3), (3, 4, 0)],
}
FAMILY = {4: "tet", 11: "tet", 5: "hex", 17: "hex", 12: "hex", 6: "wedge", 18: "wedge", 13: "wedge", 7: "pyr", 19: "pyr", 14: "pyr"}
CCX_SUPPORTED = {"C3D4", "C3D10", "C3D8", "C3D8I", "C3D8R", "C3D20", "C3D20R", "C3D6", "C3D15", "S3", "S4", "S4R", "S6", "S8", "S8R",
                 "T3D2", "T3D3"}

# Hex integration / formulation -> CalculiX element name. "default" is C3D20R for quadratic hexes (reduced
# integration, no locking, the usual structural choice) and C3D8 for linear hexes. mesh0's linear hexes come from
# subdividing tets, and incompatible modes (C3D8I) are 8-11 % too flexible on their distorted corners and do not converge
# with refinement (F-3), so C3D8I is written only when asked for explicitly. "incompatible" has no 20-node variant, so it
# falls back to C3D20R. Wedges (C3D6 / C3D15) and tets have a single full-integration formulation in CalculiX.
HEX_FORMULATIONS = {
    "C3D8": {"default": "C3D8", "incompatible": "C3D8I", "full": "C3D8", "reduced": "C3D8R"},
    "C3D20": {"default": "C3D20R", "reduced": "C3D20R", "incompatible": "C3D20R", "full": "C3D20"},
}


# Swept hexes (Wave B PR-B2, decision D3) are regular, so incompatible modes work as intended: the linear default is
# C3D8I (0.990 of beam theory on the reference bar with 288 hexes, against 0.937 for C3D8 and 1.112 for C3D8R). Quadratic stays C3D20R.
SWEPT_HEX_FORMULATIONS = {
    "C3D8": {"default": "C3D8I", "incompatible": "C3D8I", "full": "C3D8", "reduced": "C3D8R"},
    "C3D20": HEX_FORMULATIONS["C3D20"],
}


def solver_type(ccx: str, hex_formulation: str = "default", swept: bool = False) -> str:
    """CalculiX element name for a base element name under the chosen hex formulation. swept: the hexes of this job
    come from a sweep, not from subdividing tets."""
    table = (SWEPT_HEX_FORMULATIONS if swept else HEX_FORMULATIONS).get(ccx)
    return table.get(hex_formulation, table["default"]) if table else ccx


LINEAR_HEX_DEFAULT_WARNING = ("Linear hexes are written as C3D8 (full integration). Hexes made by subdividing tets are "
                              "distorted and stiff in bending; quadratic hexes (C3D20R) are recommended.")
LINEAR_HEX_INCOMPATIBLE_WARNING = ("C3D8I (incompatible modes) on hexes made by subdividing tets is 8-11 % too flexible "
                                   "in bending and does not converge with refinement; use quadratic hexes (C3D20R).")


SWEPT_LINEAR_HEX_FULL_WARNING = ("Linear hexes are written as C3D8 (full integration), which is stiff in bending (shear "
                                 "locking). C3D8I, the default for swept hexes, or quadratic hexes (C3D20R) are recommended.")


SWEPT_LINEAR_HEX_REDUCED_WARNING = ("Linear hexes are written as C3D8R (reduced integration), whose hourglass modes make a coarse "
                                    "mesh too flexible in bending (11 % on a bar three elements thick). C3D8I, the default for "
                                    "swept hexes, or quadratic hexes (C3D20R) are recommended.")


def hex_formulation_warning(base_types, hex_formulation: str = "default", swept: bool = False) -> str | None:
    """Warning for the linear-hex formulation actually written, given the base (gmsh-derived) element names."""
    if "C3D8" not in set(base_types):
        return None
    if swept:
        return {"C3D8": SWEPT_LINEAR_HEX_FULL_WARNING, "C3D8R": SWEPT_LINEAR_HEX_REDUCED_WARNING}.get(solver_type("C3D8", hex_formulation, swept=True))
    name = solver_type("C3D8", hex_formulation)
    if name == "C3D8I":
        return LINEAR_HEX_INCOMPATIBLE_WARNING
    if hex_formulation == "default":
        return LINEAR_HEX_DEFAULT_WARNING
    return None


# corner scaled Jacobian stencils: (corner, three neighbours in right-handed order) of a positively oriented gmsh hex
HEX_CORNER_STENCIL = ((0, 1, 3, 4), (1, 2, 0, 5), (2, 3, 1, 6), (3, 0, 2, 7), (4, 7, 5, 0), (5, 4, 6, 1), (6, 5, 7, 2), (7, 6, 4, 3))


PYRAMID_TYPES = (7, 19, 14)  # gmsh PYR5 / PYR13 / PYR14


def split_pyramids_centre(conn: np.ndarray, centre: np.ndarray) -> np.ndarray:
    """Split (E, 5) linear gmsh pyramids (base 0-3, apex 4) into (4E, 4) positively oriented tets around a node on the
    base centre: rows 4i..4i+3 are (b_k, b_k+1, centre, apex). centre: (E,) node ids (shared by pyramids with the same
    base). Unlike a cut along one diagonal, this passes the constant-strain patch test against a prism's bilinear quad
    face once the centre is tied to the mean of the 4 corners (bilinear_centre_equation)."""
    conn = np.asarray(conn)
    centre = np.asarray(centre, dtype=conn.dtype)
    out = np.empty((4 * len(conn), 4), dtype=conn.dtype)
    for k in range(4):
        out[k::4] = np.stack([conn[:, k], conn[:, (k + 1) % 4], centre, conn[:, 4]], axis=1)
    return out


def bilinear_centre_equation(dep: int, base) -> list[tuple[int, float]]:
    """Linear constraint tying `dep` to the centre value of a 4-node (bilinear) quad face: u_dep = 1/4 sum(corners)."""
    return [(int(dep), 1.0)] + [(int(n), -0.25) for n in base]


def diagonal_rotation(conn: np.ndarray) -> np.ndarray:
    """0 to cut a pyramid base along 0-2, 1 along 1-3: the diagonal through the smallest node id, so two pyramids
    sharing a base cut it the same way."""
    return np.where(np.isin(np.argmin(np.asarray(conn)[:, :4], axis=1), (0, 2)), 0, 1)


# gmsh PYR13 / PYR14 mid-edge node positions (corners 0-3 base, 4 apex); PYR14 adds the base centre as node 13
PYR_EDGE_MID = {(0, 1): 5, (0, 3): 6, (0, 4): 7, (1, 2): 8, (1, 4): 9, (2, 3): 10, (2, 4): 11, (3, 4): 12}
WEDGE_QUADS = ((0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5))


def split_pyramids_quadratic(conn: np.ndarray, diag: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Split (E, 13+) quadratic gmsh pyramids into (2E, 10) gmsh-ordered tet10s, cutting the base along the
    diagonal of diagonal_rotation.

    diag: (E,) node id to use as the mid-node of each cut diagonal. Returns (tets, base, base_mids): base (E, 4) the
    corners b0..b3 with the cut along b0-b2, base_mids (E, 4) the mid-nodes of b0b1, b1b2, b2b3, b3b0."""
    conn = np.asarray(conn)
    E = len(conn)
    r = diagonal_rotation(conn)
    idx = np.arange(E)
    c = [(r + k) % 4 for k in range(4)]  # local corner index of b0..b3, per element

    def node(i):
        return conn[idx, i]

    def mid(i, j):  # per-element mid-node of the edge between local nodes i and j (arrays or ints)
        i, j = np.broadcast_to(i, (E,)), np.broadcast_to(j, (E,))
        col = np.array([PYR_EDGE_MID[(min(a, b), max(a, b))] for a, b in zip(i.tolist(), j.tolist())], dtype=np.int64)
        return conn[idx, col]

    b = [node(ci) for ci in c]
    apex = conn[:, 4]
    m01, m12, m23, m30 = mid(c[0], c[1]), mid(c[1], c[2]), mid(c[2], c[3]), mid(c[3], c[0])
    ma = [mid(ci, 4) for ci in c]
    diag = np.asarray(diag, dtype=conn.dtype)
    # gmsh tet10: corners 0-3, then edges 01, 12, 02, 03, 23, 13
    t1 = np.stack([b[0], b[1], b[2], apex, m01, m12, diag, ma[0], ma[2], ma[1]], axis=1)
    t2 = np.stack([b[0], b[2], b[3], apex, diag, m23, m30, ma[0], ma[3], ma[2]], axis=1)
    out = np.empty((2 * E, 10), dtype=conn.dtype)
    out[0::2] = t1
    out[1::2] = t2
    return out, np.stack(b, axis=1), np.stack([m01, m12, m23, m30], axis=1)


def face_centre_equation(dep: int, base: np.ndarray, mids: np.ndarray) -> list[tuple[int, float]]:
    """Linear constraint tying `dep` to the centre value of an 8-node (serendipity) quad face: the prism's C3D15 face
    has no node on the diagonal a split pyramid cuts. u_dep = -1/4 sum(corners) + 1/2 sum(edge mid-nodes)."""
    return [(int(dep), 1.0)] + [(int(n), 0.25) for n in base] + [(int(n), -0.5) for n in mids]


def unsupported_types(names) -> list[str]:
    """Element names in `names` that CalculiX cannot read (they would be left out of the deck)."""
    return sorted({n for n in names if n not in CCX_SUPPORTED})


def to_abaqus(conn: np.ndarray, gmsh_type: int) -> np.ndarray:
    """Reorder (E, n) gmsh connectivity into Abaqus/CalculiX node order."""
    perm = GMSH_TYPES[gmsh_type][4]
    if perm is None:
        return conn
    return conn[:, perm]


def face_keys(corners: np.ndarray, family: str) -> tuple[np.ndarray, np.ndarray]:
    """For (E, c) corner connectivity return (E*F, 4) sorted node ids padded with 0 and local face ids."""
    faces = FACES[family]
    E = corners.shape[0]
    out = np.zeros((E * len(faces), 4), dtype=np.int64)
    local = np.zeros(E * len(faces), dtype=np.int8)
    for k, f in enumerate(faces):
        sub = corners[:, list(f)]
        sub = np.sort(sub, axis=1)
        out[k::len(faces), 4 - sub.shape[1]:] = sub
        local[k::len(faces)] = k
    return out, local


def hash_keys(keys: np.ndarray) -> np.ndarray:
    """Collision-resistant 64-bit hash of sorted node-id rows (ids are 1-based, 0 = padding)."""
    k = keys.astype(np.uint64)
    P = np.array([0x9E3779B97F4A7C15, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9, 0x27D4EB2F165667C5], dtype=np.uint64)
    h = np.zeros(k.shape[0], dtype=np.uint64)
    with np.errstate(over="ignore"):
        for i in range(4):
            h ^= (k[:, i] + np.uint64(i + 1)) * P[i]
            h ^= h >> np.uint64(29)
            h *= np.uint64(0xBF58476D1CE4E5B9)
    return h

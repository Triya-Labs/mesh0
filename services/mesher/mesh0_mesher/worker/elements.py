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
CCX_SUPPORTED = {"C3D4", "C3D10", "C3D8", "C3D8I", "C3D8R", "C3D20", "C3D20R", "C3D6", "C3D15", "S3", "S4", "S6", "S8", "T3D2", "T3D3"}

# Hex integration / formulation -> CalculiX element name. "default" is C3D20R for quadratic hexes (reduced
# integration, no locking, the usual structural choice) and C3D8I for linear hexes (incompatible modes, no
# shear locking in bending). "incompatible" has no 20-node variant, so it falls back to C3D20R.
# Wedges (C3D6 / C3D15) and tets have a single full-integration formulation in CalculiX and are unchanged.
HEX_FORMULATIONS = {
    "C3D8": {"default": "C3D8I", "incompatible": "C3D8I", "full": "C3D8", "reduced": "C3D8R"},
    "C3D20": {"default": "C3D20R", "reduced": "C3D20R", "incompatible": "C3D20R", "full": "C3D20"},
}


def solver_type(ccx: str, hex_formulation: str = "default") -> str:
    """CalculiX element name for a base element name under the chosen hex formulation."""
    table = HEX_FORMULATIONS.get(ccx)
    return table.get(hex_formulation, table["default"]) if table else ccx


PYRAMID_TYPES = (7, 19, 14)  # gmsh PYR5 / PYR13 / PYR14


def split_pyramids(conn: np.ndarray) -> np.ndarray:
    """Split (E, 5) linear pyramids (gmsh order: base 0-3, apex 4) into (2E, 4) positively oriented tets.

    CalculiX has no pyramid element, so pyramids from inflation layers are written as two tets each. The base is cut
    along the diagonal through its smallest node id, so two pyramids sharing a base pick the same diagonal.
    Element i becomes rows 2i and 2i + 1."""
    conn = np.asarray(conn)
    r = np.where(np.isin(np.argmin(conn[:, :4], axis=1), (0, 2)), 0, 1)  # diagonal 0-2 or 1-3
    idx = np.arange(len(conn))
    b = [conn[idx, (r + k) % 4] for k in range(4)]
    apex = conn[:, 4]
    t1 = np.stack([b[0], b[1], b[2], apex], axis=1)
    t2 = np.stack([b[0], b[2], b[3], apex], axis=1)
    out = np.empty((2 * len(conn), 4), dtype=conn.dtype)
    out[0::2] = t1
    out[1::2] = t2
    return out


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

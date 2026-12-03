"""Shared plumbing for the oracles: JSON in/out CLI, check reports, M0B reader, element tables.

Every oracle reads one JSON object on stdin and writes one JSON object on stdout:
    {"oracle": name, "status": "pass" | "fail" | "skip" | "error", "checks": [{name, status, expected, actual, detail}], ...}
Exit code: 0 for pass / skip, 1 for fail, 2 for error (bad input or an exception; the harness records it as `error`).

The element tables below are written from the Abaqus / CalculiX and gmsh manuals, not imported from the service, so
the oracles stay independent of the code they grade.
"""
from __future__ import annotations

import json
import math
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

import numpy as np


# ---------------------------------------------------------------------------------------------------------------
# reports


class Report:
    def __init__(self, oracle: str):
        self.oracle = oracle
        self.checks: list[dict[str, Any]] = []
        self.extra: dict[str, Any] = {}

    def add(self, name: str, status: str, expected: Any = None, actual: Any = None, detail: str = "") -> str:
        assert status in ("pass", "fail", "skip"), status
        self.checks.append({"name": name, "status": status, "expected": expected, "actual": actual, "detail": detail})
        return status

    def check(self, name: str, ok: bool, expected: Any = None, actual: Any = None, detail: str = "") -> bool:
        self.add(name, "pass" if ok else "fail", expected, actual, detail)
        return ok

    def skip(self, name: str, detail: str, expected: Any = None) -> None:
        self.add(name, "skip", expected, None, detail)

    def close(self, rel: float, a: float | None, b: float | None, name: str, detail: str = "", abs_tol: float = 0.0) -> bool:
        """Relative comparison |a - b| <= rel * max(|a|, |b|) + abs_tol (a = expected, b = actual)."""
        if a is None or b is None or not (math.isfinite(a) and math.isfinite(b)):
            return self.check(name, False, a, b, detail or "missing or non-finite value")
        ok = abs(a - b) <= rel * max(abs(a), abs(b)) + abs_tol
        err = abs(a - b) / max(abs(a), 1e-300)
        return self.check(name, ok, a, b, (detail + " " if detail else "") + f"rel err {err:.3g} (tol {rel:g}{f' + {abs_tol:g}' if abs_tol else ''})")

    @property
    def status(self) -> str:
        st = [c["status"] for c in self.checks]
        if "fail" in st:
            return "fail"
        if "pass" in st:
            return "pass"
        return "skip"

    def to_json(self) -> dict[str, Any]:
        return {"oracle": self.oracle, "status": self.status, "checks": self.checks, **self.extra}


def jsonable(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return jsonable(o.tolist())
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return f if math.isfinite(f) else None
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, Path):
        return str(o)
    return o


def cli(name: str, run: Callable[[dict[str, Any]], Report | dict[str, Any]]) -> None:
    """Entry point shared by every oracle module (`python3 -m tests.agentic.oracles.<name>`)."""
    try:
        raw = sys.stdin.read()
        args = json.loads(raw) if raw.strip() else {}
        out = run(args)
        out = out.to_json() if isinstance(out, Report) else out
        code = {"pass": 0, "skip": 0, "fail": 1}.get(out.get("status"), 2)
    except Exception as e:  # noqa: BLE001 - every failure becomes a JSON error object
        out = {"oracle": name, "status": "error", "checks": [], "error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc()}
        code = 2
    sys.stdout.write(json.dumps(jsonable(out)) + "\n")
    sys.stdout.flush()
    sys.exit(code)


def load_json_arg(v: Any) -> Any:
    """Accept either an inline object or a path to a JSON file."""
    if isinstance(v, (str, Path)) and str(v).endswith(".json") and Path(v).exists():
        return json.loads(Path(v).read_text())
    return v


# ---------------------------------------------------------------------------------------------------------------
# M0B container (layout documented in services/mesher/mesh0_mesher/worker/binary.py and apps/web/src/lib/m0b.ts)

_M0B_DTYPES = {"f32": np.float32, "u32": np.uint32, "i32": np.int32, "u16": np.uint16, "u8": np.uint8}


def read_m0b(src: str | Path | bytes) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    blob = src if isinstance(src, (bytes, bytearray)) else Path(src).read_bytes()
    if blob[:4] != b"M0B1":
        raise ValueError("not an M0B1 blob")
    hlen = int(np.frombuffer(blob[4:8], dtype="<u4")[0])
    header = json.loads(bytes(blob[8:8 + hlen]).decode("utf-8"))
    base = 8 + hlen
    bufs = {}
    for d in header["buffers"]:
        start = base + d["byteOffset"]
        arr = np.frombuffer(blob[start:start + d["byteLength"]], dtype=np.dtype(_M0B_DTYPES[d["dtype"]]).newbyteorder("<"))
        bufs[d["name"]] = arr.reshape(d["shape"])
    return bufs, header["meta"]


# ---------------------------------------------------------------------------------------------------------------
# Element tables (Abaqus / CalculiX numbering, 0-based)

# name -> (family, nodes, corners, dim)
ELEMENTS: dict[str, tuple[str, int, int, int]] = {
    "C3D4": ("tet", 4, 4, 3), "C3D10": ("tet", 10, 4, 3), "C3D10T": ("tet", 10, 4, 3),
    "C3D8": ("hex", 8, 8, 3), "C3D8R": ("hex", 8, 8, 3), "C3D8I": ("hex", 8, 8, 3),
    "C3D20": ("hex", 20, 8, 3), "C3D20R": ("hex", 20, 8, 3),
    "C3D6": ("wedge", 6, 6, 3), "C3D15": ("wedge", 15, 6, 3),
    "S3": ("tri", 3, 3, 2), "S6": ("tri", 6, 3, 2), "S4": ("quad", 4, 4, 2), "S4R": ("quad", 4, 4, 2),
    "S8": ("quad", 8, 4, 2), "S8R": ("quad", 8, 4, 2),
    "CPS3": ("tri", 3, 3, 2), "CPS6": ("tri", 6, 3, 2), "CPS4": ("quad", 4, 4, 2), "CPS8": ("quad", 8, 4, 2),
    "T3D2": ("line", 2, 2, 1), "T3D3": ("line", 3, 2, 1), "B31": ("line", 2, 2, 1), "B32": ("line", 3, 2, 1),
}
# element types CalculiX 2.21 accepts (others are a deck error for a CalculiX deck)
CCX_TYPES = {"C3D4", "C3D10", "C3D10T", "C3D8", "C3D8R", "C3D8I", "C3D20", "C3D20R", "C3D6", "C3D15", "S3", "S6", "S4", "S4R",
             "S8", "S8R", "CPS3", "CPS6", "CPS4", "CPS8", "T3D2", "T3D3", "B31", "B32"}

# mid-side node -> the two corners of its edge (Abaqus order)
MIDSIDE: dict[tuple[str, int], dict[int, tuple[int, int]]] = {
    ("tet", 10): {4: (0, 1), 5: (1, 2), 6: (2, 0), 7: (0, 3), 8: (1, 3), 9: (2, 3)},
    ("hex", 20): {8: (0, 1), 9: (1, 2), 10: (2, 3), 11: (3, 0), 12: (4, 5), 13: (5, 6), 14: (6, 7), 15: (7, 4),
                  16: (0, 4), 17: (1, 5), 18: (2, 6), 19: (3, 7)},
    ("wedge", 15): {6: (0, 1), 7: (1, 2), 8: (2, 0), 9: (3, 4), 10: (4, 5), 11: (5, 3), 12: (0, 3), 13: (1, 4), 14: (2, 5)},
    ("tri", 6): {3: (0, 1), 4: (1, 2), 5: (2, 0)},
    ("quad", 8): {4: (0, 1), 5: (1, 2), 6: (2, 3), 7: (3, 0)},
    ("line", 3): {1: (0, 2)},  # T3D3 / B32: node 2 is the middle node, nodes 1 and 3 the ends
}
# corners of a line element (T3D3: ends are nodes 1 and 3)
LINE_CORNERS = {2: [0, 1], 3: [0, 2]}

# corner Jacobian stencils: (corner, three neighbours in right-handed order) for a positively oriented element
CORNER_STENCIL = {
    "tet": [(0, 1, 2, 3), (1, 2, 0, 3), (2, 0, 1, 3), (3, 0, 2, 1)],
    "hex": [(0, 1, 3, 4), (1, 2, 0, 5), (2, 3, 1, 6), (3, 0, 2, 7), (4, 7, 5, 0), (5, 4, 6, 1), (6, 5, 7, 2), (7, 6, 4, 3)],
    "wedge": [(0, 1, 2, 3), (1, 2, 0, 4), (2, 0, 1, 5), (3, 5, 4, 0), (4, 3, 5, 1), (5, 4, 3, 2)],
}

# CalculiX / Abaqus face numbering S1..Sn (corner positions)
FACES = {
    "tet": [(0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0)],
    "hex": [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)],
    "wedge": [(0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)],
}
# mid-side nodes on each face for quadratic elements (Abaqus order) so surface loads can be distributed consistently
FACE_MIDS = {
    ("tet", 10): [(4, 5, 6), (7, 8, 4), (8, 9, 5), (9, 7, 6)],
    ("hex", 20): [(8, 9, 10, 11), (15, 14, 13, 12), (16, 12, 17, 8), (17, 13, 18, 9), (18, 14, 19, 10), (19, 15, 16, 11)],
    ("wedge", 15): [(6, 7, 8), (11, 10, 9), (12, 9, 13, 6), (13, 10, 14, 7), (14, 11, 12, 8)],
}

EDGES = {
    "tet": [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],
    "hex": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
    "wedge": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
    "tri": [(0, 1), (1, 2), (2, 0)],
    "quad": [(0, 1), (1, 2), (2, 3), (3, 0)],
    "line": [(0, 1)],
}

# gmsh element types and their mid-side edges (gmsh manual, "Node ordering"), to load a deck into gmsh for SICN etc.
GMSH_TYPE = {("tet", 4): 4, ("tet", 10): 11, ("hex", 8): 5, ("hex", 20): 17, ("wedge", 6): 6, ("wedge", 15): 18,
             ("tri", 3): 2, ("tri", 6): 9, ("quad", 4): 3, ("quad", 8): 16, ("line", 2): 1, ("line", 3): 8}
GMSH_MIDSIDE = {
    ("tet", 10): {4: (0, 1), 5: (1, 2), 6: (2, 0), 7: (3, 0), 8: (3, 2), 9: (3, 1)},
    ("hex", 20): {8: (0, 1), 9: (0, 3), 10: (0, 4), 11: (1, 2), 12: (1, 5), 13: (2, 3), 14: (2, 6), 15: (3, 7),
                  16: (4, 5), 17: (4, 7), 18: (5, 6), 19: (6, 7)},
    ("wedge", 15): {6: (0, 1), 7: (0, 2), 8: (0, 3), 9: (1, 2), 10: (1, 4), 11: (2, 5), 12: (3, 4), 13: (3, 5), 14: (4, 5)},
    ("tri", 6): {3: (0, 1), 4: (1, 2), 5: (2, 0)},
    ("quad", 8): {4: (0, 1), 5: (1, 2), 6: (2, 3), 7: (3, 0)},
    ("line", 3): {2: (0, 1)},
}


def abaqus_to_gmsh_perm(family: str, n: int) -> list[int]:
    """Column permutation p with gmsh_conn = abaqus_conn[:, p], derived by matching mid-side edges."""
    if (family, n) not in GMSH_MIDSIDE:
        return list(range(n))
    if family == "line":
        return [0, 2, 1]
    abq = {frozenset(e): i for i, e in MIDSIDE[(family, n)].items()}
    corners = ELEMENTS_BY_FAMILY_CORNERS[family]
    perm = list(range(corners))
    for g in range(corners, n):
        perm.append(abq[frozenset(GMSH_MIDSIDE[(family, n)][g])])
    return perm


ELEMENTS_BY_FAMILY_CORNERS = {"tet": 4, "hex": 8, "wedge": 6, "tri": 3, "quad": 4, "line": 2}


def corner_jacobians(family: str, xyz: np.ndarray) -> np.ndarray:
    """(E, k) corner Jacobian determinants (scaled by edge lengths) for (E, c, 3) corner coordinates."""
    cols = []
    for c, a, b, d in CORNER_STENCIL[family]:
        u, v, w = xyz[:, a] - xyz[:, c], xyz[:, b] - xyz[:, c], xyz[:, d] - xyz[:, c]
        det = np.einsum("ij,ij->i", np.cross(u, v), w)
        scale = np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1) * np.linalg.norm(w, axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            cols.append(np.where(scale > 0, det / scale, 0.0))
    return np.column_stack(cols)


def linear_volume(family: str, xyz: np.ndarray) -> np.ndarray:
    """Signed straight-sided volume of (E, c, 3) corner coordinates (tets exact; hex / wedge by tet split about the
    centroid of each face, exact for bilinear faces' planar case and second-order accurate otherwise)."""
    if family == "tet":
        return np.einsum("ij,ij->i", np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]), xyz[:, 3] - xyz[:, 0]) / 6.0
    # divergence theorem over triangulated faces (fan from each face centroid), outward = right-handed loop
    loops = {"hex": [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
             "wedge": [(0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)]}[family]
    vol = np.zeros(len(xyz))
    for loop in loops:
        pts = xyz[:, list(loop)]
        cen = pts.mean(axis=1)
        for k in range(len(loop)):
            a, b = pts[:, k], pts[:, (k + 1) % len(loop)]
            vol += np.einsum("ij,ij->i", cen, np.cross(a, b)) / 6.0
    return vol


def point_triangle_distance(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Distance from points p (N,3) to triangles (a,b,c) (N,3) each, row-wise (Ericson, Real-Time Collision Detection)."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = np.einsum("ij,ij->i", ab, ap), np.einsum("ij,ij->i", ac, ap)
    bp = p - b
    d3, d4 = np.einsum("ij,ij->i", ab, bp), np.einsum("ij,ij->i", ac, bp)
    cp = p - c
    d5, d6 = np.einsum("ij,ij->i", ab, cp), np.einsum("ij,ij->i", ac, cp)
    vc = d1 * d4 - d3 * d2
    vb = d5 * d2 - d1 * d6
    va = d3 * d6 - d5 * d4
    with np.errstate(divide="ignore", invalid="ignore"):
        denom = va + vb + vc
        v = np.where(denom != 0, vb / denom, 0.0)
        w = np.where(denom != 0, vc / denom, 0.0)
        q = a + ab * v[:, None] + ac * w[:, None]  # interior
        # edge / vertex regions
        t_ab = np.clip(np.where((d1 - d3) != 0, d1 / (d1 - d3), 0.0), 0, 1)
        t_ac = np.clip(np.where((d2 - d6) != 0, d2 / (d2 - d6), 0.0), 0, 1)
        t_bc = np.clip(np.where(((d4 - d3) + (d5 - d6)) != 0, (d4 - d3) / ((d4 - d3) + (d5 - d6)), 0.0), 0, 1)
    cand = [q, a + ab * t_ab[:, None], a + ac * t_ac[:, None], b + (c - b) * t_bc[:, None]]
    inside = (va >= 0) & (vb >= 0) & (vc >= 0)
    dist = np.stack([np.linalg.norm(p - x, axis=1) for x in cand], axis=1)
    dist[:, 0] = np.where(inside, dist[:, 0], np.inf)
    return dist.min(axis=1)


def point_segment_distance(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    ab = b - a
    den = np.einsum("ij,ij->i", ab, ab)
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.clip(np.where(den > 0, np.einsum("ij,ij->i", p - a, ab) / den, 0.0), 0, 1)
    return np.linalg.norm(p - (a + ab * t[:, None]), axis=1)

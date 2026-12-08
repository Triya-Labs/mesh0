"""Hand-written decks for the oracle unit tests: structured bricks and tets with known answers, plus helpers to
break them on purpose."""
from __future__ import annotations

from pathlib import Path

import numpy as np

HEX20_MIDS = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]


def brick(L: float, b: float, h: float, nx: int, ny: int, nz: int, etype: str = "C3D8I") -> tuple[np.ndarray, list[list[int]]]:
    """Structured box [0,L]x[0,b]x[0,h]; returns (coords (N,3), connectivity rows with 1-based node ids)."""
    xs, ys, zs = np.linspace(0, L, nx + 1), np.linspace(0, b, ny + 1), np.linspace(0, h, nz + 1)
    nid = {}
    coords = []

    def node(p) -> int:
        key = tuple(np.round(p, 9))
        if key not in nid:
            nid[key] = len(coords) + 1
            coords.append(p)
        return nid[key]

    conn = []
    for i in range(nx):
        for j in range(ny):
            for k in range(nz):
                c = [np.array([xs[i + dx], ys[j + dy], zs[k + dz]]) for dx, dy, dz in
                     ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))]
                row = [node(p) for p in c]
                if etype.startswith("C3D20"):
                    row += [node(0.5 * (c[a] + c[e])) for a, e in HEX20_MIDS]
                conn.append(row)
    return np.asarray(coords), conn


def write_deck(path: Path, coords: np.ndarray, blocks: list[tuple[str, list[list[int]], str]], extra: str = "",
               heading: str = "oracle test deck") -> Path:
    """blocks: [(type, rows of node ids, elset name)]; element ids run 1..n over the blocks."""
    out = [f"*HEADING\n{heading}\n*NODE, NSET=NALL\n"]
    out += [f"{i + 1}, {x:.10g}, {y:.10g}, {z:.10g}\n" for i, (x, y, z) in enumerate(coords)]
    eid = 1
    for etype, rows, elset in blocks:
        out.append(f"*ELEMENT, TYPE={etype}, ELSET={elset}\n")
        for r in rows:
            vals = [eid] + list(r)
            if len(vals) > 16:
                out.append(", ".join(map(str, vals[:16])) + ",\n" + ", ".join(map(str, vals[16:])) + "\n")
            else:
                out.append(", ".join(map(str, vals)) + "\n")
            eid += 1
    out.append(f"*ELSET, ELSET=EALL, GENERATE\n1, {eid - 1}, 1\n")
    out.append(extra)
    path.write_text("".join(out))
    return path


def cube_tets() -> tuple[np.ndarray, list[list[int]]]:
    """Unit cube split into 6 positively oriented tets (Kuhn triangulation), 1-based."""
    c = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
    tets = [[0, 1, 2, 6], [0, 2, 3, 6], [0, 3, 7, 6], [0, 7, 4, 6], [0, 4, 5, 6], [0, 5, 1, 6]]
    out = []
    for t in tets:
        p = c[t]
        if np.dot(np.cross(p[1] - p[0], p[2] - p[0]), p[3] - p[0]) < 0:
            t = [t[0], t[2], t[1], t[3]]
        out.append([v + 1 for v in t])
    return c, out


def two_blocks_tied(etype: str = "C3D8I", n: int = 2, n_top: int | None = None) -> str:
    """Two unit-ish bricks stacked in z with separate nodes on the interface, a *TIE between them, and BODY_ sets.
    Returns the deck text (lower block = BODY_BASE, upper = BODY_TOP). n_top: the divisions of the upper block (the
    slave side) when its mesh is not to match the lower one on the interface."""
    c1, r1 = brick(10, 10, 10, n, n, n, etype)
    c2, r2 = brick(10, 10, 10, n_top or n, n_top or n, n_top or n, etype)
    c2 = c2 + np.array([0, 0, 10.0])
    off = len(c1)
    r2 = [[v + off for v in row] for row in r2]
    coords = np.vstack([c1, c2])
    n1 = len(r1)
    top = [f"{e + 1}, S2" for e in range(n1) if np.allclose(coords[np.array(r1[e][4:8]) - 1][:, 2], 10)]
    bot = [f"{n1 + e + 1}, S1" for e in range(len(r2)) if np.allclose(coords[np.array(r2[e][:4]) - 1][:, 2], 10)]
    extra = ("*ELSET, ELSET=BODY_BASE, GENERATE\n1, %d, 1\n*ELSET, ELSET=BODY_TOP, GENERATE\n%d, %d, 1\n" % (n1, n1 + 1, n1 + len(r2))
             + "*SURFACE, NAME=TIE1_SLAVE, TYPE=ELEMENT\n" + "\n".join(bot) + "\n"
             + "*SURFACE, NAME=TIE1_MASTER, TYPE=ELEMENT\n" + "\n".join(top) + "\n"
             + "*TIE, NAME=TIE1\nTIE1_SLAVE, TIE1_MASTER\n")
    return coords, [(etype, r1, "ALL_A"), (etype, r2, "ALL_B")], extra

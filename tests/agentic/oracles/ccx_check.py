"""CalculiX solver oracle: append a material, a fixed boundary and a static load to a mesh0 deck, run `ccx` with a
timeout and grade the result.

Input (stdin JSON):
    {
      "inp": "mesh.inp",
      "material": {"E": 210000, "nu": 0.3, "density": 7.85e-9},      # default steel, mm / N / MPa / tonne
      "fixed": <selector>,                                            # all dofs of these nodes held
      "load": {"on": <selector>, "force": [0, 0, -1000]},             # total force, spread as a uniform traction
      "analytic": {"kind": "cantilever", "length": 200, "width": 20, "height": 20, "axis": 2},   # optional
      "expect": {"tip_rel": 0.05, "balance_rel": 1e-3, "max_displacement": 1.0, "tie_continuity_rel": 0.05},
      "timeout_s": 300, "workdir": "optional/dir/to/keep/files",
      "solver": "ITERATIVE CHOLESKY"      # optional: the equation solver of the *STATIC step. Default: chosen by the
                                          # size of the deck (solver_for: CalculiX's own default, the direct solver
                                          # SPOOLES, up to ITERATIVE_ABOVE_NODES nodes and the iterative solver above;
                                          # decision D4 (b) of WAVE_C_PLAN.md). "DIRECT" asks for CalculiX's default
                                          # whatever the size. The report's extra names the solver and the rule.
    }
<selector>: {"plane": {"point": [x,y,z], "normal": [nx,ny,nz], "tol": 1e-6}, "elset": "BODY_BASE"?}
            | {"surface": "NAME"} | {"locator": {"dim": 2, "point": [...], "normal": [...]}}   (a planar-face locator)
A plane selector takes the free faces of the solid mesh whose nodes all lie on the plane (optionally only faces of
elements in `elset`).

Shell decks (Wave D PR-D3: S3, S6, S4, S4R, S8, S8R with the deck's own *SHELL SECTION): the oracle defines the
material every section names, holds the six dofs of the fixed nodes and reads the results of the expanded shell
(`OUTPUT=3D`), so that a point on the surface of the solid the shell stands for is a node of the result. Selectors on
a shell deck: {"surface": NAME} takes the shell faces (S1, S2) and the shell edges (S3 to S6) of the surface, as the
shell mesher writes them for a named selection; {"nset": NAME} the nodes (for `fixed` only); a plane the nodes on it
(`fixed`) or the shell elements whose nodes all lie on it (`load`).

Shell against solid (decision D1 of WAVE_D_PLAN.md), optional for any deck:
      "probes": [{"name": "tip", "point": [x, y, z]}],                 # displacement magnitude at the point
      "gauges": [{"name": "wall", "point": [x, y, z], "radius": 4.0}], # von Mises stress at the point
Both are read from an affine least-squares fit through the nearest nodes (`fit_at`: at least FIT_NODES, and every node
within the gauge's radius), never from the nearest node, whose distance to the point changes with the mesh.
      "reference": {"probes": {"tip": 0.1234}, "gauges": {"wall": 56.7}, "rel": 0.02}
The values read are in the report's extra ("probes", "gauges"); with a reference every one of them is a check
`probe[name]` / `gauge[name]` within `rel`. The reference is the caller's: this oracle does not judge whether it is
converged (bench_wave_d.py shell does, with two sizes of the solid mesh).
Status is `skip` (never `pass`) when `ccx` is not installed.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from . import elements as E
from .common import EDGES, ELEMENTS, FACE_MIDS, FACES, Report, cli
from .inp_parse import Deck, parse, shell_sections

STEEL = {"E": 210000.0, "nu": 0.3, "density": 7.85e-9}
# Decision D4 (b) of docs/qa-audit/WAVE_C_PLAN.md: above this many nodes the solver check uses CalculiX's iterative
# solver. Measured: the direct solver (SPOOLES) was killed at 13.5 GB on a 227,180-node C3D20R deck (B04 after its
# recipe) and did not finish a 103,518-element C3D10 part in 300 s; the iterative solver passes both.
ITERATIVE_ABOVE_NODES = 150_000
ITERATIVE_SOLVER = "ITERATIVE CHOLESKY"


def solver_for(nodes: int, asked: str | None = None) -> tuple[str | None, str]:
    """(the SOLVER parameter of *STATIC, or None for CalculiX's default; why). asked: the caller's own choice."""
    if asked and asked.strip().upper() == "DIRECT":
        return None, "CalculiX's default direct solver, as asked"
    if asked:
        return asked, "as asked"
    if int(nodes) > ITERATIVE_ABOVE_NODES:
        return ITERATIVE_SOLVER, f"{int(nodes):,} nodes: the iterative solver is used above {ITERATIVE_ABOVE_NODES:,} nodes"
    return None, f"{int(nodes):,} nodes: CalculiX's default direct solver is used up to {ITERATIVE_ABOVE_NODES:,} nodes"


def interpolate_on_faces(points: np.ndarray, faces_xyz: list[np.ndarray], faces_u: list[np.ndarray],
                         nearest: int = 6) -> tuple[np.ndarray, np.ndarray]:
    """The field u, given at the nodes of faces (tri3 / tri6 / quad4 / quad8, each (n, 3)), at the closest point of
    those faces to each of `points` (P, 3). Returns (u at the closest points (P, 3), the distances to them (P,)).
    The closest point is looked for on the `nearest` faces whose centres are closest."""
    centres = np.array([f.mean(axis=0) for f in faces_xyz])
    out_u = np.zeros((len(points), 3))
    out_d = np.full(len(points), np.inf)
    for i, p in enumerate(np.asarray(points, dtype=float)):
        for j in np.argsort(((centres - p) ** 2).sum(axis=1))[:nearest]:
            xyz = faces_xyz[j]
            n = len(xyz)
            tri = n in (3, 6)
            xi, eta = (1.0 / 3.0, 1.0 / 3.0) if tri else (0.0, 0.0)
            for _ in range(12):
                N, dN = _shape(n, xi, eta)
                J = dN.T @ xyz                       # (2, 3): the two tangents
                step = np.linalg.lstsq(J @ J.T, J @ (p - N @ xyz), rcond=None)[0]
                xi, eta = xi + float(step[0]), eta + float(step[1])
                if tri:                              # back into the reference triangle
                    xi, eta = max(xi, 0.0), max(eta, 0.0)
                    if xi + eta > 1.0:
                        xi, eta = xi / (xi + eta), eta / (xi + eta)
                else:
                    xi, eta = min(max(xi, -1.0), 1.0), min(max(eta, -1.0), 1.0)
                if float(np.abs(step).max()) < 1e-12:
                    break
            N, _ = _shape(n, xi, eta)
            dist = float(np.linalg.norm(N @ xyz - p))
            if dist < out_d[i]:
                out_d[i], out_u[i] = dist, N @ faces_u[j]
    return out_u, out_d


def find_ccx() -> str | None:
    for name in (os.environ.get("CCX", ""), "ccx", "ccx_2.21", "ccx_2.22", "ccx_2.20"):
        if name and shutil.which(name):
            return shutil.which(name)
    return None


# ---------------------------------------------------------------------------------------------------------------
# face shape functions (face node order: corners in FACES order, then mid-side nodes in FACE_MIDS order)

def _tri_rule() -> tuple[np.ndarray, np.ndarray]:
    # 6-point degree-4 rule on the reference triangle (area 1/2)
    a, b = 0.445948490915965, 0.091576213509771
    wa, wb = 0.223381589678011 / 2, 0.109951743655322 / 2
    pts = np.array([[a, a], [1 - 2 * a, a], [a, 1 - 2 * a], [b, b], [1 - 2 * b, b], [b, 1 - 2 * b]])
    return pts, np.array([wa] * 3 + [wb] * 3)


def _quad_rule() -> tuple[np.ndarray, np.ndarray]:
    g, w = np.polynomial.legendre.leggauss(3)
    pts = np.array([[x, y] for x in g for y in g])
    return pts, np.array([wx * wy for wx in w for wy in w])


def _shape(n: int, xi: float, eta: float) -> tuple[np.ndarray, np.ndarray]:
    """N (n,) and dN/d(xi,eta) (n,2) for tri3 / tri6 / quad4 / quad8 faces."""
    if n in (3, 6):
        L = np.array([1 - xi - eta, xi, eta])
        dL = np.array([[-1, -1], [1, 0], [0, 1]], dtype=float)
        if n == 3:
            return L, dL
        N = [L[i] * (2 * L[i] - 1) for i in range(3)] + [4 * L[a] * L[b] for a, b in ((0, 1), (1, 2), (2, 0))]
        dN = [(4 * L[i] - 1) * dL[i] for i in range(3)] + [4 * (L[a] * dL[b] + L[b] * dL[a]) for a, b in ((0, 1), (1, 2), (2, 0))]
        return np.array(N), np.array(dN)
    sx = np.array([-1, 1, 1, -1], dtype=float)
    sy = np.array([-1, -1, 1, 1], dtype=float)
    if n == 4:
        N = 0.25 * (1 + sx * xi) * (1 + sy * eta)
        dN = np.column_stack([0.25 * sx * (1 + sy * eta), 0.25 * sy * (1 + sx * xi)])
        return N, dN
    N = list(0.25 * (1 + sx * xi) * (1 + sy * eta) * (sx * xi + sy * eta - 1))
    dN = [np.array([0.25 * sx[i] * (1 + sy[i] * eta) * (2 * sx[i] * xi + sy[i] * eta),
                    0.25 * sy[i] * (1 + sx[i] * xi) * (sx[i] * xi + 2 * sy[i] * eta)]) for i in range(4)]
    # mid-side nodes on edges 0-1 (eta=-1), 1-2 (xi=1), 2-3 (eta=1), 3-0 (xi=-1)
    N += [0.5 * (1 - xi ** 2) * (1 - eta), 0.5 * (1 + xi) * (1 - eta ** 2), 0.5 * (1 - xi ** 2) * (1 + eta), 0.5 * (1 - xi) * (1 - eta ** 2)]
    dN += [np.array([-xi * (1 - eta), -0.5 * (1 - xi ** 2)]), np.array([0.5 * (1 - eta ** 2), -eta * (1 + xi)]),
           np.array([-xi * (1 + eta), 0.5 * (1 - xi ** 2)]), np.array([-0.5 * (1 - eta ** 2), -eta * (1 - xi)])]
    return np.array(N), np.array(dN)


def face_weights(xyz: np.ndarray) -> np.ndarray:
    """Integral of each face shape function over the (possibly curved) face with nodes xyz (n,3)."""
    n = len(xyz)
    pts, w = _tri_rule() if n in (3, 6) else _quad_rule()
    out = np.zeros(n)
    for (xi, eta), wk in zip(pts, w):
        N, dN = _shape(n, xi, eta)
        J = dN.T @ xyz  # (2,3)
        out += wk * N * np.linalg.norm(np.cross(J[0], J[1]))
    return out


# ---------------------------------------------------------------------------------------------------------------
# selections

def free_faces(d: Deck, t: E.ElementTable) -> list[tuple[int, int, np.ndarray]]:
    """[(element id, face number, face node indices incl. mid-side)] for faces used by exactly one solid element."""
    keys, fe, fk = E.face_keys(d, t)
    if not len(keys):
        return []
    _, inv, cnt = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    free = cnt[inv.ravel()] == 1
    lookup = d.element_lookup()
    out = []
    for eid, k in zip(fe[free].tolist(), fk[free].tolist()):
        out.append((eid, k, face_nodes(d, t, lookup, eid, k)))
    return out


def face_nodes(d: Deck, t: E.ElementTable, lookup: dict, eid: int, k: int) -> np.ndarray:
    bi, row = lookup[eid]
    f, n, nc, dim = ELEMENTS[d.blocks[bi].type]
    idx = t.full[bi][row]
    if dim == 2:
        # a shell (PR-D4 mixed decks): S1 / S2 are its two sides (every node), S3 onwards its edges (two ends, then the
        # mid node of a quadratic edge)
        if k <= 2:
            return np.asarray(idx, dtype=np.int64)
        a, b = EDGES[f][k - 3]
        nodes = [idx[a], idx[b]] + ([idx[nc + k - 3]] if n > nc else [])
        return np.asarray(nodes, dtype=np.int64)
    nodes = [idx[i] for i in FACES[f][k - 1]]
    if (f, n) in FACE_MIDS:
        nodes += [idx[i] for i in FACE_MIDS[(f, n)][k - 1]]
    return np.asarray(nodes, dtype=np.int64)


def select_faces(d: Deck, t: E.ElementTable, sel: dict[str, Any], cache: dict) -> list[np.ndarray]:
    lookup = d.element_lookup()
    if "surface" in sel:
        s = d.surfaces.get(str(sel["surface"]).upper())
        if not s:
            raise ValueError(f"surface {sel['surface']} is not in the deck")
        return [face_nodes(d, t, lookup, e, k) for e, k in s["faces"] if e in lookup]
    plane = sel.get("plane") or ({"point": sel["locator"]["point"], "normal": sel["locator"]["normal"]} if "locator" in sel else None)
    if not plane:
        raise ValueError(f"unknown selector {sel}")
    p0 = np.asarray(plane["point"], dtype=float)
    nrm = np.asarray(plane["normal"], dtype=float)
    nrm = nrm / np.linalg.norm(nrm)
    span = float(np.linalg.norm(d.coords.max(axis=0) - d.coords.min(axis=0)))
    tol = float(plane.get("tol", 1e-6 * span))
    if "free" not in cache:
        cache["free"] = free_faces(d, t)
    allowed = set(d.elsets[sel["elset"].upper()].tolist()) if sel.get("elset") else None
    out = []
    for eid, _, nodes in cache["free"]:
        if allowed is not None and eid not in allowed:
            continue
        if np.all(np.abs((d.coords[nodes] - p0) @ nrm) <= tol):
            out.append(nodes)
    return out


# ---------------------------------------------------------------------------------------------------------------
# result files

def parse_dat(path: Path) -> dict[str, Any]:
    """Blocks of a CalculiX .dat file: {"displacements": {set: {nid: [ux,uy,uz]}}, "total force": {set: [fx,fy,fz]}}."""
    out: dict[str, Any] = {"displacements": {}, "forces": {}, "total force": {}}
    lines = path.read_text(errors="replace").splitlines()
    i = 0
    hdr = re.compile(r"^\s*(displacements|forces|total force)\s*\(.*\)\s*for set\s+(\S+)\s+and time", re.I)
    while i < len(lines):
        m = hdr.match(lines[i])
        if not m:
            i += 1
            continue
        kind, sname = m.group(1).lower(), m.group(2).upper()
        i += 1
        rows = {}
        while i < len(lines) and not hdr.match(lines[i]):
            tok = lines[i].split()
            i += 1
            if not tok:
                if rows:
                    break
                continue
            try:
                vals = [float(x) for x in tok]
            except ValueError:
                break
            if kind == "total force":
                out[kind][sname] = vals[-3:]
                break
            rows[int(vals[0])] = vals[1:4]
        if kind != "total force":
            out[kind][sname] = rows
    return out


def parse_frd(path: Path) -> dict[str, Any]:
    """Nodes, displacements and stresses of a .frd file (the last step): {"ids", "xyz" (n, 3), "u" (n, 3) or None,
    "s" (n, 6: xx, yy, zz, xy, yz, zx) or None}, rows in the order of the node block."""
    nodes: dict[int, list[float]] = {}
    disp: dict[int, list[float]] = {}
    stress: dict[int, list[float]] = {}
    mode = None
    if not path.exists():
        return {"ids": np.zeros(0, dtype=np.int64), "xyz": np.zeros((0, 3)), "u": None, "s": None}
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("    2C"):
            mode = "nodes"
            continue
        if line.startswith(" -4"):
            name = line.split()[1] if len(line.split()) > 1 else ""
            mode = {"DISP": "disp", "STRESS": "stress"}.get(name)
            continue
        if line.startswith(" -3"):
            mode = None
            continue
        if line.startswith(" -1") and mode:
            try:
                nid = int(line[3:13])
                vals = [float(line[13 + 12 * i: 25 + 12 * i]) for i in range((len(line.rstrip()) - 13) // 12)]
            except ValueError:
                continue
            {"nodes": nodes, "disp": disp, "stress": stress}[mode][nid] = vals
    ids = np.array(sorted(nodes), dtype=np.int64)
    out: dict[str, Any] = {"ids": ids, "xyz": np.array([nodes[i][:3] for i in ids.tolist()]).reshape(-1, 3), "u": None, "s": None}
    if disp and all(i in disp for i in ids.tolist()):
        out["u"] = np.array([disp[i][:3] for i in ids.tolist()])
    if stress and all(i in stress and len(stress[i]) >= 6 for i in ids.tolist()):
        out["s"] = np.array([stress[i][:6] for i in ids.tolist()])
    return out


def von_mises(s: np.ndarray) -> np.ndarray:
    sx, sy, sz, sxy, syz, szx = s.T
    return np.sqrt(0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2) + 3.0 * (sxy ** 2 + syz ** 2 + szx ** 2))


FIT_NODES = 16      # a probe or gauge reads the affine least-squares fit through at least this many nearest nodes


def fit_at(X: np.ndarray, V: np.ndarray, point: Any, radius: float = 0.0) -> tuple[np.ndarray, int, float]:
    """(the value at `point` of the affine least-squares fit of the nodal field V through the nodes within `radius`,
    and never fewer than the FIT_NODES nearest; nodes used; distance to the nearest node). A node at the point itself
    is read directly. The fit makes the reading independent of where a mesh happens to put its nodes: the nearest
    node alone is up to half an element away, which on a cantilever is a few percent of the deflection."""
    point = np.asarray(point, dtype=float)
    dist = np.linalg.norm(X - point, axis=1)
    i = int(np.argmin(dist))
    scale = float(np.ptp(X, axis=0).max()) or 1.0
    if dist[i] <= 1e-9 * scale:
        return np.asarray(V[i], dtype=float), 1, float(dist[i])
    near = np.nonzero(dist <= float(radius))[0]
    if len(near) < FIT_NODES:
        near = np.argsort(dist, kind="stable")[:FIT_NODES]
    A = np.hstack([np.ones((len(near), 1)), X[near] - point])
    sol, *_ = np.linalg.lstsq(A, np.asarray(V[near], dtype=float), rcond=None)
    return sol[0], int(len(near)), float(dist[i])


def read_probes(frd: dict[str, Any], probes: list[dict[str, Any]], gauges: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """({probe name: {"u": |u| at the point, "u_vector", "nodes", "distance": to the nearest node}}, {gauge name:
    {"mises": von Mises stress of the stress tensor at the point, "mises_mean": mean von Mises of the nodes used,
    "nodes", "distance"}}). Both read the fit of `fit_at`; a gauge fits the six stress components through the nodes
    within its radius."""
    X = frd["xyz"]
    got_p: dict[str, Any] = {}
    got_g: dict[str, Any] = {}
    if not len(X):
        return got_p, got_g
    for p in probes:
        if frd["u"] is not None:
            u, n, dist = fit_at(X, frd["u"], p["point"], float(p.get("radius", 0.0)))
            got_p[p["name"]] = {"u": float(np.linalg.norm(u)), "u_vector": [float(v) for v in u], "nodes": n, "distance": dist}
    for g in gauges:
        if frd["s"] is not None:
            radius = float(g.get("radius", 0.0))
            s, n, dist = fit_at(X, frd["s"], g["point"], radius)
            d = np.linalg.norm(X - np.asarray(g["point"], dtype=float), axis=1)
            near = np.nonzero(d <= radius)[0] if (d <= radius).sum() >= FIT_NODES else np.argsort(d, kind="stable")[:FIT_NODES]
            got_g[g["name"]] = {"mises": float(von_mises(np.asarray(s)[None, :])[0]), "mises_mean": float(von_mises(frd["s"][near]).mean()),
                                "nodes": n, "distance": dist}
    return got_p, got_g


# ---------------------------------------------------------------------------------------------------------------
# shell decks

SHELL_EDGES = {3: ((0, 1), (1, 2), (2, 0)), 4: ((0, 1), (1, 2), (2, 3), (3, 0))}     # the edge of face label S(k + 3)


def shell_selection(d: Deck, t: E.ElementTable, sel: dict[str, Any], what: str) -> tuple[list[np.ndarray], list[np.ndarray], np.ndarray]:
    """(faces, edges, nodes) of a selector on a shell deck: node-index arrays of shell faces (corners, then mid-side
    nodes), of shell edges (the two ends, then the mid node of a quadratic edge), and all nodes selected."""
    lookup = d.element_lookup()
    faces: list[np.ndarray] = []
    edges: list[np.ndarray] = []
    loose = np.zeros(0, dtype=np.int64)
    if "surface" in sel:
        s = d.surfaces.get(str(sel["surface"]).upper())
        if not s:
            raise ValueError(f"surface {sel['surface']} is not in the deck")
        for e, k in s["faces"]:
            if e not in lookup:
                continue
            bi, row = lookup[e]
            _, n, c, dim = ELEMENTS[d.blocks[bi].type]
            idx = t.full[bi][row]
            if dim != 2:
                continue
            if k in (1, 2):
                faces.append(np.asarray(idx, dtype=np.int64))
            elif 3 <= k <= c + 2:
                a, b = SHELL_EDGES[c][k - 3]
                edges.append(np.asarray([idx[a], idx[b]] + ([idx[c + k - 3]] if n > c else []), dtype=np.int64))
    elif "nset" in sel:
        ids = d.nsets.get(str(sel["nset"]).upper())
        if ids is None:
            raise ValueError(f"node set {sel['nset']} is not in the deck")
        index = d.node_index()
        loose = np.array([index[int(i)] for i in ids.tolist() if int(i) in index], dtype=np.int64)
    else:
        plane = sel.get("plane") or ({"point": sel["locator"]["point"], "normal": sel["locator"]["normal"]} if "locator" in sel else None)
        if not plane:
            raise ValueError(f"unknown selector {sel}")
        p0 = np.asarray(plane["point"], dtype=float)
        nrm = np.asarray(plane["normal"], dtype=float)
        nrm = nrm / np.linalg.norm(nrm)
        span = float(np.linalg.norm(d.coords.max(axis=0) - d.coords.min(axis=0)))
        on = np.abs((d.coords - p0) @ nrm) <= float(plane.get("tol", 1e-6 * span))
        if what == "fixed":
            used = np.unique(np.concatenate([f.ravel() for f in t.full])) if t.full else np.zeros(0, dtype=np.int64)
            loose = used[on[used]]
        else:
            for bi, b in enumerate(d.blocks):
                if ELEMENTS[b.type][3] == 2:
                    faces += [np.asarray(row, dtype=np.int64) for row in t.full[bi][on[t.full[bi]].all(axis=1)]]
    parts = [f for f in faces] + [e for e in edges] + [loose]
    nodes = np.unique(np.concatenate(parts)) if parts else loose
    return faces, edges, nodes


def edge_weights(xyz: np.ndarray) -> np.ndarray:
    """Integral of each shape function along an edge with nodes (end, end[, middle])."""
    if len(xyz) == 2:
        return np.full(2, 0.5 * float(np.linalg.norm(xyz[1] - xyz[0])))
    length = float(np.linalg.norm(xyz[2] - xyz[0]) + np.linalg.norm(xyz[1] - xyz[2]))
    return np.array([length / 6.0, length / 6.0, 4.0 * length / 6.0])


def parse_frd_disp(path: Path) -> dict[int, list[float]]:
    disp: dict[int, list[float]] = {}
    if not path.exists():
        return disp
    in_disp = False
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith(" -4") and "DISP" in line:
            in_disp = True
            continue
        if in_disp and line.startswith(" -3"):
            break
        if in_disp and line.startswith(" -1"):
            try:
                disp[int(line[3:13])] = [float(line[13:25]), float(line[25:37]), float(line[37:49])]
            except ValueError:
                pass
    return disp


def cantilever_deflection(a: dict[str, Any], mat: dict[str, float], P: float) -> dict[str, float]:
    """Tip deflection of a clamped rectangular cantilever under an end shear load P: Euler-Bernoulli bending
    PL^3/3EI plus the Timoshenko shear term PL/(k G A) with Cowper's k = 10(1+nu)/(12+11nu)."""
    L, b, h = float(a["length"]), float(a["width"]), float(a["height"])  # h along the load direction
    Em, nu = mat["E"], mat["nu"]
    I = b * h ** 3 / 12.0
    G = Em / (2 * (1 + nu))
    k = 10 * (1 + nu) / (12 + 11 * nu)
    bend = P * L ** 3 / (3 * Em * I)
    shear = P * L / (k * G * b * h)
    return {"bending": bend, "shear": shear, "total": bend + shear}


def run(args: dict[str, Any]) -> Report:
    r = Report("ccx_check")
    ccx = find_ccx()
    if not ccx:
        r.skip("ccx_available", "CalculiX (ccx) is not installed; solver checks skipped")
        return r
    src = Path(args["inp"])
    d = parse(src)
    t = E.build(d)
    solid_types = [b.type for b in d.blocks if ELEMENTS[b.type][3] == 3]
    shell_types = [b.type for b in d.blocks if ELEMENTS[b.type][3] == 2]
    sections = shell_sections(d)
    shell_deck = bool(shell_types) and not solid_types and len(shell_types) == len(d.blocks)
    # PR-D4: shells beside solids in one deck (solid elements get the oracle's section, the shells their own)
    mixed = bool(shell_types) and bool(solid_types) and len(shell_types) + len(solid_types) == len(d.blocks)
    shell_ids = np.concatenate([b.ids for b in d.blocks if ELEMENTS[b.type][3] == 2]) if shell_types else np.zeros(0, dtype=np.int64)
    if shell_deck or mixed:
        covered = np.unique(np.concatenate([d.elsets.get(s["elset"], np.zeros(0, dtype=np.int64)) for s in sections])) if sections else np.zeros(0)
        if not r.check("shell_sections", len(np.intersect1d(covered, shell_ids)) == len(shell_ids) and all(s["material"] for s in sections),
                       "every shell element in a section that names a material",
                       {"sections": len(sections), "elements_in_sections": int(len(covered)), "elements": int(len(shell_ids))}):
            return r
    elif not solid_types or len(solid_types) != len(d.blocks):
        r.check("solid_deck", False, "solid elements, shell elements, or the two side by side", sorted({b.type for b in d.blocks}),
                "ccx_check supports solid, shell and mixed meshes of these element types only")
        return r
    mat = {**STEEL, **(args.get("material") or {})}
    expect = args.get("expect") or {}
    cache: dict = {}
    load = args.get("load") or {}
    force = np.asarray(load.get("force", [0, 0, 0]), dtype=float)
    weights: dict[int, float] = {}
    area = 0.0
    if shell_deck:
        _, _, fixed_nodes = shell_selection(d, t, args["fixed"], "fixed")
        if not r.check("fixed_selection", len(fixed_nodes) > 0, "> 0 nodes", int(len(fixed_nodes))):
            return r
        load_faces, load_edges, _ = shell_selection(d, t, load["on"], "load") if load.get("on") else ([], [], None)
        if not r.check("load_selection", len(load_faces) + len(load_edges) > 0, "> 0 shell faces or edges", len(load_faces) + len(load_edges)):
            return r
        # a uniform traction over the faces (force per area), or a uniform line load along the edges when the
        # selection has no faces (force per length)
        for nodes in (load_faces or load_edges):
            w = face_weights(d.coords[nodes]) if load_faces else edge_weights(d.coords[nodes])
            area += float(w.sum())
            for nidx, wi in zip(nodes.tolist(), w.tolist()):
                weights[nidx] = weights.get(nidx, 0.0) + wi
    else:
        fixed_faces = select_faces(d, t, args["fixed"], cache)
        if not r.check("fixed_selection", len(fixed_faces) > 0, "> 0 faces", len(fixed_faces)):
            return r
        fixed_nodes = np.unique(np.concatenate(fixed_faces))
        load_faces = select_faces(d, t, load["on"], cache) if load.get("on") else []
        if not r.check("load_selection", len(load_faces) > 0, "> 0 faces", len(load_faces)):
            return r
        # consistent nodal forces of a uniform traction F / A
        for nodes in load_faces:
            w = face_weights(d.coords[nodes])
            area += float(w.sum())
            for nidx, wi in zip(nodes.tolist(), w.tolist()):
                weights[nidx] = weights.get(nidx, 0.0) + wi
    traction = force / area
    load_nodes = np.array(sorted(weights), dtype=np.int64)

    work = Path(args["workdir"]) if args.get("workdir") else Path(tempfile.mkdtemp(prefix="ccx-oracle-"))
    work.mkdir(parents=True, exist_ok=True)
    nid = d.node_ids

    def nset(name: str, idx: np.ndarray) -> str:
        ids = nid[idx]
        rows = [", ".join(str(int(v)) for v in ids[i:i + 16]) for i in range(0, len(ids), 16)]
        return f"*NSET, NSET={name}\n" + "\n".join(rows) + "\n"

    tie_sets = []
    master_faces: dict[int, list[np.ndarray]] = {}     # tie -> the node indices of every face of its master surface
    lookup = d.element_lookup()
    extra = []
    for k, tie in enumerate(d.ties):
        for role in ("slave", "master"):
            s = d.surfaces.get(tie[role])
            if s:
                faces = [face_nodes(d, t, lookup, e, f) for e, f in s["faces"] if e in lookup]
                nodes = np.unique(np.concatenate(faces))
                extra.append(nset(f"ORACLE_T{k}{role[0].upper()}", nodes))
                tie_sets.append((k, role, nodes))
                if role == "master":
                    master_faces[k] = faces
    solid_ids = (np.setdiff1d(t.ids, shell_ids) if mixed else t.ids) if not shell_deck else np.zeros(0, dtype=np.int64)
    eall = [", ".join(str(int(v)) for v in solid_ids[i:i + 16]) for i in range(0, len(solid_ids), 16)]
    cl = []
    for n in load_nodes.tolist():
        for dof in range(3):
            v = traction[dof] * weights[n]
            if v != 0.0:
                cl.append(f"{int(nid[n])}, {dof + 1}, {v:.12g}")
    solver, solver_rule = solver_for(len(d.node_ids), args.get("solver"))
    deck = src.read_text()
    deck = deck.rstrip() + "\n** ---- appended by tests/agentic/oracles/ccx_check.py ----\n"
    if not shell_deck:
        deck += "*ELSET, ELSET=ORACLE_SOLID\n" + "\n".join(eall) + "\n"
    deck += nset("ORACLE_FIX", fixed_nodes) + nset("ORACLE_LOAD", load_nodes) + "".join(extra)
    probes, gauges = list(args.get("probes") or []), list(args.get("gauges") or [])
    if shell_deck:
        # the sections are the deck's own; the oracle defines the materials they name, and holds all six dofs
        for name in sorted({str(s["material"]) for s in sections}):
            deck += f"*MATERIAL, NAME={name}\n*ELASTIC\n{mat['E']:.12g}, {mat['nu']:.12g}\n*DENSITY\n{mat['density']:.12g}\n"
        deck += "*BOUNDARY\nORACLE_FIX, 1, 6, 0.\n"
    else:
        deck += (f"*MATERIAL, NAME=ORACLE_STEEL\n*ELASTIC\n{mat['E']:.12g}, {mat['nu']:.12g}\n*DENSITY\n{mat['density']:.12g}\n"
                 "*SOLID SECTION, ELSET=ORACLE_SOLID, MATERIAL=ORACLE_STEEL\n"
                 "*BOUNDARY\nORACLE_FIX, 1, 3, 0.\n")
        if mixed:
            for name in sorted({str(s["material"]) for s in sections} - {"ORACLE_STEEL"}):
                deck += f"*MATERIAL, NAME={name}\n*ELASTIC\n{mat['E']:.12g}, {mat['nu']:.12g}\n*DENSITY\n{mat['density']:.12g}\n"
            # a held node of a shell holds its rotations too
            on_shell = np.intersect1d(fixed_nodes, np.unique(np.concatenate([t.full[bi].ravel() for bi, b in enumerate(d.blocks)
                                                                            if ELEMENTS[b.type][3] == 2])))
            if len(on_shell):
                deck += nset("ORACLE_FIX_ROT", on_shell) + "*BOUNDARY\nORACLE_FIX_ROT, 4, 6, 0.\n"
    deck += ("*STEP\n*STATIC" + (f", SOLVER={solver}" if solver else "") + "\n*CLOAD\n" + "\n".join(cl) + "\n"
             "*NODE PRINT, NSET=ORACLE_LOAD\nU\n*NODE PRINT, NSET=ORACLE_FIX, TOTALS=ONLY\nRF\n")
    deck += "".join(f"*NODE PRINT, NSET=ORACLE_T{k}{role[0].upper()}\nU\n" for k, role, _ in tie_sets)
    # a shell is read as the solid CalculiX expands it into, so that points on the solid's surface are result nodes
    out3d = ", OUTPUT=3D" if shell_deck or mixed else ""
    deck += f"*NODE FILE{out3d}\nU\n" + (f"*EL FILE{out3d}\nS\n" if gauges else "") + "*END STEP\n"
    (work / "job.inp").write_text(deck)
    timeout = float(args.get("timeout_s", 300))
    env = {**os.environ, "OMP_NUM_THREADS": str(args.get("threads", 2)), "CCX_NPROC_EQUATION_SOLVER": str(args.get("threads", 2))}
    try:
        p = subprocess.run([ccx, "-i", "job"], cwd=work, capture_output=True, text=True, timeout=timeout, env=env)
        log = p.stdout + p.stderr
        rc = p.returncode
    except subprocess.TimeoutExpired:
        r.check("ccx_finished", False, f"<= {timeout} s", "timeout")
        r.extra["workdir"] = str(work)
        r.extra["solver"] = str(solver or "default")
        r.extra["solver_rule"] = solver_rule
        return r
    (work / "ccx.log").write_text(log)
    errors = [ln.strip() for ln in log.splitlines() if "*ERROR" in ln]
    dat = work / "job.dat"
    ok = r.check("solver_accepted", rc == 0 and not errors and dat.exists(), "exit 0, no *ERROR", {"exit": rc, "errors": errors[:10]},
                 log[-1500:] if (rc or errors) else "")
    r.extra["workdir"] = str(work)
    r.extra["solver"] = str(solver or "default")
    r.extra["solver_rule"] = solver_rule
    r.extra["nodes"] = int(len(d.node_ids))
    r.extra["applied_force"] = force.tolist()
    r.extra["load_area"] = area
    if not ok:
        return r
    res = parse_dat(dat)
    rf = res["total force"].get("ORACLE_FIX")
    fnorm = float(np.linalg.norm(force))
    if rf is None:
        r.check("reaction_balance", False, "total RF of ORACLE_FIX in .dat", None)
    else:
        resid = float(np.linalg.norm(np.asarray(rf) + force))
        r.check("reaction_balance", resid <= float(expect.get("balance_rel", 1e-3)) * max(fnorm, 1e-30),
                (-force).tolist(), rf, f"|RF + F| / |F| = {resid / max(fnorm, 1e-30):.3g}")
    if shell_deck:
        r.extra["shell"] = {"sections": len(sections), "types": sorted(set(shell_types)), "load": "faces" if load_faces else "edges"}
    elif mixed:
        r.extra["shell"] = {"sections": len(sections), "types": sorted(set(shell_types)), "mixed": True, "solid_types": sorted(set(solid_types))}
    if probes or gauges:
        frd = parse_frd(work / "job.frd")
        got_p, got_g = read_probes(frd, probes, gauges)
        r.extra["probes"], r.extra["gauges"] = got_p, got_g
        r.check("probes_read", len(got_p) == len(probes) and len(got_g) == len(gauges), f"{len(probes)} probes, {len(gauges)} gauges",
                f"{len(got_p)} probes, {len(got_g)} gauges")
        ref = args.get("reference") or {}
        rel_ref = float(ref.get("rel", 0.02))
        for name, want in (ref.get("probes") or {}).items():
            r.close(rel_ref, float(want), (got_p.get(name) or {}).get("u"), f"probe[{name}]", "displacement against the reference")
        for name, want in (ref.get("gauges") or {}).items():
            r.close(rel_ref, float(want), (got_g.get(name) or {}).get("mises"), f"gauge[{name}]", "von Mises stress against the reference")
    U = parse_frd_disp(work / "job.frd")
    if U:
        umax = float(max(np.linalg.norm(v) for v in U.values()))
        finite = all(np.isfinite(v).all() for v in U.values())
        r.check("displacements_finite", finite, True, finite)
        r.extra["max_displacement"] = umax
        if "max_displacement" in expect:
            r.check("max_displacement", umax <= float(expect["max_displacement"]), f"<= {expect['max_displacement']}", umax)
    disp = res["displacements"].get("ORACLE_LOAD", {})
    a = args.get("analytic")
    if a and a.get("kind") == "cantilever":
        P = fnorm
        ref = cantilever_deflection(a, mat, P)
        dirv = force / max(fnorm, 1e-30)
        # mean displacement of the loaded face along the load (the analytic value is the beam-axis deflection)
        tip = float(np.mean([np.dot(v, dirv) for v in disp.values()])) if disp else float("nan")
        r.extra["cantilever"] = {**ref, "fe": tip, "ratio": tip / ref["total"] if ref["total"] else None}
        r.close(float(expect.get("tip_rel", 0.05)), ref["total"], tip, "cantilever_tip_deflection",
                f"PL^3/3EI = {ref['bending']:.5g}, shear term {ref['shear']:.5g}")
    # tie continuity: each slave node moves like the point of the master surface it is tied to. The master's
    # displacement there is interpolated on the master face with the face's own shape functions (finding B6-8:
    # comparing with the nearest master node read 0.072 on a tie of two hex meshes whose real jump is 1e-6, because
    # the nearest node of a mesh that does not match is somewhere else)
    rel = float(expect.get("tie_continuity_rel", 0.05))
    index = {int(v): i for i, v in enumerate(d.node_ids)}
    for k, tie in enumerate(d.ties):
        sd = res["displacements"].get(f"ORACLE_T{k}S", {})
        md = res["displacements"].get(f"ORACLE_T{k}M", {})
        faces = [f for f in master_faces.get(k, []) if all(int(d.node_ids[i]) in md for i in f)]
        if not sd or not md or not faces:
            r.check(f"tie[{tie['name']}].continuity", False, "slave and master displacements", None)
            continue
        sid = sorted(sd)
        su = np.array([sd[i] for i in sid])
        um, dist = interpolate_on_faces(d.coords[[index[i] for i in sid]], [d.coords[f] for f in faces],
                                        [np.array([md[int(d.node_ids[i])] for i in f]) for f in faces])
        diffs = np.linalg.norm(su - um, axis=1)
        scale = max(float(np.abs(np.array(list(md.values()))).max()), float(np.abs(su).max()), 1e-30)
        shell_slave = any(ELEMENTS[d.blocks[lookup[e][0]].type][3] == 2 for e, _ in (d.surfaces.get(tie["slave"]) or {}).get("faces", [])[:1]
                          if e in lookup)
        if shell_slave and U:
            # PR-D4: a shell's edge or side tied to a face. Its nodes are the mid-surface's: they carry the shell's
            # rotation through the wall, which the face does not, and where a tie sits at a clamped root both sides
            # move by round-off. The jump is judged against the largest displacement of the model there; a tie
            # that does not hold moves its shell by a share of that (the wrong side of a plate: 0.83 of it)
            scale = max(scale, umax)
        r.check(f"tie[{tie['name']}].continuity", float(np.mean(diffs)) <= rel * scale, f"mean |u_s - u_m| <= {rel} x max|u|",
                float(np.mean(diffs)) / scale, f"max {float(np.max(diffs)) / scale:.3g} x max|u|; master displacement interpolated on the "
                                               f"master face (slave nodes up to {float(dist.max()):.3g} from it)")
        r.extra.setdefault("tie_jump", {})[tie["name"]] = {"mean": float(np.mean(diffs)) / scale, "max": float(np.max(diffs)) / scale,
                                                           "largest_distance": float(dist.max())}
    return r


if __name__ == "__main__":
    cli("ccx_check", run)

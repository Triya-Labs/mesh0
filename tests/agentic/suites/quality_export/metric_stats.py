"""Per-metric quality statistics recomputed from a mesh0 `.msh` export, graded against the MeshSummary.

Lane 2C helper (not an oracle module: it lives with its suite). Run from the repo root:
    python3 tests/agentic/suites/quality_export/metric_stats.py < in.json
Input:  {"msh": "mesh.msh", "inp": "mesh.inp" (fallback when the .msh is unreadable), "summary": {...MeshSummary...} | "summary.json", "rel": 1e-6}
Output: {"status": "pass"|"fail"|"error", "checks": [...], "recomputed": {metric: {min,max,mean,std,tail,counts,below}}}

Metric definitions follow the documented vocabulary the app shows (Ansys element quality, gmsh SICN / gamma, edge
ratio, equivolume skewness, Jacobian ratio, dihedral / corner angles, Abaqus tet shape factor) and are evaluated
here from the exported elements only: gmsh is used as a calculator on the discrete mesh read back from the file
(the service's own code is not imported). Only elements of the mesh's top dimension are graded, as in the app.
"""
from __future__ import annotations

import json
import math
import sys
import traceback
from typing import Any

import numpy as np

FAMILY = {4: "tet", 11: "tet", 5: "hex", 17: "hex", 12: "hex", 6: "wedge", 18: "wedge", 13: "wedge", 7: "pyr", 19: "pyr",
          14: "pyr", 2: "tri", 9: "tri", 3: "quad", 16: "quad", 10: "quad"}
DIM = {"tet": 3, "hex": 3, "wedge": 3, "pyr": 3, "tri": 2, "quad": 2}
CORNERS = {"tet": 4, "hex": 8, "wedge": 6, "pyr": 5, "tri": 3, "quad": 4}
ORDER2 = {11, 17, 12, 18, 13, 19, 14, 9, 16, 10}
EDGES = {
    "tet": [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],
    "hex": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
    "wedge": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
    "pyr": [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)],
    "tri": [(0, 1), (1, 2), (2, 0)],
    "quad": [(0, 1), (1, 2), (2, 3), (3, 0)],
}
FACES = {
    "hex": [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
    "wedge": [(0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)],
    "tri": [(0, 1, 2)],
    "quad": [(0, 1, 2, 3)],
}
TET_DIHEDRAL = [(0, 1, 2, 3), (0, 2, 1, 3), (0, 3, 1, 2), (1, 2, 0, 3), (1, 3, 0, 2), (2, 3, 0, 1)]
# Ansys element quality constants: C * measure / sqrt(sum L^2)^3 (3D) or C * area / sum L^2 (2D)
EQ_CONST = {"tet": 124.70765802, "hex": 41.56921938, "wedge": 62.35382905, "pyr": 96.0, "tri": 6.92820323, "quad": 4.0}
BINS = 20


def _angle(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    nu, nv = np.linalg.norm(u, axis=1), np.linalg.norm(v, axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        c = np.einsum("ij,ij->i", u, v) / (nu * nv)
    return np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))


def angles(fam: str, xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    n = len(xyz)
    if fam == "pyr":
        return np.full(n, np.nan), np.full(n, np.nan)
    a = []
    if fam == "tet":
        for i, j, k, l in TET_DIHEDRAL:
            e = xyz[:, j] - xyz[:, i]
            a.append(_angle(np.cross(e, xyz[:, k] - xyz[:, i]), np.cross(e, xyz[:, l] - xyz[:, i])))
    else:
        for face in FACES[fam]:
            m = len(face)
            for q in range(m):
                p = xyz[:, face[q]]
                a.append(_angle(xyz[:, face[q - 1]] - p, xyz[:, face[(q + 1) % m]] - p))
    A = np.vstack(a)
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            return np.nanmin(A, axis=0), np.nanmax(A, axis=0)


def _load_deck(inp: str) -> None:
    """Fallback source: the .inp deck as a discrete gmsh model (node order converted with the oracles' tables)."""
    import gmsh

    root = str(__import__("pathlib").Path(__file__).resolve().parents[4])
    if root not in sys.path:
        sys.path.insert(0, root)
    from tests.agentic.oracles.common import ELEMENTS, GMSH_TYPE, abaqus_to_gmsh_perm
    from tests.agentic.oracles.inp_parse import parse

    deck = parse(inp)
    gmsh.model.add("deck")
    dims = sorted({ELEMENTS[b.type][3] for b in deck.blocks})
    ents = {d: gmsh.model.addDiscreteEntity(d) for d in dims}
    gmsh.model.mesh.addNodes(dims[-1], ents[dims[-1]], deck.node_ids.tolist(), deck.coords.ravel().tolist())
    for b in deck.blocks:
        f, n, _, d = ELEMENTS[b.type]
        if (f, n) not in GMSH_TYPE:
            continue
        gmsh.model.mesh.addElementsByType(ents[d], GMSH_TYPE[(f, n)], b.ids.tolist(), b.conn[:, abaqus_to_gmsh_perm(f, n)].ravel().tolist())


def recompute(path: str, inp: str | None = None) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    import gmsh

    was = gmsh.isInitialized()
    if not was:
        gmsh.initialize(readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    source = "msh"
    try:
        try:
            gmsh.open(path)
        except Exception as e:  # noqa: BLE001
            if not inp:
                raise
            source = f"inp (the .msh could not be read by gmsh {gmsh.__version__}: {gmsh.logger.getLastError() or e})"
            gmsh.clear()
            _load_deck(inp)
        ntags, ncoord, _ = gmsh.model.mesh.getNodes()
        coords = np.asarray(ncoord).reshape(-1, 3)
        index = {int(t): i for i, t in enumerate(ntags)}
        types, etags, enodes = gmsh.model.mesh.getElements()
        blocks = [(int(t), np.asarray(et, dtype=np.uint64), np.asarray(en, dtype=np.uint64)) for t, et, en in zip(types, etags, enodes) if int(t) in FAMILY]
        top = max((DIM[FAMILY[t]] for t, _, _ in blocks), default=0)
        blocks = [b for b in blocks if DIM[FAMILY[b[0]]] == top]
        order = 2 if any(t in ORDER2 for t, _, _ in blocks) else 1
        out: dict[str, list[np.ndarray]] = {k: [] for k in ("element_quality", "sicn", "gamma", "aspect", "skewness", "jacobian", "min_angle", "max_angle", "shape_factor")}
        used_nodes: set[int] = set()

        def q(tags: np.ndarray, name: str) -> np.ndarray:
            try:
                return np.asarray(gmsh.model.mesh.getElementQualities(tags.tolist(), name), dtype=np.float64)
            except Exception:  # noqa: BLE001
                return np.full(len(tags), np.nan)

        n_el = 0
        min_edge = math.inf
        for t, tags, nodes in blocks:
            fam = FAMILY[t]
            props = gmsh.model.mesh.getElementProperties(t)
            nn = int(props[3])
            conn = nodes.reshape(-1, nn)
            used_nodes.update(int(x) for x in np.unique(conn))
            corners = np.vectorize(lambda v: index[int(v)], otypes=[np.int64])(conn[:, :CORNERS[fam]])
            xyz = coords[corners]
            n_el += len(tags)
            measure = q(tags, "volume")
            L2 = np.zeros(len(tags))
            L = []
            for a, b in EDGES[fam]:
                d = xyz[:, a] - xyz[:, b]
                L2 += np.einsum("ij,ij->i", d, d)
                L.append(np.sqrt(np.einsum("ij,ij->i", d, d)))
            L = np.column_stack(L)
            if L.size:
                min_edge = min(min_edge, float(L.min()))
            c = EQ_CONST[fam]
            with np.errstate(divide="ignore", invalid="ignore"):
                eq = c * np.abs(measure) / L2 if DIM[fam] == 2 else c * np.abs(measure) / np.sqrt(L2) ** 3
            eq = np.clip(np.nan_to_num(eq, nan=0.0), 0.0, 1.0)
            emin, emax = q(tags, "minEdge"), q(tags, "maxEdge")
            with np.errstate(divide="ignore", invalid="ignore"):
                aspect = np.where(emin > 0, emax / emin, np.inf)
            simplex = fam in ("tet", "tri")
            rout = q(tags, "outerRadius") if simplex else None
            with np.errstate(divide="ignore", invalid="ignore"):
                if fam == "tet":
                    skew = np.clip(1.0 - np.abs(measure) / ((8.0 * math.sqrt(3.0) / 27.0) * rout ** 3), 0.0, 1.0)
                elif fam == "tri":
                    skew = np.clip(1.0 - np.abs(measure) / ((3.0 * math.sqrt(3.0) / 4.0) * rout ** 2), 0.0, 1.0)
                else:
                    skew = np.full(len(tags), np.nan)
            gamma = q(tags, "gamma") if simplex else np.full(len(tags), np.nan)
            if simplex and order == 2:
                dmin, dmax = q(tags, "minDetJac"), q(tags, "maxDetJac")
                with np.errstate(divide="ignore", invalid="ignore"):
                    jac = np.where(dmax > 0, dmin / dmax, 0.0)
            elif simplex:
                jac = np.full(len(tags), np.nan)
            else:
                jac = q(tags, "minSJ")
            amin, amax = angles(fam, xyz)
            out["element_quality"].append(eq)
            out["sicn"].append(q(tags, "minSICN"))
            out["gamma"].append(gamma)
            out["aspect"].append(aspect)
            out["skewness"].append(skew)
            out["jacobian"].append(jac)
            out["min_angle"].append(amin)
            out["max_angle"].append(amax)
            out["shape_factor"].append(1.0 - skew if fam == "tet" else np.full(len(tags), np.nan))
        arrays = {k: (np.concatenate(v) if v else np.zeros(0)) for k, v in out.items()}
        info = {"source": source, "elements": n_el, "nodes_used": len(used_nodes), "nodes_in_file": int(len(ntags)), "min_edge": min_edge if math.isfinite(min_edge) else None, "dim": top, "order": order,
                "types": {str(t): int(len(tags)) for t, tags, _ in blocks}}
        return arrays, info
    finally:
        if not was:
            gmsh.finalize()


def close(a: float, b: float, rel: float, absol: float = 1e-9) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if not (math.isfinite(a) and math.isfinite(b)):
        return a == b
    return abs(a - b) <= max(absol, rel * max(abs(a), abs(b)))


def run(args: dict[str, Any]) -> dict[str, Any]:
    summary = args["summary"]
    if isinstance(summary, str):
        summary = json.load(open(summary))
    rel = float(args.get("rel", 1e-6))
    arrays, info = recompute(args["msh"], args.get("inp"))
    # the deck prints coordinates with ~1e-9 relative precision: metrics recomputed from it carry ~1e-8 noise
    absol = 1e-9 if info["source"] == "msh" else 1e-6
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, expected: Any, actual: Any, detail: str = "") -> None:
        checks.append({"name": name, "status": "pass" if ok else "fail", "expected": expected, "actual": actual, "detail": detail})

    check("element_count", info["elements"] == summary["num_elements"], summary["num_elements"], info["elements"], "top-dimension elements in the .msh vs summary.num_elements")
    recomputed: dict[str, Any] = {}
    reported = {m["name"]: m for m in summary.get("quality", [])}
    for name, a in arrays.items():
        finite = a[np.isfinite(a)]
        if finite.size == 0:
            if name in reported:
                check(f"{name}.present", False, "not reported (undefined for these elements)", "reported")
            continue
        m = reported.get(name)
        if m is None:
            check(f"{name}.present", False, "reported", "missing from summary.quality")
            continue
        hib = bool(m["higher_is_better"])
        stats = {"min": float(finite.min()), "max": float(finite.max()), "mean": float(finite.mean()), "std": float(finite.std()),
                 "tail": float(np.percentile(finite, 0.1 if hib else 99.9))}
        lo, hi, thr = float(m["range_min"]), float(m["range_max"]), float(m["threshold"])
        counts, _ = np.histogram(np.clip(finite, lo, hi), bins=len(m["counts"]) or BINS, range=(lo, hi))
        below = int(np.sum(finite < thr)) if hib else int(np.sum(finite > thr))
        stats["counts"] = [int(c) for c in counts]
        stats["below_threshold"] = below
        stats["n"] = int(finite.size)
        recomputed[name] = stats
        bad = {k: {"reported": m.get(k), "recomputed": stats[k]} for k in ("min", "max", "mean", "std", "tail") if not close(m.get(k), stats[k], rel, absol)}
        check(f"{name}.stats", not bad, {k: stats[k] for k in ("min", "max", "mean", "std", "tail")}, {k: m.get(k) for k in ("min", "max", "mean", "std", "tail")},
              f"mismatched: {bad}" if bad else f"rel tol {rel:g}, abs tol {absol:g} (source {info['source'][:3]})")
        # histogram bins: a value sitting exactly on a bin edge may land either side, so allow 0.1 % of elements to move
        moved = int(np.sum(np.abs(np.asarray(m["counts"]) - counts))) // 2
        # values within the source's noise of a bin edge may fall on either side (e.g. exact 90 degree dihedrals
        # recomputed from the deck's printed coordinates)
        edges = np.linspace(lo, hi, len(m["counts"]) + 1)
        near = int(np.sum(np.min(np.abs(finite[:, None] - edges[None, :]), axis=1) <= max(absol, 1e-9) * max(1.0, abs(hi))))
        allowed = max(1, finite.size // 1000) + (near if info["source"] != "msh" else 0)
        check(f"{name}.histogram", sum(m["counts"]) == finite.size and moved <= allowed, stats["counts"], m["counts"],
              f"{moved} element(s) in a different bin (allowed {allowed}, {near} within noise of a bin edge); sum {sum(m['counts'])} vs {finite.size}")
        near_thr = int(np.sum(np.abs(finite - thr) <= max(absol, 1e-9) * max(1.0, abs(thr)))) if info["source"] != "msh" else 0
        check(f"{name}.below_threshold", abs(int(m["below_threshold"]) - below) <= max(0, finite.size // 10000) + near_thr, below, m["below_threshold"], f"threshold {thr:g}")
    status = "pass" if all(c["status"] == "pass" for c in checks) else "fail"
    return {"oracle": "metric_stats", "status": status, "checks": checks, "recomputed": recomputed, "info": info}


def main() -> None:
    try:
        out = run(json.load(sys.stdin))
    except Exception as e:  # noqa: BLE001
        out = {"oracle": "metric_stats", "status": "error", "checks": [], "error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc()}
    sys.stdout.write(json.dumps(out, default=str))


if __name__ == "__main__":
    main()

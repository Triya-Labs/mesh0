"""Exact locator resolution against a live gmsh model (corpus self-test only).

The audit's locator rule (tests/agentic/README.md): a locator names the entity of its dimension closest to its point;
zero or several entities within 1e-3 x the model diagonal is an error. Here distances are exact OpenCASCADE
distances to the trimmed entity (BRepExtrema through occ.getDistance), and bodies use point-in-solid.
The oracles (tests/agentic/oracles/locate.py) and harness (locate.ts) resolve against the topology report instead;
this module only proves that every corpus locator is unambiguous on the real geometry.

CLI (from the repo root):  python3 tests/corpus/locate_exact.py < request.json > tags.json
  request: {"source_path", "healing": {...}, "operations": [...], "locators": {name: locator}}
  The file is loaded with the mesher's own import (mesh0_mesher.worker.geometry_io.load_geometry), so the tags are
  the ones the geometry worker reports.  Answer: {name: [tags]}.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import gmsh

NORMAL_COS = math.cos(math.radians(5.0))


def model_diag() -> float:
    x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
    return math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) or 1.0


def _face_normal(tag: int, xyz: list[float]) -> list[float] | None:
    try:
        uv = gmsh.model.getParametrization(2, tag, xyz)
        n = list(gmsh.model.getNormal(tag, list(uv)))
    except Exception:
        return None
    ln = math.sqrt(sum(c * c for c in n))
    return [c / ln for c in n] if ln > 1e-300 else None


def resolve(loc: dict, diag: float | None = None) -> list[int]:
    """Tags of every entity of loc['dim'] that matches the locator in the current gmsh model."""
    occ = gmsh.model.occ
    diag = diag or model_diag()
    tol = 1e-3 * diag
    dim, pt = int(loc["dim"]), [float(v) for v in loc["point"]]
    ents = [t for _, t in gmsh.model.getEntities(dim)]
    if dim == 3:
        inside = [t for t in ents if gmsh.model.isInside(3, t, pt)]
        if inside:
            return sorted(inside)
    p = occ.addPoint(*pt)
    try:
        hits = []
        for t in ents:
            d = occ.getDistance(0, p, dim, t)
            if d[0] <= tol:
                hits.append((t, [d[4], d[5], d[6]]))
    finally:
        # no synchronize: it would bring back stray entities the mesher removed from the model (not from OCC)
        occ.remove([(0, p)])
    if dim == 2 and loc.get("normal") and len(hits) > 1:
        want = loc["normal"]
        keep = []
        for t, xyz in hits:
            n = _face_normal(t, xyz)
            if n is None or abs(sum(a * b for a, b in zip(n, want))) >= NORMAL_COS:
                keep.append((t, xyz))
        hits = keep
    return sorted(t for t, _ in hits)


def main() -> None:
    req = json.load(sys.stdin)
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "services" / "mesher"))
    from mesh0_mesher.models import HealingSettings
    from mesh0_mesher.worker.geometry_io import init_gmsh, load_geometry

    init_gmsh(threads=1)
    try:
        gmsh.model.add("locate")
        load_geometry(req["source_path"], HealingSettings.model_validate(req.get("healing") or {}), log=lambda *a, **k: None,
                      operations=req.get("operations") or [])
        diag = model_diag()
        out = {name: resolve(loc, diag) for name, loc in req["locators"].items()}
    finally:
        gmsh.finalize()
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()

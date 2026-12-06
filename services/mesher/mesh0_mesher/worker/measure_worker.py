"""Measure job: minimum distance and angle between two entities of the processed geometry.

Usage: python -m mesh0_mesher.worker.measure_worker <job_dir>
job_dir/input.json: {"source_path": str, "filename": str, "healing": HealingSettings, "a": EntityRef, "b": EntityRef,
                     "route": the topology report's "kernel" entry, "prepared_dir": folder of the prepared geometry}
Re-imports the geometry with the same deterministic sequence as the geometry job, so the tags are the topology's.
"""
from __future__ import annotations

import json
import math
import sys
import traceback
from pathlib import Path
from typing import Any

import gmsh

from ..models import HealingSettings
from . import ipc
from .geometry_io import init_gmsh, load_geometry


def _direction(dim: int, tag: int, xyz: list[float]) -> list[float] | None:
    """Unit normal (faces) or tangent (edges) at the point of the entity closest to xyz; None for points and bodies."""
    if dim not in (1, 2):
        return None
    try:
        uv = list(gmsh.model.getParametrization(dim, tag, xyz))
        v = list(gmsh.model.getNormal(tag, uv)) if dim == 2 else list(gmsh.model.getDerivative(1, tag, uv))[:3]
    except Exception:
        return None
    n = math.sqrt(sum(c * c for c in v))
    return [c / n for c in v] if n > 1e-300 else None


def measure(a: dict[str, int], b: dict[str, int]) -> dict[str, Any]:
    """Minimum distance between two entities, and the angle between them where both have a direction: between two
    faces their normals, two edges their tangents (both at the closest points), an edge and a face the edge's angle to
    the face. Directions are undirected, so the angle is reported in [0, 90] degrees."""
    for e in (a, b):
        if (e["dim"], e["tag"]) not in set(gmsh.model.getEntities(e["dim"])):
            raise ValueError(f"No entity of dimension {e['dim']} with tag {e['tag']}")
    dist, x1, y1, z1, x2, y2, z2 = gmsh.model.occ.getDistance(a["dim"], a["tag"], b["dim"], b["tag"])
    pa, pb = [x1, y1, z1], [x2, y2, z2]
    da, db = _direction(a["dim"], a["tag"], pa), _direction(b["dim"], b["tag"], pb)
    angle = None
    if da is not None and db is not None:
        c = min(1.0, abs(sum(p * q for p, q in zip(da, db))))
        angle = math.degrees(math.acos(c))
        if (a["dim"] == 1) != (b["dim"] == 1):  # an edge against a face: its angle to the plane, not to the normal
            angle = 90.0 - angle
    return {"a": a, "b": b, "distance": float(dist), "point_a": pa, "point_b": pb, "angle_deg": angle}


def main(job_dir: str) -> None:
    inp = json.loads(Path(job_dir, "input.json").read_text())
    init_gmsh(threads=1)
    try:
        gmsh.model.add("measure")
        load_geometry(inp["source_path"], HealingSettings.model_validate(inp.get("healing", {})), log=lambda *a, **k: None,
                      operations=inp.get("operations") or [], route=inp.get("route"), prepared_dir=inp.get("prepared_dir"))
        ipc.result(measurement=measure(inp["a"], inp["b"]))
    except Exception as e:
        ipc.error(f"{type(e).__name__}: {e}", traceback=traceback.format_exc())
        sys.exit(2)
    finally:
        try:
            gmsh.finalize()
        except Exception:
            pass


if __name__ == "__main__":
    main(sys.argv[1])

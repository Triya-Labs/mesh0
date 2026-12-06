"""Prepared geometry: the CAD file after the kernel's recipe steps (defeature today), as a BREP file that every job
imports, so the steps run once per geometry and all jobs see the same entity tags.

The geometry job runs the steps with the OCP kernel and writes, into its output folder,

    defeatured.brep   the shape after the steps, in model units (what gmsh imports instead of the source file)
    defeatured.json   {"key", "report": the defeature report with the entity history, "handoff": kernel-to-gmsh summary}

The service publishes both next to the source file. A mesh, estimate or measure job finds them there; when the key
(source bytes, scale, steps, automatic size, kernel version) matches, it imports defeatured.brep directly, without
loading OCP and without repeating the removal. A missing or stale cache is rebuilt by the same deterministic steps.

This module does not import OCP at module level: the kernel is loaded only when the steps have to run.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable

BREP_NAME = "defeatured.brep"
META_NAME = "defeatured.json"
DEFEATURED_FILES = (BREP_NAME, META_NAME)


def defeature_steps(operations: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """The enabled defeature steps of a list of geometry operations, in order."""
    return [o for o in (operations or []) if o.get("kind") == "defeature" and o.get("enabled", True)]


def _step_key(o: dict[str, Any]) -> dict[str, Any]:
    faces = [[(f.get("fingerprint") or {}).get("type", ""), (f.get("fingerprint") or {}).get("size", 0.0),
              list((f.get("fingerprint") or {}).get("centroid") or []), f.get("adjacency", "")] for f in o.get("faces") or []]
    return {"feature": o.get("feature", "faces"), "max_size": o.get("max_size"), "engine": o.get("engine", "auto"),
            "max_volume_change_percent": o.get("max_volume_change_percent", 0.5), "scale": o.get("scale", 1.0), "faces": faces}


def prepared_key(source_path: str, scale: float, steps: list[dict[str, Any]], small_feature_fraction: float) -> str:
    """Identifies the prepared shape: equal keys mean the same source bytes, scale, steps and kernel."""
    from ..geometry_kernel import KERNEL_API, OCP_VERSION

    h = hashlib.sha256()
    with open(source_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    h.update(json.dumps({"scale": scale, "steps": [_step_key(o) for o in steps], "fraction": small_feature_fraction,
                         "api": KERNEL_API, "ocp": OCP_VERSION}, sort_keys=True).encode())
    return h.hexdigest()


def read_cache(cache_dir: str | None, key: str) -> dict[str, Any] | None:
    """{"brep": path, "report", "handoff", "labels"} when cache_dir holds a defeatured shape with this key, else None."""
    if not cache_dir:
        return None
    brep, meta = Path(cache_dir, BREP_NAME), Path(cache_dir, META_NAME)
    try:
        data = json.loads(meta.read_text())
    except (OSError, ValueError):
        return None
    if data.get("key") != key or not brep.is_file() or brep.stat().st_size == 0:
        return None
    return {"brep": str(brep), "report": data.get("report") or {}, "handoff": data.get("handoff"), "labels": data.get("labels")}


def write_meta(cache_dir: str, key: str, report: dict[str, Any], handoff: dict[str, Any] | None,
               labels: list[dict[str, Any]] | None = None) -> None:
    tmp = Path(cache_dir, META_NAME + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"key": key, "report": report, "handoff": handoff, "labels": labels}))
    tmp.replace(Path(cache_dir, META_NAME))


LABEL_RTOL = 1e-6   # as geometry_worker.LABEL_RTOL: a labelled body or face is the history row's entity


def relabel(labels: list[dict[str, Any]], history: dict[str, list[dict[str, Any]]] | None) -> list[dict[str, Any]]:
    """The names and colours the STEP file gives (geometry_io._kernel_labels, measured on the file as read) moved onto
    the defeatured shape: a body or face the steps changed takes the numbers of what it became (the history's new
    fingerprint), a face they removed loses its label, everything else is where it was. Without this the labels would
    be looked for with the volume and area of the original and not be found."""
    import math

    if not history:
        return labels

    def row_of(rows: list[dict[str, Any]], size: float, centroid: list[float], scale: float) -> dict[str, Any] | None:
        for r in rows:
            fp = r["old_fp"]
            if abs(fp["size"] - size) <= LABEL_RTOL * max(abs(size), 1e-300) and math.dist(fp["centroid"], centroid) <= LABEL_RTOL * scale:
                return r
        return None

    out = []
    for lab in labels:
        b = dict(lab)
        span = max(abs(lab["volume"]) ** (1.0 / 3.0), 1e-300)   # a length of the body, for the centre tolerance
        row = row_of(history.get("body") or [], lab["volume"], lab["centroid"], span)
        if row is not None and row.get("new_fp"):
            b["volume"], b["centroid"] = row["new_fp"][0]["size"], list(row["new_fp"][0]["centroid"])
        faces = []
        for lf in lab.get("faces") or []:
            fr = row_of(history.get("face") or [], lf["area"], lf["centroid"], span)
            if fr is None:
                faces.append(lf)
            elif fr["status"] != "removed":
                faces.extend({**lf, "area": n["size"], "centroid": list(n["centroid"])} for n in fr.get("new_fp") or [])
        b["faces"] = faces
        out.append(b)
    return out


def summary(report: dict[str, Any], cached: bool) -> dict[str, Any]:
    """The report as it goes into the topology report: everything but the entity history and the per-feature face
    lists (those stay in defeatured.json)."""
    out = {k: v for k, v in report.items() if k != "history"}
    out["features"] = [{k: v for k, v in f.items() if k != "face_indices"} for f in report.get("features", [])]
    out["history_counts"] = {kind: {"removed": sum(1 for r in rows if r["status"] == "removed"),
                                    "modified": sum(1 for r in rows if r["status"] == "modified")}
                             for kind, rows in (report.get("history") or {}).items()}
    out["cached"] = cached
    return out


def unsupported_report(steps: list[dict[str, Any]], message: str) -> dict[str, Any]:
    """The report when the steps could not run at all (a file the kernel path does not take): every step
    "unsupported" with the reason, nothing removed."""
    return {"steps": [{"id": str(o.get("id", "")), "name": o.get("name", ""), "feature": o.get("feature", "faces"),
                       "status": "unsupported", "message": message, "engine": "", "numbers": {}, "refs": []} for o in steps],
            "features": [], "totals": None, "bodies": [], "engines": [], "valid": True, "changed": False, "cached": False}


def warnings_for(report: dict[str, Any], units: str) -> list[str]:
    """User-facing lines: what was removed with its exact volume change and engine, and what was not."""
    t = report.get("totals") or {}
    out = []
    if not t:
        return [f"Defeature step '{s.get('name') or s['feature']}' was not applied. {s['message']}" for s in report.get("steps", [])]
    n = int(t.get("features_removed", 0))
    engines = {"ocp": f"OpenCASCADE {(report.get('versions') or {}).get('occt', '')}".strip(), "gmsh": "gmsh (occ.defeature)"}
    if n:
        faces = int(t.get("faces_before", 0)) - int(t.get("faces_after", 0))
        by = " and ".join(engines.get(e, e) for e in report.get("engines", []))
        out.append(f"Defeaturing removed {n} feature{'s' if n != 1 else ''} ({faces} fewer face{'s' if faces != 1 else ''}) with {by}: "
                   f"volume {t["volume_before"]:.8g} -> {t["volume_after"]:.8g} {units}^3 ({t['volume_delta_percent']:+.4f} %; the mass "
                   f"changes by the same percentage at uniform density), area {t['area_delta_percent']:+.4f} %, centroid moved "
                   f"{t['centroid_shift']:.3g} {units}.")
    bad = int(t.get("features_failed", 0))
    if bad:
        first = next((f for f in report.get("features", []) if f["status"] == "failed"), None)
        out.append(f"{bad} feature{'s' if bad != 1 else ''} could not be removed and {'were' if bad != 1 else 'was'} left as "
                   f"{'they are' if bad != 1 else 'it is'}" + (f" (first: {first['id']}: {first['reason']})" if first else "") + ".")
    skipped = int(t.get("features_skipped", 0))
    if skipped:
        out.append(f"Defeaturing stopped at its time budget of {report.get('budget_s', 0):g} s: {skipped} "
                   f"feature{'s' if skipped != 1 else ''} were not reached and are still in the geometry.")
    for s in report.get("steps", []):
        if s["status"] in ("not_found", "failed"):
            out.append(f"Defeature step '{s.get('name') or s['feature']}': {s['message']}")
    if report.get("changed") and not report.get("valid", True):
        out.append("After defeaturing a body fails OpenCASCADE's validity check; meshing it may fail.")
    return out


def run(shape: Any, steps: list[dict[str, Any]], scale: float, small_feature_fraction: float,
        progress: Callable[[int, int, str], None] | None = None, budget_s: float | None = None) -> tuple[Any, dict[str, Any]]:
    """Run the defeature steps on a kernel shape (imports OCP). Returns (the prepared shape, the report)."""
    import math

    from ..geometry_kernel import defeature, features, shapes

    box = shapes.bbox(shape)
    auto = features.auto_limit(math.dist(box[:3], box[3:]), small_feature_fraction)
    kwargs = {} if budget_s is None else {"budget_s": budget_s}
    return defeature.defeature(shape, steps, scale=scale, progress=progress, auto_size=auto, **kwargs)

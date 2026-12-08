"""Virtual topology 2.0 in the import pipeline: the `merge_faces` and `collapse_edges` geometry operations.

Both are carried in the project's operations list (the Prep Recipe steps of the same names) and are replayed by every
job that imports the geometry, so geometry, estimate and mesh jobs see the same entities and tags. They run once,
right after healing and before any split:

1. the healed gmsh model is written as BREP and read by the OCP kernel,
2. geometry_kernel.virtual_topology.collapse takes the strip faces and short edges under the limits out of the
   topology (no surface changes; see that module),
3. the result replaces the gmsh model through the verified hand-off, with no ShapeFix pass after it (gmsh's healing
   would put the collapsed edges back).

When nothing is under the limits the gmsh model is left exactly as it was. Every outcome is reported: one status per
operation (applied / partly_applied / not_found / failed), the kernel's report in notes["virtual_topology"] and a
warning line with the counts, the largest deviation and the engine. Nothing is skipped silently.

`suggest` is the cheap half used by the topology report: it lists the candidates from numbers gmsh already measured,
without the kernel, so the default import path does not change.
"""
from __future__ import annotations

import os
import tempfile
from typing import Any

from . import ipc

VT_KINDS = ("merge_faces", "collapse_edges")
# Automatic limit as a fraction of the bounding-box diagonal: features 10,000 times smaller than the part. On the
# impeller pilot (diagonal 202 mm) that is 20 micron: the six 2 micron strips and two 13 micron faces go; its 31 and
# 67 micron features stay, because collapsing those made gmsh's volume meshing unstable (PR-A5 spike).
AUTO_FRACTION = 1e-4
MIN_ASPECT = 4.0   # as geometry_kernel.virtual_topology.MIN_ASPECT (kept apart: this module must not import OCP)


def auto_limit(diag: float) -> float:
    return AUTO_FRACTION * diag


def suggest(faces: list[dict[str, Any]], edges: list[dict[str, Any]], diag: float) -> dict[str, Any] | None:
    """Strip faces and short edges under the automatic limit, from the topology report's own numbers (no kernel).
    None when there are none. {"limit", "strip_faces": [{"tag", "width", "length", "into"}], "short_edges":
    [{"tag", "length"}]}: `width` is 2 area / perimeter (the kernel measures the real width when the operation runs),
    `into` the faces across the strip's long edges."""
    limit = auto_limit(diag)
    length = {e["tag"]: e["length"] for e in edges}
    faces_of = {e["tag"]: e.get("face_tags", []) for e in edges}
    strips, taken = [], set()
    for f in faces:
        per = sum(length.get(t, 0.0) for t in f["edge_tags"])
        if f["area"] <= 0 or per <= 0:
            continue
        est = 2.0 * f["area"] / per
        if est > limit or per / 2.0 < MIN_ASPECT * est:
            continue
        into = sorted({g for t in f["edge_tags"] if length.get(t, 0.0) > 3.0 * est for g in faces_of.get(t, [])} - {f["tag"]})
        strips.append({"tag": f["tag"], "width": est, "length": per / 2.0, "into": into})
        taken.update(f["edge_tags"])
    short = [{"tag": e["tag"], "length": e["length"]} for e in edges if 0 < e["length"] <= limit and e["tag"] not in taken]
    if not strips and not short:
        return None
    return {"limit": limit, "strip_faces": strips, "short_edges": short}


def _status(op: dict[str, Any], status: str, message: str = "", numbers: dict[str, float] | None = None) -> dict[str, Any]:
    return {"id": op.get("id", ""), "kind": op.get("kind"), "status": status, "body_tag": None, "candidates": [], "pieces": [],
            "message": message, "engine": "ocp" if status in ("applied", "partly_applied", "not_found", "failed") else "",
            "numbers": numbers or {}}


def _limit(ops: list[dict[str, Any]], kind: str, key: str, scale: float) -> float:
    """The largest limit of the enabled operations of one kind, in the units of this import."""
    return max([float(o.get(key) or 0.0) * scale / float(o.get("scale") or 1.0) for o in ops if o.get("kind") == kind],
               default=0.0)


def _where(entry: dict[str, Any]) -> str:
    return "(" + ", ".join(f"{c:.4g}" for c in entry["centroid"]) + ")"


def _brief(entry: dict[str, Any]) -> dict[str, Any]:
    keep = ("kind", "shape", "width", "length", "size", "centroid", "pass", "reason")
    return {k: entry[k] for k in keep if k in entry}


def _bodies() -> list[tuple[int, float, list[float]]]:
    import gmsh

    out = []
    for _, t in gmsh.model.getEntities(3):
        out.append((t, float(gmsh.model.occ.getMass(3, t)), [float(v) for v in gmsh.model.occ.getCenterOfMass(3, t)]))
    return out


def collapse_small_features(ops: list[dict[str, Any]], scale: float, notes: dict[str, Any], log=ipc.log) -> dict[str, dict[str, Any]]:
    """Run the merge_faces / collapse_edges operations of `ops` on the current (healed, synchronized) gmsh model.
    Returns {operation id: status}; fills notes["virtual_topology"] and notes["warnings"]."""
    import gmsh

    from .. import geometry_kernel as gk

    mine = [o for o in ops if o.get("kind") in VT_KINDS]
    out = {o.get("id", ""): _status(o, "disabled") for o in mine if not o.get("enabled", True)}
    live = [o for o in mine if o.get("enabled", True)]
    if not live:
        return out
    max_width = _limit(live, "merge_faces", "max_width", scale)
    max_length = _limit(live, "collapse_edges", "max_length", scale)

    def fail(message: str) -> dict[str, dict[str, Any]]:
        for o in live:
            out[o.get("id", "")] = _status(o, "failed", message)
        notes["warnings"].append(message)
        log(message, "warning")
        return out

    if not gk.ocp_available():
        return fail(f"Strip faces and short edges were not suppressed: this needs the OCP geometry kernel "
                    f"({gk.OCP_DISTRIBUTION}), which is not installed on this server. The geometry is unchanged.")

    from ..geometry_kernel import handoff, shapes
    from ..geometry_kernel import virtual_topology as kernel_vt

    before = _bodies()
    names = {t: gmsh.model.getEntityName(3, t) for t, _, _ in before}
    fd, path = tempfile.mkstemp(suffix=".brep", prefix="mesh0_vt_")
    os.close(fd)
    scaling = gmsh.option.getNumber("Geometry.OCCScaling")
    try:
        gmsh.option.setNumber("Geometry.OCCScaling", 1.0)   # the model is in its final units already
        gmsh.write(path)
        shape = shapes.read_brep(path)
    except Exception as e:  # the export or the read failed: nothing has changed yet
        return fail(f"Strip faces and short edges were not suppressed: the healed geometry could not be passed to the "
                    f"OCP kernel ({type(e).__name__}: {e}). The geometry is unchanged.")
    finally:
        gmsh.option.setNumber("Geometry.OCCScaling", scaling)
        try:
            os.unlink(path)
        except OSError:  # pragma: no cover
            pass
    if shapes.count(shape, "body") != len(before):
        return fail(f"Strip faces and short edges were not suppressed: the kernel read {shapes.count(shape, 'body')} bodies "
                    f"where the model has {len(before)}. The geometry is unchanged.")

    result, report = kernel_vt.collapse(shape, max_width or None, max_length or None)
    strips = [c for c in report["collapsed"] if c["kind"] == "strip_face"]
    edges = [c for c in report["collapsed"] if c["kind"] == "short_edge"]
    skipped_s = [c for c in report["skipped"] if c["kind"] == "strip_face"]
    skipped_e = [c for c in report["skipped"] if c["kind"] == "short_edge"]
    unit = notes.get("units") or "mm"
    summary = {k: report[k] for k in ("engine", "max_width", "max_length", "max_deviation", "counts_before", "counts_after",
                                      "volume_before", "volume_after", "volume_delta_percent", "area_before", "area_after",
                                      "passes", "seconds")}
    summary.update(collapsed=[_brief(c) for c in report["collapsed"]], skipped=[_brief(c) for c in report["skipped"]],
                   strip_faces=len(strips), short_edges=len(edges), applied=bool(report["collapsed"]))

    if report["collapsed"]:
        def restore() -> None:
            gmsh.clear()
            handoff.to_gmsh(shape, verify=("body",))
            gmsh.model.occ.synchronize()

        gmsh.clear()
        try:
            h = handoff.to_gmsh(result)
            gmsh.model.occ.synchronize()
            after = _bodies()
            if [t for t, _, _ in after] != [t for t, _, _ in before]:
                raise handoff.HandoffError("the body tags changed")
            for (t, v0, _), (_, v1, _) in zip(before, after):
                if v0 > 0 and abs(v1 - v0) / v0 * 100.0 > kernel_vt.MAX_VOLUME_CHANGE_PERCENT:
                    raise handoff.HandoffError(f"the volume of body {t} changed from {v0:.9g} to {v1:.9g}")
        except Exception as e:
            restore()
            for t, name in names.items():
                if name:
                    gmsh.model.setEntityName(3, t, name)
            summary.update(applied=False, collapsed=[], strip_faces=0, short_edges=0, error=f"{type(e).__name__}: {e}")
            notes["virtual_topology"] = summary
            return fail(f"Strip faces and short edges were not suppressed: gmsh did not take the collapsed geometry back "
                        f"({e}). The healed geometry is used as it was.")
        for t, name in names.items():
            if name:
                gmsh.model.setEntityName(3, t, name)
        summary["handoff"] = {k: h[k] for k in ("counts", "verified", "max_error", "brep_bytes", "seconds")}
        # the bodies the step changed, with the deviation it states for each (kernel body k is the k-th body of the
        # model: the hand-off was verified body for body). A sweep of such a body works within it (worker/hex_sweep.py)
        summary["bodies"] = [{"tag": int(before[int(k) - 1][0]), "deviation": float(d)}
                             for k, d in sorted((report.get("body_deviation") or {}).items()) if 1 <= int(k) <= len(before)]
    notes["virtual_topology"] = summary

    def outcome(op: dict[str, Any], done: list[dict[str, Any]], skipped: list[dict[str, Any]], what: str, limit: float) -> dict[str, Any]:
        numbers = {"collapsed": float(len(done)), "skipped": float(len(skipped)), "limit": limit,
                   "max_deviation": float(report["max_deviation"]), "volume_delta_percent": float(report["volume_delta_percent"])}
        skip_text = ""
        if skipped:
            first = skipped[0]
            skip_text = (f" {len(skipped)} {'was' if len(skipped) == 1 else 'were'} left as {'it is' if len(skipped) == 1 else 'they are'}"
                         f": the one at {_where(first)} because {first['reason']}"
                         + (f" (and {len(skipped) - 1} more)" if len(skipped) > 1 else "") + ".")
        if not done and not skipped:
            return _status(op, "not_found", f"No {what} under {limit:.4g} {unit} in this geometry.", numbers)
        if not done:
            return _status(op, "failed", f"No {what} could be suppressed." + skip_text, numbers)
        return _status(op, "partly_applied" if skipped else "applied",
                       f"{len(done)} {what}{'s' if len(done) != 1 else ''} suppressed." + skip_text, numbers)

    for o in live:
        if o["kind"] == "merge_faces":
            out[o.get("id", "")] = outcome(o, strips, skipped_s, "strip face", max_width)
        else:
            out[o.get("id", "")] = outcome(o, edges, skipped_e, "short edge", max_length)
    if report["collapsed"]:
        parts = []
        if strips:
            parts.append(f"{len(strips)} strip face{'s' if len(strips) != 1 else ''}")
        if edges:
            parts.append(f"{len(edges)} short edge{'s' if len(edges) != 1 else ''}")
        line = (f"Virtual topology: {' and '.join(parts)} suppressed by the OCP kernel (largest deviation "
                f"{report['max_deviation']:.3g} {unit}; no surface was changed). The mesh leaves the CAD by at most that "
                f"distance, at the collapsed edges only. Kernel volume {report['volume_before']:.9g} -> "
                f"{report['volume_after']:.9g} ({report['volume_delta_percent']:+.4f} %; the collapsed body is closed "
                "within its tolerance, so this figure is not exact).")
        notes["warnings"].append(line)
        log(line)
    for group, what in ((skipped_s, "strip face"), (skipped_e, "short edge")):
        if group:
            line = (f"Virtual topology: {len(group)} {what}{'s' if len(group) != 1 else ''} under the limit "
                    f"{'was' if len(group) == 1 else 'were'} not suppressed (first: at {_where(group[0])}, {group[0]['reason']}).")
            notes["warnings"].append(line)
            log(line, "warning")
    return out

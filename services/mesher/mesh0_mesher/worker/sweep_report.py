"""Sweep classes in the topology report (Wave B PR-B1): every body gets a `sweep` entry, and the report a summary.

The classes come from the OCP kernel (geometry_kernel/sweep.py: one_to_one, stacked, revolve, none plus the reason).
This module carries them into the report in the report's own tags and words:

* gmsh path (the default import): the final model in gmsh, after healing, operations and fragmenting, is written as
  BREP and read by the kernel, so the classes describe the bodies that will be meshed. Each kernel body is found again
  in the report by volume and centre of mass, each face by area and centre, each edge by length and centre; a body
  whose entities cannot be matched keeps its class and says that its faces are not listed.
* instanced path (large assemblies): the prototypes are analysed once and the result is placed per instance.
* mesh files (STL and the like) have no CAD faces: every body says so. So does a server without the kernel.

Nothing here changes the model, and a failure never fails the import: the bodies then say why they were not analysed.
The analyser's verdict is geometric ("this body is a prism"); whether the mesher finds a source mesh that clears the
quality bar is a second verdict, given by the mesh job (WAVE_B_PLAN.md section 3.3). Keep them apart.

This module imports neither gmsh nor OCP at import time.
"""
from __future__ import annotations

import math
import os
import pickle
import tempfile
import time
from typing import Any

MATCH_RTOL = 1e-6        # a kernel entity is the report's entity: size, and centre as a fraction of the model diagonal
BUDGET_S = 30.0          # analysing the bodies of one import (gmsh path); bodies after that say "not analysed"
CLASS_WORDS = {"one_to_one": "one-to-one", "stacked": "stacked", "revolve": "revolve", "none": "not sweepable"}
# reasons a body was not analysed (class "none", analysed False)
NOT_ANALYSED = {
    "mesh_source": "This body comes from a mesh file, which has no CAD faces: sweep classes need STEP, IGES or BREP geometry.",
    "no_kernel": "The OCP geometry kernel is not installed on this server, so sweep classes were not analysed.",
    "handoff_failed": "The geometry could not be passed to the OCP geometry kernel, so sweep classes were not analysed",
    "body_not_found": "The OCP geometry kernel did not find this body again in the exported geometry, so it was not analysed.",
    "budget": "The time budget of the sweep analysis ran out before this body.",
    "error": "The sweep analysis of this body failed",
}


def direction_words(axis: list[float] | None) -> str:
    """"Z" for a coordinate direction, "(0.866, 0.5, 0)" otherwise."""
    if axis is None:
        return ""
    k = max(range(3), key=lambda i: abs(axis[i]))
    if abs(axis[k]) >= 1.0 - 1e-6:
        return "XYZ"[k]
    return "(" + ", ".join(f"{x:.3g}" if abs(x) > 5e-7 else "0" for x in axis) + ")"


def summary_words(report: dict[str, Any]) -> str:
    """One line for the outline and the inspector: "one-to-one along Z", "stacked along X, 4 cap levels",
    "revolve about Z", "revolve about Z, 90 degree turn", "not sweepable", "not analysed"."""
    if not report.get("analysed", True):
        return "not analysed"
    cls = report["class"]
    if cls == "one_to_one":
        return f"one-to-one along {direction_words(report['axis'])}"
    if cls == "stacked":
        return f"stacked along {direction_words(report['axis'])}, {len(report['cap_levels'])} cap levels"
    if cls == "revolve":
        turn = "" if report.get("angle") is None or report["angle"] >= 360.0 - 1e-9 else f", {report['angle']:.4g} degree turn"
        return f"revolve about {direction_words(report['axis'])}{turn}"
    return "not sweepable"


def reason_words(reason: dict[str, Any], texts: dict[str, str]) -> str:
    """The sentence shown for a body that is not sweepable; faces by their report tags."""
    text = texts.get(reason["code"], reason["code"])
    text = text[0].upper() + text[1:]
    parts = []
    if reason.get("face") is not None:
        more = reason.get("count", 1) - 1
        parts.append(f"face {reason['face']}, {reason.get('face_type') or 'surface'}" + (f", and {more} more" if more > 0 else ""))
    elif reason.get("count", 0) > 0:
        parts.append(f"{reason['count']} face{'s' if reason['count'] != 1 else ''}")
    if reason.get("axis") is not None:
        what = "axis" if reason["code"] == "revolve_touches_axis" else "best sweep direction tried"
        parts.append(f"{what}: {direction_words(reason['axis'])}")
    return text + (" (" + "; ".join(parts) + ")" if parts else "") + "."


def not_analysed(code: str, detail: str = "") -> dict[str, Any]:
    text = NOT_ANALYSED[code] + (f" ({detail})." if detail else "")
    return {"class": "none", "analysed": False, "summary": "not analysed", "axis": None, "axis_label": None, "axis_point": None,
            "length": None, "angle": None, "source_faces": [], "target_faces": [], "side_faces": [], "linking_edges": [],
            "cap_levels": [], "sampled_faces": [], "max_deviation": 0.0, "touches_axis": None, "also": [],
            "reason": {"code": code, "text": text, "axis": None, "face": None, "faces": [], "count": 0, "face_type": None},
            "entities_listed": False}


def in_report_tags(report: dict[str, Any], face_tag: Any, edge_tag: Any, texts: dict[str, str]) -> dict[str, Any]:
    """A kernel sweep report (local face and edge numbers) as the `sweep` entry of a body of the topology report.
    face_tag(local) / edge_tag(local) give the report's tag, or None when the entity was not found: the entry then
    keeps class, axis and reason code and lists no faces or edges (entities_listed False)."""
    listed = True

    def faces(local: list[int]) -> list[int]:
        nonlocal listed
        out = [face_tag(j) for j in local]
        if any(t is None for t in out):
            listed = False
            return []
        return sorted(out)

    out = {k: report[k] for k in ("class", "analysed", "axis", "axis_point", "length", "angle", "max_deviation", "touches_axis", "also")}
    out["axis_label"] = None if report["axis"] is None else (direction_words(report["axis"]) if len(direction_words(report["axis"])) == 1 else None)
    out["source_faces"] = faces(report["source_faces"])
    out["target_faces"] = faces(report["target_faces"])
    out["side_faces"] = faces(report["side_faces"])
    out["sampled_faces"] = faces(report["sampled_faces"])
    out["cap_levels"] = [{"position": row["position"], "faces_down": faces(row["faces_down"]), "faces_up": faces(row["faces_up"])}
                         for row in report["cap_levels"]]
    edges = [edge_tag(j) for j in report["linking_edges"]]
    if any(t is None for t in edges):
        listed = False
    out["linking_edges"] = sorted(t for t in edges if t is not None)
    reason = None
    if report.get("reason"):
        r = report["reason"]
        tags = [face_tag(j) for j in r["faces"]]
        if any(t is None for t in tags):
            listed = False
            tags = []
        first = face_tag(r["face"]) if r["face"] is not None else None
        reason = {"code": r["code"], "axis": r["axis"], "face": first, "faces": tags, "count": r["count"], "face_type": r["face_type"]}
        if r.get("axis_point") is not None:
            reason["axis_point"] = r["axis_point"]
        reason["text"] = reason_words(reason, texts)
    out["reason"] = reason
    if not listed:
        for k in ("source_faces", "target_faces", "side_faces", "sampled_faces", "linking_edges"):
            out[k] = []
        out["cap_levels"] = [{"position": row["position"], "faces_down": [], "faces_up": []} for row in report["cap_levels"]]
    out["entities_listed"] = listed
    out["summary"] = summary_words(out)
    return out


def summarize(bodies: list[dict[str, Any]], seconds: float, status: str = "done", **extra: Any) -> dict[str, Any]:
    """The report's `sweep` summary: {"status": "done" | "not_analysed", "classes": {class: bodies}, "analysed",
    "not_analysed", "entities_not_listed", "sweepable", "seconds", "engine", "api"} plus what the caller adds."""
    from ..geometry_kernel import KERNEL_API

    classes = {c: 0 for c in CLASS_WORDS}
    analysed = unlisted = 0
    for b in bodies:
        s = b.get("sweep") or {}
        if s.get("analysed"):
            analysed += 1
            classes[s["class"]] = classes.get(s["class"], 0) + 1
            unlisted += 0 if s.get("entities_listed", True) else 1
    return {"status": status, "classes": classes, "analysed": analysed, "not_analysed": len(bodies) - analysed,
            "entities_not_listed": unlisted, "sweepable": analysed - classes["none"], "seconds": round(seconds, 3),
            "api": KERNEL_API, **extra}


def _all_not_analysed(bodies: list[dict[str, Any]], code: str, detail: str = "") -> None:
    for b in bodies:
        b["sweep"] = not_analysed(code, detail)


class _Finder:
    """Finds a kernel entity among report rows by size and centre."""

    def __init__(self, rows: list[dict[str, Any]], size_key: str, diag: float):
        self.rows = {r["tag"]: r for r in rows}
        self.size_key = size_key
        self.diag = diag

    def same(self, row: dict[str, Any], size: float, centre: list[float]) -> bool:
        c = row.get("centroid") or []
        return (len(c) == 3 and abs(row[self.size_key] - size) <= MATCH_RTOL * max(abs(size), 1e-300)
                and math.dist(c, centre) <= MATCH_RTOL * self.diag)

    def find(self, tags: list[int], guess: int | None, size: float, centre: list[float], taken: set[int]) -> int | None:
        if guess is not None and guess not in taken and guess in self.rows and self.same(self.rows[guess], size, centre):
            return guess
        for t in tags:
            if t not in taken and t in self.rows and self.same(self.rows[t], size, centre):
                return t
        return None


class Helper:
    """A forked child that loads the OCP kernel while the import runs, then analyses the BREP it is sent.

    Start it first thing in the geometry job, before gmsh starts any thread: loading the kernel takes 0.6 to 1 s and
    about 230 MB, which the import then neither waits for nor carries. send() hands it one analyse_brep request,
    result() waits for the answer (None when there is no child or it failed: the caller then analyses in its own
    process), cancel() lets it go unused. The child writes nothing to stdout (the worker's event channel)."""

    def __init__(self) -> None:
        from .. import geometry_kernel as gk
        from ..geometry_kernel import parallel

        self.pid = 0
        self.w = self.r = -1
        self.sent = False
        if not parallel.can_fork() or not gk.ocp_available():
            return
        try:
            r1, w1 = os.pipe()   # request: this process -> child
            r2, w2 = os.pipe()   # result: child -> this process
            pid = os.fork()
        except OSError:
            return
        if pid == 0:
            code = 1
            try:
                os.close(w1)
                os.close(r2)
                from ..geometry_kernel import _ocp  # noqa: F401  (the slow part, while the parent imports the file)

                with os.fdopen(r1, "rb") as fh:
                    data = fh.read()             # until the parent closes its end
                if data:
                    out = pickle.dumps(analyse_brep(**pickle.loads(data)), protocol=pickle.HIGHEST_PROTOCOL)
                    with os.fdopen(w2, "wb") as fh:
                        fh.write(out)
                code = 0
            except BaseException:
                pass
            finally:
                os._exit(code)
        os.close(r1)
        os.close(w2)
        self.pid, self.w, self.r = pid, w1, r2

    def send(self, **request: Any) -> bool:
        if not self.pid or self.sent:
            return False
        try:
            with os.fdopen(self.w, "wb") as fh:
                fh.write(pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL))
        except OSError:
            self.w = -1
            self.cancel()
            return False
        self.w = -1
        self.sent = True
        return True

    def result(self) -> Any:
        if not self.pid or not self.sent:
            self.cancel()
            return None
        with os.fdopen(self.r, "rb") as fh:
            data = fh.read()
        self.r = -1
        _, status = os.waitpid(self.pid, 0)
        self.pid = 0
        if status == 0 and data:
            try:
                return pickle.loads(data)
            except Exception:
                return None
        return None

    def cancel(self) -> None:
        for fd in (self.w, self.r):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self.w = self.r = -1
        if self.pid:
            try:
                os.waitpid(self.pid, 0)   # the child sees the closed request pipe and exits
            except OSError:
                pass
            self.pid = 0


class GmshModelJob:
    """The sweep analysis of the model in gmsh, running beside the rest of the geometry job.

    The constructor writes the model as BREP (gmsh, this process) and hands it to the helper child, which alone
    loads the OCP kernel. finish() gives every body row its `sweep` entry and returns the summary. Without a helper
    (no fork on this system), or when the child fails, the analysis runs in this process at finish()."""

    def __init__(self, rows: dict[str, list[dict[str, Any]]], diag: float, notes: dict[str, Any], log: Any = None,
                 helper: Helper | None = None, budget_s: float = BUDGET_S, sections: bool = False):
        self.bodies = rows["bodies"]
        self.log = log
        self.helper = helper
        self.request: dict[str, Any] | None = None
        self.early: dict[str, Any] | None = None
        t0 = time.monotonic()
        if notes.get("source_kind") != "cad":
            _all_not_analysed(self.bodies, "mesh_source")
            self.early = summarize(self.bodies, 0.0, "not_analysed", reason=NOT_ANALYSED["mesh_source"])
        elif not self.bodies:
            self.early = summarize(self.bodies, 0.0)
        else:
            from .. import geometry_kernel as gk

            if not gk.ocp_available():
                _all_not_analysed(self.bodies, "no_kernel")
                self.early = summarize(self.bodies, 0.0, "not_analysed", reason=NOT_ANALYSED["no_kernel"])
        if self.early is not None:
            if helper is not None:
                helper.cancel()
            return
        import gmsh

        fd, path = tempfile.mkstemp(suffix=".brep", prefix="mesh0_sweep_")
        os.close(fd)
        scaling = gmsh.option.getNumber("Geometry.OCCScaling")
        try:
            gmsh.option.setNumber("Geometry.OCCScaling", 1.0)   # the model is in its final units already
            gmsh.write(path)
        except Exception as e:
            _unlink(path)
            if helper is not None:
                helper.cancel()
            self.early = self._failed(f"{type(e).__name__}: {e}")
            return
        finally:
            gmsh.option.setNumber("Geometry.OCCScaling", scaling)
        # the child gets only what the matching reads
        slim = {"bodies": [{k: b[k] for k in ("tag", "volume", "centroid", "face_tags", "edge_tags")} for b in rows["bodies"]],
                "faces": [{k: f.get(k) for k in ("tag", "area", "centroid")} for f in rows["faces"]],
                "edges": [{k: e.get(k) for k in ("tag", "length", "centroid")} for e in rows["edges"]]}
        self.request = {"path": path, "rows": slim, "diag": diag, "budget_s": budget_s, "export_s": time.monotonic() - t0}
        if sections:   # a hex mesh job: the plane sections the stacked and revolve sweeps start from
            self.request["sections"] = True
        self.in_child = bool(helper is not None and helper.send(**self.request))

    def _failed(self, detail: str) -> dict[str, Any]:
        _all_not_analysed(self.bodies, "handoff_failed", detail)
        if self.log:
            self.log(f"Sweep analysis skipped: {NOT_ANALYSED['handoff_failed']} ({detail}).", "warning")
        return summarize(self.bodies, 0.0, "not_analysed", reason=f"{NOT_ANALYSED['handoff_failed']} ({detail}).")

    def finish(self) -> dict[str, Any]:
        if self.early is not None:
            return self.early
        try:
            got = self.helper.result() if self.in_child else None
            if got is None:
                self.in_child = False
                got = analyse_brep(**self.request)
            entries, summary = got
        except Exception as e:
            return self._failed(f"{type(e).__name__}: {e}")
        finally:
            _unlink(self.request["path"])
        for b in self.bodies:
            b["sweep"] = entries.get(b["tag"]) or not_analysed("body_not_found")
        return {**summarize(self.bodies, summary["seconds"]), **{k: v for k, v in summary.items() if k != "seconds"},
                "in_child_process": self.in_child}


def _unlink(path: str | None) -> None:
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def analyse_brep(path: str, rows: dict[str, list[dict[str, Any]]], diag: float, budget_s: float = BUDGET_S,
                 export_s: float = 0.0, sections: bool = False) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    """Read the BREP export of the model with the kernel, analyse its bodies and put the result in the report's tags:
    ({body tag: sweep entry}, {"seconds", "engine", "read_seconds", "budget_s" when it ran out}). Loads OCP; no gmsh.
    sections (hex mesh jobs): every stacked or revolve body's entry also carries its plane section
    (geometry_kernel/arrangement.py) under "section", in the report's tags, or "section_error" with the reason."""
    t0 = time.monotonic()
    from ..geometry_kernel import _ocp as K
    from ..geometry_kernel import shapes, sweep

    bodies = rows["bodies"]
    shape = shapes.read_brep(path)
    solids = shapes.subshapes(shape, "body")
    t_read = time.monotonic() - t0

    body_finder = _Finder([{**b, "size": b["volume"]} for b in bodies], "size", diag)
    face_finder = _Finder(rows["faces"], "area", diag)
    edge_finder = _Finder(rows["edges"], "length", diag)
    all_tags = [b["tag"] for b in bodies]
    by_tag = {b["tag"]: b for b in bodies}
    taken: set[int] = set()
    entries: dict[int, dict[str, Any]] = {}
    out_of_time = False
    for k, solid in enumerate(solids):
        mp = shapes.mass_properties(solid, 3)
        tag = body_finder.find(all_tags, all_tags[k] if k < len(all_tags) else None, mp["mass"], mp["centroid"], taken)
        if tag is None:
            continue
        taken.add(tag)
        body = by_tag[tag]
        if out_of_time or time.monotonic() - t0 > budget_s:
            out_of_time = True
            entries[tag] = not_analysed("budget")
            continue
        try:
            report = sweep.analyse_body(solid)
            k_faces = shapes.subshapes(solid, "face")
            k_edges = shapes.subshapes(solid, "edge")
            f_tags, e_tags = sorted(body["face_tags"]), sorted(body["edge_tags"])
            f_taken: set[int] = set()
            e_taken: set[int] = set()
            f_map: dict[int, int | None] = {}
            e_map: dict[int, int | None] = {}

            def face_tag(j: int) -> int | None:
                if j not in f_map:
                    m = shapes.mass_properties(k_faces[j - 1], 2)
                    guess = f_tags[j - 1] if len(f_tags) == len(k_faces) else None
                    f_map[j] = face_finder.find(f_tags, guess, m["mass"], m["centroid"], f_taken)
                    if f_map[j] is not None:
                        f_taken.add(f_map[j])
                return f_map[j]

            def edge_tag(j: int) -> int | None:
                if j not in e_map:
                    m = shapes.mass_properties(K.as_edge(k_edges[j - 1]), 1)
                    guess = e_tags[j - 1] if len(e_tags) == len(k_edges) else None
                    e_map[j] = edge_finder.find(e_tags, guess, m["mass"], m["centroid"], e_taken)
                    if e_map[j] is not None:
                        e_taken.add(e_map[j])
                return e_map[j]

            entries[tag] = in_report_tags(report, face_tag, edge_tag, sweep.REASONS)
            if sections and report["class"] in ("stacked", "revolve"):
                from ..geometry_kernel import arrangement

                try:
                    data = (arrangement.stacked if report["class"] == "stacked" else arrangement.meridian)(solid, report)
                    entries[tag]["section"] = arrangement.in_report_tags(data, face_tag, edge_tag)
                except Exception as e:   # the body then keeps tetrahedra, with this reason
                    entries[tag]["section_error"] = str(e) if isinstance(e, arrangement.SectionError) else f"{type(e).__name__}: {e}"
        except Exception as e:   # one body must not cost the others their class
            entries[tag] = not_analysed("error", f"{type(e).__name__}: {e}")
    summary: dict[str, Any] = {"seconds": round(export_s + time.monotonic() - t0, 3), "engine": f"ocp {K.ocp_version()}",
                               "read_seconds": round(t_read, 3), "export_seconds": round(export_s, 3)}
    if out_of_time:
        summary["budget_s"] = budget_s
    return entries, summary


def analyse_prototypes(prep: Any, rows: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Instanced path: analyse every prototype of a prepared assembly once and give every body row its `sweep` entry,
    placed by the instance's transform. Tags are the prototype's local numbers plus the body's offsets, as in
    instanced.topology_rows. Returns the summary."""
    from ..geometry_kernel import _ocp as K
    from ..geometry_kernel import sweep

    t0 = time.monotonic()
    reports: dict[int, Any] = {}
    for p, solid in prep.proto_shapes.items():
        try:
            reports[p] = sweep.analyse_body(solid)
        except Exception as e:
            reports[p] = e
    fo, eo = prep.offsets["face"], prep.offsets["edge"]
    for i, p in enumerate(prep.proto):
        body = rows["bodies"][i]
        report = reports[p]
        if isinstance(report, Exception):
            body["sweep"] = not_analysed("error", f"{type(report).__name__}: {report}")
            continue
        if i != p:
            report = sweep.moved(report, prep.matrix[i])
        f0, e0 = int(fo[i]), int(eo[i])
        body["sweep"] = in_report_tags(report, lambda j, f0=f0: f0 + j, lambda j, e0=e0: e0 + j, sweep.REASONS)
    return summarize(rows["bodies"], time.monotonic() - t0, engine=f"ocp {K.ocp_version()}", prototypes=len(reports))

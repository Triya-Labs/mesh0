"""Wall classes in the topology report (Wave D PR-D1): every body gets a `thin_wall` entry, and the report a summary.

The walls come from the OCP kernel (geometry_kernel/thinwall.py: sheet, mixed or solid, with the wall pairs and their
exact thickness). For a sheet body the kernel also tries the mid-surface (geometry_kernel/midsurface.py), so the entry
says whether a shell can be offered for the body and, when it cannot, the named reason. This module carries both into
the report in the report's own tags and words. It rides on the sweep analysis (worker/sweep_report.py): the same BREP
export of the final gmsh model, the same helper process, the same matching of faces; on the instanced path the
prototypes are analysed once and the result is placed per instance.

Nothing here changes the model, and a failure never fails the import: the bodies then say why they were not analysed.
"Shell offered" is the kernel's verdict that the mid-surface comes out as one stitched shell. Meshing it and writing a
shell deck is PR-D3; until a body is set to "shell" every mesh and every deck is what it was.

Containment (`run_contained`): the kernel work of all bodies runs in a forked child that sends one entry per body
as it finishes, simplest bodies first. A body whose analysis ends that child (OpenCASCADE can stop a process on bad geometry) is named as
such and the rest goes on in a fresh child; a child that overruns the budget is stopped and the bodies it did not
reach say "budget". So neither a crash nor a hang in this analysis costs the import, the sweep classes or the
other bodies.

This module imports neither gmsh nor OCP at import time.
"""
from __future__ import annotations

import os
import pickle
import select
import signal
import struct
import time
from typing import Any

BUDGET_S = 10.0          # wall analysis and mid-surfaces of all bodies of one import; bodies after that say "not analysed"
GENERAL_BUDGET_S = 15.0  # on top of it, the general mid-surface method (PR-D2) on the bodies the 90 degree rule refuses for
#                          their junctions; it has its own allowance so that it never costs another body its wall class.
#                          Bodies after it keep their class and say that the time budget of the mid-surface ran out
GRACE_S = 5.0            # a child that is still inside one body this long after the budget is stopped
MAX_CRASHES = 3          # bodies that may end the helper before the rest is left unanalysed
CLASS_WORDS = {"sheet": "sheet", "mixed": "walls and solid parts", "solid": "solid"}
NOT_ANALYSED = {
    "mesh_source": "This body comes from a mesh file, which has no CAD faces: wall analysis needs STEP, IGES or BREP geometry.",
    "no_kernel": "The OCP geometry kernel is not installed on this server, so walls were not analysed.",
    "handoff_failed": "The geometry could not be passed to the OCP geometry kernel, so walls were not analysed",
    "body_not_found": "The OCP geometry kernel did not find this body again in the exported geometry, so its walls were not analysed.",
    "budget": "The time budget of the wall analysis ran out before this body.",
    "crashed": "The wall analysis of this body stopped its helper process; the body was left out and the analysis went on with the others.",
    "error": "The wall analysis of this body failed",
}


def _g(x: float) -> str:
    return f"{x:.4g}"


def summary_words(entry: dict[str, Any]) -> str:
    """One line for the outline and the inspector: "sheet, wall 1.5", "sheet, walls 4 to 5", "walls and solid parts",
    "solid", "not analysed"."""
    if not entry.get("analysed", True):
        return "not analysed"
    walls = entry.get("walls") or []
    if entry["class"] == "sheet" and walls:
        if len(walls) == 1:
            return f"sheet, wall {_g(walls[0]['thickness'])}"
        return f"sheet, walls {_g(walls[0]['thickness'])} to {_g(walls[-1]['thickness'])}"
    return CLASS_WORDS.get(entry["class"], entry["class"])


def reason_words(reason: dict[str, Any], texts: dict[str, str]) -> str:
    """The sentence shown for a body that is not a sheet, or whose shell is refused; faces by their report tags,
    numbers in model units."""
    text = texts.get(reason["code"], reason["code"])
    text = text[0].upper() + text[1:]
    n = reason.get("numbers") or {}
    parts = []
    if reason["code"] == "thick" and "thickness" in n:
        parts.append(f"wall {_g(n['thickness'])} is {_g(100.0 * n['wall_over_diagonal'])} % of the diagonal; the limit is {_g(100.0 * n['limit'])} %")
    elif reason["code"] == "thick_for_curvature" and "radius" in n:
        parts.append(f"wall {_g(n['thickness'])} at radius {_g(n['radius'])}"
                     + (f"; the limit of a bend is {_g(n['limit'])} x the radius" if n.get("bend") else ""))
    elif reason["code"] == "open_junction" and "x" in n:
        parts.append(f"near ({_g(n['x'])}, {_g(n['y'])}, {_g(n['z'])})")
    elif reason["code"] == "variable_thickness" and "spread" in n:
        parts.append(f"it varies by {_g(100.0 * n['spread'])} %")
    elif reason["code"] == "several_thicknesses" and "thinnest" in n:
        parts.append(f"{_g(n['thinnest'])} to {_g(n['thickest'])}")
    elif reason["code"] == "junction_not_supported" and "angle_degrees" in n:
        parts.append(f"walls at {_g(n['angle_degrees'])} degrees")
    elif reason["code"] == "volume_mismatch" and "mass_delta_percent" in n:
        parts.append(f"{n['mass_delta_percent']:+.3g} %")
    faces = reason.get("faces") or []
    if faces:
        more = reason.get("count", len(faces)) - len(faces)
        parts.append(f"face{'s' if len(faces) != 1 else ''} {', '.join(str(f) for f in faces[:6])}"
                     + (f" and {more + max(len(faces) - 6, 0)} more" if more + max(len(faces) - 6, 0) > 0 else ""))
    if reason.get("detail"):
        parts.append(str(reason["detail"]))
    return text + (" (" + "; ".join(parts) + ")" if parts else "") + "."


def no_shell(code: str, text: str) -> dict[str, Any]:
    return {"offered": False, "status": "not_built", "reason": {"code": code, "text": text, "faces": [], "count": 0, "numbers": {}},
            "method": None, "faces": [], "face_count": 0, "edges": 0, "free_edges": 0, "junction_edges": 0, "area": 0.0, "thickness": None,
            "thickness_table": [], "volume": None, "shell_volume": None, "mass_delta_percent": None, "digest": None}


def not_analysed(code: str, detail: str = "") -> dict[str, Any]:
    text = NOT_ANALYSED[code] + (f" ({detail})." if detail else "")
    return {"class": "solid", "analysed": False, "summary": "not analysed", "thickness": None, "walls": [], "pairs": [],
            "paired_share": None, "wall_volume_share": None, "wall_over_diagonal": None, "edge_faces": [], "unpaired_faces": [],
            "reason": {"code": code, "text": text, "faces": [], "count": 0}, "entities_listed": False, "shell": no_shell(code, text)}


def entry(walls: dict[str, Any], mid: dict[str, Any] | None, face_tag: Any, digest: str | None = None) -> dict[str, Any]:
    """A kernel wall report (and the report of the mid-surface built from it, when one was tried) as the `thin_wall`
    entry of a body of the topology report. face_tag(local) gives the report's tag of a face of the body, or None
    when it was not found: the entry then keeps class, walls and reasons and lists no faces (entities_listed False)."""
    from ..geometry_kernel import midsurface, thinwall

    listed = True

    def tags(local: list[int]) -> list[int]:
        nonlocal listed
        out = [face_tag(j) for j in local]
        if any(t is None for t in out):
            listed = False
            return []
        return sorted(out)

    pairs = []
    for p in walls["pairs"]:
        faces = tags(p["faces"])
        pairs.append({**{k: p[k] for k in ("thickness", "spread", "exact", "surface", "area", "width", "radius", "bend") if k in p}, "faces": faces})
    out = {k: walls[k] for k in ("class", "analysed", "thickness", "walls", "paired_share", "wall_volume_share", "wall_over_diagonal")}
    out["pairs"] = pairs
    out["edge_faces"] = tags(walls["edge_faces"])
    out["unpaired_faces"] = tags(walls["unpaired_faces"])
    reason = None
    if walls.get("reason"):
        r = walls["reason"]
        reason = {"code": r["code"], "faces": tags(r["faces"]), "count": r["count"]}
        reason["text"] = reason_words(reason, thinwall.REASONS)
    out["reason"] = reason
    if mid is None:      # not a sheet: the class is the reason
        code = "no_wall_pair" if walls["class"] == "solid" else "not_a_sheet"
        r = {"code": code, "faces": out["unpaired_faces"][:midsurface.MAX_LISTED], "count": len(walls["unpaired_faces"]), "numbers": {}}
        r["text"] = reason_words(r, midsurface.REASONS)
        shell = {**no_shell(code, r["text"]), "status": "refused", "reason": r}
    else:
        shell = {k: mid[k] for k in ("status", "method", "face_count", "edges", "free_edges", "junction_edges", "area", "thickness",
                                     "thickness_table", "volume", "shell_volume", "mass_delta_percent")}
        shell["offered"] = mid["status"] == "shell"
        # a tapered face carries its thickness field, a tight bend its radius (general method, PR-D2); the points of a
        # field are in the coordinates of the shape that was analysed (the prototype's own on the instanced path)
        shell["faces"] = [{**{k: f[k] for k in ("index", "type", "thickness", "area", "thickness_field", "bend") if k in f},
                           "origin_faces": tags(f["origin_faces"])} for f in mid["faces"]]
        shell["reason"] = None
        if mid.get("reason"):
            r = mid["reason"]
            shell["reason"] = {"code": r["code"], "faces": tags(r["faces"]), "count": r["count"], "numbers": r.get("numbers") or {}}
            if r.get("first"):
                shell["reason"]["first"] = r["first"]
            if r.get("detail"):
                shell["reason"]["detail"] = r["detail"]
            shell["reason"]["text"] = reason_words(shell["reason"], midsurface.REASONS)
        shell["digest"] = digest
    out["shell"] = shell
    out["entities_listed"] = listed
    out["summary"] = summary_words(out)
    return out


def analyse_solid(solid: Any, seconds_left: float) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
    """(wall report, mid-surface report or None for a body that is not a sheet, digest of the mid-surface or None),
    all in the kernel's local numbers, by the rule for walls at 90 degrees alone: a body that rule refuses for its
    junctions says so with "general": "not_tried" in its reason, and analyse_general goes on from there. Loads OCP."""
    from ..geometry_kernel import midsurface, thinwall

    walls = thinwall.analyse_body(solid)
    if walls["class"] != "sheet":
        return walls, None, None
    shape, mid = midsurface.build(solid, walls, budget_s=max(0.5, min(midsurface.BUDGET_S, seconds_left)), general_s=0.0)
    return walls, mid, (midsurface.brep_digest(shape) if shape is not None else None)


def analyse_general(solid: Any, walls: dict[str, Any], first: str, seconds_left: float) -> tuple[dict[str, Any], str | None]:
    """(mid-surface report, digest or None) of the general method (PR-D2) for a body analyse_solid left to it."""
    from ..geometry_kernel import midsurface

    shape, mid = midsurface.build_general(solid, walls, max(0.5, min(midsurface.GENERAL_BUDGET_S, seconds_left)), first=first)
    return mid, (midsurface.brep_digest(shape) if shape is not None else None)


def waiting(mid: dict[str, Any], code: str, seconds: float, detail: str = "") -> dict[str, Any]:
    """The mid-surface report of a body the general method did not finish: refused for the time budget (or `code`),
    with what the rule for walls at 90 degrees said as "first"."""
    r = mid["reason"]
    reason = {"code": code, "faces": list(r["faces"]), "count": r["count"], "numbers": {"seconds": float(seconds)}, "first": r["code"]}
    if detail:
        reason["detail"] = detail
    return {**mid, "reason": reason}


def summarize(bodies: list[dict[str, Any]], status: str = "done", **extra: Any) -> dict[str, Any]:
    """The report's `thin_wall` summary: {"status": "done" | "not_analysed", "classes": {"sheet", "mixed", "solid": body
    counts}, "analysed", "not_analysed", "shell_offered": bodies whose mid-surface came out as one stitched shell,
    "shell_refused": sheet bodies without one, "entities_not_listed", "api"} plus what the caller adds."""
    from ..geometry_kernel import KERNEL_API

    classes = {c: 0 for c in CLASS_WORDS}
    analysed = offered = refused = unlisted = 0
    for b in bodies:
        e = b.get("thin_wall") or {}
        if e.get("analysed"):
            analysed += 1
            classes[e["class"]] = classes.get(e["class"], 0) + 1
            unlisted += 0 if e.get("entities_listed", True) else 1
            if e["shell"]["offered"]:
                offered += 1
            elif e["class"] == "sheet":
                refused += 1
    return {"status": status, "classes": classes, "analysed": analysed, "not_analysed": len(bodies) - analysed, "shell_offered": offered,
            "shell_refused": refused, "entities_not_listed": unlisted, "api": KERNEL_API, **extra}


def none_analysed(bodies: list[dict[str, Any]], code: str, detail: str = "") -> dict[str, Any]:
    """No body was analysed, for one reason: every row says so; returns the summary."""
    for b in bodies:
        b["thin_wall"] = not_analysed(code, detail)
    return summarize(bodies, "not_analysed", reason=NOT_ANALYSED[code] + (f" ({detail})." if detail else ""))


def apply(bodies: list[dict[str, Any]], got: dict[str, Any] | None) -> dict[str, Any]:
    """Give every body row its entry from the result of the analysis ({"entries": {body tag: entry}, "seconds",
    "engine", "budget_s" when it ran out}) and return the summary."""
    if got is None:
        return none_analysed(bodies, "error", "the analysis returned nothing")
    for b in bodies:
        b["thin_wall"] = got["entries"].get(b["tag"]) or not_analysed("body_not_found")
    return summarize(bodies, **{k: v for k, v in got.items() if k != "entries"})


class Clock:
    """Shares BUDGET_S among the bodies of one import, and GENERAL_BUDGET_S among those that need the general
    mid-surface method; the time of that method counts against its own allowance only.

    tell: called with ("general_start", the body's entry should the method not come back) before the general method
    starts on a body and with ("general_end", seconds) after it: the parent of a helper process follows the two clocks
    with it."""

    def __init__(self, budget_s: float = BUDGET_S, general_s: float = GENERAL_BUDGET_S, tell: Any = None):
        self.budget_s = budget_s
        self.general_s = general_s
        self.used = 0.0
        self.general_used = 0.0
        self.ran_out = False
        self.general_ran_out = False
        self.tell = tell or (lambda *a: None)

    def run(self, solid: Any, face_tag: Any) -> dict[str, Any]:
        if self.ran_out or self.used >= self.budget_s:
            self.ran_out = True
            return not_analysed("budget")
        t0 = time.monotonic()
        general = 0.0
        try:
            walls, mid, digest = analyse_solid(solid, self.budget_s - self.used)
            if mid is not None and mid["status"] == "refused" and mid["reason"].get("general") == "not_tried":
                left = self.general_s - self.general_used
                held = entry(walls, waiting(mid, "budget", self.general_s), face_tag, None)
                if left <= 0.0:      # the body does not say "junction not supported": it was not tried
                    self.general_ran_out = True
                    return held
                self.tell("general_start", held)
                t1 = time.monotonic()
                try:
                    mid, digest = analyse_general(solid, walls, mid["reason"]["code"], left)
                finally:
                    general = time.monotonic() - t1
                    self.tell("general_end", general)
                if mid["status"] == "refused" and mid["reason"]["code"] == "budget":
                    self.general_ran_out = True
            return entry(walls, mid, face_tag, digest)
        except Exception as e:   # one body must not cost the others their class
            return not_analysed("error", f"{type(e).__name__}: {e}")
        finally:
            self.general_used += general
            self.used += time.monotonic() - t0 - general

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {"seconds": round(self.used + self.general_used, 3)}
        if self.general_used:
            out["seconds_general"] = round(self.general_used, 3)
        if self.ran_out:
            out["budget_s"] = self.budget_s
        if self.general_ran_out:
            out["general_budget_s"] = self.general_s
        return out


def _child(todo: list[tuple[Any, Any, Any]], budget_s: float, grace_s: float, general_s: float = 0.0) -> tuple[list[dict[str, Any]], str, dict[str, Any]]:
    """The entries of the first bodies of `todo`, computed in a forked child, how the child ended, and {"general":
    seconds the general mid-surface method took in it, "general_ran_out"}.

    Ends: "done" (an entry for every body), "crashed" (it ended before the body after the last entry was done),
    "timeout" (it was still inside that body `grace_s` after the budget, and was stopped); "general_crashed" and
    "general_timeout": the same inside the general method on a body, whose entry is then the last one returned: its
    walls as analysed, its shell refused."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.close(r)
            with os.fdopen(w, "wb") as fh:
                def send(*message: Any) -> None:
                    data = pickle.dumps(message, protocol=pickle.HIGHEST_PROTOCOL)
                    fh.write(struct.pack("<I", len(data)) + data)
                    fh.flush()

                clock = Clock(budget_s, general_s, tell=send)
                for _, solid, face_tag in todo:
                    send("entry", clock.run(solid, face_tag), clock.general_ran_out)
            code = 0
        except BaseException:
            pass
        finally:
            os._exit(code)
    os.close(w)
    start = time.monotonic()
    buf = b""
    at = 0
    got: list[dict[str, Any]] = []
    held: dict[str, Any] | None = None       # the entry of the body the general method is on
    since = 0.0                              # ... and when it started
    general = 0.0
    ran_out = False
    state = ""
    try:
        while True:
            now = time.monotonic()
            running = now - since if held is not None else 0.0
            if now - start - general - running > budget_s + grace_s:
                state = "timeout"
                break
            if held is not None and general + running > general_s + grace_s:
                state = "general_timeout"
                break
            ready, _, _ = select.select([r], [], [], 0.05 if held is not None else 0.25)
            if not ready:
                continue
            chunk = os.read(r, 1 << 16)
            if not chunk:
                break
            buf += chunk
            while len(buf) - at >= 4:
                n = struct.unpack_from("<I", buf, at)[0]
                if len(buf) - at - 4 < n:
                    break
                try:
                    message = pickle.loads(buf[at + 4:at + 4 + n])
                except Exception:
                    message = ("broken",)
                at += 4 + n
                if message[0] == "entry" and len(got) < len(todo):
                    got.append(message[1])
                    ran_out = ran_out or bool(message[2])
                elif message[0] == "general_start":
                    held, since = message[1], time.monotonic()
                elif message[0] == "general_end" and held is not None:
                    general += time.monotonic() - since
                    held = None
    finally:
        os.close(r)
    if state:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    _, status = os.waitpid(pid, 0)
    if held is not None and len(got) < len(todo):
        general += time.monotonic() - since
        if state == "general_timeout":
            got.append(held)
            ran_out = True
        else:        # the child ended inside the general method
            state = "general_crashed"
            shell = held["shell"]
            reason = {**shell["reason"], "code": "error", "numbers": {},
                      "detail": "the general method stopped its helper process on this body; the body stays a solid"}
            from ..geometry_kernel import midsurface

            reason["text"] = reason_words(reason, midsurface.REASONS)
            got.append({**held, "shell": {**shell, "reason": reason}})
    if not state:
        state = "done" if status == 0 and len(got) == len(todo) else "crashed"
    return got, state, {"general": general, "general_ran_out": ran_out}


def run_contained(jobs: list[tuple[Any, Any, Any]], budget_s: float = BUDGET_S, grace_s: float = GRACE_S,
                  general_s: float = GENERAL_BUDGET_S) -> tuple[dict[Any, dict[str, Any]], dict[str, Any]]:
    """The `thin_wall` entry of every job (key, solid, face_tag(local) -> report tag or None), keyed by `key`, and
    {"seconds", "seconds_general" (of them, the general mid-surface method), "budget_s" when the budget ran out,
    "general_budget_s" when that of the general method did, "crashed": bodies that ended a helper process}. The kernel
    work runs in forked children (see the module text); where the platform cannot fork it runs here."""
    from ..geometry_kernel import parallel, shapes

    t0 = time.monotonic()
    entries: dict[Any, dict[str, Any]] = {}
    out: dict[str, Any] = {}
    # bodies with few faces first (ties in the given order): in a large assembly the budget then reaches the many
    # simple bodies, plates and covers among them, before the few free-form ones that take seconds each
    faces = [shapes.count(solid, "face") for _, solid, _ in jobs]
    jobs = [jobs[i] for i in sorted(range(len(jobs)), key=lambda i: (faces[i], i))]
    if not parallel.can_fork():
        clock = Clock(budget_s, general_s)
        for key, solid, face_tag in jobs:
            entries[key] = clock.run(solid, face_tag)
        return entries, clock.summary()
    todo = list(jobs)
    crashed = 0
    ran_out = general_ran_out = False
    general = 0.0
    while todo:
        left = budget_s - (time.monotonic() - t0 - general)      # the general method runs on its own allowance
        if left <= 0 or crashed >= MAX_CRASHES:
            for key, _, _ in todo:
                entries[key] = not_analysed("budget") if left <= 0 else not_analysed("error", "the helper process stopped on several bodies; this one was not tried")
            ran_out = ran_out or left <= 0
            break
        got, state, info = _child(todo, left, grace_s, max(0.0, general_s - general))
        general += info["general"]
        general_ran_out = general_ran_out or info["general_ran_out"]
        for (key, _, _), e in zip(todo, got):
            entries[key] = e
        todo = todo[len(got):]
        if state == "timeout":
            for key, _, _ in todo:
                entries[key] = not_analysed("budget")
            ran_out, todo = True, []
        elif state == "general_timeout":
            general = max(general, general_s)      # nothing is left of it: the bodies after this one are not tried
        elif state == "general_crashed":
            crashed += 1
        elif state == "crashed" and todo:
            entries[todo[0][0]] = not_analysed("crashed")
            crashed += 1
            todo = todo[1:]
    ran_out = ran_out or any(not e.get("analysed") and (e.get("reason") or {}).get("code") == "budget" for e in entries.values())
    out["seconds"] = round(time.monotonic() - t0, 3)
    if general:
        out["seconds_general"] = round(general, 3)
    if ran_out:
        out["budget_s"] = budget_s
    if general_ran_out:
        out["general_budget_s"] = general_s
    if crashed:
        out["crashed"] = crashed
    return entries, out


def analyse_prototypes(prep: Any, rows: dict[str, list[dict[str, Any]]], budget_s: float = BUDGET_S) -> dict[str, Any]:
    """Instanced path: analyse every prototype of a prepared assembly once and give every body row its `thin_wall`
    entry. Tags are the prototype's local numbers plus the body's offsets, as in instanced.topology_rows; nothing in
    an entry depends on where the instance sits. Returns the summary."""
    from ..geometry_kernel import _ocp as K

    # per prototype an entry in the prototype's local face numbers; every instance then shifts it to its own tags
    protos = list(prep.proto_shapes.items())
    local, clock = run_contained([(p, solid, lambda j: j) for p, solid in protos], budget_s)
    fo = prep.offsets["face"]
    for i, p in enumerate(prep.proto):
        rows["bodies"][i]["thin_wall"] = shifted(local[p], int(fo[i])) if p in local else not_analysed("body_not_found")
    return summarize(rows["bodies"], prototypes=len(protos), engine=f"ocp {K.ocp_version()}", **clock)


def shifted(entry: dict[str, Any], offset: int) -> dict[str, Any]:
    """A copy of an entry written in local face numbers (1, 2, ...) in the tags of a body whose faces start after
    `offset`."""
    if not entry.get("analysed"):
        return {**entry, "reason": dict(entry["reason"]), "shell": {**entry["shell"], "reason": dict(entry["shell"]["reason"])}}
    move = lambda faces: [offset + int(j) for j in faces]     # noqa: E731

    def reason(r: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if r is None else {**r, "faces": move(r["faces"])}

    out = {**entry, "pairs": [{**p, "faces": move(p["faces"])} for p in entry["pairs"]], "edge_faces": move(entry["edge_faces"]),
           "unpaired_faces": move(entry["unpaired_faces"]), "reason": reason(entry["reason"])}
    shell = entry["shell"]
    out["shell"] = {**shell, "faces": [{**f, "origin_faces": move(f["origin_faces"])} for f in shell["faces"]], "reason": reason(shell["reason"])}
    # the sentences name faces by tag: written again for this body
    from ..geometry_kernel import midsurface, thinwall

    if out["reason"] is not None:
        out["reason"]["text"] = reason_words(out["reason"], thinwall.REASONS)
    if out["shell"]["reason"] is not None:
        out["shell"]["reason"]["text"] = reason_words(out["shell"]["reason"], midsurface.REASONS)
    return out

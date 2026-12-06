"""Remove recognised features (or picked faces) from a shape and say exactly what changed (KERNEL_API 1). Imports
OCP: worker processes only.

How a run goes:

1. The steps say what to remove: every hole / fillet / chamfer / text feature up to a size (features.py recognises
   them), or exactly the faces a step lists by fingerprint.
2. Each feature is removed on its own with OpenCASCADE's BRepAlgoAPI_Defeaturing, on the body it belongs to. The
   result is only kept when (a) the algorithm reports done, (b) the feature's faces are really gone (it can report
   done and change nothing), (c) the body is still one closed solid whose new faces pass BRepCheck, (d) the volume
   changed by no more than the feature can account for, and (e) the step's total volume change stays inside its
   limit. A feature that fails is rolled back alone (the body is simply left as it was before that feature) and
   reported with the reason; the others are still removed.
3. When OpenCASCADE 8 fails on a feature, gmsh's own `occ.defeature` (OpenCASCADE 7.8) is tried on a copy of the body
   in a scratch gmsh model, under the same checks. The report names the engine that removed each feature.
4. Every body that changed gets a full BRepCheck at the end. If one fails, its features are replayed with the full
   check after each, so the feature that broke it is found and rolled back.

The report states volume before and after, the change in percent (the mass change is the same percentage at uniform
density), the area change and the centroid shift, for the whole model, per body and per feature. It also holds the
history: for every face, edge, vertex and body of the input that did not survive unchanged, whether it was removed
or what it turned into, with fingerprints of both sides, so references made on the old geometry can follow.
"""
from __future__ import annotations

import math
import os
import tempfile
import time
from typing import Any, Callable

from . import _ocp as K
from . import features as feat
from . import shapes, signature

ENGINES = ("auto", "ocp", "gmsh")
# a feature may change the volume by this many times its estimate (features.py) plus a hair of the model volume
VOLUME_BOUND_FACTOR = 4.0
VOLUME_BOUND_FLOOR = 1e-12
# fingerprints of two entities are "the same place": centroid within this fraction of the diagonal, size within 1 %
# (the tolerances of remap.py, which matches the same fingerprints on the service side)
CENTROID_TOL = 1e-3
SIZE_TOL = 0.01
DEFAULT_BUDGET_S = 300.0
_HIST_KINDS = ("body", "face", "edge", "vertex")
_DIM = {"body": 3, "face": 2, "edge": 1, "vertex": 0}


class _Failed(Exception):
    """One feature could not be removed; the message is the reason shown to the user."""


# ---- fingerprints ----
# the topology report names types as gmsh does; the kernel's names differ for these
_GMSH_TYPE = {"BSplineSurface": "BSpline surface", "BezierSurface": "Bezier surface", "SurfaceOfRevolution": "Surface of Revolution",
              "SurfaceOfExtrusion": "Surface of Extrusion", "BSplineCurve": "BSpline", "BezierCurve": "Bezier"}


def fingerprint(kind: str, sub: Any) -> dict[str, Any]:
    """{"type", "centroid", "size", "bbox"} of a body, face, edge or vertex: the fingerprint remap.py compares, with
    the type named as in the topology report."""
    fp = _fingerprint(kind, sub)
    fp["type"] = _GMSH_TYPE.get(fp["type"], fp["type"])
    return fp


def _fingerprint(kind: str, sub: Any) -> dict[str, Any]:
    if kind == "vertex":
        p = K.BRep_Tool.Pnt_s(K.as_vertex(sub))
        xyz = [p.X(), p.Y(), p.Z()]
        return {"type": "Point", "centroid": xyz, "size": 0.0, "bbox": xyz + xyz}
    if kind == "edge":
        t = signature.curve_type(sub)
        if t == "Degenerated":
            p = K.BRep_Tool.Pnt_s(K.as_vertex(shapes.subshapes(sub, "vertex")[0]))
            xyz = [p.X(), p.Y(), p.Z()]
            return {"type": t, "centroid": xyz, "size": 0.0, "bbox": xyz + xyz}
        mp = shapes.mass_properties(sub, 1)
        return {"type": t, "centroid": mp["centroid"], "size": mp["mass"], "bbox": shapes.bbox(sub)}
    if kind == "face":
        mp = shapes.mass_properties(sub, 2)
        return {"type": signature.surface_type(sub), "centroid": mp["centroid"], "size": mp["mass"], "bbox": shapes.bbox(sub)}
    mp = shapes.mass_properties(sub, 3)
    return {"type": "Volume", "centroid": mp["centroid"], "size": mp["mass"], "bbox": shapes.bbox(sub)}


def same_place(a: dict[str, Any], b: dict[str, Any], diag: float, typed: bool = True) -> bool:
    if typed and a.get("type") != b.get("type"):
        return False
    ca, cb = a.get("centroid") or [], b.get("centroid") or []
    if len(ca) != 3 or len(cb) != 3 or math.dist(ca, cb) > CENTROID_TOL * diag:
        return False
    sa, sb = float(a.get("size") or 0.0), float(b.get("size") or 0.0)
    return abs(sa - sb) <= SIZE_TOL * max(abs(sa), abs(sb))


def _scaled(fp: dict[str, Any], dim: int, r: float) -> dict[str, Any]:
    if r == 1.0:
        return fp
    return {**fp, "centroid": [c * r for c in fp.get("centroid") or []], "bbox": [c * r for c in fp.get("bbox") or []],
            "size": float(fp.get("size") or 0.0) * r ** dim}


# ---- engines ----
def _one_solid(result: Any) -> Any:
    solids = shapes.subshapes(result, "body")
    if len(solids) != 1:
        raise _Failed(f"the result is {len(solids)} solids instead of one")
    return solids[0]


def _ocp_remove(solid: Any, faces: list[Any]) -> tuple[Any, Callable[[Any], list[Any] | None]]:
    """BRepAlgoAPI_Defeaturing on one solid. Returns the new solid and its history as a function: successors of a
    sub-shape of the old solid ([] removed, None unchanged)."""
    algo = K.BRepAlgoAPI_Defeaturing()
    algo.SetShape(solid)
    for f in faces:
        algo.AddFaceToRemove(f)
    algo.SetToFillHistory(True)
    algo.SetRunParallel(False)   # one thread: the same input gives the same result in every job
    try:
        algo.Build()
    except Exception as e:
        raise _Failed(f"OpenCASCADE raised {type(e).__name__}") from None
    if not algo.IsDone():
        raise _Failed("OpenCASCADE could not rebuild the neighbouring faces")
    new = _one_solid(algo.Shape())
    hist = algo.History()
    if not all(hist.IsRemoved(f) for f in faces):
        raise _Failed("OpenCASCADE reported success but left the faces in place")

    def successors(sub: Any) -> list[Any] | None:
        if hist.IsRemoved(sub):
            return []
        mod = list(hist.Modified(sub))
        return mod or None

    return new, successors


def _gmsh_remove(solid: Any, faces: list[Any], diag: float) -> tuple[Any, Callable[[Any], list[Any] | None]]:
    """gmsh.model.occ.defeature on a copy of the solid in a scratch gmsh model (gmsh's own OpenCASCADE). The result
    comes back as BREP; its history is rebuilt by geometry, because gmsh returns none."""
    import gmsh

    from . import handoff

    started = not gmsh.isInitialized()
    if started:
        gmsh.initialize()
        gmsh.option.setNumber("General.Terminal", 0)
    previous = gmsh.model.getCurrent()
    index = K.shape_map()
    for f in shapes.subshapes(solid, "face"):
        index.Add(f)
    fd, path = tempfile.mkstemp(suffix=".brep", prefix="mesh0_defeature_")
    os.close(fd)
    gmsh.model.add("mesh0_defeature_scratch")
    try:
        h = handoff.to_gmsh(solid, verify=("body", "face"))
        tags = [h["tags"]["face"][index.FindIndex(f) - 1] for f in faces]
        try:
            out = gmsh.model.occ.defeature(h["tags"]["body"], tags, removeVolume=True)
        except Exception as e:
            raise _Failed(f"gmsh could not remove the faces ({str(e).strip() or type(e).__name__})") from None
        vols = [t for d, t in out if d == 3]
        if len(vols) != 1:
            raise _Failed(f"gmsh returned {len(vols)} solids instead of one")
        gmsh.model.occ.synchronize()
        gmsh.write(path)
        new = _one_solid(shapes.read_brep(path))
    except (handoff.HandoffError, shapes.KernelError) as e:
        raise _Failed(f"the body could not be exchanged with gmsh ({e})") from None
    finally:
        gmsh.model.remove()
        try:
            if previous in gmsh.model.list():
                gmsh.model.setCurrent(previous)
        except Exception:  # pragma: no cover
            pass
        if started:
            gmsh.finalize()
        try:
            os.unlink(path)
        except OSError:  # pragma: no cover
            pass
    # gmsh reports success when it changed nothing: a face that still has its twin in the result was not removed
    left = [fingerprint("face", f) for f in shapes.subshapes(new, "face")]
    for f in faces:
        fp = fingerprint("face", f)
        if any(g["type"] == fp["type"] and math.dist(g["centroid"], fp["centroid"]) <= 1e-7 * diag
               and abs(g["size"] - fp["size"]) <= 1e-7 * max(abs(fp["size"]), 1e-300) + 1e-12 for g in left):
            raise _Failed("gmsh reported success but left the faces in place")
    return new, _geometric_history(solid, new, faces, diag)


def _geometric_history(old: Any, new: Any, removed: list[Any], diag: float) -> Callable[[Any], list[Any] | None]:
    """History between two solids that share no topology objects: an old entity whose twin (same type, size and
    centre to 1e-7) exists in the new solid became that twin; the removed faces and everything that only they owned
    are gone; any other old face became the one new face of the same surface type that contains it."""
    table = K.shape_map()
    succ: dict[int, list[Any]] = {}
    gone = K.shape_map()
    for f in removed:
        gone.Add(f)
    tol_c = 1e-7 * diag
    for kind in ("face", "edge", "vertex"):
        olds = shapes.subshapes(old, kind)
        news = shapes.subshapes(new, kind)
        nfp = [fingerprint(kind, s) for s in news]
        used: set[int] = set()
        left: list[tuple[Any, dict[str, Any]]] = []
        for s in olds:
            i = table.Add(s)
            if gone.Contains(s):
                succ[i] = []
                continue
            fp = fingerprint(kind, s)
            hit = next((j for j, g in enumerate(nfp) if j not in used and g["type"] == fp["type"]
                        and math.dist(g["centroid"], fp["centroid"]) <= tol_c
                        and abs(g["size"] - fp["size"]) <= 1e-7 * max(abs(fp["size"]), 1e-300) + 1e-12), None)
            if hit is not None:
                used.add(hit)
                succ[i] = [news[hit]]
            else:
                left.append((s, fp))
        for s, fp in left:
            i = table.FindIndex(s)
            cands = [j for j, g in enumerate(nfp) if j not in used and g["type"] == fp["type"] and _contains(news[j], s, kind, tol_c)]
            succ[i] = [news[cands[0]]] if len(cands) == 1 else []

    def successors(sub: Any) -> list[Any] | None:
        i = table.FindIndex(sub)
        return succ.get(i) if i else None

    return successors


def _contains(new: Any, old: Any, kind: str, tol: float) -> bool:
    """Whether the old face / edge lies on the new one: its vertices and edge midpoints are within tol of it."""
    if kind == "vertex":
        return False
    pts = [K.BRep_Tool.Pnt_s(K.as_vertex(v)) for v in shapes.subshapes(old, "vertex")]
    for e in (shapes.subshapes(old, "edge") if kind == "face" else [old]):
        if K.BRep_Tool.Degenerated_s(K.as_edge(e)):
            continue
        c = K.BRepAdaptor_Curve(K.as_edge(e))
        pts.append(c.Value(0.5 * (c.FirstParameter() + c.LastParameter())))
    if not pts:
        return False
    for p in pts:
        d = K.BRepExtrema_DistShapeShape(K.BRepBuilderAPI_MakeVertex(p).Vertex(), new)
        if not d.IsDone() or d.Value() > tol:
            return False
    return True


# ---- checks ----
def _closed_and_valid(solid: Any, new_faces: list[Any] | None) -> str | None:
    """None when the solid passes; otherwise what is wrong. new_faces: check only these faces and the shells'
    closure (the quick per-feature check); None: the whole solid (BRepCheck_Analyzer on everything)."""
    if new_faces is None:
        return None if K.BRepCheck_Analyzer(solid).IsValid() else "the body fails OpenCASCADE's validity check (BRepCheck)"
    for sh in shapes.subshapes(solid, "shell"):
        if K.enum_name(K.BRepCheck_Shell(K.as_shell(sh)).Closed(False)) != "BRepCheck_NoError":
            return "the body is no longer closed"
    for f in new_faces:
        if not K.BRepCheck_Analyzer(f).IsValid():
            return "a rebuilt face fails OpenCASCADE's validity check (BRepCheck)"
    return None


class _Tracker:
    """Where every body, face, edge and vertex of the input shape is now."""

    def __init__(self, shape: Any):
        self.orig = {kind: shapes.subshapes(shape, kind) for kind in _HIST_KINDS}
        self.now: dict[str, list[list[Any]]] = {kind: [[s] for s in self.orig[kind]] for kind in _HIST_KINDS}
        self.changed: dict[str, list[bool]] = {kind: [False] * len(self.orig[kind]) for kind in _HIST_KINDS}
        # which original entities belong to which original body (indices from 0), so one body's update is cheap
        self.of_body: list[dict[str, list[int]]] = []
        index = {kind: K.shape_map() for kind in ("face", "edge", "vertex")}
        for kind in index:
            for s in self.orig[kind]:
                index[kind].Add(s)
        for solid in self.orig["body"]:
            self.of_body.append({kind: [index[kind].FindIndex(s) - 1 for s in shapes.subshapes(solid, kind)] for kind in index})

    def snapshot(self, body: int) -> Any:
        return ({kind: {i: list(self.now[kind][i]) for i in self.of_body[body][kind]} for kind in ("face", "edge", "vertex")},
                {kind: {i: self.changed[kind][i] for i in self.of_body[body][kind]} for kind in ("face", "edge", "vertex")},
                list(self.now["body"][body]), self.changed["body"][body])

    def restore(self, body: int, snap: Any) -> None:
        now, changed, solid, flag = snap
        for kind in now:
            for i, v in now[kind].items():
                self.now[kind][i] = v
                self.changed[kind][i] = changed[kind][i]
        self.now["body"][body] = solid
        self.changed["body"][body] = flag

    def apply(self, body: int, new_solid: Any, successors: Callable[[Any], list[Any] | None]) -> None:
        for kind in ("face", "edge", "vertex"):
            # what is still in the new solid as the same object is unchanged: only the rest is asked of the history
            still = K.shape_map()
            K.TopExp.MapShapes_s(new_solid, shapes.KINDS[kind], still)
            for i in self.of_body[body][kind]:
                cur = self.now[kind][i]
                if not cur or all(still.Contains(s) for s in cur):
                    continue
                nxt = [None if still.Contains(s) else (successors(s) or []) for s in cur]
                if all(n is None for n in nxt):
                    continue
                # the history can name one successor twice (once per orientation): keep each shape once
                seen = K.shape_map()
                for s, n in zip(cur, nxt):
                    for x in ([s] if n is None else n):
                        seen.Add(x)
                self.now[kind][i] = [seen.FindKey(j) for j in range(1, seen.Extent() + 1)]
                self.changed[kind][i] = True
        self.now["body"][body] = [new_solid]
        self.changed["body"][body] = True

    def faces_now(self, indices: list[int]) -> list[Any] | None:
        """The current faces of the original faces with these kernel indices; None when one of them is gone."""
        out = K.shape_map()
        for k in indices:
            cur = self.now["face"][k - 1]
            if not cur:
                return None
            for s in cur:
                out.Add(s)
        return [out.FindKey(i) for i in range(1, out.Extent() + 1)]


def _ref_fingerprint(ref: dict[str, Any]) -> dict[str, Any]:
    """The fingerprint of a reference in either spelling: {"fingerprint": {...}} (DefeatureOperation, EntityRef) or
    the flat signature of a Prep Recipe step ({"type", "size", "centroid", "bbox", ...})."""
    fp = ref.get("fingerprint") or ({k: ref[k] for k in ("type", "centroid", "size", "bbox") if ref.get(k) is not None} if ref.get("centroid") else {})
    return {**fp, "type": _GMSH_TYPE.get(fp["type"], fp["type"])} if fp.get("type") else fp


def _resolve_bodies(refs: list[dict[str, Any]], shape: Any, diag: float, ratio: float) -> set[int] | None:
    """Kernel indices of the bodies a step is limited to (None: every body). A referenced body that is not found
    limits the step to nothing, it never widens it."""
    if not refs:
        return None
    bodies = [fingerprint("body", b) for b in shapes.subshapes(shape, "body")]
    out: set[int] = set()
    for ref in refs:
        fp = _scaled(_ref_fingerprint(ref), 3, ratio)
        out.update(i + 1 for i, b in enumerate(bodies) if same_place(fp, b, diag, typed=False))
    return out


def _resolve_faces(refs: list[dict[str, Any]], sigs: list[dict[str, Any]], diag: float, ratio: float) -> list[dict[str, Any]]:
    """Find each referenced face among the face signatures of the shape. Per reference: {"status": "kept" (found
    where it was) | "remapped" (found elsewhere by signature) | "ambiguous" | "unmatched", "index": kernel face index
    or None, "moved": distance from the recorded place}."""
    out = []
    for ref in refs:
        fp = _scaled(_ref_fingerprint(ref), 2, ratio)
        res: dict[str, Any] = {"status": "unmatched", "index": None, "moved": 0.0}
        if fp.get("centroid"):
            exact = [s for s in sigs if same_place(fp, s, diag)]
            if len(exact) >= 1:
                best = min(exact, key=lambda s: math.dist(s["centroid"], fp["centroid"]))
                res.update(status="kept", index=best["index"], moved=math.dist(best["centroid"], fp["centroid"]))
            elif ref.get("adjacency") and ratio == 1.0:
                # not where it was: the same face by what it is (type, area) and what it touches (adjacency digest)
                like = [s for s in sigs if s["type"] == fp.get("type") and s["adjacency"] == ref["adjacency"]
                        and abs(s["size"] - float(fp.get("size") or 0.0)) <= SIZE_TOL * max(s["size"], 1e-300)]
                like.sort(key=lambda s: math.dist(s["centroid"], fp["centroid"]))
                if len(like) == 1 or (len(like) > 1 and math.dist(like[0]["centroid"], fp["centroid"])
                                      <= 0.5 * math.dist(like[1]["centroid"], fp["centroid"])):
                    res.update(status="remapped", index=like[0]["index"], moved=math.dist(like[0]["centroid"], fp["centroid"]))
                elif like:
                    res["status"] = "ambiguous"
        out.append(res)
    return out


def _limit(step: dict[str, Any], scale: float, auto_size: float | None) -> float:
    """The size limit of a rule step in the units of this import: its max_size scaled from the scale it was defined
    at, or the automatic size when it has none."""
    if step.get("max_size"):
        return float(step["max_size"]) * scale / float(step.get("scale") or 1.0)
    return float(auto_size or 0.0)


def plan(shape: Any, steps: list[dict[str, Any]], scale: float = 1.0, auto_size: float | None = None) -> dict[str, Any]:
    """What the steps would remove from the shape, without removing anything.

    steps: dictionaries of DefeatureOperation (models.py) or of DefeatureStep (recipe.py, as dump_recipe writes
    them): {"id", "feature": "holes" | "fillets" | "chamfers" | "text" | "faces", "max_size", "faces": [{"fingerprint",
    "adjacency"} or a flat face signature], "bodies": [body signatures a rule step is limited to; empty = all],
    "enabled", "scale"}. scale: scale_applied of this import; a step defined at another scale has its sizes and fingerprints
    scaled by the ratio. auto_size: the limit of a rule step without max_size (features.auto_limit).

    Returns {"groups": [{"id", "step", "kind", "size", "size_label", "body", "faces" (kernel indices), "bbox",
    "centroid", "area", "volume_estimate" (None for picked faces), "excluded": bool, "detail"}], "steps": {step id:
    {"found": n, "refs": [per-reference result of a "faces" step]}}, "recognition": features.recognize report or
    None, "diag"}."""
    box = shapes.bbox(shape)
    diag = math.dist(box[:3], box[3:]) or 1.0
    active = [s for s in steps if s.get("enabled", True)]
    limits: dict[str, float] = {}
    for s in active:
        kind = s.get("feature", "faces")
        if kind in feat.KINDS and _limit(s, scale, auto_size) > 0:
            limits[kind] = max(limits.get(kind, 0.0), _limit(s, scale, auto_size))
    rec = feat.recognize(shape, limits) if limits else None
    sigs: list[dict[str, Any]] | None = None
    need_sigs = any(s.get("faces") for s in active)
    if need_sigs:
        sigs = signature.face_signatures(shape)
        for g in sigs:
            g["type"] = _GMSH_TYPE.get(g["type"], g["type"])
    groups: list[dict[str, Any]] = []
    per_step: dict[str, Any] = {}
    claimed: set[int] = set()
    for s in active:
        sid = str(s.get("id", ""))
        kind = s.get("feature", "faces")
        ratio = scale / float(s.get("scale") or 1.0)
        refs = _resolve_faces(list(s.get("faces") or []), sigs or [], diag, ratio)
        info: dict[str, Any] = {"found": 0, "refs": refs}
        if kind in feat.KINDS:
            limit = _limit(s, scale, auto_size)
            info["limit"] = limit
            keep_out = {r["index"] for r in refs if r["index"]}
            only = _resolve_bodies(list(s.get("bodies") or []), shape, diag, ratio)
            for f in (rec["features"] if rec and limit > 0 else []):
                if f["kind"] != kind or f["size"] > limit * (1 + 1e-12) or claimed & set(f["faces"]):
                    continue
                if only is not None and f["body"] not in only:
                    continue
                excluded = bool(keep_out & set(f["faces"]))
                groups.append({**f, "step": sid, "excluded": excluded})
                claimed.update(f["faces"])
                info["found"] += 1
        elif kind == "faces":
            wanted = sorted({r["index"] for r in refs if r["index"]} - claimed)
            if wanted:
                m = feat._Model(shape)
                want = set(wanted)
                n = 0
                for comp in feat._components(wanted, lambda k: [j for j in m.neighbours(k) if j in want]):
                    if len({m.body[k] for k in comp}) != 1 or m.body[comp[0]] <= 0:
                        for k in comp:
                            for r in refs:
                                if r["index"] == k:
                                    r.update(status="unmatched", index=None)
                        continue
                    n += 1
                    area = float(sum(m.area[k] for k in comp))
                    centroid = (m.centroid[comp] * m.area[comp][:, None]).sum(axis=0) / area if area > 0 else m.centroid[comp].mean(axis=0)
                    groups.append({"id": f"{sid}-faces-{n}", "kind": "faces", "size": math.sqrt(area), "size_label": "face size",
                                   "body": m.body[comp[0]], "faces": comp, "bbox": m.bbox(comp),
                                   "centroid": [float(c) for c in centroid], "area": area, "volume_estimate": None,
                                   "detail": {}, "step": sid, "excluded": False})
                    claimed.update(comp)
                    info["found"] += 1
        per_step[sid] = info
    return {"groups": groups, "steps": per_step, "recognition": rec, "diag": diag, "signatures": sigs}


def defeature(shape: Any, steps: list[dict[str, Any]], scale: float = 1.0, budget_s: float = DEFAULT_BUDGET_S,
              progress: Callable[[int, int, str], None] | None = None, auto_size: float | None = None) -> tuple[Any, dict[str, Any]]:
    """Apply the defeature steps to the shape. Returns (the new shape, the report); the shape itself is returned
    when nothing was removed. See the module docstring for the checks and plan() for the step format; a step's
    "engine" ("auto": OpenCASCADE 8, then gmsh when it fails; "ocp"; "gmsh") and "max_volume_change_percent" (limit
    on the step's total volume change, in percent of the model volume) are honoured here."""
    t0 = time.monotonic()
    p = plan(shape, steps, scale, auto_size)
    diag = p["diag"]
    tracker = _Tracker(shape)
    bodies = tracker.orig["body"]
    before = shapes.mass_properties(shape, 3)
    area_before = shapes.mass_properties(shape, 2)["mass"]
    v_model = before["mass"]
    body_volume = {}          # body index (from 0) -> current volume, measured when first needed
    body_volume0: dict[int, float] = {}
    step_of = {str(s.get("id", "")): s for s in steps}
    step_delta: dict[str, float] = {sid: 0.0 for sid in step_of}
    applied_per_body: dict[int, list[dict[str, Any]]] = {}
    results: list[dict[str, Any]] = []
    todo = [g for g in p["groups"]]
    exhausted = False

    def attempt(g: dict[str, Any], full_check: bool) -> dict[str, Any]:
        """Try to remove one group from its body as it is now; on success the tracker and volumes are updated."""
        step = step_of[g["step"]]
        b = g["body"] - 1
        res = {"status": "failed", "engine": "", "reason": "", "volume_delta": 0.0, "tried": []}
        faces = tracker.faces_now(g["faces"])
        if faces is None:
            res["reason"] = "one of its faces was already removed with another feature"
            return res
        solid = tracker.now["body"][b][0]
        if b not in body_volume:
            body_volume[b] = body_volume0[b] = shapes.mass_properties(solid, 3)["mass"]
        want = step.get("engine", "auto")
        engines = {"auto": ("ocp", "gmsh"), "ocp": ("ocp",), "gmsh": ("gmsh",)}.get(want, ("ocp", "gmsh"))
        reasons = []
        for engine in engines:
            try:
                new, successors = _ocp_remove(solid, faces) if engine == "ocp" else _gmsh_remove(solid, faces, diag)
                # the rebuilt faces: successors of surviving neighbours that changed
                old_index = K.shape_map()
                for f in shapes.subshapes(solid, "face"):
                    old_index.Add(f)
                new_faces = [f for f in shapes.subshapes(new, "face") if not old_index.Contains(f)] if engine == "ocp" else None
                if len(shapes.subshapes(new, "face")) >= old_index.Extent() and engine == "ocp" and not new_faces:
                    raise _Failed("nothing changed")
                problem = _closed_and_valid(new, None if (full_check or new_faces is None) else new_faces)
                if problem:
                    raise _Failed(problem)
                v_new = shapes.mass_properties(new, 3)["mass"]
                dv = v_new - body_volume[b]
                if g["volume_estimate"] is not None:
                    bound = VOLUME_BOUND_FACTOR * g["volume_estimate"] + VOLUME_BOUND_FLOOR * v_model
                    if abs(dv) > bound:
                        raise _Failed(f"the volume would change by {dv:+.6g}, more than this feature accounts for (at most {bound:.3g})")
                limit = float(step.get("max_volume_change_percent", 0.5))
                if abs(step_delta[g["step"]] + dv) > limit / 100.0 * v_model:
                    raise _Failed(f"the step's volume change would pass its limit of {limit:g} %")
            except _Failed as e:
                reasons.append(f"{'OpenCASCADE' if engine == 'ocp' else 'gmsh'}: {e}")
                res["tried"].append(engine)
                continue
            tracker.apply(b, new, successors)
            body_volume[b] = v_new
            step_delta[g["step"]] += dv
            res.update(status="removed", engine=engine, volume_delta=dv, reason="; ".join(reasons))
            res["tried"].append(engine)
            return res
        res["reason"] = "; ".join(reasons)
        return res

    total = sum(1 for g in todo if not g["excluded"])
    done = 0
    for g in todo:
        t1 = time.monotonic()
        row = {k: g[k] for k in ("id", "step", "kind", "size", "size_label", "body", "bbox", "centroid", "area", "volume_estimate")}
        row["faces"] = len(g["faces"])
        row["face_indices"] = list(g["faces"])
        if g["excluded"]:
            row.update(status="excluded", engine="", reason="kept: you excluded it", volume_delta=0.0, seconds=0.0)
        elif exhausted or time.monotonic() - t0 > budget_s:
            exhausted = True
            row.update(status="skipped", engine="", reason=f"not reached within the time budget of {budget_s:g} s", volume_delta=0.0, seconds=0.0)
        else:
            snap = tracker.snapshot(g["body"] - 1)
            r = attempt(g, full_check=False)
            row.update(status=r["status"], engine=r["engine"], reason=r["reason"], volume_delta=r["volume_delta"],
                       seconds=round(time.monotonic() - t1, 3))
            if r["status"] == "removed":
                applied_per_body.setdefault(g["body"] - 1, []).append({"group": g, "row": row, "snap": snap})
            done += 1
            if progress:
                progress(done, total, f"{g['kind']} {done} of {total}")
        results.append(row)

    # full validity of every body that changed; on failure replay that body with the full check after each feature
    for b, applied in sorted(applied_per_body.items()):
        solid = tracker.now["body"][b][0]
        if _closed_and_valid(solid, None) is None:
            continue
        first = applied[0]
        tracker.restore(b, first["snap"])
        for a in applied:
            step_delta[a["group"]["step"]] -= a["row"]["volume_delta"]
        body_volume[b] = body_volume0[b]
        for a in applied:
            t1 = time.monotonic()
            r = attempt(a["group"], full_check=True)
            a["row"].update(status=r["status"], engine=r["engine"], volume_delta=r["volume_delta"],
                            reason=r["reason"] or ("" if r["status"] == "removed" else "the body failed the validity check with this feature removed"),
                            seconds=round(a["row"]["seconds"] + time.monotonic() - t1, 3))

    changed = [b for b in range(len(bodies)) if tracker.changed["body"][b] and not tracker.now["body"][b][0].IsSame(bodies[b])]
    if not changed:
        new_shape = shape
    elif len(bodies) == 1 and shape.IsSame(bodies[0]):
        new_shape = tracker.now["body"][0][0]
    else:
        rs = K.BRepTools_ReShape()
        for b in changed:
            rs.Replace(bodies[b], tracker.now["body"][b][0])
        new_shape = rs.Apply(shape)
        if shapes.count(new_shape, "body") != len(bodies):
            raise shapes.KernelError("Defeaturing could not put the changed bodies back into the model.")

    # ---- report ----
    after = shapes.mass_properties(new_shape, 3) if changed else before
    area_after = shapes.mass_properties(new_shape, 2)["mass"] if changed else area_before
    final = {kind: shapes.subshapes(new_shape, kind) for kind in _HIST_KINDS}
    history = _history(tracker, final, changed) if changed else {kind: [] for kind in _HIST_KINDS}
    removed_rows = [r for r in results if r["status"] == "removed"]
    dv = after["mass"] - before["mass"]
    pct = 100.0 * dv / before["mass"] if before["mass"] else 0.0
    totals = {
        "volume_before": before["mass"], "volume_after": after["mass"], "volume_delta": dv, "volume_delta_percent": pct,
        "mass_delta_percent": pct,   # uniform density: mass changes by the same percentage as volume
        "area_before": area_before, "area_after": area_after, "area_delta": area_after - area_before,
        "area_delta_percent": 100.0 * (area_after - area_before) / area_before if area_before else 0.0,
        "centroid_before": before["centroid"], "centroid_after": after["centroid"],
        "centroid_shift": math.dist(before["centroid"], after["centroid"]),
        "faces_before": len(tracker.orig["face"]), "faces_after": len(final["face"]),
        "features_found": len(results), "features_removed": len(removed_rows),
        "features_failed": sum(1 for r in results if r["status"] == "failed"),
        "features_skipped": sum(1 for r in results if r["status"] == "skipped"),
        "features_excluded": sum(1 for r in results if r["status"] == "excluded"),
    }
    body_rows = []
    for b in changed:
        v0, v1 = body_volume0[b], body_volume[b]
        body_rows.append({"index": b + 1, "volume_before": v0, "volume_after": v1, "volume_delta": v1 - v0,
                          "volume_delta_percent": 100.0 * (v1 - v0) / v0 if v0 else 0.0,
                          "features_removed": sum(1 for r in removed_rows if r["body"] == b + 1)})
    step_rows = []
    for s in steps:
        sid = str(s.get("id", ""))
        rows = [r for r in results if r["step"] == sid]
        info = p["steps"].get(sid, {"found": 0, "refs": []})
        n_ok = sum(1 for r in rows if r["status"] == "removed")
        n_bad = sum(1 for r in rows if r["status"] in ("failed", "skipped"))
        lost = [i for i, r in enumerate(info["refs"]) if r["index"] is None] if s.get("feature", "faces") == "faces" else []
        if not s.get("enabled", True):
            status, msg = "skipped", "The step is switched off."
        elif not rows and not lost:
            status = "not_found"
            msg = ("None of the faces of this step were found in the geometry." if s.get("feature", "faces") == "faces"
                   else f"No {_PLURAL.get(s.get('feature'), 'features')} up to this size were found.")
        elif n_ok and not n_bad and not lost:
            status, msg = "applied", ""
        elif n_ok:
            status = "partly_applied"
            msg = f"{n_ok} of {len(rows)} removed" + (f"; {len(lost)} face{'s' if len(lost) != 1 else ''} not found" if lost else "") + "."
        elif lost and not rows:
            status, msg = "not_found", "The faces of this step were not found in the geometry."
        elif all(r["status"] == "excluded" for r in rows):
            status, msg = "skipped", "Every feature of this step is excluded."
        else:
            status, msg = "failed", "No feature of this step could be removed."
        engines = sorted({r["engine"] for r in rows if r["engine"]})
        step_rows.append({"id": sid, "name": s.get("name", ""), "feature": s.get("feature", "faces"), "status": status,
                          "message": msg, "engine": "+".join(engines), "limit": info.get("limit"),
                          "automatic": s.get("feature", "faces") in feat.KINDS and not s.get("max_size"),
                          "numbers": {"features_found": float(len(rows)), "features_removed": float(n_ok),
                                      "features_failed": float(sum(1 for r in rows if r["status"] == "failed")),
                                      "features_skipped": float(sum(1 for r in rows if r["status"] == "skipped")),
                                      "faces_removed": float(sum(r["faces"] for r in rows if r["status"] == "removed")),
                                      "volume_delta": step_delta.get(sid, 0.0),
                                      "volume_delta_percent": 100.0 * step_delta.get(sid, 0.0) / v_model if v_model else 0.0},
                          "refs": [{"status": r["status"], "moved": r["moved"],
                                    "signature": ({k: v for k, v in p["signatures"][r["index"] - 1].items() if k != "index"}
                                                  if r["index"] and p["signatures"] else None)} for r in info["refs"]]})
    report = {
        "steps": step_rows, "features": results, "totals": totals, "bodies": body_rows, "history": history,
        "engines": sorted({r["engine"] for r in results if r["engine"]}),
        "valid": all(_closed_and_valid(tracker.now["body"][b][0], None) is None for b in changed),
        "budget_s": budget_s, "budget_exhausted": exhausted, "limits": (p["recognition"] or {}).get("limits", {}),
        "auto_size": auto_size, "diagonal": diag,
        "versions": {"ocp": K.ocp_version(), "occt": K.occt_version()},
        "changed": bool(changed), "seconds": round(time.monotonic() - t0, 3),
    }
    return new_shape, report


_PLURAL = {"holes": "holes", "fillets": "fillets", "chamfers": "chamfers", "text": "text or logo features"}


def _history(tracker: _Tracker, final: dict[str, list[Any]], changed: list[int]) -> dict[str, list[dict[str, Any]]]:
    """Rows for every input entity of a changed body that did not survive as it was: {"old": kernel index in the
    input, "status": "removed" | "modified", "new": kernel indices in the result, "old_fp", "new_fp": fingerprints}.
    Entities that are not listed kept their geometry (their kernel index can still differ)."""
    out: dict[str, list[dict[str, Any]]] = {kind: [] for kind in _HIST_KINDS}
    index = {kind: K.shape_map() for kind in _HIST_KINDS}
    for kind in _HIST_KINDS:
        for s in final[kind]:
            index[kind].Add(s)
    for b in changed:
        cur = tracker.now["body"][b][0]
        out["body"].append({"old": b + 1, "status": "modified", "new": [index["body"].FindIndex(cur)],
                            "old_fp": fingerprint("body", tracker.orig["body"][b]), "new_fp": [fingerprint("body", cur)]})
        for kind in ("face", "edge", "vertex"):
            for i in tracker.of_body[b][kind]:
                now = [s for s in tracker.now[kind][i] if index[kind].Contains(s)]
                orig = tracker.orig[kind][i]
                if len(now) == 1 and not tracker.changed[kind][i] and now[0].IsSame(orig):
                    continue
                if len(now) == 1 and now[0].IsSame(orig):
                    continue
                row = {"old": i + 1, "status": "modified" if now else "removed", "new": [index[kind].FindIndex(s) for s in now],
                       "old_fp": fingerprint(kind, orig), "new_fp": [fingerprint(kind, s) for s in now]}
                if now and len(now) == 1:
                    a, c = row["old_fp"], row["new_fp"][0]
                    if a["type"] == c["type"] and math.dist(a["centroid"], c["centroid"]) <= 1e-9 * max(1.0, abs(a["size"])) \
                            and abs(a["size"] - c["size"]) <= 1e-9 * max(abs(a["size"]), 1e-300):
                        continue      # a new object with the old geometry (the gmsh engine): unchanged for references
                out[kind].append(row)
    for kind in out:
        out[kind].sort(key=lambda r: r["old"])
    return out

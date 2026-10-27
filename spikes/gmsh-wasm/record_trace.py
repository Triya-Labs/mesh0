"""Run one of the real mesh0 workers on native gmsh and record every gmsh API call it makes.

The trace (arguments + a fingerprint of each result + timings) is replayed against gmsh-wasm by
replay.mjs, which proves that the exact call sequence of the production pipeline works in WASM and
yields the same results.

    python record_trace.py geometry ../../services/mesher/samples/bracket.step out/geometry
    python record_trace.py mesh     ../../services/mesher/samples/bracket.step out/mesh [threads] [global_settings or MeshSettings json]
"""
from __future__ import annotations

import functools
import inspect
import json
import math
import runpy
import sys
import time
from pathlib import Path

import numpy as np

MESHER = Path(__file__).resolve().parents[2] / "services" / "mesher"
sys.path.insert(0, str(MESHER))

import gmsh  # noqa: E402

CALLS: list[dict] = []
_depth = 0


def flatten(v, out):
    if isinstance(v, (str, bytes)):
        out.append(v if isinstance(v, str) else v.decode())
    elif isinstance(v, np.ndarray):
        out.extend(v.astype(np.float64).ravel().tolist())
    elif isinstance(v, (list, tuple)):
        for x in v:
            flatten(x, out)
    elif isinstance(v, dict):
        for x in v.values():
            flatten(x, out)
    elif v is None:
        pass
    else:
        out.append(float(v))
    return out


def fingerprint(v) -> dict:
    flat = flatten(v, [])
    nums = [x for x in flat if isinstance(x, float)]
    strs = [x for x in flat if isinstance(x, str)]
    fp = {"n": len(nums), "sum": math.fsum(nums), "abs": math.fsum(abs(x) for x in nums)}
    if strs:
        fp["str"] = strs
    if len(nums) <= 32:
        fp["values"] = nums
    return fp


def jsonable(v):
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return float(v)
    return v


def wrap(path: str, fn):
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def inner(*args, **kwargs):
        global _depth
        _depth += 1
        t = time.perf_counter()
        err = None
        try:
            res = fn(*args, **kwargs)
            return res
        except Exception as e:  # recorded so the replay can expect the same failure
            err = str(e)
            raise
        finally:
            dt = time.perf_counter() - t
            _depth -= 1
            if _depth == 0:
                b = sig.bind(*args, **kwargs)
                b.apply_defaults()
                rec = {"fn": path, "args": {k: jsonable(a) for k, a in b.arguments.items()}, "t": dt}
                if err is not None:
                    rec["error"] = err
                else:
                    rec["result"] = fingerprint(res)  # noqa: F821 - bound on success
                CALLS.append(rec)

    return inner


# every measure mesh0's quality.py asks gmsh for
QUALITIES = ("minSICN", "gamma", "volume", "minEdge", "maxEdge", "minSJ", "outerRadius", "minDetJac", "maxDetJac")


def mesh_summary() -> dict:
    """Compare-by-value summary of the final mesh, computed from gmsh's own tags (same code in replay.mjs)."""
    etypes, etags, _ = gmsh.model.mesh.getElements(3)
    tags = np.concatenate(etags).astype(np.int64).tolist() if len(etags) else []
    if not tags:
        return {}
    ntags, coord, _ = gmsh.model.mesh.getNodes()
    xyz = np.asarray(coord).reshape(-1, 3)
    s = {"elements3d": len(tags), "byType": {gmsh.model.mesh.getElementProperties(int(t))[0]: len(g) for t, g in zip(etypes, etags)},
         "nodes": int(len(ntags)), "nodeBBox": xyz.min(axis=0).tolist() + xyz.max(axis=0).tolist(),
         # OCC volumes of the original bodies: after prism layers the model holds geo volumes too
         "cadVolume": math.fsum(gmsh.model.occ.getMass(3, v) for _, v in gmsh.model.occ.getEntities(3))}
    for q in QUALITIES:
        # per element type, like quality.py
        v = np.concatenate([np.asarray(gmsh.model.mesh.getElementQualities(g.astype(np.int64).tolist(), q)) for g in etags])
        s[q] = {"min": float(v.min()), "mean": float(v.mean()), "sum": math.fsum(v.tolist()), "below01": int((v < 0.1).sum())}
    return s


SUMMARY: dict = {}


def finalize_with_summary(wrapped):
    def inner(*args, **kwargs):
        global _depth
        if not SUMMARY:
            _depth += 1  # not part of the worker's own call sequence
            try:
                SUMMARY.update(mesh_summary())
            finally:
                _depth -= 1
        return wrapped(*args, **kwargs)
    return inner


def instrument(obj, prefix: str) -> None:
    for name in dir(obj):
        if name.startswith("_"):
            continue
        attr = getattr(obj, name)
        if inspect.isclass(attr) and attr.__module__ == "gmsh":
            instrument(attr, f"{prefix}{name}.")
        elif callable(attr) and getattr(attr, "__module__", None) == "gmsh":
            setattr(obj, name, staticmethod(wrap(prefix + name, attr)) if inspect.isclass(obj) else wrap(prefix + name, attr))


def main() -> None:
    kind, step, out = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    threads = int(sys.argv[4]) if len(sys.argv) > 4 else 1
    extra = json.loads(sys.argv[5]) if len(sys.argv) > 5 else {}
    # either global settings only, or a full MeshSettings document (with inflation_controls etc.)
    settings = extra if "global_settings" in extra else {"global_settings": extra}
    settings["global_settings"] = {"threads": threads, **settings["global_settings"]}
    out.mkdir(parents=True, exist_ok=True)
    job = out / "job"
    job.mkdir(exist_ok=True)
    payload = {"source_path": str(step), "filename": step.name, "out_dir": str(job / "out"), "threads": threads}
    if kind == "geometry":
        payload["healing"] = {}
        module = "mesh0_mesher.worker.geometry_worker"
    else:
        payload.update(settings=settings, mode="mesh", body_names={"1": "Main"}, mesh_name="spike")
        module = "mesh0_mesher.worker.mesh_worker"
    (job / "input.json").write_text(json.dumps(payload))

    for name in ("initialize", "finalize", "write", "merge", "open", "clear"):
        setattr(gmsh, name, wrap(name, getattr(gmsh, name)))
    for cls, prefix in ((gmsh.option, "option."), (gmsh.model, "model."), (gmsh.logger, "logger.")):
        instrument(cls, prefix)
    gmsh.finalize = finalize_with_summary(gmsh.finalize)

    t0 = time.perf_counter()
    sys.argv = [module, str(job)]
    code = 0
    try:
        runpy.run_module(module, run_name="__main__")
    except SystemExit as e:
        code = e.code or 0
    wall = time.perf_counter() - t0
    trace = {"worker": kind, "step": step.name, "threads": threads, "gmsh": gmsh.__version__, "exit": code,
             "wall_seconds": wall, "gmsh_seconds": math.fsum(c["t"] for c in CALLS), "summary": SUMMARY, "calls": CALLS}
    (out / "trace.json").write_text(json.dumps(trace))
    print(f"[native] {kind}: {len(CALLS)} gmsh calls, gmsh {trace['gmsh_seconds']:.2f}s of {wall:.2f}s wall, exit {code}", file=sys.stderr)


if __name__ == "__main__":
    main()

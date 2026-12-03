"""Server vs PWA parity oracle: diff two driver results for the same geometry and settings.

Input (stdin JSON):
    {
      "a": <result>, "b": <result>,                # typically a = server, b = pwa
      "tolerances": {"volume_rel": 1e-6, "area_rel": 1e-6, "elements_rel": 0.10, "dof_rel": 0.10}
    }
<result> (every field optional; only fields present on both sides are compared):
    {"mode": "server", "topology": GeometryTopology, "mapping": MappingReport, "mesh": MeshSummary,
     "inp": "path/to/mesh.inp", "seconds": {"geometry": 1.2, "mesh": 3.4}}
Compared: topology counts (exact), per-body volumes and total area (sorted, 1e-6), interfaces / gaps / small
features (exact counts by kind), import units and scale (exact); mapping statuses (exact multiset by owner and
dim); element counts and DOF (+-10 %: gmsh 4.15 native vs gmsh-wasm 5.0 differ), element types and gate verdict
(exact); deck structure (set / surface names, element types, tie count). Timings are reported, not graded.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from .common import Report, cli, load_json_arg

DEFAULT_TOL = {"volume_rel": 1e-6, "area_rel": 1e-6, "elements_rel": 0.10, "dof_rel": 0.10}


def _rel(a: float, b: float) -> float:
    return abs(a - b) / max(abs(a), abs(b), 1e-300)


def topology(r: Report, a: dict, b: dict, tol: dict) -> None:
    for k in ("bodies", "faces", "edges", "vertices"):
        na, nb = len(a.get(k) or []), len(b.get(k) or [])
        r.check(f"topology.{k}", na == nb, na, nb)
    va = sorted(float(x["volume"]) for x in a.get("bodies") or [])
    vb = sorted(float(x["volume"]) for x in b.get("bodies") or [])
    if len(va) == len(vb):
        worst = max((_rel(x, y) for x, y in zip(va, vb)), default=0.0)
        r.check("topology.body_volumes", worst <= tol["volume_rel"], va, vb, f"worst rel diff {worst:.3g}")
    aa = sum(float(x["area"]) for x in a.get("bodies") or [])
    ab = sum(float(x["area"]) for x in b.get("bodies") or [])
    r.check("topology.area", _rel(aa, ab) <= tol["area_rel"], aa, ab, f"rel diff {_rel(aa, ab):.3g}")
    for key, field in (("interfaces", "kind"), ("small_features", "kind")):
        ca = Counter(x[field] for x in a.get(key) or [])
        cb = Counter(x[field] for x in b.get(key) or [])
        r.check(f"topology.{key}", ca == cb, dict(ca), dict(cb))
    r.check("topology.gaps", len(a.get("gaps") or []) == len(b.get("gaps") or []), len(a.get("gaps") or []), len(b.get("gaps") or []))
    for k in ("units", "source_units", "scale_applied"):
        if k in a or k in b:
            r.check(f"topology.{k}", a.get(k) == b.get(k), a.get(k), b.get(k))


def mapping(r: Report, a: dict, b: dict) -> None:
    key = lambda it: (it.get("owner_kind"), it.get("owner_name"), it.get("dim"), it.get("status"))  # noqa: E731
    ca, cb = Counter(map(key, a.get("items") or [])), Counter(map(key, b.get("items") or []))
    r.check("mapping.items", ca == cb, sorted(map(list, ca.elements())), sorted(map(list, cb.elements())),
            "" if ca == cb else f"only in a: {sorted(map(list, (ca - cb).elements()))}; only in b: {sorted(map(list, (cb - ca).elements()))}")
    sa = Counter(it["status"] for it in a.get("items") or [])
    sb = Counter(it["status"] for it in b.get("items") or [])
    r.check("mapping.counts", sa == sb, dict(sa), dict(sb))


def mesh(r: Report, a: dict, b: dict, tol: dict) -> None:
    ea, eb = int(a.get("num_elements", 0)), int(b.get("num_elements", 0))
    r.check("mesh.elements", _rel(ea, eb) <= tol["elements_rel"], ea, eb, f"rel diff {_rel(ea, eb):.3g} (tol {tol['elements_rel']})")
    if "dof" in a and "dof" in b:
        r.check("mesh.dof", _rel(a["dof"], b["dof"]) <= tol["dof_rel"], a["dof"], b["dof"])
    ta, tb = sorted((a.get("element_counts") or {}).keys()), sorted((b.get("element_counts") or {}).keys())
    r.check("mesh.element_types", ta == tb, ta, tb)
    ga, gb = (a.get("gates") or {}).get("verdict"), (b.get("gates") or {}).get("verdict")
    if ga is not None or gb is not None:
        r.check("mesh.gate_verdict", ga == gb, ga, gb)
    for k in ("order", "dim"):
        if k in a and k in b:
            r.check(f"mesh.{k}", a[k] == b[k], a[k], b[k])
    pa = sorted(p.get("name", "") for p in a.get("per_body") or [])
    pb = sorted(p.get("name", "") for p in b.get("per_body") or [])
    if pa or pb:
        r.check("mesh.bodies", pa == pb, pa, pb)


def deck(r: Report, pa: str, pb: str) -> None:
    from .inp_parse import parse
    da, db = parse(pa), parse(pb)
    ta, tb = sorted({x.type for x in da.blocks}), sorted({x.type for x in db.blocks})
    r.check("deck.element_types", ta == tb, ta, tb)
    for kind in ("elsets", "nsets", "surfaces"):
        sa = sorted(k for k in getattr(da, kind) if not k.startswith("ALL_"))
        sb = sorted(k for k in getattr(db, kind) if not k.startswith("ALL_"))
        r.check(f"deck.{kind}", sa == sb, sa, sb)
    r.check("deck.ties", [(t["slave"], t["master"]) for t in da.ties] == [(t["slave"], t["master"]) for t in db.ties],
            len(da.ties), len(db.ties))


def run(args: dict[str, Any]) -> Report:
    r = Report("parity")
    a, b = args["a"], args["b"]
    tol = {**DEFAULT_TOL, **(args.get("tolerances") or {})}
    ta, tb = load_json_arg(a.get("topology")), load_json_arg(b.get("topology"))
    if ta and tb:
        topology(r, ta, tb, tol)
    ma, mb = load_json_arg(a.get("mapping")), load_json_arg(b.get("mapping"))
    if ma is not None or mb is not None:
        mapping(r, ma or {}, mb or {})
    sa, sb = load_json_arg(a.get("mesh")), load_json_arg(b.get("mesh"))
    if sa and sb:
        mesh(r, sa, sb, tol)
    if a.get("inp") and b.get("inp"):
        deck(r, a["inp"], b["inp"])
    if a.get("seconds") or b.get("seconds"):
        r.extra["timings"] = {"a": a.get("seconds"), "b": b.get("seconds"),
                              "ratio_b_over_a": {k: (b["seconds"][k] / a["seconds"][k]) for k in (a.get("seconds") or {})
                                                 if k in (b.get("seconds") or {}) and a["seconds"][k]}}
    r.extra["modes"] = [a.get("mode"), b.get("mode")]
    if not r.checks:
        r.skip("parity", "no comparable fields in both results")
    return r


if __name__ == "__main__":
    cli("parity", run)

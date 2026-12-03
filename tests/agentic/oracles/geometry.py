"""Geometry oracle: grade a topology report (GeometryTopology) against the manifest's analytical ground truth.

Input (stdin JSON):
    {
      "topology": {...} | "topology.json",
      "truth": {...},                    # manifest geometries[i].truth
      "tolerances": {...},               # manifest geometries[i].tolerances (defaults below)
      "source_unit": "in",               # optional manifest geometries[i].source_unit (checked against source_units)
      "scale_applied": 25.4,             # optional expected import scale
      "measured": [{"distance": ..., "angle_deg": ...}],   # driver.measure results, in truth.measurements order
      "mapping": {...},                  # optional project.geometry.mapping (MappingReport) graded against truth.remap
      "materials": {"steel": 7850, "aluminium": 2700}      # kg/m^3 for truth.mass_kg
    }
Conventions (manifest authors: keep to these):
  * volume = sum of body volumes; area = sum of body surface areas (a face shared by two bodies counts twice);
  * centroid = volume-weighted centroid of all bodies; inertia_unit_density = about that centroid, density 1,
    combined with the parallel-axis theorem; units are the model units after import scaling (mm unless D-tier);
  * mass_kg[material] = volume x density, converted from the model unit to kg (mm: x 1e-9 m^3/mm^3);
  * interfaces: [{"kind": "contact"|"overlap", "area"?: A, "volume"?: V, "tied"?: bool}] matched as a multiset
    by kind (and tied) with areas / volumes compared after sorting;
  * gaps: [{"distance": d}] compared after sorting; small_features: {"min": {kind: n}, "max": {kind: n}};
  * remap: {"counts": {status: n}, "items": [{"owner_name": ..., "dim"?: d, "status": s | [s, ...]}]}.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

import numpy as np

from .common import Report, cli, load_json_arg

DEFAULT_TOL = {"volume_rel": 1e-4, "area_rel": 1e-3, "inertia_rel": 1e-3, "mass_rel": 1e-4, "centroid_rel": 1e-6,
               "bbox_rel": 1e-2, "interface_rel": 1e-3, "gap_abs": 1e-6, "distance_rel": 1e-5, "angle_abs": 1e-3}
UNIT_TO_M = {"mm": 1e-3, "m": 1.0, "cm": 1e-2, "in": 0.0254, "ft": 0.3048}


def combined_mass_properties(topo: dict[str, Any]) -> dict[str, Any]:
    bodies = topo.get("bodies") or []
    V = sum(float(b["volume"]) for b in bodies)
    A = sum(float(b["area"]) for b in bodies)
    if V <= 0:
        return {"volume": V, "area": A, "centroid": None, "inertia": None}
    c = sum(float(b["volume"]) * np.asarray(b["centroid"], float) for b in bodies) / V
    I = np.zeros((3, 3))
    have_inertia = all(len(b.get("inertia") or []) == 9 for b in bodies)
    if have_inertia:
        for b in bodies:
            d = np.asarray(b["centroid"], float) - c
            I += np.asarray(b["inertia"], float).reshape(3, 3) + float(b["volume"]) * (np.dot(d, d) * np.eye(3) - np.outer(d, d))
    return {"volume": V, "area": A, "centroid": c, "inertia": I if have_inertia else None}


def run(args: dict[str, Any]) -> Report:
    r = Report("geometry")
    topo = load_json_arg(args["topology"])
    truth = args.get("truth") or {}
    tol = {**DEFAULT_TOL, **(args.get("tolerances") or {})}
    diag = float(topo.get("diagonal") or 1.0)
    stats = topo.get("stats") or {}
    counts = {"bodies": len(topo.get("bodies", [])), "faces": len(topo.get("faces", [])), "edges": len(topo.get("edges", [])),
              "vertices": len(topo.get("vertices", []))}
    for k, n in counts.items():
        if k in truth:
            r.check(f"topology.{k}", int(truth[k]) == n, int(truth[k]), n)
            if k in stats and stats[k] != n:
                r.check(f"topology.{k}_stats_consistent", False, n, stats[k], "stats disagree with the entity lists")
    mp = combined_mass_properties(topo)
    r.extra["computed"] = {"volume": mp["volume"], "area": mp["area"], "centroid": mp["centroid"],
                           "inertia": None if mp["inertia"] is None else mp["inertia"].tolist(), "diagonal": diag}
    if "volume" in truth:
        r.close(tol["volume_rel"], float(truth["volume"]), mp["volume"], "volume")
    if "area" in truth:
        r.close(tol["area_rel"], float(truth["area"]), mp["area"], "area")
    if truth.get("centroid") is not None:
        if mp["centroid"] is None:
            r.check("centroid", False, truth["centroid"], None)
        else:
            err = float(np.linalg.norm(np.asarray(truth["centroid"], float) - mp["centroid"]))
            r.check("centroid", err <= tol["centroid_rel"] * diag + 1e-9, truth["centroid"], mp["centroid"].tolist(), f"|delta| = {err:.3g}")
    if truth.get("bbox") is not None:
        bb = np.asarray(topo.get("bbox"), float)
        err = float(np.max(np.abs(np.asarray(truth["bbox"], float) - bb)))
        r.check("bbox", err <= tol["bbox_rel"] * diag, truth["bbox"], bb.tolist(), f"max |delta| = {err:.3g} (OCC boxes may be loose)")
    if truth.get("inertia_unit_density") is not None:
        T = np.asarray(truth["inertia_unit_density"], float).reshape(3, 3)
        if mp["inertia"] is None:
            r.check("inertia", False, T.tolist(), None, "topology has no inertia for every body")
        else:
            # each component relative to its own scale: diagonal terms to themselves, products of inertia to
            # sqrt(I_ii I_jj), so a small principal moment is graded as strictly as a large one
            dg = np.abs(np.diag(T))
            scale = np.sqrt(np.outer(dg, dg))
            scale = np.where(scale > 0, scale, max(float(dg.max()), 1e-300))
            err = float(np.max(np.abs(T - mp["inertia"]) / scale))
            r.check("inertia", err <= tol["inertia_rel"], T.tolist(), mp["inertia"].tolist(), f"max |delta_ij| / sqrt(I_ii I_jj) = {err:.3g}")
    units = topo.get("units", "mm")
    mats = {"steel": 7850.0, "aluminium": 2700.0, **(args.get("materials") or {})}
    for mat, kg in (truth.get("mass_kg") or {}).items():
        if mat not in mats:
            r.skip(f"mass[{mat}]", "unknown material density")
            continue
        # mesh0's documented mass: volume x density in the model's consistent unit set, reported here in kg
        mass = mp["volume"] * UNIT_TO_M[units] ** 3 * mats[mat]
        r.close(tol["mass_rel"], float(kg), mass, f"mass[{mat}]", f"density {mats[mat]} kg/m^3")
    if args.get("source_unit") is not None:
        su = topo.get("source_units")
        want = args["source_unit"]
        r.check("source_units", (su or "mm") == want or (su is None and want == "mm"), want, su)
    if args.get("scale_applied") is not None:
        r.close(1e-9, float(args["scale_applied"]), float(topo.get("scale_applied", 1.0)), "scale_applied")
    # interfaces
    if "interfaces" in truth:
        got = topo.get("interfaces") or []
        want = truth["interfaces"] or []
        groups_w, groups_g = defaultdict(list), defaultdict(list)
        for i in want:
            groups_w[(i["kind"], bool(i.get("tied", False)))].append(i)
        for i in got:
            groups_g[(i["kind"], bool(i.get("tied", False)))].append(i)
        for key in sorted(set(groups_w) | set(groups_g)):
            w, g = groups_w.get(key, []), groups_g.get(key, [])
            label = f"interfaces[{key[0]}{', tied' if key[1] else ''}]"
            if not r.check(f"{label}.count", len(w) == len(g), len(w), len(g)):
                continue
            for field in ("area", "volume"):
                ws = sorted(float(x[field]) for x in w if x.get(field) is not None)
                if not ws:
                    continue
                gs = sorted(float(x.get(field, 0.0)) for x in g)
                ok = all(abs(a - b) <= tol["interface_rel"] * max(abs(a), 1e-12) for a, b in zip(ws, gs))
                r.check(f"{label}.{field}", ok, ws, gs)
    if "gaps" in truth:
        w = sorted(float(g["distance"]) for g in truth["gaps"] or [])
        g = sorted(float(x["distance"]) for x in topo.get("gaps") or [])
        if r.check("gaps.count", len(w) == len(g), len(w), len(g)):
            r.check("gaps.distance", all(abs(a - b) <= tol["gap_abs"] + 1e-6 * abs(a) for a, b in zip(w, g)), w, g)
    sf = truth.get("small_features") or {}
    if sf.get("min") or sf.get("max"):
        have: dict[str, int] = defaultdict(int)
        for f in topo.get("small_features") or []:
            have[f["kind"]] += 1
        for kind in sorted(set(sf.get("min", {})) | set(sf.get("max", {}))):
            lo, hi = sf.get("min", {}).get(kind, 0), sf.get("max", {}).get(kind, float("inf"))
            r.check(f"small_features[{kind}]", lo <= have.get(kind, 0) <= hi, [lo, hi if hi != float("inf") else None], have.get(kind, 0))
    # measurements
    meas = truth.get("measurements") or []
    measured = args.get("measured")
    if meas and measured is None:
        r.skip("measurements", "no measured values passed (driver.measure results in truth order)")
    for i, m in enumerate(meas if measured is not None else []):
        got = measured[i] if i < len(measured) else None
        if got is None:
            r.check(f"measurement[{i}]", False, m, None, "missing")
            continue
        if m.get("distance") is not None:
            r.close(tol["distance_rel"], float(m["distance"]), got.get("distance"), f"measurement[{i}].distance", abs_tol=1e-9 * diag)
        if m.get("angle_deg") is not None:
            a = got.get("angle_deg")
            r.check(f"measurement[{i}].angle_deg", a is not None and abs(float(a) - float(m["angle_deg"])) <= tol["angle_abs"], m["angle_deg"], a)
    # remap report
    rm = truth.get("remap")
    if rm:
        mapping = load_json_arg(args.get("mapping"))
        if not mapping:
            r.check("remap.report_present", False, "a MappingReport", None)
        else:
            items = mapping.get("items") or []
            if rm.get("counts") is not None:
                got = defaultdict(int)
                for it in items:
                    got[it["status"]] += 1
                want = {k: int(v) for k, v in rm["counts"].items()}
                r.check("remap.counts", all(got.get(k, 0) == v for k, v in want.items()), want, dict(got))
            for exp in rm.get("items") or []:
                match = [it for it in items if it.get("owner_name") == exp["owner_name"] and ("dim" not in exp or it.get("dim") == exp["dim"])]
                allowed = exp["status"] if isinstance(exp["status"], list) else [exp["status"]]
                label = f"remap[{exp['owner_name']}{'/d' + str(exp['dim']) if 'dim' in exp else ''}]"
                r.check(label, bool(match) and all(it["status"] in allowed for it in match), allowed, [it["status"] for it in match])
    return r


if __name__ == "__main__":
    cli("geometry", run)

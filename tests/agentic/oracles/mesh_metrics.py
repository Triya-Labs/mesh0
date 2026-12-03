"""Mesh metrics oracle: read a mesh0 mesh (.msh master file, or the viewer's M0B buffer) and measure it.

Input (stdin JSON):
    {
      "msh": "mesh.msh" | "m0b": "mesh.m0b",
      "expect": {"volume": 1e6, "volume_rel": 0.005,          # element volume sum vs CAD volume
                 "min_edge_floor": 0.5,                       # no element edge shorter than this (size floor)
                 "max_edge": 12.0, "max_elements": 200000, "min_elements": 10,
                 "min_sicn": 0.0, "max_aspect": 30},
      "rays": [{"name": "plate_thickness", "origin": [x,y,z], "direction": [0,0,1], "length": 1.0,
                "min_cells": 3, "max_cells": 10}]            # cells crossed along a segment (proximity capture)
    }
Volumes are isoparametric (Gauss quadrature of det J), so quadratic meshes are measured with their curved geometry.
Rays need the .msh (element lookup by coordinates); with an M0B only volumes, edges and counts are measured
(straight-sided).
"""
from __future__ import annotations

from typing import Any

import numpy as np

from .common import Report, cli, linear_volume, read_m0b

GMSH_FAMILY = {4: "tet", 11: "tet", 5: "hex", 17: "hex", 12: "hex", 6: "wedge", 18: "wedge", 13: "wedge", 7: "pyr", 19: "pyr", 14: "pyr"}
EDGES = {"tet": [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],
         "hex": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
         "wedge": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
         "pyr": [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)]}
PCTS = (0.1, 1.0, 50.0, 99.0, 99.9)


def _pct(a: np.ndarray) -> dict[str, float] | None:
    a = a[np.isfinite(a)]
    if a.size == 0:
        return None
    return {"min": float(a.min()), "max": float(a.max()), "mean": float(a.mean()), **{f"p{p:g}": float(np.percentile(a, p)) for p in PCTS}}


def from_msh(path: str, rays: list[dict[str, Any]]) -> dict[str, Any]:
    import gmsh

    was = gmsh.isInitialized()
    if not was:
        gmsh.initialize(readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.open(path)
        dim = 3 if any(len(gmsh.model.mesh.getElements(3, t)[0]) for _, t in gmsh.model.getEntities(3)) else 2
        ntags, ncoord, _ = gmsh.model.mesh.getNodes()
        order = np.argsort(ntags)
        ntags = np.asarray(ntags)[order]
        xyz = np.asarray(ncoord).reshape(-1, 3)[order]
        types = {}
        vol = 0.0
        sicn, jac, aspect, edges_min, edges_max = [], [], [], [], []
        for gt in gmsh.model.mesh.getElementTypes(dim):
            name, edim, _, nn, _, nprim = gmsh.model.mesh.getElementProperties(gt)
            tags, nodes = gmsh.model.mesh.getElementsByType(gt)
            if len(tags) == 0:
                continue
            types[name] = int(len(tags))
            lc, w = gmsh.model.mesh.getIntegrationPoints(gt, "Gauss6")
            _, det, _ = gmsh.model.mesh.getJacobians(gt, lc)
            if dim == 3:
                vol += float(np.asarray(det).reshape(len(tags), len(w)).dot(np.asarray(w)).sum())
            sicn.append(np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN")))
            dmin = np.asarray(gmsh.model.mesh.getElementQualities(tags, "minDetJac"))
            dmax = np.asarray(gmsh.model.mesh.getElementQualities(tags, "maxDetJac"))
            with np.errstate(divide="ignore", invalid="ignore"):
                jac.append(np.where(dmax > 0, dmin / dmax, 0.0))
            fam = GMSH_FAMILY.get(int(gt))
            if fam:
                corners = np.searchsorted(ntags, np.asarray(nodes).reshape(len(tags), nn)[:, :nprim])
                L = np.column_stack([np.linalg.norm(xyz[corners[:, a]] - xyz[corners[:, b]], axis=1) for a, b in EDGES[fam]])
                edges_min.append(L.min(axis=1))
                edges_max.append(L.max(axis=1))
                with np.errstate(divide="ignore", invalid="ignore"):
                    aspect.append(L.max(axis=1) / L.min(axis=1))
        cat = lambda xs: np.concatenate(xs) if xs else np.zeros(0)  # noqa: E731
        ray_out = []
        for ray in rays:
            o = np.asarray(ray["origin"], float)
            dvec = np.asarray(ray["direction"], float)
            dvec = dvec / np.linalg.norm(dvec)
            L = float(ray["length"])
            n = int(ray.get("samples", 400))
            seen: list[int] = []
            misses = 0
            for s in np.linspace(0.0, L, n + 1)[1:-1] if n > 1 else [0.5 * L]:
                p = o + s * dvec
                try:
                    tag = gmsh.model.mesh.getElementByCoordinates(float(p[0]), float(p[1]), float(p[2]), dim, False)[0]
                except Exception:  # noqa: BLE001 - point outside the mesh
                    misses += 1
                    continue
                if not seen or seen[-1] != tag:
                    seen.append(int(tag))
            ray_out.append({**ray, "cells": len(set(seen)), "outside_samples": misses})
        return {"dim": dim, "types": types, "elements": int(sum(types.values())), "nodes": int(len(ntags)), "volume": vol,
                "sicn": _pct(cat(sicn)), "jacobian_ratio": _pct(cat(jac)), "aspect": _pct(cat(aspect)),
                "min_edge": float(cat(edges_min).min()) if edges_min else None, "max_edge": float(cat(edges_max).max()) if edges_max else None,
                "edge_min_per_element": _pct(cat(edges_min)), "rays": ray_out, "volume_method": "isoparametric"}
    finally:
        gmsh.clear()
        if not was:
            gmsh.finalize()


def from_m0b(path: str) -> dict[str, Any]:
    bufs, meta = read_m0b(path)
    xyz = bufs["nodes"].astype(np.float64).reshape(-1, 3)
    types, vol, emin, emax, aspect = {}, 0.0, [], [], []
    for tm in meta.get("types", []):
        fam = GMSH_FAMILY.get(int(tm["gmsh_type"]))
        conn = bufs[tm["buffer"]].astype(np.int64).reshape(int(tm["count"]), int(tm["corners"]))
        types[tm["ccx"]] = types.get(tm["ccx"], 0) + int(tm["count"])
        if not fam:
            continue
        if fam in ("tet", "hex", "wedge"):
            vol += float(np.abs(linear_volume(fam, xyz[conn])).sum())
        L = np.column_stack([np.linalg.norm(xyz[conn[:, a]] - xyz[conn[:, b]], axis=1) for a, b in EDGES[fam]])
        emin.append(L.min(axis=1))
        emax.append(L.max(axis=1))
        with np.errstate(divide="ignore", invalid="ignore"):
            aspect.append(L.max(axis=1) / L.min(axis=1))
    cat = lambda xs: np.concatenate(xs) if xs else np.zeros(0)  # noqa: E731
    return {"dim": meta.get("dim"), "types": types, "elements": int(meta.get("num_elements", sum(types.values()))),
            "nodes": int(meta.get("num_nodes", len(xyz))), "volume": vol, "aspect": _pct(cat(aspect)),
            "min_edge": float(cat(emin).min()) if emin else None, "max_edge": float(cat(emax).max()) if emax else None,
            "rays": [], "volume_method": "straight-sided corners (float32 viewer buffer)"}


def run(args: dict[str, Any]) -> Report:
    r = Report("mesh_metrics")
    expect = args.get("expect") or {}
    rays = args.get("rays") or []
    if args.get("msh"):
        m = from_msh(args["msh"], rays)
    elif args.get("m0b"):
        m = from_m0b(args["m0b"])
        for ray in rays:
            r.skip(f"ray[{ray.get('name', '?')}]", "rays need the .msh file")
    else:
        raise ValueError("pass 'msh' or 'm0b'")
    r.extra["metrics"] = m
    r.check("has_elements", m["elements"] > 0, "> 0", m["elements"])
    if "volume" in expect:
        r.close(float(expect.get("volume_rel", 0.005)), float(expect["volume"]), m["volume"], "volume_vs_cad")
    if "min_edge_floor" in expect and m["min_edge"] is not None:
        # 1e-6 relative slack: node coordinates are rounded when written
        r.check("min_edge_vs_floor", m["min_edge"] >= float(expect["min_edge_floor"]) * (1 - 1e-6), f">= {expect['min_edge_floor']}", m["min_edge"])
    if "max_edge" in expect and m["max_edge"] is not None:
        r.check("max_edge", m["max_edge"] <= float(expect["max_edge"]) * (1 + 1e-6), f"<= {expect['max_edge']}", m["max_edge"])
    if "max_elements" in expect:
        r.check("max_elements", m["elements"] <= int(expect["max_elements"]), f"<= {expect['max_elements']}", m["elements"])
    if "min_elements" in expect:
        r.check("min_elements", m["elements"] >= int(expect["min_elements"]), f">= {expect['min_elements']}", m["elements"])
    if "min_sicn" in expect and m.get("sicn"):
        r.check("min_sicn", m["sicn"]["min"] > float(expect["min_sicn"]), f"> {expect['min_sicn']}", m["sicn"]["min"])
    if "max_aspect" in expect and m.get("aspect"):
        r.check("max_aspect", m["aspect"]["max"] <= float(expect["max_aspect"]), f"<= {expect['max_aspect']}", m["aspect"]["max"])
    for ray in m["rays"]:
        lo, hi = ray.get("min_cells"), ray.get("max_cells")
        ok = (lo is None or ray["cells"] >= lo) and (hi is None or ray["cells"] <= hi)
        r.check(f"ray[{ray.get('name', '?')}]", ok, [lo, hi], ray["cells"], f"{ray['outside_samples']} samples fell outside the mesh")
    return r


if __name__ == "__main__":
    cli("mesh_metrics", run)

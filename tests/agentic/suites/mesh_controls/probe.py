"""Local mesh measurements for the mesh-controls lane (2B): what a sizing, inflation, region or virtual-topology control
did to the mesh *near the entity it targets*. The shared oracles grade whole meshes (volume, quality, rays, decks);
this probe answers the local questions they do not: edge lengths of the elements classified on one CAD entity, edge
lengths near a point, element types along a ray (inflation layers), nodes lying on a CAD edge (virtual topology) and
the area of a surface mesh (shells).

Run as `python3 -m tests.agentic.suites.mesh_controls.probe` from the repo root, one JSON object in and out:

    in:  {"msh": "path/mesh.msh", "queries": [
            {"kind": "entity_h", "dim": 2, "tag": 7},                   # mesh edges of elements on that entity
            {"kind": "near_h", "point": [x,y,z], "radius": 3.0},         # edges of volume elements with centroid in a ball
            {"kind": "ray", "origin": [...], "direction": [...], "length": 5, "samples": 2000},
            {"kind": "nodes_on_segment", "a": [...], "b": [...], "tol": 1e-3, "end_margin": 0.5},
            {"kind": "surface_area"},
            {"kind": "elem_min_edge", "exclude": [[x,y,z]], "radius": 1.0, "below": 0.3},  # per-element shortest edge                                     # Gauss area of all 2D elements (shell meshes)
            {"kind": "types"}],                                           # element type name -> count, by dimension
         "inp": "path/mesh.inp", "deck_queries": [                        # optional, on the CalculiX deck
            {"kind": "deck_sets"},                                        # every ELSET / NSET / SURFACE with sizes, NSET bboxes
            {"kind": "deck_nodes_in_box", "box": [x0,y0,z0,x1,y1,z1]}]}  # nodes strictly inside a box
    out: {"probe": "mesh_controls", "results": [...one object per query...]}

Edge lengths use corner nodes only (mid-side nodes of quadratic elements are ignored). Entity tags are the ones of the
.msh file, which mesh0 writes from the same gmsh model as the topology report, so a tag resolved by a locator on the
topology is the tag here (checked by the suite on a face with a known area).
"""
from __future__ import annotations

import json
import sys
from typing import Any

import numpy as np

EDGES = {
    "tet": [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],
    "hex": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
    "wedge": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
    "pyr": [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)],
    "tri": [(0, 1), (1, 2), (2, 0)],
    "quad": [(0, 1), (1, 2), (2, 3), (3, 0)],
    "line": [(0, 1)],
}


def family(name: str) -> str | None:
    n = name.lower()
    for key, fam in (("tetra", "tet"), ("hexa", "hex"), ("prism", "wedge"), ("pyramid", "pyr"), ("triangle", "tri"),
                     ("quadrangle", "quad"), ("line", "line")):
        if n.startswith(key):
            return fam
    return None


def stats(a: np.ndarray) -> dict[str, Any] | None:
    a = a[np.isfinite(a)]
    if a.size == 0:
        return None
    return {"n": int(a.size), "min": float(a.min()), "p10": float(np.percentile(a, 10)), "median": float(np.median(a)),
            "mean": float(a.mean()), "p90": float(np.percentile(a, 90)), "max": float(a.max())}


class Mesh:
    def __init__(self, gmsh: Any):
        self.g = gmsh
        tags, coords, _ = gmsh.model.mesh.getNodes()
        order = np.argsort(tags)
        self.ntags = np.asarray(tags, dtype=np.int64)[order]
        self.xyz = np.asarray(coords, dtype=float).reshape(-1, 3)[order]

    def idx(self, node_tags: Any) -> np.ndarray:
        return np.searchsorted(self.ntags, np.asarray(node_tags, dtype=np.int64))

    def blocks(self, dim: int, tag: int = -1):
        """(family, corners[n, k], element tags, type name) per element type on an entity (or all of a dimension)."""
        g = self.g
        types, etags, enodes = g.model.mesh.getElements(dim, tag)
        for t, et, en in zip(types, etags, enodes):
            name, _, _, nn, _, nprim = g.model.mesh.getElementProperties(int(t))
            fam = family(name)
            conn = self.idx(en).reshape(len(et), nn)[:, :nprim]
            yield fam, conn, np.asarray(et, dtype=np.int64), name

    def edge_lengths(self, blocks) -> np.ndarray:
        out = []
        for fam, conn, _, _ in blocks:
            if fam not in EDGES:
                continue
            for a, b in EDGES[fam]:
                out.append(np.linalg.norm(self.xyz[conn[:, a]] - self.xyz[conn[:, b]], axis=1))
        return np.concatenate(out) if out else np.zeros(0)


def q_entity_h(m: Mesh, q: dict[str, Any]) -> dict[str, Any]:
    dim, tag = int(q["dim"]), int(q["tag"])
    g = m.g
    if dim == 0:
        # edges of every element (any dimension) that uses the vertex's mesh node
        ntags, coords, _ = g.model.mesh.getNodes(0, tag, includeBoundary=True)
        if len(ntags) == 0:
            return {"edge_length": None, "elements": 0, "note": "no mesh node on this vertex"}
        node = int(m.idx([ntags[0]])[0])
        lens = []
        top = max(d for d, _ in g.model.getEntities()) if g.model.getEntities() else 3
        for fam, conn, _, _ in m.blocks(top):
            hit = np.any(conn == node, axis=1)
            if fam in EDGES and hit.any():
                c = conn[hit]
                for a, b in EDGES[fam]:
                    use = (c[:, a] == node) | (c[:, b] == node)
                    lens.append(np.linalg.norm(m.xyz[c[use, a]] - m.xyz[c[use, b]], axis=1))
        arr = np.concatenate(lens) if lens else np.zeros(0)
        return {"edge_length": stats(arr), "node_xyz": [float(v) for v in m.xyz[node]]}
    blocks = list(m.blocks(dim, tag))
    n = int(sum(len(b[2]) for b in blocks))
    return {"edge_length": stats(m.edge_lengths(blocks)), "elements": n, "types": {b[3]: int(len(b[2])) for b in blocks}}


def q_near_h(m: Mesh, q: dict[str, Any]) -> dict[str, Any]:
    p = np.asarray(q["point"], float)
    r = float(q["radius"])
    dim = int(q.get("dim", 3))
    sel = []
    for fam, conn, et, name in m.blocks(dim):
        c = m.xyz[conn].mean(axis=1)
        hit = np.linalg.norm(c - p, axis=1) <= r
        if hit.any():
            sel.append((fam, conn[hit], et[hit], name))
    n = int(sum(len(b[2]) for b in sel))
    return {"edge_length": stats(m.edge_lengths(sel)), "elements": n}


def q_ray(m: Mesh, q: dict[str, Any]) -> dict[str, Any]:
    """Elements crossed along a segment: consecutive runs of one element, with their type and length on the segment."""
    g = m.g
    o = np.asarray(q["origin"], float)
    d = np.asarray(q["direction"], float)
    d = d / np.linalg.norm(d)
    L = float(q["length"])
    n = int(q.get("samples", 2000))
    dim = int(q.get("dim", 3))
    names: dict[int, str] = {}
    runs: list[dict[str, Any]] = []
    misses = 0
    step = L / n
    for i in range(n):
        s = (i + 0.5) * step
        p = o + s * d
        try:
            etag, etype, *_ = g.model.mesh.getElementByCoordinates(float(p[0]), float(p[1]), float(p[2]), dim, bool(q.get("strict", True)))
        except Exception:  # noqa: BLE001 - outside the mesh
            misses += 1
            continue
        if int(etype) not in names:
            names[int(etype)] = g.model.mesh.getElementProperties(int(etype))[0]
        if runs and runs[-1]["element"] == int(etag):
            runs[-1]["length"] += step
            runs[-1]["end"] = s + step / 2
        else:
            runs.append({"element": int(etag), "type": names[int(etype)], "start": s - step / 2, "end": s + step / 2, "length": step})
    return {"runs": [{k: (round(v, 6) if isinstance(v, float) else v) for k, v in r.items()} for r in runs],
            "outside_samples": misses, "step": step}


def q_nodes_on_segment(m: Mesh, q: dict[str, Any]) -> dict[str, Any]:
    a = np.asarray(q["a"], float)
    b = np.asarray(q["b"], float)
    tol = float(q.get("tol", 1e-6))
    margin = float(q.get("end_margin", 0.0))
    ab = b - a
    L = float(np.linalg.norm(ab))
    t = np.clip((m.xyz - a) @ ab / (L * L), 0.0, 1.0)
    dist = np.linalg.norm(m.xyz - (a + t[:, None] * ab), axis=1)
    s = t * L
    on = (dist <= tol) & (s > margin) & (s < L - margin)
    return {"nodes": int(on.sum()), "length": L}


def q_elem_min_edge(m: Mesh, q: dict[str, Any]) -> dict[str, Any]:
    """Shortest corner edge of each volume element, optionally only for elements whose centroid is farther than
    `radius` from every point of `exclude` (e.g. the small CAD features that force short edges)."""
    dim = int(q.get("dim", 3))
    ex = np.asarray(q.get("exclude") or [], float).reshape(-1, 3)
    r = float(q.get("radius", 0.0))
    below = q.get("below")
    mins = []
    for fam, conn, _, _ in m.blocks(dim):
        if fam not in EDGES:
            continue
        L = np.column_stack([np.linalg.norm(m.xyz[conn[:, a]] - m.xyz[conn[:, b]], axis=1) for a, b in EDGES[fam]]).min(axis=1)
        if len(ex):
            c = m.xyz[conn].mean(axis=1)
            far = np.min(np.linalg.norm(c[:, None, :] - ex[None, :, :], axis=2), axis=1) > r
            L = L[far]
        mins.append(L)
    arr = np.concatenate(mins) if mins else np.zeros(0)
    out: dict[str, Any] = {"min_edge": stats(arr), "elements": int(arr.size)}
    if below is not None:
        out["below"] = int((arr < float(below)).sum())
    return out


def q_surface_area(m: Mesh, q: dict[str, Any]) -> dict[str, Any]:
    g = m.g
    area = 0.0
    types: dict[str, int] = {}
    for t in g.model.mesh.getElementTypes(2):
        name = g.model.mesh.getElementProperties(int(t))[0]
        tags, _ = g.model.mesh.getElementsByType(int(t))
        if len(tags) == 0:
            continue
        types[name] = int(len(tags))
        lc, w = g.model.mesh.getIntegrationPoints(int(t), "Gauss6")
        _, det, _ = g.model.mesh.getJacobians(int(t), lc)
        area += float(np.abs(np.asarray(det).reshape(len(tags), len(w))).dot(np.asarray(w)).sum())
    return {"area": area, "types": types}


def q_types(m: Mesh, q: dict[str, Any]) -> dict[str, Any]:
    g = m.g
    out: dict[str, dict[str, int]] = {}
    for dim in (1, 2, 3):
        for t in g.model.mesh.getElementTypes(dim):
            name = g.model.mesh.getElementProperties(int(t))[0]
            tags, _ = g.model.mesh.getElementsByType(int(t))
            out.setdefault(str(dim), {})[name] = int(len(tags))
    return {"types": out}


QUERIES = {"entity_h": q_entity_h, "near_h": q_near_h, "ray": q_ray, "nodes_on_segment": q_nodes_on_segment,
           "surface_area": q_surface_area, "elem_min_edge": q_elem_min_edge, "types": q_types}


def deck_queries(path: str, queries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from tests.agentic.oracles.inp_parse import parse

    d = parse(path)
    index = d.node_index()
    out: list[dict[str, Any]] = []
    for q in queries:
        if q["kind"] == "deck_sets":
            nsets = {}
            for name, ids in d.nsets.items():
                xyz = d.coords[[index[int(i)] for i in ids if int(i) in index]] if len(ids) else np.zeros((0, 3))
                nsets[name] = {"nodes": int(len(ids)), "bbox": (xyz.min(axis=0).tolist() + xyz.max(axis=0).tolist()) if len(xyz) else None}
            out.append({"kind": "deck_sets", "elsets": {k: int(len(v)) for k, v in d.elsets.items()}, "nsets": nsets,
                        "surfaces": {k: int(len(v.get("faces") or v.get("nodes") or [])) for k, v in d.surfaces.items()},
                        "ties": len(d.ties), "types": {b.type: int(len(b.ids)) for b in d.blocks}, "nodes": int(len(d.node_ids))})
        elif q["kind"] == "deck_nodes_in_box":
            b = np.asarray(q["box"], float)
            inside = np.all((d.coords > b[:3]) & (d.coords < b[3:]), axis=1)
            out.append({"kind": "deck_nodes_in_box", "nodes": int(inside.sum())})
        else:
            out.append({"kind": q.get("kind"), "error": "unknown deck query"})
    return out


def run(args: dict[str, Any]) -> dict[str, Any]:
    if not args.get("msh"):
        return {"probe": "mesh_controls", "results": [], "deck": deck_queries(args["inp"], args.get("deck_queries", []))}
    import gmsh

    gmsh.initialize(readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.open(args["msh"])
        m = Mesh(gmsh)
        out = []
        for q in args.get("queries", []):
            try:
                out.append({"kind": q["kind"], **QUERIES[q["kind"]](m, q)})
            except Exception as e:  # noqa: BLE001 - reported per query
                out.append({"kind": q.get("kind"), "error": f"{type(e).__name__}: {e}"})
        deck = deck_queries(args["inp"], args.get("deck_queries", [])) if args.get("inp") else []
        return {"probe": "mesh_controls", "results": out, "deck": deck}
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    try:
        print(json.dumps(run(json.load(sys.stdin))))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"probe": "mesh_controls", "error": f"{type(e).__name__}: {e}"}))
        sys.exit(2)

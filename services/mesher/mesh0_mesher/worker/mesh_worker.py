"""Mesh job: geometry -> settings -> gmsh -> quality/statistics -> viewer buffers -> solver exports.

Usage: python -m mesh0_mesher.worker.mesh_worker <job_dir>
input.json: {"source_path", "filename", "settings": MeshSettings, "out_dir", "mode": "mesh"|"estimate",
             "body_names": {tag: name}, "mesh_name": str}
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np

from ..models import MeshSettings
from . import ipc
from .binary import pack
from .elements import CCX_SUPPORTED, FAMILY, GMSH_TYPES, face_keys, hash_keys, to_abaqus
from .geometry_io import init_gmsh, load_geometry, model_bbox
from .inp_writer import write_inp
from .quality import compute_metrics, summarize, worst_elements
from .sizing import apply_global, build_fields, layer_heights

EXPORTS = {"inp": "mesh.inp", "msh": "mesh.msh", "vtk": "mesh.vtk", "unv": "mesh.unv", "bdf": "mesh.bdf"}


# ----------------------------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------------------------
def _entity_sets():
    import gmsh

    return (
        {t for _, t in gmsh.model.getEntities(2)},
        {t for _, t in gmsh.model.getEntities(1)},
        {t for _, t in gmsh.model.getEntities(3)},
        {t for _, t in gmsh.model.getEntities(0)},
    )


def _prism_layers(settings: MeshSettings, face_tags: set[int], warnings: list[str]) -> dict[int, list[int]]:
    """Extrude true boundary layers from selected faces. Returns {original volume: [replacement volumes]}."""
    import gmsh

    replaced: dict[int, list[int]] = {}
    controls = [c for c in settings.inflation_controls if c.enabled and c.method == "prism_layers"]
    if not controls:
        return replaced
    vols = [t for _, t in gmsh.model.getEntities(3)]
    for v in vols:
        bnd = gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False)
        vfaces = sorted({abs(t) for _, t in bnd})
        sel: list[int] = []
        first, growth, nlay = None, None, None
        for c in controls:
            if c.scope == "body" and any(e.tag == v for e in c.entities):
                sel = vfaces
            else:
                sel += [e.tag for e in c.entities if e.tag in vfaces]
            if sel and first is None:
                first, growth, nlay = c.first_layer_thickness, c.growth_rate, c.num_layers
        sel = sorted(set(sel))
        if not sel or first is None:
            continue
        whole = len(sel) == len(vfaces)
        heights = layer_heights(first, growth, nlay)
        try:
            ext = gmsh.model.geo.extrudeBoundaryLayer([(2, f) for f in sel], [1] * nlay, heights, recombine=whole)
            tops = [ext[i] for i in range(len(ext) - 1) if ext[i][0] == 2 and ext[i + 1][0] == 3]
            bl_vols = [e[1] for e in ext if e[0] == 3]
            gmsh.model.geo.synchronize()
            gmsh.model.removeEntities([(3, v)], recursive=False)
            if whole:
                loop_faces = [t for _, t in tops]
            else:
                b2 = gmsh.model.getBoundary([(3, t) for t in bl_vols], combined=True, oriented=False, recursive=False)
                lateral = [abs(t) for _, t in b2 if abs(t) not in {tt[1] for tt in tops} and abs(t) not in sel]
                inner = [f for f in vfaces if f not in sel]
                loop_faces = inner + [t for _, t in tops] + lateral
            sl = gmsh.model.geo.addSurfaceLoop(loop_faces)
            nv = gmsh.model.geo.addVolume([sl])
            gmsh.model.geo.synchronize()
            replaced[v] = bl_vols + [nv]
            ipc.log(f"Inflation: {nlay} layers on {len(sel)} face(s) of body {v} ({'prisms' if whole else 'tetrahedral layers'})")
            if not whole:
                warnings.append(
                    f"Body {v}: inflation on a subset of faces produces tetrahedral layers (prisms need the full body surface)."
                )
        except Exception as e:
            warnings.append(f"Body {v}: prism layers failed ({e}); meshed without inflation layers.")
            ipc.log(f"Inflation failed on body {v}: {e}", "warning")
    return replaced


def _physical_groups(settings: MeshSettings, body_names: dict[int, str], replaced: dict[int, list[int]], warnings: list[str]) -> dict[str, Any]:
    import gmsh

    gmsh.model.removePhysicalGroups()
    groups: dict[str, Any] = {"bodies": [], "selections": []}
    body_tags = sorted({t for _, t in gmsh.model.getEntities(3)})
    assigned: set[int] = set()
    for orig, name in body_names.items():
        tags = replaced.get(int(orig), [int(orig)])
        tags = [t for t in tags if t in body_tags]
        if not tags:
            continue
        pg = gmsh.model.addPhysicalGroup(3, tags, name=f"Body_{name}")
        groups["bodies"].append({"tag": int(orig), "name": name, "physical": pg, "volumes": tags})
        assigned.update(tags)
    for t in body_tags:
        if t not in assigned:
            pg = gmsh.model.addPhysicalGroup(3, [t], name=f"Body_{t}")
            groups["bodies"].append({"tag": t, "name": f"Body {t}", "physical": pg, "volumes": [t]})
    for sel in settings.named_selections:
        bydim: dict[int, list[int]] = {}
        for e in sel.entities:
            bydim.setdefault(e.dim, []).append(e.tag)
        for dim, tags in bydim.items():
            existing = {t for _, t in gmsh.model.getEntities(dim)}
            tags = [t for t in tags if t in existing]
            if not tags:
                warnings.append(f"Named selection '{sel.name}': entities no longer exist after healing")
                continue
            gmsh.model.addPhysicalGroup(dim, tags, name=sel.name)
            groups["selections"].append({"name": sel.name, "dim": dim, "tags": tags})
    return groups


def _collect_mesh(order: int):
    """Gather nodes and element blocks (3D if present else 2D) in a compact numbering."""
    import gmsh

    ntags, coords, _ = gmsh.model.mesh.getNodes()
    ntags = np.asarray(ntags, dtype=np.int64)
    coords = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
    sorter = np.argsort(ntags)
    ntags_sorted = ntags[sorter]
    coords = coords[sorter]
    # compact id: position in sorted tags (+1 for 1-based solver ids)

    def compact(tags: np.ndarray) -> np.ndarray:
        return np.searchsorted(ntags_sorted, tags)

    dim = 3 if gmsh.model.getEntities(3) and len(gmsh.model.mesh.getElements(3)[0]) else 2
    etypes, etags, enodes = gmsh.model.mesh.getElements(dim)
    blocks = []
    for et, tg, nd in zip(etypes, etags, enodes):
        et = int(et)
        if et not in GMSH_TYPES:
            continue
        ccx, _, nn, nc, _ = GMSH_TYPES[et]
        tg = np.asarray(tg, dtype=np.int64)
        conn = compact(np.asarray(nd, dtype=np.int64)).reshape(len(tg), nn)
        blocks.append({"gmsh_type": et, "ccx": ccx, "tags": tg, "conn": conn, "corners": nc, "nodes": nn, "dim": dim})
    # order: tets, hexes, wedges, pyramids, then 2D
    rank = {4: 0, 11: 0, 5: 1, 17: 1, 12: 1, 6: 2, 18: 2, 13: 2, 7: 3, 19: 3, 14: 3}
    blocks.sort(key=lambda b: rank.get(b["gmsh_type"], 9))
    off = 0
    for b in blocks:
        b["offset"] = off
        off += len(b["tags"])
    return coords, ntags_sorted, blocks, dim


def _skin(blocks, dim: int, coords: np.ndarray, ntags_sorted: np.ndarray):
    """Boundary faces of the volume mesh -> triangles, parent element, local face, geometric face tag."""
    import gmsh

    if dim == 3:
        all_keys, all_local, all_parent, all_nn = [], [], [], []
        for b in blocks:
            fam = FAMILY[b["gmsh_type"]]
            corners = b["conn"][:, : b["corners"]] + 1  # 1-based for hashing (0 = padding)
            keys, local = face_keys(corners, fam)
            nf = len(keys) // len(corners)
            all_keys.append(keys)
            all_local.append(local)
            all_parent.append(np.repeat(np.arange(len(corners)) + b["offset"], nf))
        keys = np.concatenate(all_keys)
        local = np.concatenate(all_local)
        parent = np.concatenate(all_parent)
        h = hash_keys(keys)
        uniq, idx, counts = np.unique(h, return_index=True, return_counts=True)
        bidx = idx[counts == 1]
        bkeys = keys[bidx]
        bparent = parent[bidx]
        blocal = local[bidx]
        bhash = h[bidx]
    else:
        bkeys = np.zeros((0, 4), dtype=np.int64)
        bparent = np.zeros(0, dtype=np.int64)
        blocal = np.zeros(0, dtype=np.int8)
        bhash = np.zeros(0, dtype=np.uint64)

    # map geometric faces -> boundary faces using the 2D elements of each surface entity
    order = np.argsort(bhash)
    bhash_sorted = bhash[order]
    tris, tri_face, tri_elem, tri_local, tri_flag = [], [], [], [], []
    surf_elem_blocks = []  # for surface-only meshes
    face_elements: dict[int, np.ndarray] = {}
    for _, f in gmsh.model.getEntities(2):
        etypes, etags, enodes = gmsh.model.mesh.getElements(2, f)
        for et, tg, nd in zip(etypes, etags, enodes):
            et = int(et)
            if et not in GMSH_TYPES:
                continue
            nn, nc = GMSH_TYPES[et][2], GMSH_TYPES[et][3]
            nd = np.searchsorted(ntags_sorted, np.asarray(nd, dtype=np.int64)).reshape(-1, nn)
            corners = nd[:, :nc]
            if dim == 3:
                key = np.zeros((len(corners), 4), dtype=np.int64)
                key[:, 4 - nc:] = np.sort(corners + 1, axis=1)
                hh = hash_keys(key)
                pos = np.searchsorted(bhash_sorted, hh)
                pos = np.clip(pos, 0, max(0, len(bhash_sorted) - 1))
                ok = (len(bhash_sorted) > 0) & (bhash_sorted[pos] == hh)
                if not np.any(ok):
                    continue  # interior interface between bodies: not part of the skin
                corners = corners[ok]
                par = bparent[order[pos[ok]]]
                loc = blocal[order[pos[ok]]]
            else:
                par = np.full(len(corners), 0xFFFFFFFF, dtype=np.int64)
                loc = np.zeros(len(corners), dtype=np.int8)
            if nc == 3:
                tris.append(corners)
                tri_flag.append(np.zeros(len(corners), dtype=np.uint8))
                tri_face.append(np.full(len(corners), f, dtype=np.uint32))
                tri_elem.append(par)
                tri_local.append(loc)
            else:
                q = corners
                tris.append(np.concatenate([q[:, [0, 1, 2]], q[:, [0, 2, 3]]]))
                tri_flag.append(np.concatenate([np.full(len(q), 1, np.uint8), np.full(len(q), 2, np.uint8)]))
                tri_face.append(np.full(2 * len(q), f, dtype=np.uint32))
                tri_elem.append(np.concatenate([par, par]))
                tri_local.append(np.concatenate([loc, loc]))
            face_elements.setdefault(f, [])
            face_elements[f].append(np.stack([par, loc], axis=1))
    def cat(parts, dtype, shape):
        return np.concatenate(parts).astype(dtype) if parts else np.zeros(shape, dtype=dtype)
    skin = {
        "tris": cat(tris, np.uint32, (0, 3)),
        "face": cat(tri_face, np.uint32, (0,)),
        "elem": cat(tri_elem, np.uint32, (0,)),
        "flag": cat(tri_flag, np.uint8, (0,)),
    }
    face_elements = {f: np.concatenate(v) for f, v in face_elements.items()}
    return skin, face_elements


def _estimate(diag: float, hmax: float, settings: MeshSettings) -> dict[str, Any]:
    """Cheap estimate from the surface mesh: N3D ~ k * V * (T/A)^1.5 for a size-graded tet mesh."""
    import gmsh

    etypes, etags, _ = gmsh.model.mesh.getElements(2)
    T = int(sum(len(t) for t in etags))
    vols = gmsh.model.getEntities(3)
    V = sum(float(gmsh.model.occ.getMass(3, v)) for _, v in vols) if vols else 0.0
    faces = gmsh.model.getEntities(2)
    A = sum(float(gmsh.model.occ.getMass(2, f)) for _, f in faces) or 1.0
    gs = settings.global_settings
    if gs.element_type.startswith("surface") or V <= 0:
        n_el = T
        n_nodes = int(T * (0.55 if gs.element_order == 1 else 2.1))
    else:
        n_tet = 1.4 * V * (T / A) ** 1.5  # calibrated on gmsh HXT meshes of the bundled samples
        # interior coarsening: surface refinement does not extend to the core
        n_tet = max(T, int(n_tet))
        if gs.element_type == "hexahedral":
            n_el = n_tet * 4
            n_nodes = int(n_el * (1.1 if gs.element_order == 1 else 4.2))
        else:
            n_el = n_tet
            n_nodes = int(n_el * (0.2 if gs.element_order == 1 else 1.4))
    return {"surface_elements": T, "elements": int(n_el), "nodes": int(n_nodes), "volume": V, "area": A}


# ----------------------------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------------------------
def main(job_dir: str) -> None:
    import gmsh

    t_start = time.time()
    inp = json.loads(Path(job_dir, "input.json").read_text())
    settings = MeshSettings.model_validate(inp.get("settings", {}))
    gs = settings.global_settings
    mode = inp.get("mode", "mesh")
    out_dir = Path(inp["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    body_names = {int(k): v for k, v in (inp.get("body_names") or {}).items()}
    warnings: list[str] = []

    init_gmsh(threads=gs.threads, verbosity=4)
    gmsh.option.setNumber("General.Terminal", 1)  # gmsh's own log lines are relayed by the service
    try:
        gmsh.model.add("mesh")
        ipc.progress(2, "import", f"Importing {inp['filename']}")
        notes = load_geometry(inp["source_path"], settings.healing)
        warnings += notes.get("warnings", [])
        bbox, diag = model_bbox()

        # restrict to selected bodies
        if settings.bodies:
            keep = set(settings.bodies)
            drop = [(3, t) for _, t in gmsh.model.getEntities(3) if t not in keep]
            if drop:
                gmsh.model.removeEntities(drop, recursive=True)
        want_volume = gs.element_type in ("tetrahedral", "hexahedral") and bool(gmsh.model.getEntities(3))
        if gs.element_type in ("tetrahedral", "hexahedral") and not gmsh.model.getEntities(3):
            warnings.append("No solid body available; generating a surface mesh instead.")

        for vt in settings.virtual_topology:
            try:
                gmsh.model.mesh.setCompound(vt.dim, vt.tags)
            except Exception as e:
                warnings.append(f"Virtual topology '{vt.name}' ignored: {e}")

        sizes = apply_global(gs, diag, want_volume)
        face_tags, edge_tags, vol_tags, vertex_tags = _entity_sets()
        notes_f = build_fields(settings, sizes["hmax"], sizes["hmin"], face_tags, edge_tags, vol_tags, vertex_tags)
        warnings += notes_f
        ipc.log(f"Global size: max {sizes['hmax']:.4g}, min {sizes['hmin']:.4g} (model diagonal {diag:.4g})")

        if mode == "estimate":
            ipc.progress(20, "estimate", "Surface meshing for estimate")
            gmsh.option.setNumber("Mesh.ElementOrder", 1)
            gmsh.model.mesh.generate(2)
            est = _estimate(diag, sizes["hmax"], settings)
            est["hmax"], est["hmin"] = sizes["hmax"], sizes["hmin"]
            ipc.progress(100, "done", "Estimate ready")
            ipc.result(estimate=est, seconds=round(time.time() - t_start, 3), warnings=warnings)
            return

        replaced: dict[int, list[int]] = {}
        order = gs.element_order
        if want_volume and any(c.enabled and c.method == "prism_layers" for c in settings.inflation_controls):
            if gs.element_type == "hexahedral":
                warnings.append("Prism inflation layers are not combined with hexahedral subdivision; layers skipped.")
            else:
                ipc.progress(8, "surface", "Surface meshing before inflation layers")
                gmsh.option.setNumber("Mesh.ElementOrder", 1)
                gmsh.model.mesh.generate(2)
                replaced = _prism_layers(settings, face_tags, warnings)
                gmsh.option.setNumber("Mesh.ElementOrder", order)

        groups = _physical_groups(settings, body_names, replaced, warnings)

        ipc.progress(10, "meshing", "Meshing")
        t_mesh = time.time()
        gmsh.model.mesh.generate(3 if want_volume else 2)
        if want_volume and gs.element_type == "hexahedral":
            # subdivision happens inside generate(); nothing else to do
            pass
        mesh_seconds = time.time() - t_mesh
        ipc.progress(72, "quality", "Computing quality metrics")

        coords, ntags_sorted, blocks, dim = _collect_mesh(order)
        if not blocks:
            raise RuntimeError("Mesher produced no elements")
        if want_volume:
            for _, v in gmsh.model.getEntities(3):
                et_v, _, _ = gmsh.model.mesh.getElements(3, v)
                if len(et_v) == 0:
                    warnings.append(f"Volume {v} produced no elements (open shell or failed boundary recovery); check the geometry for gaps.")
        type_blocks = [{"gmsh_type": b["gmsh_type"], "tags": b["tags"], "dim": b["dim"], "corners": b["conn"][:, : b["corners"]]} for b in blocks]
        arrays, qwarn = compute_metrics(type_blocks, order, coords)
        warnings += qwarn
        n_elem = sum(len(b["tags"]) for b in blocks)
        # centroids on corner nodes
        cent = np.concatenate([coords[b["conn"][:, : b["corners"]]].mean(axis=1) for b in blocks])
        type_names = np.concatenate([np.full(len(b["tags"]), b["ccx"]) for b in blocks])
        quality = summarize(arrays)
        worst = worst_elements(arrays, cent, type_names)

        ipc.progress(80, "skin", "Extracting surface skin")
        skin, face_elements = _skin(blocks, dim, coords, ntags_sorted)

        # element -> body index
        elem_body = np.zeros(n_elem, dtype=np.uint16)
        per_body = []
        if dim == 3:
            tag_index = {}
            for b in blocks:
                tag_index[b["gmsh_type"]] = (b["tags"], b["offset"])
            for bi, g in enumerate(groups["bodies"]):
                count = 0
                for v in g["volumes"]:
                    et, tg, _ = gmsh.model.mesh.getElements(3, v)
                    for e, t in zip(et, tg):
                        e = int(e)
                        if e not in tag_index:
                            continue
                        tags, off = tag_index[e]
                        pos = np.searchsorted(tags, np.asarray(t, dtype=np.int64))
                        pos = np.clip(pos, 0, len(tags) - 1)
                        ok = tags[pos] == np.asarray(t, dtype=np.int64)
                        elem_body[off + pos[ok]] = bi
                        count += int(ok.sum())
                per_body.append({"tag": g["tag"], "name": g["name"], "elements": count})

        ipc.progress(86, "export", "Writing solver files")
        exports: list[str] = []
        # --- CalculiX deck ---
        inp_blocks = []
        first = 1
        for b in blocks:
            conn = to_abaqus(b["conn"], b["gmsh_type"]) + 1
            inp_blocks.append({"ccx": b["ccx"], "conn": conn, "elset": f"ALL_{b['ccx']}", "first_id": first})
            first += len(conn)
        body_elsets: dict[str, np.ndarray] = {}
        for bi, g in enumerate(groups["bodies"]):
            body_elsets[f"BODY_{g['name']}"] = np.nonzero(elem_body == bi)[0] + 1
        node_sets: dict[str, np.ndarray] = {}
        elsets: dict[str, np.ndarray] = dict(body_elsets)
        surfaces: dict[str, list[tuple[int, int]]] = {}
        for s in groups["selections"]:
            nodes_in = []
            for t in s["tags"]:
                nt, _, _ = gmsh.model.mesh.getNodes(s["dim"], t, includeBoundary=True)
                nodes_in.append(np.searchsorted(ntags_sorted, np.asarray(nt, dtype=np.int64)) + 1)
            node_sets[s["name"]] = np.unique(np.concatenate(nodes_in)) if nodes_in else np.zeros(0, dtype=np.int64)
            if s["dim"] == 2 and dim == 3:
                fl = [face_elements[t] for t in s["tags"] if t in face_elements]
                if fl:
                    fe = np.concatenate(fl)
                    fe = fe[fe[:, 0] != 0xFFFFFFFF]
                    surfaces[s["name"]] = [(int(e) + 1, int(l) + 1) for e, l in np.unique(fe, axis=0)]
            if s["dim"] == 3:
                tags_set = set(s["tags"])
                sel_idx = [bi for bi, g in enumerate(groups["bodies"]) if g["tag"] in tags_set or any(v in tags_set for v in g["volumes"])]
                if sel_idx:
                    elsets[s["name"]] = np.nonzero(np.isin(elem_body, sel_idx))[0] + 1
        info = write_inp(str(out_dir / EXPORTS["inp"]), heading=f"mesh0 - {inp.get('mesh_name', 'mesh')} - {inp['filename']}",
                         nodes=coords, blocks=inp_blocks, node_sets=node_sets, element_sets=elsets, surfaces=surfaces)
        exports.append("inp")
        if info["skipped_types"]:
            warnings.append(f"Element types not supported by CalculiX were left out of the .inp: {', '.join(info['skipped_types'])}")
        # --- other formats via gmsh ---
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.option.setNumber("Mesh.Binary", 0)
        gmsh.option.setNumber("Mesh.MshFileVersion", 4.1)
        for fmt in ("msh", "vtk", "unv", "bdf"):
            try:
                gmsh.write(str(out_dir / EXPORTS[fmt]))
                exports.append(fmt)
            except Exception as e:
                warnings.append(f"Export {fmt} failed: {e}")

        ipc.progress(94, "pack", "Packing viewer buffers")
        buffers: dict[str, np.ndarray] = {"nodes": coords.astype(np.float32)}
        type_meta = []
        for b in blocks:
            name = f"conn_{b['gmsh_type']}"
            buffers[name] = b["conn"][:, : b["corners"]].astype(np.uint32)
            type_meta.append({"gmsh_type": b["gmsh_type"], "ccx": b["ccx"], "count": int(len(b["tags"])), "corners": int(b["corners"]),
                              "nodes_per_element": int(b["nodes"]), "offset": int(b["offset"]), "buffer": name, "dim": b["dim"]})
        for k, a in arrays.items():
            buffers[f"q_{k}"] = np.nan_to_num(a, nan=0.0, posinf=1e6, neginf=-1e6).astype(np.float32)
        buffers["elemBody"] = elem_body
        buffers["skinTris"] = skin["tris"]
        buffers["skinFace"] = skin["face"]
        buffers["skinElem"] = skin["elem"]
        buffers["skinFlag"] = skin["flag"]
        element_counts: dict[str, int] = {}
        for b in blocks:
            element_counts[b["ccx"]] = element_counts.get(b["ccx"], 0) + int(len(b["tags"]))
        wall = time.time() - t_start
        meta = {
            "kind": "mesh", "dim": dim, "order": order, "types": type_meta, "num_nodes": int(len(coords)), "num_elements": int(n_elem),
            "bbox": [float(v) for v in bbox], "bodies": per_body, "skin_triangles": int(len(skin["tris"])),
        }
        (out_dir / "mesh.m0b").write_bytes(pack(buffers, meta))
        summary = {
            "num_nodes": int(len(coords)), "num_elements": int(n_elem), "element_counts": element_counts, "per_body": per_body,
            "quality": quality, "worst_elements": worst, "wall_seconds": round(wall, 3), "mesh_seconds": round(mesh_seconds, 3),
            "cpu_cores": gs.threads, "exports": exports, "warnings": warnings, "bbox": [float(v) for v in bbox],
            "dim": dim, "order": order, "sizes": sizes, "skin_triangles": int(len(skin["tris"])),
            "selections": [{"name": s["name"], "dim": s["dim"], "count": len(s["tags"])} for s in groups["selections"]],
        }
        (out_dir / "summary.json").write_text(json.dumps(summary))
        ipc.progress(100, "done", f"{n_elem:,} elements, {len(coords):,} nodes")
        ipc.result(summary=summary, seconds=round(wall, 3))
    except Exception as e:
        ipc.error(f"{type(e).__name__}: {e}", traceback=traceback.format_exc(), warnings=warnings)
        sys.exit(2)
    finally:
        try:
            gmsh.finalize()
        except Exception:
            pass


if __name__ == "__main__":
    main(sys.argv[1])

"""Geometry job: import -> heal -> topology report -> small-feature detection -> viewport tessellation.

Usage: python -m mesh0_mesher.worker.geometry_worker <job_dir>
job_dir/input.json: {"source_path": str, "filename": str, "healing": HealingSettings, "out_dir": str}
Writes out_dir/topology.json and out_dir/tess.m0b; emits JSON-lines events on stdout.

Large assemblies on the instanced path (worker/instanced.py, Wave A PR-A2) are reported from the kernel's prototypes:
out_dir also gets prepared.brep / .json / .npz, a "ready" event says that topology.json and tess.m0b can be used
("geometry ready"), and the interface checks run afterwards as a follow-on stage that rewrites topology.json (see
instanced_job).
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Callable

import numpy as np

from ..models import HealingSettings
from . import ipc
from .binary import pack
from .geometry_io import Stages, entity_name, init_gmsh, load_geometry, model_bbox


def _mass(dim: int, tag: int) -> float:
    try:
        import gmsh

        return float(gmsh.model.occ.getMass(dim, tag))
    except Exception:
        return 0.0


def _center(dim: int, tag: int) -> list[float]:
    import gmsh

    try:
        return [float(v) for v in gmsh.model.occ.getCenterOfMass(dim, tag)]
    except Exception:
        bb = gmsh.model.getBoundingBox(dim, tag)
        return [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]


def _bbox_center(bb: list[float]) -> list[float]:
    return [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]


def unique_body_names(bodies: list[dict]) -> None:
    """Bodies sharing a name (patterned parts, unnamed STEP solids) get ' (2)', ' (3)' ... suffixes."""
    seen: dict[str, int] = {}
    taken = {b["name"] for b in bodies}
    for b in bodies:
        n = seen.get(b["name"], 0) + 1
        seen[b["name"]] = n
        if n > 1:
            k = n
            while f"{b['name']} ({k})" in taken:
                k += 1
            b["name"] = f"{b['name']} ({k})"
            taken.add(b["name"])


NS_PREFIX = "NS_"


def cad_named_selections(bodies: list[dict], faces: list[dict] | None = None) -> list[dict]:
    """Bodies whose CAD (STEP product) name starts with NS_ are named-selection tags: NS_<x> -> selection <x> holding
    every body tagged with it. Read before unique_body_names, so repeated tags group instead of getting suffixes.

    faces (kernel path, where the file's face names are read): faces named NS_<x> become the face selection <x>, every
    face with that name in it (a named face of a part placed 12 times gives 12 faces). A face selection whose name a
    body selection already has is called "<x> (faces)"."""
    out: dict[str, list[int]] = {}
    for b in bodies:
        name = b["name"]
        if name.startswith(NS_PREFIX) and name[len(NS_PREFIX):].strip():
            out.setdefault(name[len(NS_PREFIX):].strip(), []).append(int(b["tag"]))
    selections = [{"name": k, "dim": 3, "tags": v} for k, v in out.items()]
    by_face: dict[str, list[int]] = {}
    for f in faces or []:
        name = (f.get("name") or "").strip()
        if name.startswith(NS_PREFIX) and name[len(NS_PREFIX):].strip():
            by_face.setdefault(name[len(NS_PREFIX):].strip(), []).append(int(f["tag"]))
    selections += [{"name": f"{k} (faces)" if k in out else k, "dim": 2, "tags": v} for k, v in by_face.items()]
    return selections


LABEL_RTOL = 1e-6   # a body or face of the report is the one the file labels: size, and centre as a fraction of the diagonal


def apply_kernel_labels(bodies: list[dict], faces: list[dict], labels: list[dict], diag: float) -> dict:
    """Kernel path without instancing: put the names and colours the STEP file gives (geometry_io._kernel_labels) on
    the bodies and faces of the final gmsh model. gmsh may have healed, fragmented or renumbered them since, so each
    labelled body is found again by volume and centre of mass and each labelled face, within that body, by area and
    centre (LABEL_RTOL); what is not found keeps its default name. Returns the counts that were matched."""
    from .instanced import clean_name

    face_by_tag = {f["tag"]: f for f in faces}
    free = list(bodies)
    hit_bodies = hit_faces = want_faces = 0
    for lab in labels:
        want_faces += len(lab["faces"])
        body = next((b for b in free if abs(b["volume"] - lab["volume"]) <= LABEL_RTOL * max(abs(lab["volume"]), 1e-300)
                     and math.dist(b["centroid"], lab["centroid"]) <= LABEL_RTOL * diag), None)
        if body is None:
            continue
        free.remove(body)
        hit_bodies += 1
        name = clean_name(lab.get("name"), "")
        if name:
            body["name"] = name
        if lab.get("color"):
            body["color"] = lab["color"]
        own = [face_by_tag[t] for t in body["face_tags"] if t in face_by_tag]
        for lf in lab["faces"]:
            face = next((f for f in own if abs(f["area"] - lf["area"]) <= LABEL_RTOL * max(abs(lf["area"]), 1e-300)
                         and math.dist(f["centroid"], lf["centroid"]) <= LABEL_RTOL * diag), None)
            if face is None:
                continue
            hit_faces += 1
            if lf.get("name"):
                face["name"] = lf["name"]
            if lf.get("color"):
                face["color"] = lf["color"]
    return {"bodies": hit_bodies, "bodies_in_file": len(labels), "faces": hit_faces, "faces_labelled_in_file": want_faces}


def tight_model_bbox(fallback: list[float]) -> list[float]:
    """Model box for the topology report from OCC's triangulation-based bounds (F-9).

    OCC's default bounding box of a doubly curved face (A05's torus) is padded by its control polygon, 5.8 mm on a
    R60/r10 torus. With Geometry.OCCBoundsUseStl the box comes from the face triangulation and is tight. Only the
    report uses it: sizing keeps model_bbox()'s diagonal. Setting the option triangulates the shapes, which changes
    later loose boxes too, so call this after every other box of the report has been read; the option is restored.
    """
    import gmsh

    try:
        old = gmsh.option.getNumber("Geometry.OCCBoundsUseStl")
    except Exception:
        return fallback
    try:
        gmsh.option.setNumber("Geometry.OCCBoundsUseStl", 1)
        bb = [float(v) for v in gmsh.model.getBoundingBox(-1, -1)]
        if len(bb) != 6 or not all(math.isfinite(v) for v in bb) or any(bb[i] > bb[i + 3] for i in range(3)):
            return fallback
        return bb
    except Exception:
        return fallback
    finally:
        gmsh.option.setNumber("Geometry.OCCBoundsUseStl", old)


def _inertia(dim: int, tag: int) -> list[float]:
    """Inertia tensor about the centre of mass for unit density (OCC GProp), row-major 3x3."""
    try:
        import gmsh

        return [float(v) for v in gmsh.model.occ.getMatrixOfInertia(dim, tag)]
    except Exception:
        return []


def analyze_topology(filename: str, fmt: str, healing: HealingSettings, notes: dict, source_path: str = "") -> dict:
    """The topology report of the model in gmsh."""
    bbox, diag = model_bbox()
    rows = gmsh_rows(notes)
    labels = (notes.get("kernel") or {}).pop("labels", None)
    if labels:
        notes["kernel"]["labelled"] = apply_kernel_labels(rows["bodies"], rows["faces"], labels, diag)
    cad_selections = cad_named_selections(rows["bodies"], rows["faces"])
    unique_body_names(rows["bodies"])
    # F-9: the reported model box is tight (triangulation bounds); `diag` (sizing, thresholds) stays the loose OCC
    # box read above. Last, because it triangulates the model (see tight_model_bbox). Large assemblies skip it (112 s
    # on 1,607 bodies): main() takes their box from the display tessellation instead.
    if notes.get("source_kind") == "cad" and not notes.get("large_assembly"):
        bbox = tight_model_bbox(bbox)
    return topology_report(filename, fmt, healing, notes, bbox, diag, rows, cad_selections)


def gmsh_rows(notes: dict) -> dict[str, list[dict]]:
    """bodies / faces / edges / vertices rows of the topology report, read from the model in gmsh."""
    import gmsh

    bodies, faces, edges, vertices = [], [], [], []
    body_of_face: dict[int, list[int]] = {}
    is_cad = notes.get("source_kind") == "cad"
    # mesh sources: mass properties from the closed triangle shells (mesh_shell, divergence theorem; F-8)
    shell = notes.get("mesh_shell") or {}
    shell_bodies, shell_faces, shell_edges = shell.get("bodies", {}), shell.get("faces", {}), shell.get("edges", {})

    vol_ents = gmsh.model.getEntities(3)
    for i, (d, t) in enumerate(vol_ents):
        bnd = gmsh.model.getBoundary([(d, t)], combined=False, oriented=False, recursive=False)
        ftags = sorted({abs(x[1]) for x in bnd})
        # combined=False: shared edges would cancel out in a combined boundary of a closed shell
        ebnd = gmsh.model.getBoundary([(2, f) for f in ftags], combined=False, oriented=False, recursive=False)
        etags = sorted({abs(x[1]) for x in ebnd})
        for f in ftags:
            body_of_face.setdefault(f, []).append(t)
        sb = shell_bodies.get(t)
        area = sum(_mass(2, f) for f in ftags) if is_cad else (sb["area"] if sb else 0.0)
        bodies.append({
            "tag": t,
            "name": entity_name(d, t, f"Body {i + 1}"),
            "volume": _mass(3, t) if is_cad else (sb["volume"] if sb else 0.0),
            "area": area,
            "bbox": [float(v) for v in gmsh.model.getBoundingBox(d, t)],
            "centroid": _center(d, t) if is_cad else (list(sb["centroid"]) if sb else [0, 0, 0]),
            "inertia": _inertia(d, t) if is_cad else (list(sb["inertia"]) if sb else []),
            "face_tags": ftags,
            "edge_tags": etags,
        })
    for d, t in gmsh.model.getEntities(2):
        down = gmsh.model.getBoundary([(d, t)], combined=False, oriented=False, recursive=False)
        fbb = [float(v) for v in gmsh.model.getBoundingBox(d, t)]
        faces.append({
            "tag": t,
            "type": gmsh.model.getType(d, t),
            "area": _mass(2, t) if is_cad else (shell_faces[t]["area"] if t in shell_faces else 0.0),
            "body_tags": body_of_face.get(t, []),
            "edge_tags": sorted({abs(x[1]) for x in down}),
            "bbox": fbb,
            "centroid": _center(d, t) if is_cad else (list(shell_faces[t]["centroid"]) if t in shell_faces else _bbox_center(fbb)),
        })

    for d, t in gmsh.model.getEntities(1):
        up, down = gmsh.model.getAdjacencies(d, t)
        ebb = [float(v) for v in gmsh.model.getBoundingBox(d, t)]
        edges.append({
            "tag": t,
            "type": gmsh.model.getType(d, t),
            "length": _mass(1, t) if is_cad else shell_edges.get(t, 0.0),
            "face_tags": [int(x) for x in up],
            "vertex_tags": [int(x) for x in down],
            "bbox": ebb,
            "centroid": _center(d, t) if is_cad else _bbox_center(ebb),
        })

    for d, t in gmsh.model.getEntities(0):
        up, _ = gmsh.model.getAdjacencies(d, t)
        bb = gmsh.model.getBoundingBox(d, t)
        vertices.append({"tag": t, "xyz": [float(bb[0]), float(bb[1]), float(bb[2])], "edge_tags": [int(x) for x in up]})

    return {"bodies": bodies, "faces": faces, "edges": edges, "vertices": vertices}


def topology_report(filename: str, fmt: str, healing: HealingSettings, notes: dict, bbox: list[float], diag: float,
                    rows: dict[str, list[dict]], cad_selections: list[dict],
                    interfaces: tuple[list[dict], list[dict]] | None = None) -> dict:
    """The topology report from the entity rows (gmsh_rows, or the kernel's rows on the instanced path): small
    features, interfaces, suggested sizes, warnings. interfaces: (interfaces, gaps) when the caller has them or
    fills them in later (the instanced path's follow-on stage); otherwise they are built here from the model in gmsh."""
    bodies, faces, edges, vertices = rows["bodies"], rows["faces"], rows["edges"], rows["vertices"]
    is_cad = notes.get("source_kind") == "cad"

    # ---- small feature detection -------------------------------------------------------
    thr = healing.small_feature_fraction * diag
    small = []
    length_by_tag = {e["tag"]: e["length"] for e in edges}
    if is_cad:
        for e in edges:
            if 0 < e["length"] < thr:
                small.append({
                    "kind": "short_edge", "dim": 1, "tag": e["tag"], "value": e["length"], "threshold": thr,
                    "hint": "Short edge forces tiny elements nearby. Consider merging adjacent faces (virtual topology) or a local minimum size.",
                })
        for f in faces:
            if f["area"] <= 0:
                continue
            perim = sum(length_by_tag.get(et, 0.0) for et in f["edge_tags"])
            if f["area"] < thr * thr:
                small.append({
                    "kind": "small_face", "dim": 2, "tag": f["tag"], "value": f["area"], "threshold": thr * thr,
                    "hint": "Very small face. It will be captured by small elements; merge it into a neighbour if it is not structurally relevant.",
                })
            elif perim > 0 and f["area"] / (perim * perim) < 0.006:
                small.append({
                    "kind": "sliver_face", "dim": 2, "tag": f["tag"], "value": f["area"] / (perim * perim), "threshold": 0.006,
                    "hint": "Sliver face (very high aspect ratio). Expect poorly shaped elements unless it is merged or refined.",
                })
        for b in bodies:
            if 0 < b["volume"] < thr ** 3:
                small.append({
                    "kind": "tiny_body", "dim": 3, "tag": b["tag"], "value": b["volume"], "threshold": thr ** 3,
                    "hint": "Tiny body; probably a modelling artefact.",
                })

    line_warnings: list[str] = []
    if interfaces is None:
        interfaces, gaps = build_interfaces(notes, faces, bodies, diag, max(healing.tolerance, 1e-7 * diag), line_warnings,
                                            budget=notes.get("interface_budget"))
    else:
        interfaces, gaps = interfaces

    # ---- suggested sizing ------------------------------------------------------------
    # identical to the automatic sizing at the default fineness (see sizing.resolve_sizes)
    from ..models import GlobalMeshSettings
    from .sizing import resolve_sizes

    defaults = GlobalMeshSettings()
    sugg_max, sugg_min = resolve_sizes(defaults, diag)
    total_volume = sum(b["volume"] for b in bodies)
    suggested = {
        "max_size": round(sugg_max, 4),
        "min_size": round(sugg_min, 4),
        "curvature_normal_angle": defaults.curvature_normal_angle,
        "growth_rate": defaults.growth_rate,
        "estimated_elements_default": int(total_volume / (0.14 * (sugg_max * 0.65) ** 3)) if total_volume > 0 else 0,
    }

    if is_cad:
        # virtual topology 2.0: strip faces and short edges the merge_faces / collapse_edges operations would suppress
        # at the automatic limit; the key is absent when there are none
        from .virtual_topology import suggest

        vt = suggest(faces, edges, diag)
        if vt:
            suggested["virtual_topology"] = vt

    declared = notes.get("declared_units")
    units = notes.get("units") or healing.target_unit
    scale = float(notes.get("scale", 1.0))
    warnings_extra = list(line_warnings)
    if fmt in (".step", ".stp") and declared is None and healing.source_unit == "auto":
        warnings_extra.append("No length unit declared in the file; assuming millimetres. Set the source unit in Healing & units if that is wrong.")
    elif fmt not in (".step", ".stp", ".iges", ".igs") and healing.source_unit == "auto":
        warnings_extra.append(f"{fmt.upper().lstrip('.')} files carry no length unit; numbers were read as millimetres.")
    return {
        "source_filename": filename,
        "format": fmt,
        "units": units,
        "source_units": declared,
        "scale_applied": scale,
        "bbox": bbox,
        "diagonal": diag,
        "bodies": bodies,
        "faces": faces,
        "edges": edges,
        "vertices": vertices,
        "small_features": small,
        "interfaces": interfaces,
        "gaps": gaps,
        "cad_named_selections": cad_selections,
        "healing_applied": healing.model_dump(),
        "stats": {
            "bodies": len(bodies), "faces": len(faces), "edges": len(edges), "vertices": len(vertices),
            "volume": total_volume, "area": sum(b["area"] for b in bodies),
            "small_features": len(small),
            "interfaces": len(interfaces), "overlaps": sum(1 for i in interfaces if i["kind"] == "overlap"), "gaps": len(gaps),
            "fragmented": bool(notes.get("fragmented", False)),
            "large_assembly": bool(notes.get("large_assembly", False)),
            "stage_seconds": notes.get("stage_seconds", {}),
            "source_kind": notes.get("source_kind", "cad"),
        },
        "suggested": suggested,
        "warnings": list(notes.get("warnings", [])) + warnings_extra,
        "operations": list(notes.get("operations", [])),
        "kernel": notes.get("kernel"),
        "defeature": notes.get("defeature"),
        "virtual_topology": notes.get("virtual_topology"),
        "sweep": None,   # filled by the geometry job (worker/sweep_report.py) once the bodies have their sweep classes
        "thin_wall": None,   # the same for the walls of the bodies (worker/thinwall_report.py)
        "fasteners": None,   # filled by the geometry job (worker/fastener_report.py): candidates and pre-selected groups
    }


def build_interfaces(notes: dict, faces: list[dict], bodies: list[dict], diag: float, touch: float | None = None,
                     warnings: list[str] | None = None, budget: float | None = None) -> tuple[list[dict], list[dict]]:
    """Interfaces and gaps between bodies, in the tags of the final (merged / fragmented) model.

    Overlaps and gaps come from the checks before merging (geometry_io.detect_interference), whose bodies are found
    again by fingerprint (volume + centre of mass). Contacts are the faces two final bodies share; an overlap region
    that became its own body is reported with its overlap, not as two contacts.

    Touching bodies that were not fragmented get the area of their coincident faces from the live gmsh model; touching
    bodies with no common area that meet along an edge are a line contact (non-manifold edge): no interface, one
    warning in `warnings`. touch defaults to 1e-7 of the diagonal.

    budget (seconds, large-assembly mode): the contact areas and line-contact checks of touching bodies stop when it
    is spent; the remaining touching pairs are listed as contacts without faces or area, and a warning says so."""
    from .groups import body_contact_area, common_edge_length

    touch = max(touch or 0.0, 1e-7 * diag)
    inter = notes.get("interference") or {"pairs": [], "bodies": {}}
    area_of = {f["tag"]: f["area"] for f in faces}
    faces_of = {b["tag"]: b["face_tags"] for b in bodies}
    finals = [(b["tag"], [b["volume"], *b["centroid"]]) for b in bodies]

    def match(fp: list[float]) -> int | None:
        for tag, g in finals:
            if abs(g[0] - fp[0]) <= 1e-5 * max(fp[0], 1e-30) and math.dist(g[1:], fp[1:]) <= 1e-5 * diag:
                return tag
        return None

    untraced: set[int] = set()

    def final(t: int) -> int | None:
        info = inter["bodies"].get(t) or inter["bodies"].get(str(t)) or {}
        for fp in info.get("pieces", []):
            m = match(fp)
            if m is not None:
                return m
        m = match(info["full"]) if info.get("full") else None
        if m is not None:
            return m
        if t in faces_of:
            return t
        # PR-D7: the body was merged away and none of its pieces is a final body (a merge that changed it beyond its
        # fingerprints). Its old tag names nothing now ("Unknown model region with tag 1" on a pilot duct).
        untraced.add(int(t))
        return None

    interfaces: list[dict] = []
    gaps: list[dict] = []
    overlap_bodies: set[int] = set()
    touching: list[tuple[int, int]] = []
    deadline = time.monotonic() + budget if budget is not None else math.inf
    unmeasured: list[tuple[int, int]] = []
    for p in inter["pairs"]:
        a, b = final(p["a"]), final(p["b"])
        if a is None or b is None:
            continue
        if p["kind"] == "overlap":
            shared = sorted({m for m in (match(fp) for fp in p["region"]) if m is not None and m not in (a, b)})
            overlap_bodies.update(shared)
            ftags = sorted({f for s in shared for f in faces_of.get(s, [])})
            interfaces.append({
                "id": f"overlap-{min(a, b)}-{max(a, b)}", "kind": "overlap", "body_a": min(a, b), "body_b": max(a, b), "face_tags": ftags,
                "area": sum(area_of.get(f, 0.0) for f in ftags), "volume": p["volume"], "overlap_bodies": shared,
            })
        elif p["kind"] == "gap":
            pa, pb = (p["point_a"], p["point_b"]) if a <= b else (p["point_b"], p["point_a"])
            gaps.append({"body_a": min(a, b), "body_b": max(a, b), "distance": p["distance"], "point_a": pa, "point_b": pb})
        elif p["kind"] == "contact":
            touching.append((min(a, b), max(a, b)))
            if notes.get("fragmented") or a == b:
                continue
            # touching bodies that were not fragmented share no faces: their meshes will not be conformal there.
            # Their coincident faces give the contact area (faces_a / faces_b are each body's own faces).
            if time.monotonic() > deadline:
                unmeasured.append((min(a, b), max(a, b)))
                continue
            fa, fb, area = body_contact_area(min(a, b), max(a, b), touch, diag)
            if area > 0:
                interfaces.append({"id": f"contact-{min(a, b)}-{max(a, b)}", "kind": "contact", "body_a": min(a, b), "body_b": max(a, b),
                                   "face_tags": sorted(set(fa + fb)), "area": area, "volume": 0.0, "overlap_bodies": [], "faces_a": fa, "faces_b": fb})

    contacts: dict[tuple[int, int], list[int]] = {}
    for f in faces:
        bt = f["body_tags"]
        if len(bt) == 2 and not (overlap_bodies & set(bt)):
            contacts.setdefault((min(bt), max(bt)), []).append(f["tag"])
    seen = {i["id"] for i in interfaces}
    for (a, b), ftags in sorted(contacts.items()):
        if f"contact-{a}-{b}" in seen:
            continue
        interfaces.append({"id": f"contact-{a}-{b}", "kind": "contact", "body_a": a, "body_b": b, "face_tags": sorted(ftags),
                           "area": sum(area_of.get(f, 0.0) for f in ftags), "volume": 0.0, "overlap_bodies": []})
    for t in notes.get("ties") or []:
        # touching bodies of different share-topology groups: coincident faces, tied in the solver deck
        if f"contact-{t['a']}-{t['b']}" in seen:
            continue
        interfaces.append({"id": f"contact-{t['a']}-{t['b']}", "kind": "contact", "body_a": t["a"], "body_b": t["b"],
                           "face_tags": sorted(t["faces_a"] + t["faces_b"]), "area": t["area"], "volume": 0.0, "overlap_bodies": [],
                           "tied": True, "faces_a": t["faces_a"], "faces_b": t["faces_b"]})
    seen = {i["id"] for i in interfaces}
    for a, b in sorted(set(unmeasured)):
        interfaces.append({"id": f"contact-{a}-{b}", "kind": "contact", "body_a": a, "body_b": b, "face_tags": [],
                           "area": 0.0, "volume": 0.0, "overlap_bodies": [], "faces_a": [], "faces_b": []})
    if untraced and warnings is not None:
        n = sum(1 for p in inter["pairs"] if int(p["a"]) in untraced or int(p["b"]) in untraced)
        warnings.append(f"{n} overlap, contact or gap pair{'s' if n != 1 else ''} found before the bodies were merged "
                        f"could not be followed into the merged model ({len(untraced)} "
                        f"bod{'ies' if len(untraced) != 1 else 'y'} of the file changed beyond recognition in the merge) "
                        f"and {'are' if n != 1 else 'is'} not listed under Interfaces.")
    if unmeasured and warnings is not None:
        warnings.append(f"Contact faces and areas were found for {len(set(touching)) - len(set(unmeasured))} of "
                        f"{len(set(touching))} touching body pairs (large-assembly mode: {budget:g} s budget); the "
                        "other contacts are listed without faces or area.")
    seen = {i["id"] for i in interfaces}
    for a, b in sorted(set(touching)):
        if f"contact-{a}-{b}" in seen or a in overlap_bodies or b in overlap_bodies:
            continue
        if time.monotonic() > deadline:
            break
        # touching without a common area: an edge (line contact, non-manifold) or a point
        length, _ = common_edge_length(a, b, touch, 1e-7 * diag)
        if length > 0 and warnings is not None:
            warnings.append(f"Line contact (non-manifold edge): bodies {a} and {b} touch only along an edge "
                            f"({length:.6g} long). No contact face: a conformal mesh shares the edge's nodes, a tie "
                            f"or contact between them transfers no load there.")
    interfaces.sort(key=lambda i: (i["kind"] != "overlap", i["body_a"], i["body_b"]))
    gaps.sort(key=lambda g: (g["body_a"], g["body_b"]))
    return interfaces, gaps


# Wave D PR-D7 (finding C8-3, the import crash of fc_duct_circular_bend_reduction): gmsh's surface mesher repairs a
# face whose boundary polygon crosses itself (a ring or strip narrower than the chord error of its own curves: the
# 0.4 mm end ring of that duct's insulation, 850 mm across) by splitting the 1D mesh of the curves around it
# ("intersections in the 1D mesh", "splitting those edges and trying again"). The faces on the other side of those
# curves read the same 1D mesh on other threads at that moment: a data race that ends with a face without triangles
# or with signal 11 (4 of 6 imports on two threads, 0 of 8 on one). So the narrow faces are meshed first, on one
# thread, and the rest in parallel on what is then a settled 1D mesh (Mesh.MeshOnlyEmpty); a parallel pass in which
# gmsh still reports the repair is thrown away and done again on one thread.
ONE_D_REPAIR_MARK = "intersections in the 1D mesh"
NARROW_MARGIN = 2.0


def narrow_face_limit(per_circle: float) -> float:
    """Area / perimeter^2 under which a face counts as narrow for a tessellation of per_circle segments per turn. A
    curve of length L meshed with at least two segments has a chord error of at most pi L / (8 per_circle); a face
    whose mean width 2 A / P is under NARROW_MARGIN times that, with L = P / 2, may have a boundary polygon that
    crosses itself. A strip longer than 51 widths at 40 per turn."""
    return NARROW_MARGIN * math.pi / (32.0 * max(float(per_circle), 1.0))


def narrow_faces(faces: list[int], per_circle: float) -> list[int]:
    """The CAD faces of `faces` under narrow_face_limit: area and boundary length by the kernel. A face that cannot be
    measured (not an OpenCASCADE entity) is not listed."""
    import gmsh

    limit = narrow_face_limit(per_circle)
    lengths: dict[int, float] = {}
    out = []
    for f in faces:
        try:
            area = float(gmsh.model.occ.getMass(2, f))
            perimeter = 0.0
            for _, e in gmsh.model.getBoundary([(2, f)], combined=False, oriented=False, recursive=False):
                e = abs(int(e))
                if e not in lengths:
                    lengths[e] = float(gmsh.model.occ.getMass(1, e))
                perimeter += lengths[e]
        except Exception:
            continue
        if perimeter > 0 and area < limit * perimeter ** 2:
            out.append(f)
    return out


def _generate_display_mesh(faces: list[int], retry: bool = True, per_circle: float | None = None,
                           log: Callable[..., None] | None = None) -> tuple[set[int], list[str]]:
    """generate(2) on `faces`, skipping the faces gmsh cannot mesh: an error names the face ("Impossible to mesh
    periodic surface 1"), which is hidden (Mesh.MeshOnlyVisible) before the next try. Returns the skipped faces and
    the errors.

    retry=False (models above the display budget, where one pass takes minutes): keep what the first pass meshed;
    gmsh meshes the other faces before it reports the error, and the faces left without triangles are named.

    per_circle (the tessellation's segments per turn; with retry, on more than one thread): the narrow faces
    (narrow_faces) are meshed first on one thread and the others in parallel after them, and a parallel pass in which
    gmsh re-split curves is done again on one thread (see ONE_D_REPAIR_MARK above)."""
    import gmsh

    skipped: set[int] = set()
    errors: list[str] = []
    threads = int(gmsh.option.getNumber("General.NumThreads"))
    guard = bool(retry and per_circle and threads > 1)
    serial = set(narrow_faces(faces, per_circle)) if guard else set()
    if serial and log is not None:
        log(f"Display mesh: {len(serial)} narrow face(s) of {len(faces)} are meshed first, on one thread")
    all_faces = gmsh.model.getEntities(2)
    # faces of the model that were not asked for are not meshed (PR-D7: the wrap asks for the faces of its source
    # only; the narrow end rings of the pilot duct, which lie between two bodies, are not among them and crashed
    # the parallel pass all the same)
    others = {t for _, t in all_faces} - set(faces)
    hidden_before = [(2, t) for t in sorted(others) if not gmsh.model.getVisibility(2, t)]

    def show(tags: set[int] | None) -> None:
        """Mesh only `tags` (None: every face asked for) without the skipped faces."""
        hidden = set(skipped) | others | (set(faces) - tags if tags is not None else set())
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1 if hidden else 0)
        gmsh.model.setVisibility(all_faces, 1)
        if hidden:
            gmsh.model.setVisibility([(2, t) for t in sorted(hidden)], 0)

    def one_pass(parallel: bool) -> bool:
        """Mesh every face that is not skipped. True: a parallel pass in which gmsh re-split curves."""
        if not guard:
            show(None)
            gmsh.model.mesh.generate(2)
            return False
        first = serial - skipped if parallel else None
        gmsh.option.setNumber("General.NumThreads", 1)
        if first is not None and not first:
            pass                                    # no narrow face: one parallel pass
        else:
            show(first)
            gmsh.model.mesh.generate(2)
            if first is None or first >= set(faces) - skipped:
                return False
        gmsh.option.setNumber("General.NumThreads", threads)
        gmsh.option.setNumber("Mesh.MeshOnlyEmpty", 1 if first else 0)
        show(None)
        gmsh.logger.start()
        try:
            gmsh.model.mesh.generate(2)
        finally:
            lines = gmsh.logger.get()
            gmsh.logger.stop()
            gmsh.option.setNumber("Mesh.MeshOnlyEmpty", 0)
        return any(ONE_D_REPAIR_MARK in line for line in lines)

    parallel = True
    try:
        for _ in range(2 * len(faces) + 2):
            try:
                if one_pass(parallel):
                    parallel = False
                    if log is not None:
                        log("Display mesh: gmsh re-split curves of a face during the parallel pass; meshing the faces "
                            "again on one thread")
                    gmsh.model.mesh.clear()
                    continue
                break
            except Exception as e:
                errors.append(str(e))
                if not retry:
                    break
                m = re.search(r"surface (\d+)", str(e))
                tag = int(m.group(1)) if m else None
                if tag is None or tag in skipped or tag not in faces:
                    break  # no face to blame: keep what was meshed
                skipped.add(tag)
                gmsh.model.mesh.clear()
    finally:
        gmsh.option.setNumber("General.NumThreads", threads)
        gmsh.option.setNumber("Mesh.MeshOnlyEmpty", 0)
        gmsh.model.setVisibility(all_faces, 1)
        if hidden_before:
            gmsh.model.setVisibility(hidden_before, 0)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 0)
    return skipped, errors


# Display tessellation budget: models up to this many faces keep the full-detail settings; above it the curvature
# resolution and the minimum size coarsen with sqrt(faces / DISPLAY_FULL_DETAIL_FACES). Measured on krc_actuator
# (27,798 faces): full detail 421 s, 10.05 M triangles, 2.8 GB; budgeted (16 per circle, min diag / 503) 121 s,
# 2.80 M triangles, 1.3 GB. Coarser settings (12 / diag / 400) crashed gmsh's parallel 2D meshing on that model (not on
# one thread): main() announces the stage so the job is relaunched once on one thread if it dies there.
DISPLAY_FULL_DETAIL_FACES = 2000


def display_tessellation_sizes(diag: float, n_faces: int) -> dict[str, float]:
    """Curvature resolution (elements per 2 pi) and min / max sizes of the display tessellation for a model of n_faces
    faces: the full-detail settings up to DISPLAY_FULL_DETAIL_FACES faces, coarser above with k = sqrt(faces / budget):
    40 / k^0.7 elements per circle (at least 8) and a minimum size of diag / (1500 / k^0.83) (at most diag / 200)."""
    k = math.sqrt(max(n_faces, 1) / DISPLAY_FULL_DETAIL_FACES)
    if k <= 1:
        return {"curvature": 40, "max_size": diag / 30, "min_size": diag / 1500}
    return {"curvature": max(8, round(40 / k ** 0.7)), "max_size": diag / 30,
            "min_size": diag / max(200.0, 1500.0 / k ** 0.83)}


def _with_embedded_nodes(face: int, ntags, coords: np.ndarray, params) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The face's nodes (tags, xyz, uv) with those of the curves and points embedded in it appended; uv of the added
    nodes from the face's parametrisation. Unchanged for a face with nothing embedded."""
    import gmsh

    ntags = np.asarray(ntags, dtype=np.int64)
    params = np.asarray(params, dtype=np.float64)
    try:
        embedded = [(int(d), int(t)) for d, t in gmsh.model.mesh.getEmbedded(2, face) if d < 2]
    except Exception:
        return ntags, coords, params
    if not embedded:
        return ntags, coords, params
    have = set(ntags.tolist())
    add_tags: list[int] = []
    add_xyz: list[np.ndarray] = []
    for d, t in embedded:
        try:
            tags, xyz, _ = gmsh.model.mesh.getNodes(d, t, includeBoundary=True)
        except Exception:
            continue
        xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
        for n, c in zip(np.asarray(tags, dtype=np.int64).tolist(), xyz):
            if n not in have:
                have.add(n)
                add_tags.append(n)
                add_xyz.append(c)
    if not add_tags:
        return ntags, coords, params
    extra = np.asarray(add_xyz, dtype=np.float64)
    try:
        uv = np.asarray(gmsh.model.getParametrization(2, face, extra.ravel()), dtype=np.float64)
        if uv.size != 2 * len(extra) or params.size != 2 * len(ntags):
            raise ValueError
        params = np.concatenate([params, uv])
    except Exception:
        params = np.zeros(0)    # no parametric normals for this face: tessellate() takes them from the triangles
    return np.concatenate([ntags, np.asarray(add_tags, dtype=np.int64)]), np.concatenate([coords, extra]), params


def tessellate(diag: float, warnings: list[str] | None = None, mesh_source: bool = False) -> tuple[dict[str, np.ndarray], dict]:
    """Coarse curvature-adapted surface mesh used only for display + picking.

    Fault tolerant per face, so a display problem never fails an import (F-4): a face gmsh cannot mesh, or whose
    triangles cannot be read, is left out and named in a warning (appended to warnings and logged).

    mesh_source: the faces already carry the input triangles (geometry_io.build_mesh_source); they are drawn as they
    are, with normals from the triangles, instead of re-meshing the discrete surfaces (F-38)."""
    import gmsh

    face_tags = [f for _, f in gmsh.model.getEntities(2)]
    sizes = display_tessellation_sizes(diag, len(face_tags))
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", sizes["curvature"])
    gmsh.option.setNumber("Mesh.MeshSizeMax", sizes["max_size"])
    gmsh.option.setNumber("Mesh.MeshSizeMin", sizes["min_size"])
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
    gmsh.option.setNumber("Mesh.Algorithm", 6)
    gmsh.option.setNumber("Mesh.ElementOrder", 1)
    gmsh.option.setNumber("Mesh.Optimize", 0)
    errors: list[str] = []
    if not mesh_source:
        _, errors = _generate_display_mesh(face_tags, retry=len(face_tags) <= DISPLAY_FULL_DETAIL_FACES,
                                           per_circle=sizes["curvature"], log=ipc.log)

    positions, normals, indices, face_of_vertex = [], [], [], []
    face_ranges = []
    missing: list[int] = []
    vcount = 0
    icount = 0
    for f in face_tags:
        try:
            ntags, coords, params = gmsh.model.mesh.getNodes(2, f, includeBoundary=True, returnParametricCoord=True)
        except Exception:
            missing.append(f)
            continue
        if len(ntags) == 0:
            missing.append(f)
            continue
        coords = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
        try:
            etypes, etags, enodes = gmsh.model.mesh.getElements(2, f)
        except Exception:
            missing.append(f)
            continue
        if not mesh_source:
            # curves and points that lie inside the face (internal edges of the B-Rep, embedded by gmsh): its triangles
            # use their nodes too (PR-D7: the duct face that an end plane of a flange crosses was "not drawn")
            ntags, coords, params = _with_embedded_nodes(f, ntags, coords, params)
        sorted_tags = np.sort(np.asarray(ntags, dtype=np.int64))
        perm = np.argsort(np.asarray(ntags, dtype=np.int64))
        tris = []
        for et, en in zip(etypes, enodes):
            en = np.asarray(en, dtype=np.int64)
            if et == 2:
                tris.append(en.reshape(-1, 3))
            elif et == 3:
                q = en.reshape(-1, 4)
                tris.append(np.concatenate([q[:, [0, 1, 2]], q[:, [0, 2, 3]]], axis=0))
        if not tris:
            missing.append(f)
            continue
        tri = np.concatenate(tris, axis=0)
        pos = np.searchsorted(sorted_tags, tri)
        if np.any(pos >= len(sorted_tags)) or np.any(sorted_tags[np.minimum(pos, len(sorted_tags) - 1)] != tri):
            missing.append(f)  # a triangle node that is not on the face: corrupt display mesh
            continue
        tri_local = perm[pos]
        # normals from parametrisation, oriented to agree with the triangle winding
        try:
            if mesh_source:
                raise ValueError  # facet normals: the parametrisation of a discrete face is not its surface normal
            nrm = np.asarray(gmsh.model.getNormal(f, params), dtype=np.float64).reshape(-1, 3)
            if nrm.shape[0] != coords.shape[0]:
                raise ValueError
        except Exception:
            nrm = np.zeros_like(coords)
        p0, p1, p2 = coords[tri_local[:, 0]], coords[tri_local[:, 1]], coords[tri_local[:, 2]]
        fn = np.cross(p1 - p0, p2 - p0)
        # accumulate geometric normals for vertices lacking a parametric normal
        acc = np.zeros_like(coords)
        for k in range(3):
            np.add.at(acc, tri_local[:, k], fn)
        bad = np.linalg.norm(nrm, axis=1) < 1e-12
        nrm[bad] = acc[bad]
        agree = np.sum(fn * (nrm[tri_local[:, 0]] + nrm[tri_local[:, 1]] + nrm[tri_local[:, 2]]), axis=1)
        if np.sum(agree) < 0:
            nrm = -nrm
        lens = np.linalg.norm(nrm, axis=1)
        lens[lens == 0] = 1
        nrm = nrm / lens[:, None]

        positions.append(coords.astype(np.float32))
        normals.append(nrm.astype(np.float32))
        indices.append((tri_local + vcount).astype(np.uint32).ravel())
        face_of_vertex.append(np.full(coords.shape[0], f, dtype=np.uint32))
        face_ranges.append({"tag": int(f), "start": int(icount), "count": int(tri_local.size)})
        vcount += coords.shape[0]
        icount += tri_local.size

    edge_pos, edge_ids, edge_ranges = [], [], []
    ecount = 0
    for d, e in gmsh.model.getEntities(1):
        try:
            etypes, etags, enodes = gmsh.model.mesh.getElements(1, e)
            segs = [np.asarray(en, dtype=np.int64).reshape(-1, 2) for et, en in zip(etypes, enodes) if et == 1]
            if not segs:
                continue
            seg = np.concatenate(segs, axis=0)
            ntags, coords, _ = gmsh.model.mesh.getNodes(1, e, includeBoundary=True)
        except Exception:
            continue
        ntags = np.asarray(ntags, dtype=np.int64)
        perm_e = np.argsort(ntags)
        coords = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
        pos_e = np.searchsorted(ntags[perm_e], seg)
        if np.any(pos_e >= len(ntags)) or np.any(ntags[perm_e][np.minimum(pos_e, len(ntags) - 1)] != seg):
            continue
        idx = perm_e[pos_e]
        pts = coords[idx.ravel()]
        edge_pos.append(pts.astype(np.float32))
        edge_ids.append(np.full(pts.shape[0], e, dtype=np.uint32))
        edge_ranges.append({"tag": int(e), "start": int(ecount), "count": int(pts.shape[0])})
        ecount += pts.shape[0]

    vert_pos, vert_tags = [], []
    for d, v in gmsh.model.getEntities(0):
        bb = gmsh.model.getBoundingBox(d, v)
        vert_pos.append([bb[0], bb[1], bb[2]])
        vert_tags.append(v)

    def cat(parts, dtype, width):
        if not parts:
            return np.zeros((0, width) if width > 1 else (0,), dtype=dtype)
        return np.concatenate(parts, axis=0).astype(dtype)

    buffers = {
        "positions": cat(positions, np.float32, 3),
        "normals": cat(normals, np.float32, 3),
        "indices": cat(indices, np.uint32, 1),
        "faceId": cat(face_of_vertex, np.uint32, 1),
        "edgePositions": cat(edge_pos, np.float32, 3),
        "edgeId": cat(edge_ids, np.uint32, 1),
        "vertexPositions": np.asarray(vert_pos, dtype=np.float32).reshape(-1, 3),
        "vertexTag": np.asarray(vert_tags, dtype=np.uint32),
    }
    meta = {"kind": "tessellation", "faces": face_ranges, "edges": edge_ranges, "triangles": int(icount // 3)}
    if missing:
        w = tessellation_warning(missing, errors)
        ipc.log(w, "warning")
        if warnings is not None:
            warnings.append(w)
    return buffers, meta


def tessellation_bbox(positions: np.ndarray, fallback: list[float]) -> list[float]:
    """Model box from the display tessellation's vertices, clipped to the (loose) OCC box `fallback`."""
    p = np.asarray(positions, dtype=np.float64).reshape(-1, 3)
    if not len(p) or not np.all(np.isfinite(p)):
        return fallback
    lo, hi = p.min(axis=0), p.max(axis=0)
    lo = np.maximum(lo, fallback[:3])
    hi = np.minimum(hi, fallback[3:])
    if np.any(lo > hi):
        return fallback
    return [float(v) for v in (*lo, *hi)]


def tessellation_warning(missing: list[int], errors: list[str]) -> str:
    """Warning naming the faces the display tessellation left out."""
    faces = ", ".join(str(f) for f in missing)
    why = f" (gmsh: {errors[0]})" if errors else ""
    return (f"{'Face' if len(missing) == 1 else 'Faces'} {faces} could not be tessellated for display and "
            f"{'is' if len(missing) == 1 else 'are'} not drawn{why}. Meshing {'it' if len(missing) == 1 else 'them'} "
            "will probably fail too.")


def main(job_dir: str) -> None:
    import gmsh

    t0 = time.time()
    inp = json.loads(Path(job_dir, "input.json").read_text())
    healing = HealingSettings.model_validate(inp.get("healing", {}))
    out_dir = Path(inp["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    # Sweep classes of the bodies (Wave B PR-B1) come from the OCP kernel. A helper child starts loading it now,
    # before gmsh has a thread, so the import neither waits for the kernel nor carries its memory.
    from . import fastener_report, sweep_report
    from .geometry_io import CAD_FORMATS, detect_format

    sweep_helper = sweep_report.Helper() if detect_format(inp["source_path"]) in CAD_FORMATS else None
    init_gmsh(threads=inp.get("threads", 2))
    try:
        gmsh.model.add("geometry")
        ipc.progress(5, "import", f"Importing {inp['filename']}")
        # each import stage reports progress (5-35 %, in pipeline order) and its elapsed seconds (F: pilot P1)
        import_steps = ["units", "kernel", "instances", "defeature", "import", "kernel_check", "synchronize", "pole_scan", "heal", "heal_keep", "sew",
                        "virtual_topology", "interfaces",
                        "duplicates", "operations", "groups", "fragment", "cleanup"]

        def on_start(name: str, label: str) -> None:
            k = import_steps.index(name) if name in import_steps else len(import_steps) - 1
            ipc.progress(5 + 30 * k / len(import_steps), "import", f"{label} ({time.time() - t0:.0f} s)")

        stages = Stages(ipc.log, on_start)
        def on_feature(done: int, total: int, label: str) -> None:
            k = import_steps.index("defeature")
            ipc.progress(5 + 30 * (k + done / max(total, 1)) / len(import_steps), "import",
                         f"Removing small features: {label} ({time.time() - t0:.0f} s)")

        threads = max(1, int(inp.get("threads", 2)))
        # prepared_dir: the shape after the defeature steps is written next to the other outputs; one that a previous
        # job left there for the same source and steps is reused (the instanced path does not use it here)
        notes = load_geometry(inp["source_path"], healing, detect_interfaces=True, operations=inp.get("operations") or [],
                              stages=stages, check_geometry=True, prepared_dir=str(out_dir), defer_gmsh=True, threads=threads,
                              on_progress=on_feature)
        for w in notes.get("warnings", []):
            ipc.log(w, "warning")
        stages.on_start = lambda name, label: None
        if notes.get("instanced") is not None:
            if sweep_helper is not None:
                sweep_helper.cancel()   # the instanced path has the kernel loaded and analyses its prototypes itself
            instanced_job(inp, healing, notes, stages, out_dir, t0, threads)
            return
        ipc.progress(35, "topology", "Analysing topology")
        with stages("topology", "Analysing topology"):
            topo = analyze_topology(inp["filename"], notes["format"], healing, notes, inp["source_path"])
        ipc.log(f"Topology: {topo['stats']['bodies']} bodies, {topo['stats']['faces']} faces, {topo['stats']['edges']} edges, "
                f"{topo['stats']['small_features']} small features flagged")
        # the model is written as BREP here and analysed by the helper while this process tessellates; nothing in
        # the model changes
        with stages("sweep_export", "Writing the bodies for the sweep analysis (BREP)"):
            try:
                sweep_job = sweep_report.GmshModelJob(topo, topo["diagonal"], notes, ipc.log, sweep_helper, thin_wall=True,
                                                      fasteners=True)
            except Exception as e:
                sweep_job = None
                topo["sweep"] = sweep_failed(topo["bodies"], e)
                topo["thin_wall"] = walls_failed(topo["bodies"], e)
                topo["fasteners"] = fastener_report.not_analysed("error", f"{type(e).__name__}: {e}")
        ipc.progress(55, "tessellate", "Tessellating for display")
        fb = inp.get("stage_fallback") or {}
        single = fb.get("stage") == "display_tessellation"
        if single:
            # the first attempt crashed in gmsh's parallel 2D meshing (jobs.py relaunched the job)
            gmsh.option.setNumber("General.NumThreads", 1)
            topo["warnings"].append("The display tessellation crashed with parallel surface meshing and was redone on one "
                                    "thread (slower). The geometry itself is not affected.")
        # every CAD model on more than one thread announces the stage (PR-D7; before, only models above the display
        # budget): a crash of gmsh's parallel surface meshing that the narrow-face pass of _generate_display_mesh did
        # not prevent costs one relaunch on one thread instead of the import
        announced = notes.get("source_kind") != "mesh" and not single and int(inp.get("threads", 2)) > 1
        if announced:
            ipc.emit("stage", stage="display_tessellation", fallback="single_thread", budget_s=None)
        with stages("tessellate", "Tessellating for display"):
            buffers, meta = tessellate(topo["diagonal"], topo["warnings"], mesh_source=notes.get("source_kind") == "mesh")
        if announced:
            ipc.emit("stage", stage=None, fallback=None, budget_s=None)
        if notes.get("large_assembly") and len(buffers["positions"]):
            # tight box from the display triangles (their nodes lie on the faces) instead of tight_model_bbox
            topo["bbox"] = tessellation_bbox(buffers["positions"], topo["bbox"])
        meta["bbox"] = topo["bbox"]
        if sweep_job is not None:
            with stages("sweep", "Finding sweepable bodies (OCP kernel)"):
                try:
                    topo["sweep"] = sweep_job.finish()
                    topo["thin_wall"] = sweep_job.walls
                except Exception as e:
                    topo["sweep"] = sweep_failed(topo["bodies"], e)
                    topo["thin_wall"] = walls_failed(topo["bodies"], e)
            log_sweep(topo["sweep"])
            sweep_timings(topo["sweep"], stages)
            log_walls(topo["thin_wall"], stages)
            topo["fasteners"] = sweep_job.fasteners
            fastener_timings(topo["fasteners"], sweep_job.fastener_seconds, stages)
        (out_dir / "tess.m0b").write_bytes(pack(buffers, meta))
        (out_dir / "topology.json").write_text(json.dumps(topo))
        ipc.progress(100, "done", "Geometry ready")
        ipc.result(stats=topo["stats"], units=topo["units"], seconds=round(time.time() - t0, 3), triangles=meta["triangles"],
                   stage_seconds=stages.seconds, large_assembly=bool(notes.get("large_assembly")))
    except Exception as e:  # report and exit non-zero
        ipc.error(f"{type(e).__name__}: {e}", traceback=traceback.format_exc())
        sys.exit(2)
    finally:
        if sweep_helper is not None:
            sweep_helper.cancel()
        try:
            gmsh.finalize()
        except Exception:
            pass


def log_sweep(summary: dict, where: str = "") -> None:
    if summary.get("analysed"):
        c = summary["classes"]
        ipc.log(f"Sweep classes: {c['one_to_one']} one-to-one, {c['stacked']} stacked, {c['revolve']} revolve, {c.get('blocks', 0)} in blocks, "
                f"{c['none']} not sweepable" + (f", {summary['not_analysed']} not analysed" if summary["not_analysed"] else "")
                + f" ({summary['seconds']:.2f} s{where})")


def fastener_timings(report: dict | None, seconds: float, stages: Stages) -> None:
    """Log the fastener report and put its time into the stage table (the report itself carries no times)."""
    from . import fastener_report

    line = fastener_report.log_line(report)
    if line:
        ipc.log(f"{line} ({seconds:.2f} s)")
    elif report and report.get("code") == "error":
        ipc.log(f"Fastener analysis failed: {report['reason']}", "warning")
    if report and report.get("status") == "done":
        stages.seconds["fasteners"] = round(seconds, 3)


def sweep_timings(summary: dict, stages: Stages) -> None:
    """Times leave the sweep summary for the stage table (`sweep_analysis`: reading and classifying in the kernel,
    `sweep_read` its reading part): two imports of one file give the same report apart from stats.stage_seconds."""
    for key, stage in (("seconds", "sweep_analysis"), ("read_seconds", "sweep_read"), ("export_seconds", None)):
        value = summary.pop(key, None)
        if value is not None and stage is not None:
            stages.seconds[stage] = value


def log_walls(summary: dict | None, stages: Stages, where: str = "") -> None:
    """One log line for the wall analysis; its time leaves the summary for the stage table (`thin_wall`), so that two
    imports of one file give the same report apart from stats.stage_seconds."""
    if not summary:
        return
    seconds = summary.pop("seconds", None)
    if seconds is not None:
        stages.seconds["thin_wall"] = seconds
    if summary.get("analysed"):
        c = summary["classes"]
        ipc.log(f"Walls: {c['sheet']} sheet bodies ({summary['shell_offered']} can be meshed as a shell), {c['mixed']} with walls and solid parts, "
                f"{c['solid']} solid" + (f", {summary['not_analysed']} not analysed" if summary["not_analysed"] else "")
                + (f" ({seconds:.2f} s{where})" if seconds is not None else ""))


def walls_failed(bodies: list[dict], e: Exception) -> dict:
    """The wall classes are a report too: a failure there is a warning, never a failed import."""
    from . import thinwall_report

    why = f"{type(e).__name__}: {e}"
    ipc.log(f"Wall analysis failed: {why}", "warning")
    return thinwall_report.none_analysed(bodies, "error", why)


def sweep_failed(bodies: list[dict], e: Exception) -> dict:
    """The sweep classes are a report: a failure there is a warning, never a failed import."""
    from . import sweep_report

    why = f"{type(e).__name__}: {e}"
    for b in bodies:
        b["sweep"] = sweep_report.not_analysed("error", why)
    ipc.log(f"Sweep analysis failed: {why}", "warning")
    return sweep_report.summarize(bodies, 0.0, "not_analysed", reason=f"{sweep_report.NOT_ANALYSED['error']} ({why}).")


def _write_json(path: Path, data: dict) -> None:
    """Replace the file in one step: the service may be reading the previous one."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


# budget of the kernel's self-intersection check of the prototypes; it runs beside the interface checks, not before
# "geometry ready" (BRepCheck itself always covers every prototype)
PROTOTYPE_CHECK_BUDGET_S = 60.0


def peak_rss_mb() -> dict[str, float]:
    """Peak resident memory so far: of this process, and the largest of its finished child processes (forked helpers
    share most of their pages with this process, so the two do not add up)."""
    import resource

    return {"process": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
            "largest_child": round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, 1)}


INTERFACES_NOT_FINISHED = ("The interface checks did not finish ({why}). The geometry is ready; contacts, overlaps and "
                           "gaps between bodies are not listed. Process the geometry again to repeat the checks.")


def release_memory() -> None:
    """Collect garbage and hand freed heap pages back to the system (glibc; a no-op elsewhere)."""
    import gc

    gc.collect()
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def instanced_job(inp: dict, healing: HealingSettings, notes: dict, stages: Stages, out_dir: Path, t0: float, threads: int) -> None:
    """The geometry job of a large assembly on the instanced path (worker/instanced.py).

    Until "geometry ready" nothing is loaded into gmsh: the entity rows come from the kernel's measurements of the
    prototypes, placed per instance, and the display triangles from BRepMesh on the prototypes (in a forked child,
    while this process measures). topology.json (interface_status "checking"), tess.m0b and the prepared geometry are
    written and the "ready" event is sent: its `seconds` is the time to geometry ready.

    Follow-on stage, same process: the prepared BREP is loaded into gmsh, which proves the tag map of the report
    (instanced.import_prepared; a mismatch fails the job), the body pairs are checked for overlaps, contacts and gaps
    exactly as on the gmsh path, and the kernel checks the validity of every prototype. topology.json is then
    rewritten with the interfaces, gaps and warnings and interface_status "done". If the checks fail for any other
    reason the geometry stays ready: interface_status is "failed" and a warning says so."""
    import gmsh

    from ..geometry_kernel import parallel
    from . import instanced
    from .geometry_io import check_interfaces

    prep = notes.pop("instanced")
    ipc.progress(35, "topology", "Analysing topology")
    # fork before any multi-threaded kernel work: the child tessellates with its own thread pool
    tess_job = parallel.Background(lambda: instanced.tessellate_prototypes(prep, threads=max(1, threads - 1)))
    with stages("topology", "Analysing topology (prototypes, placed per instance)"):
        instanced.measure_prototypes(prep)
        rows = instanced.topology_rows(prep)
        cad_selections = cad_named_selections(rows["bodies"], rows["faces"])
        file_names = [b["name"] for b in rows["bodies"]]
        unique_body_names(rows["bodies"])
        names = [b["name"] for b in rows["bodies"]]
        notes["instancing"] = instanced.instance_summary(prep, file_names, notes["kernel"]["reason"])
        many = len(rows["bodies"]) > 1
        topo = topology_report(inp["filename"], notes["format"], healing, notes, prep.bbox, prep.diagonal, rows, cad_selections,
                               interfaces=([], []))
        topo["instancing"] = notes["instancing"]
        topo["interface_status"] = "checking" if many else "done"
        from . import fastener_report

        # found after "geometry ready", beside the interface checks: the time to geometry ready does not grow
        topo["fasteners"] = fastener_report.checking() if many else fastener_report.not_analysed("single_body")
    with stages("sweep", "Finding sweepable bodies (prototypes, OCP kernel)"):
        from . import sweep_report

        try:
            topo["sweep"] = sweep_report.analyse_prototypes(prep, rows)
        except Exception as e:
            topo["sweep"] = sweep_failed(rows["bodies"], e)
    s = topo["stats"]
    ipc.log(f"Topology: {s['bodies']} bodies ({notes['instancing']['prototypes']} prototypes), {s['faces']} faces, {s['edges']} edges, "
            f"{s['small_features']} small features flagged")
    log_sweep(topo["sweep"], " on the prototypes")
    sweep_timings(topo["sweep"], stages)
    with stages("thin_wall", "Finding thin walls (prototypes, OCP kernel)"):
        from . import thinwall_report

        try:
            topo["thin_wall"] = thinwall_report.analyse_prototypes(prep, rows)
        except Exception as e:
            topo["thin_wall"] = walls_failed(rows["bodies"], e)
    log_walls(topo["thin_wall"], stages, " on the prototypes")
    with stages("prepared", "Writing the prepared bodies (BREP)"):
        prepared = instanced.write_prepared(prep, str(out_dir), names)
        notes["kernel"]["prepared"] = "written"
    ipc.progress(55, "tessellate", "Tessellating for display")
    with stages("tessellate", "Tessellating the prototypes for display (BRepMesh)"):
        tess = tess_job.result()
        if tess_job.child_failed:
            ipc.log("The tessellation helper process failed; the prototypes were tessellated in the main process.", "warning")
        buffers, meta, missing = instanced.display_buffers(prep, tess)
        if missing:
            w = tessellation_warning(sorted(missing), [])
            ipc.log(w, "warning")
            topo["warnings"].append(w)
        if len(buffers["positions"]):
            topo["bbox"] = tessellation_bbox(buffers["positions"], topo["bbox"])
        meta["bbox"] = topo["bbox"]
        (out_dir / "tess.m0b").write_bytes(pack(buffers, meta))
        _write_json(out_dir / "topology.json", topo)
    ready_s = round(time.time() - t0, 3)
    ready_stages = dict(stages.seconds)
    ipc.emit("ready", stats=topo["stats"], units=topo["units"], seconds=ready_s, triangles=meta["triangles"],
             stage_seconds=ready_stages, large_assembly=True, interface_status=topo["interface_status"], peak_rss_mb=peak_rss_mb())
    ipc.progress(90, "interfaces", f"Geometry ready ({ready_s:.0f} s); checking interfaces")

    # ---- follow-on stage ---------------------------------------------------------------------------------------
    t1 = time.time()
    # The display buffers are on disk: free them before the helper is forked, so neither process carries them while
    # gmsh loads the model. (Releasing the kernel shapes here as well was measured on krc_actuator and made the peak
    # of the job higher, 1.61 GB against 1.55 GB: the helper still needs them, so the pages only stop being shared.)
    triangles = meta["triangles"]
    del tess, buffers
    release_memory()
    # forked before gmsh starts its threads; the kernel check of the prototypes runs beside the interface checks
    slim_rows = {"bodies": [{"name": b["name"]} for b in topo["bodies"]]}
    check_job = parallel.Background(lambda: (instanced.check_prototypes(prep, names, budget_s=PROTOTYPE_CHECK_BUDGET_S),
                                             fastener_report.analyse_prototypes(prep, slim_rows) if many else None))
    known = len(notes["warnings"])
    failure: Exception | None = None
    interfaces: list[dict] = []
    gaps: list[dict] = []
    line_warnings: list[str] = []
    try:
        with stages("interface_import", "Loading the bodies into gmsh (prepared BREP, tags verified)"):
            notes["kernel"]["handoff"] = instanced.import_prepared(prepared["brep"], prepared["expected"], ipc.log, workers=threads)
            gmsh.model.occ.synchronize()
        if many:
            check_interfaces(healing, notes, stages, True)
            with stages("interface_faces", "Measuring the contact faces"):
                interfaces, gaps = build_interfaces(notes, topo["faces"], topo["bodies"], topo["diagonal"],
                                                    max(healing.tolerance, 1e-7 * topo["diagonal"]), line_warnings,
                                                    budget=notes.get("interface_budget"))
    except instanced.HandoffMismatch:
        raise
    except Exception as e:
        failure = e
        ipc.log(f"Interface checks failed: {type(e).__name__}: {e}", "error")
    with stages("kernel_check", "Checking the prototypes (BRepCheck, self-intersection)"):
        try:
            (report, check_warnings), found = check_job.result()
            notes["kernel"]["check"] = report
            if found is not None:
                topo["fasteners"] = found[0]
                fastener_timings(found[0], found[1], stages)
        except Exception as e:
            check_warnings = [f"The kernel's validity check of the bodies did not finish ({type(e).__name__}: {e})."]
            if many:
                topo["fasteners"] = fastener_report.not_analysed("error", f"{type(e).__name__}: {e}")
    new_warnings = notes["warnings"][known:] + line_warnings + check_warnings
    if failure is not None:
        new_warnings.append(INTERFACES_NOT_FINISHED.format(why=f"{type(failure).__name__}: {failure}"))
    for w in new_warnings:
        ipc.log(w, "warning")
    topo["warnings"] = topo["warnings"] + new_warnings
    topo["interfaces"], topo["gaps"] = interfaces, gaps
    topo["interface_status"] = "failed" if failure is not None else "done"
    topo["kernel"] = notes["kernel"]
    topo["stats"].update(interfaces=len(interfaces), overlaps=sum(1 for i in interfaces if i["kind"] == "overlap"), gaps=len(gaps),
                         stage_seconds=stages.seconds, ready_seconds=ready_s)
    _write_json(out_dir / "topology.json", topo)
    ipc.progress(100, "done", "Geometry ready, interfaces checked" if failure is None else "Geometry ready; the interface checks failed")
    ipc.result(stats=topo["stats"], units=topo["units"], seconds=ready_s, seconds_total=round(time.time() - t0, 3),
               interface_seconds=round(time.time() - t1, 3), triangles=triangles, stage_seconds=stages.seconds,
               large_assembly=True, interface_status=topo["interface_status"], peak_rss_mb=peak_rss_mb(), instancing={k: v for k, v in notes["instancing"].items() if k != "families"})


if __name__ == "__main__":
    main(sys.argv[1])

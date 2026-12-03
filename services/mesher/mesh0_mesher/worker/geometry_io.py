"""Shared geometry import + healing so that the topology analysis and the meshing job see the
exact same entity tags (both run the identical deterministic import sequence)."""
from __future__ import annotations

import math
import os
import re
from typing import Any

import gmsh

from ..models import HealingSettings
from . import ipc

CAD_FORMATS = {".step", ".stp", ".iges", ".igs", ".brep", ".brp"}
MESH_FORMATS = {".stl", ".obj", ".off", ".ply"}
SUPPORTED = sorted(CAD_FORMATS | MESH_FORMATS)


def detect_format(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    if ext not in CAD_FORMATS | MESH_FORMATS:
        raise ValueError(f"Unsupported geometry format '{ext}'. Supported: {', '.join(SUPPORTED)}")
    return ext


def init_gmsh(threads: int = 2, verbosity: int = 4) -> None:
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.Verbosity", verbosity)
    gmsh.option.setNumber("General.NumThreads", threads)
    gmsh.option.setNumber("Geometry.OCCImportLabels", 1)
    gmsh.option.setNumber("Geometry.OCCParallel", 1)


def apply_healing_options(h: HealingSettings) -> None:
    on = 1 if h.enabled else 0
    gmsh.option.setNumber("Geometry.OCCFixDegenerated", on and int(h.fix_degenerated))
    gmsh.option.setNumber("Geometry.OCCFixSmallEdges", on and int(h.fix_small_edges))
    gmsh.option.setNumber("Geometry.OCCFixSmallFaces", on and int(h.fix_small_faces))
    # Sewing at import time merges the faces of touching bodies into one shell and silently drops
    # the solids of multi-body files, so sewing / solid creation is only applied as a fallback
    # for surface-only input (see load_geometry).
    gmsh.option.setNumber("Geometry.OCCSewFaces", 0)
    gmsh.option.setNumber("Geometry.OCCMakeSolids", 0)
    if h.tolerance and h.tolerance > 0:
        gmsh.option.setNumber("Geometry.Tolerance", h.tolerance)


# millimetres per unit
UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "ft": 304.8}


def resolve_scale(ext: str, declared: str | None, healing: HealingSettings) -> tuple[float, str]:
    """Uniform scale to apply after import, and the unit the file's numbers were read in.

    OpenCASCADE converts STEP/IGES coordinates to millimetres using the unit the file declares, so after
    import the model is in mm (when no unit is declared, the numbers are taken as mm). BREP and mesh formats
    are unitless: their numbers are taken as mm unless source_unit says otherwise.
    """
    native = declared if (ext in (".step", ".stp") and declared in UNIT_MM) else "mm"
    source = native if healing.source_unit == "auto" else healing.source_unit
    scale = UNIT_MM[source] / UNIT_MM[native] / UNIT_MM[healing.target_unit] * float(healing.scale_factor)
    return scale, source


def load_geometry(path: str, healing: HealingSettings, log=ipc.log, detect_interfaces: bool = False,
                  operations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Import CAD or mesh geometry into the current gmsh model. Returns import notes;
    notes["operations"] holds one status per replayed geometry operation (see operations.py).

    detect_interfaces: check body pairs for overlaps, contacts and gaps before the assembly is fragmented
    (notes["interference"]). The checks leave the model and its entity tags exactly as without them."""
    ext = detect_format(path)
    notes: dict[str, Any] = {"format": ext, "warnings": [], "source_kind": "cad" if ext in CAD_FORMATS else "mesh", "operations": []}
    operations = [o for o in (operations or [])]
    apply_healing_options(healing)
    declared = detect_step_units(path) if ext in (".step", ".stp") else None
    scale, source_unit = resolve_scale(ext, declared, healing)
    notes.update(declared_units=declared, source_unit=source_unit, units=healing.target_unit, scale=scale)

    if ext in CAD_FORMATS:
        # Scale at import (a similarity transform, so planes, cylinders, ... stay analytic; occ.dilate would
        # convert every surface to a B-spline). Healing and the small-feature checks then work in model units.
        gmsh.option.setNumber("Geometry.OCCScaling", scale)
        gmsh.model.occ.importShapes(path, highestDimOnly=False)
        gmsh.model.occ.synchronize()
        if abs(scale - 1.0) > 1e-12:
            log(f"Scaled geometry by {scale:g} ({source_unit} -> {healing.target_unit})")
        nvol = len(gmsh.model.getEntities(3))
        if healing.enabled:
            # ShapeFix pass. Sewing + solid creation only when the file carries no solids
            # (IGES, surface-only STEP): on solid models it would merge touching bodies.
            surface_only = nvol == 0 and len(gmsh.model.getEntities(2)) > 0
            gmsh.model.occ.healShapes(
                tolerance=healing.tolerance if healing.tolerance > 0 else 1e-8,
                fixDegenerated=healing.fix_degenerated,
                fixSmallEdges=healing.fix_small_edges,
                fixSmallFaces=healing.fix_small_faces,
                sewFaces=healing.sew_faces and surface_only,
                makeSolids=healing.make_solids and surface_only,
            )
            gmsh.model.occ.synchronize()
            if surface_only and gmsh.model.getEntities(3):
                notes["warnings"].append("Surfaces were sewn into solid bodies during healing.")
        if detect_interfaces and len(gmsh.model.getEntities(3)) > 1:
            # before removeAllDuplicates / fragment: both merge interfering bodies, which hides the overlap
            notes["interference"] = detect_interference([t for _, t in gmsh.model.getEntities(3)], healing, notes["warnings"])
        from .groups import active_groups, apply_groups

        groups = active_groups(healing) if nvol > 0 else []
        if healing.remove_duplicates and not groups:
            # (removeAllDuplicates fragments everything, which would share faces across groups; each group's own
            # fragment removes the duplicates within it)
            gmsh.model.occ.removeAllDuplicates()
            gmsh.model.occ.synchronize()
        if operations:
            # before the conformal fragment, which then makes the new interfaces shared with touching bodies
            from .operations import apply_operations

            notes["operations"] = apply_operations(operations, log, scale)
        vols = gmsh.model.getEntities(3)
        if len(vols) == 0:
            faces = gmsh.model.getEntities(2)
            if faces:
                notes["warnings"].append(
                    "No solid bodies found; geometry imported as surfaces (shell). Volume meshing is unavailable "
                    "unless the surfaces form a closed shell."
                )
        if groups and len(vols) > 1:
            # share topology per group: fragment within each group, tie touching bodies of different groups
            _, diag = model_bbox()
            res = apply_groups(groups, scale, max(healing.tolerance, 1e-7 * diag), diag, notes["warnings"], log)
            notes["fragmented"] = True
            notes["groups"] = res["groups"]
            notes["ties"] = res["ties"]
        elif healing.conformal_assembly and len(vols) > 1:
            # Fragment all bodies against each other so touching bodies share faces -> conformal mesh
            try:
                gmsh.model.occ.fragment(vols[:1], vols[1:])
                gmsh.model.occ.synchronize()
                notes["fragmented"] = True
            except Exception as e:  # pragma: no cover - depends on geometry
                notes["warnings"].append(f"Could not make assembly conformal: {e}")
        if nvol != len(gmsh.model.getEntities(3)):
            log(f"Healing changed body count {nvol} -> {len(gmsh.model.getEntities(3))}")
        # drop free lower-dimensional entities that are not part of any body (stray points / curves)
        _remove_stray_entities()
    else:
        gmsh.merge(path)
        if abs(scale - 1.0) > 1e-12:
            gmsh.model.mesh.affineTransform([scale, 0, 0, 0, 0, scale, 0, 0, 0, 0, scale, 0])
            log(f"Scaled geometry by {scale:g} ({source_unit} -> {healing.target_unit})")
        # Reconstruct CAD-like topology from the discrete surface: classify by dihedral angle
        angle = 40.0
        gmsh.model.mesh.classifySurfaces(angle * math.pi / 180.0, True, True, 180 * math.pi / 180.0)
        gmsh.model.mesh.createGeometry()
        surfaces = gmsh.model.getEntities(2)
        try:
            loop = gmsh.model.geo.addSurfaceLoop([t for _, t in surfaces])
            gmsh.model.geo.addVolume([loop])
            gmsh.model.geo.synchronize()
        except Exception as e:
            notes["warnings"].append(f"Surface mesh is not a closed shell; volume could not be created ({e}).")
            gmsh.model.geo.synchronize()
        notes["classified_faces"] = len(surfaces)
        notes["operations"] = [{"id": o.get("id", ""), "status": "unsupported", "body_tag": None, "candidates": [], "pieces": [],
                                "message": "Geometry operations need CAD input (STEP, IGES, BREP)."} for o in operations]
    return notes


MAX_INTERFERENCE_PAIRS = 2000


def _bbox_gap(a: list[float], b: list[float]) -> float:
    """Largest axis separation of two boxes (negative when they overlap on every axis)."""
    return max(max(a[k] - b[k + 3], b[k] - a[k + 3]) for k in range(3))


def detect_interference(vol_tags: list[int], healing: HealingSettings, warnings: list[str]) -> dict[str, Any]:
    """Classify body pairs before they are merged: overlap (interfering volumes), contact (touching) or gap (closer
    than healing.gap_tolerance). Pairs are prefiltered by bounding box. Booleans are computed with their inputs kept
    and their results removed again, so the model and its entity tags stay exactly as without the checks.

    Removing duplicates / fragmenting renumbers bodies and splits overlapping ones, so every body is described by
    fingerprints (volume + centre of mass) of the pieces it will become: itself, or itself minus the bodies it
    overlaps, plus the overlap regions. build_interfaces matches them against the final bodies."""
    _, diag = model_bbox()
    touch = max(healing.tolerance, 1e-7 * diag)
    reach = max(healing.gap_tolerance, 0.0) + touch
    boxes = {t: list(gmsh.model.getBoundingBox(3, t)) for t in vol_tags}
    volumes = {t: _occ_mass(3, t) for t in vol_tags}
    candidates = [(a, b) for i, a in enumerate(vol_tags) for b in vol_tags[i + 1:] if _bbox_gap(boxes[a], boxes[b]) <= reach]
    if len(candidates) > MAX_INTERFERENCE_PAIRS:
        warnings.append(f"Interface detection checked the first {MAX_INTERFERENCE_PAIRS} of {len(candidates)} candidate body pairs.")
        candidates = candidates[:MAX_INTERFERENCE_PAIRS]
    pairs: list[dict[str, Any]] = []
    partners: dict[int, list[int]] = {}
    for a, b in candidates:
        overlap, region = 0.0, []
        if _bbox_gap(boxes[a], boxes[b]) < -touch:
            out = _boolean("intersect", a, [b])
            region = [fp for fp in out if fp[0] > 0]
            overlap = sum(fp[0] for fp in region)
        if overlap > max(1e-12 * diag ** 3, 1e-6 * min(volumes[a], volumes[b])):
            pairs.append({"kind": "overlap", "a": a, "b": b, "volume": overlap, "region": region})
            partners.setdefault(a, []).append(b)
            partners.setdefault(b, []).append(a)
            continue
        try:
            dist, x1, y1, z1, x2, y2, z2 = gmsh.model.occ.getDistance(3, a, 3, b)
        except Exception:  # pragma: no cover - depends on the geometry
            continue
        if dist <= touch:
            pairs.append({"kind": "contact", "a": a, "b": b})
        elif dist <= healing.gap_tolerance:
            pairs.append({"kind": "gap", "a": a, "b": b, "distance": dist, "point_a": [x1, y1, z1], "point_b": [x2, y2, z2]})
    bodies = {}
    for t in sorted({p[k] for p in pairs for k in ("a", "b")}):
        full = [volumes[t], *_occ_center(t)]
        pieces = _boolean("cut", t, partners[t]) if t in partners else []
        bodies[t] = {"full": full, "pieces": [fp for fp in pieces if fp[0] > 0]}
    gmsh.model.occ.synchronize()
    return {"pairs": pairs, "bodies": bodies}


def _boolean(op: str, obj: int, tools: list[int]) -> list[list[float]]:
    """Fingerprints [volume, cx, cy, cz] of the solids of a boolean whose inputs are kept; the result is removed."""
    try:
        fn = gmsh.model.occ.intersect if op == "intersect" else gmsh.model.occ.cut
        out, _ = fn([(3, obj)], [(3, t) for t in tools], removeObject=False, removeTool=False)
    except Exception:  # pragma: no cover - boolean failures depend on the geometry
        return []
    fps = [[_occ_mass(3, t), *_occ_center(t)] for d, t in out if d == 3]
    if out:
        gmsh.model.occ.remove(out, recursive=True)
    return fps


def _occ_center(tag: int) -> list[float]:
    try:
        return [float(v) for v in gmsh.model.occ.getCenterOfMass(3, tag)]
    except Exception:
        return [0.0, 0.0, 0.0]


def _occ_mass(dim: int, tag: int) -> float:
    try:
        return float(gmsh.model.occ.getMass(dim, tag))
    except Exception:
        return 0.0


def _remove_stray_entities() -> None:
    for dim in (2, 1, 0):
        stray = []
        for d, t in gmsh.model.getEntities(dim):
            up, _ = gmsh.model.getAdjacencies(d, t)
            if len(up) == 0 and len(gmsh.model.getEntities(dim + 1)) > 0:
                stray.append((d, t))
        if stray:
            try:
                gmsh.model.removeEntities(stray, recursive=False)
            except Exception:
                pass


_UNIT_PATTERNS = [
    (re.compile(r"SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)", re.I), "mm"),
    (re.compile(r"SI_UNIT\s*\(\s*\.CENTI\.\s*,\s*\.METRE\.\s*\)", re.I), "cm"),
    (re.compile(r"SI_UNIT\s*\(\s*\$\s*,\s*\.METRE\.\s*\)", re.I), "m"),
    (re.compile(r"CONVERSION_BASED_UNIT\s*\(\s*'INCH'", re.I), "in"),
    (re.compile(r"CONVERSION_BASED_UNIT\s*\(\s*'FOOT'", re.I), "ft"),
]


def detect_step_units(path: str) -> str | None:
    """Read the length unit declared in a STEP file header (gmsh exposes no API for it)."""
    try:
        with open(path, "rb") as f:
            head = f.read(2_000_000).decode("latin-1")
    except OSError:
        return None
    for pat, unit in _UNIT_PATTERNS:
        if pat.search(head):
            return unit
    return None


def model_bbox() -> tuple[list[float], float]:
    try:
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
    except Exception:
        x0 = y0 = z0 = 0.0
        x1 = y1 = z1 = 1.0
    diag = math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) or 1.0
    return [x0, y0, z0, x1, y1, z1], diag


def entity_name(dim: int, tag: int, fallback: str) -> str:
    try:
        name = gmsh.model.getEntityName(dim, tag) or ""
    except Exception:
        name = ""
    name = name.split("/")[-1].strip()
    if not name or name.lower().startswith("open cascade step translator"):
        return fallback
    return name

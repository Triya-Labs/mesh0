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


def load_geometry(path: str, healing: HealingSettings, log=ipc.log) -> dict[str, Any]:
    """Import CAD or mesh geometry into the current gmsh model. Returns import notes."""
    ext = detect_format(path)
    notes: dict[str, Any] = {"format": ext, "warnings": [], "source_kind": "cad" if ext in CAD_FORMATS else "mesh"}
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
        if healing.remove_duplicates:
            gmsh.model.occ.removeAllDuplicates()
            gmsh.model.occ.synchronize()
        vols = gmsh.model.getEntities(3)
        if len(vols) == 0:
            faces = gmsh.model.getEntities(2)
            if faces:
                notes["warnings"].append(
                    "No solid bodies found; geometry imported as surfaces (shell). Volume meshing is unavailable "
                    "unless the surfaces form a closed shell."
                )
        if healing.conformal_assembly and len(vols) > 1:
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
    return notes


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

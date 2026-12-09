"""Geometry and assembly kernel on OpenCASCADE 8 (cadquery-ocp-novtk): the first of mesh0's three server engines
(kernel prepares geometry, gmsh meshes it, MMG repairs it from Wave C).

Rules of this package (docs/DECISIONS.md, "Geometry kernel"):

* `_ocp.py` is the only module that imports OCP. It, and every module here that imports it (shapes, signature, check,
  handoff, assembly, instancing, topology, tessellate, sweep, arrangement, decompose, thinwall, midsurface, junctions, fasteners), may only be
  imported inside a worker process, at the point of
  use. Importing OCP costs 0.6 to 1 s and about 230 MB of resident memory, so the FastAPI process must never do it.
  This file, `recipe.py` and `parallel.py` are free of OCP and safe to import anywhere.
* Only plain data (dict, list, str, float, int, bool) crosses the kernel boundary: callers never receive or pass an
  OCP object except through the functions of this package. KERNEL_API is raised when that data changes shape.
* A kernel function never trusts `IsDone()`: it compares the shape before and after and reports what changed.
"""
from __future__ import annotations

import importlib.util
import re
from typing import Any

# 2 (Wave B PR-B1): sweep reports (sweep.py); the recipe gains the partition and hex_method step kinds
# 3 (Wave B PR-B4): a body's sweep entry can be of class "blocks", with its partition (decompose.py)
# 4 (Wave D PR-D1): wall reports (thinwall.py) and mid-surfaces (midsurface.py); the recipe gains the midsurface step kind
#   (Wave D PR-D5, the same number): fastener candidates and groups (fasteners.py)
# 5 (Wave D PR-D2): mid-surfaces by the general method (junctions.py): a report has a method, a thickness table with
#   tapered rows, faces with a thickness field or a bend note, and `thickness` None for a body with several
KERNEL_API = 5
# the exact distribution the kernel is written against (services/mesher/requirements.txt)
OCP_DISTRIBUTION = "cadquery-ocp-novtk"
OCP_VERSION = "8.0.1.1.0"


def ocp_available() -> bool:
    """Whether OCP can be imported, found without importing it."""
    return importlib.util.find_spec("OCP") is not None


def gmsh_versions() -> dict[str, Any]:
    """{"gmsh", "gmsh_occt"}: gmsh's version and the OpenCASCADE it was built with (None when gmsh is not initialised
    or does not say). gmsh is imported here, at the call, so this module stays cheap to import."""
    import gmsh

    info = gmsh.option.getString("General.BuildInfo") if gmsh.isInitialized() else ""
    m = re.search(r"OCC version:\s*([0-9.]+)", info)
    return {"gmsh": gmsh.__version__, "gmsh_occt": m.group(1) if m else None}


# gmsh must import a kernel shape exactly as written: no scaling, no import-time ShapeFix, no sewing
NEUTRAL_IMPORT_OPTIONS = {"Geometry.OCCScaling": 1.0, "Geometry.OCCFixDegenerated": 0, "Geometry.OCCFixSmallEdges": 0,
                          "Geometry.OCCFixSmallFaces": 0, "Geometry.OCCSewFaces": 0, "Geometry.OCCMakeSolids": 0}


def import_brep(path: str) -> list[tuple[int, int]]:
    """Import a BREP file written by the kernel into the current gmsh model, exactly as written (the options above;
    the caller's options are restored). Returns gmsh's (dim, tag) list; the model is not synchronized. The hand-off
    (handoff.to_gmsh) and the prepared-geometry cache both import through here, so the same file gives the same
    tags in every job. No OCP import."""
    import gmsh

    saved = {name: gmsh.option.getNumber(name) for name in NEUTRAL_IMPORT_OPTIONS}
    try:
        for name, value in NEUTRAL_IMPORT_OPTIONS.items():
            gmsh.option.setNumber(name, value)
        return [(int(d), int(t)) for d, t in gmsh.model.occ.importShapes(path, highestDimOnly=False, format="brep")]
    finally:
        for name, value in saved.items():
            gmsh.option.setNumber(name, value)

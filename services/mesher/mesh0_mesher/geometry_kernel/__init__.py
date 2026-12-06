"""Geometry and assembly kernel on OpenCASCADE 8 (cadquery-ocp-novtk): the first of mesh0's three server engines
(kernel prepares geometry, gmsh meshes it, MMG repairs it from Wave C).

Rules of this package (docs/DECISIONS.md, "Geometry kernel"):

* `_ocp.py` is the only module that imports OCP. It, and every module here that imports it (shapes, signature, check,
  handoff, assembly, instancing, topology, tessellate), may only be imported inside a worker process, at the point of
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

KERNEL_API = 1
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

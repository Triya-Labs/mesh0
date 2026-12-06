"""Read and write CAD shapes with the OCP kernel, and measure them (KERNEL_API 1).

Imports OCP: worker processes only (see the package docstring). A "shape" here is an opaque kernel handle; callers
outside this package pass it back to kernel functions and never look inside.

Kernel index: every body, face, edge and vertex of a shape has an index, counted from 1, in the order of
`subshapes(shape, kind)`. That order is OpenCASCADE's own exploration order, bodies first, and it is the order in
which gmsh numbers the entities of the same shape when it imports it (handoff.py proves that on every hand-off).
"""
from __future__ import annotations

import os
from typing import Any

from . import _ocp as K


class KernelError(ValueError):
    """The kernel could not do what was asked. The message is written for the user."""


NO_GEOMETRY = ("No geometry could be read from this file: OpenCASCADE transferred no shapes. The file may be corrupt, "
               "truncated or written in a variant mesh0 cannot read.")

KINDS = {"body": K.TopAbs_SOLID, "shell": K.TopAbs_SHELL, "face": K.TopAbs_FACE, "wire": K.TopAbs_WIRE,
         "edge": K.TopAbs_EDGE, "vertex": K.TopAbs_VERTEX}
# containers gmsh binds one after the other on import: all solids, then shells outside solids, faces outside shells,
# wires outside faces, edges outside wires, vertices outside edges
_CONTAINERS = [K.TopAbs_SOLID, K.TopAbs_SHELL, K.TopAbs_FACE, K.TopAbs_WIRE, K.TopAbs_EDGE, K.TopAbs_VERTEX]


def _transfer(reader: Any, path: str, what: str) -> Any:
    if not os.path.isfile(path):
        raise KernelError(f"{what} file not found: {path}")
    if reader.ReadFile(path) != K.IFSelect_RetDone:
        raise KernelError(NO_GEOMETRY)
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape is None or shape.IsNull():
        raise KernelError(NO_GEOMETRY)
    return shape


def read_step(path: str) -> Any:
    """Every root of a STEP file as one shape. OpenCASCADE converts the coordinates to millimetres from the unit the
    file declares, exactly as gmsh's importer does."""
    return _transfer(K.STEPControl_Reader(), path, "STEP")


def read_iges(path: str) -> Any:
    return _transfer(K.IGESControl_Reader(), path, "IGES")


def read_brep(path: str) -> Any:
    if not os.path.isfile(path):
        raise KernelError(f"BREP file not found: {path}")
    shape = K.TopoDS_Shape()
    if not K.BRepTools.Read_s(shape, path, K.BRep_Builder()) or shape.IsNull():
        raise KernelError(NO_GEOMETRY)
    return shape


READERS = {".step": read_step, ".stp": read_step, ".iges": read_iges, ".igs": read_iges, ".brep": read_brep,
           ".brp": read_brep}


def read_cad(path: str, ext: str | None = None) -> Any:
    """Read a STEP, IGES or BREP file; ext (".step", ...) overrides the file name's extension."""
    ext = (ext or os.path.splitext(path)[1]).lower()
    if ext not in READERS:
        raise KernelError(f"The OCP kernel reads STEP, IGES and BREP files, not '{ext}'.")
    shape = READERS[ext](path)
    if not any(count(shape, kind) for kind in ("body", "face", "edge", "vertex")):
        raise KernelError(NO_GEOMETRY)
    return shape


def write_brep(shape: Any, path: str) -> None:
    """Write the shape as ASCII BREP (format version 1, no triangulation): the exchange format towards gmsh, whose
    own OpenCASCADE (7.8.1) reads what OpenCASCADE 8 writes. Doubles are written with 15 significant digits."""
    ok = K.BRepTools.Write_s(shape, path, False, False, K.TopTools_FormatVersion.TopTools_FormatVersion_VERSION_1)
    if not ok or not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise KernelError(f"The kernel could not write the BREP exchange file {path}.")


def scaled(shape: Any, factor: float) -> Any:
    """The shape scaled uniformly about the origin: a similarity transform, so planes, cylinders, cones, spheres
    and tori stay analytic (what gmsh's Geometry.OCCScaling does). The kernel indices do not change."""
    if abs(factor - 1.0) <= 1e-12:
        return shape
    t = K.gp_Trsf()
    t.SetScaleFactor(float(factor))
    out = K.BRepBuilderAPI_Transform(shape, t, True)
    res = out.Shape()
    if res is None or res.IsNull() or counts(res) != counts(shape):
        raise KernelError(f"Scaling the geometry by {factor:g} failed in the kernel.")
    return res


def subshapes(shape: Any, kind: str) -> list[Any]:
    """The bodies, faces, edges or vertices of a shape in kernel-index order (element k has index k + 1).

    Entities are collected container by container, the way gmsh binds an imported shape: everything in the solids
    (solid by solid), then in the shells outside any solid, the faces outside any shell, and so on. An entity
    reached twice (a face shared by two solids) keeps its first index. For a shape made of solids only this is
    TopExp.MapShapes of the whole shape."""
    want = KINDS[kind]
    m = K.shape_map()
    start = _CONTAINERS.index(want)
    for level, container in enumerate(_CONTAINERS):
        if level > start:
            break
        # e.g. faces: explore the solids, then the shells that are in no solid, then the faces that are in no shell
        ex = (K.TopExp_Explorer(shape, container) if level == 0
              else K.TopExp_Explorer(shape, container, _CONTAINERS[level - 1]))
        while ex.More():
            K.TopExp.MapShapes_s(ex.Current(), want, m)
            ex.Next()
    return [m.FindKey(i) for i in range(1, m.Extent() + 1)]


def count(shape: Any, kind: str) -> int:
    return len(subshapes(shape, kind))


def counts(shape: Any) -> dict[str, int]:
    return {"bodies": count(shape, "body"), "faces": count(shape, "face"), "edges": count(shape, "edge"),
            "vertices": count(shape, "vertex")}


def bbox(shape: Any) -> list[float]:
    """[xmin, ymin, zmin, xmax, ymax, zmax] from the geometry (never from a triangulation). OpenCASCADE pads the box
    of a doubly curved face by its control polygon, so this box can be loose; it is never too small."""
    box = K.Bnd_Box()
    K.BRepBndLib.Add_s(shape, box, False)
    if box.IsVoid():
        raise KernelError("The shape has no extent.")
    return K.bbox_corners(box)


def mass_properties(shape: Any, dim: int) -> dict[str, Any]:
    """Mass properties at unit density. dim 3: volume of the bodies of the shape, dim 2: area of its faces, dim 1:
    length of its edges; every body, face or edge counts once (a face shared by two bodies is not counted twice, and
    loose faces beside the bodies add nothing to the volume). Returns {"mass", "centroid": [x, y, z], "inertia": 9
    numbers, row-major, about the centroid along the global axes}: the definitions gmsh's occ.getMass,
    getCenterOfMass and getMatrixOfInertia use."""
    if dim not in (1, 2, 3):
        raise KernelError(f"mass_properties: dim must be 1, 2 or 3, not {dim}")
    kind = {3: "body", 2: "face", 1: "edge"}[dim]
    add = {3: K.BRepGProp.VolumeProperties_s, 2: K.BRepGProp.SurfaceProperties_s, 1: K.BRepGProp.LinearProperties_s}[dim]
    parts = [shape] if shape.ShapeType() == KINDS[kind] else subshapes(shape, kind)
    if len(parts) == 1:
        g = K.GProp_GProps()
        add(parts[0], g)
    else:
        g = K.GProp_GProps()
        for part in parts:
            one = K.GProp_GProps()
            add(part, one)   # each call measures one entity (it does not accumulate), ...
            g.Add(one)       # ... and Add builds the system of all of them
    if not parts:
        return {"mass": 0.0, "centroid": [0.0, 0.0, 0.0], "inertia": [0.0] * 9}
    c = g.CentreOfMass()
    m = g.MatrixOfInertia()
    return {"mass": float(g.Mass()), "centroid": [c.X(), c.Y(), c.Z()],
            "inertia": [float(m.Value(i, j)) for i in (1, 2, 3) for j in (1, 2, 3)]}

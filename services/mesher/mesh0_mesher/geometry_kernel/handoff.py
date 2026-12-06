"""Hand a kernel shape to gmsh, with a proven map from kernel indices to gmsh tags (KERNEL_API 1). Imports OCP:
worker processes only.

The exchange is an ASCII BREP file. gmsh links its own OpenCASCADE (7.8.1) and the kernel uses 8.0.1, so an OCP
shape is never passed by pointer (`gmsh.model.occ.importShapesNativePointer` would hand an 8.0.1 object to 7.8.1
code).

gmsh numbers the entities of an imported shape in OpenCASCADE's exploration order, which is the kernel-index order
of shapes.subshapes. That is how gmsh behaves, not something its API promises, so every hand-off checks it: entity k
of the kernel and the gmsh entity it is mapped to must have the same volume / area / length and the same centre.
A mismatch raises HandoffError; nothing downstream may run on an unproven map.
"""
from __future__ import annotations

import math
import os
import tempfile
import time
from typing import Any

from . import _ocp as K
from . import shapes

DIMS = {"body": 3, "face": 2, "edge": 1, "vertex": 0}
# gmsh must import the kernel's shape exactly as written: no scaling, no import-time ShapeFix, no sewing
_NEUTRAL_OPTIONS = {"Geometry.OCCScaling": 1.0, "Geometry.OCCFixDegenerated": 0, "Geometry.OCCFixSmallEdges": 0,
                    "Geometry.OCCFixSmallFaces": 0, "Geometry.OCCSewFaces": 0, "Geometry.OCCMakeSolids": 0}


class HandoffError(RuntimeError):
    """gmsh did not reproduce the kernel's shape entity for entity."""


def _gmsh_measure(gmsh: Any, dim: int, tag: int, zero: float) -> tuple[float, list[float]]:
    """(size, centre) of a gmsh entity. zero: sizes at or below it mean "no extent" (a vertex, a pole edge), whose
    centre is the middle of the bounding box (OpenCASCADE pads the box by the entity's tolerance on every side)."""
    mass = float(gmsh.model.occ.getMass(dim, tag)) if dim else 0.0
    if mass <= zero:
        bb = gmsh.model.occ.getBoundingBox(dim, tag)
        return 0.0, [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]
    return mass, [float(v) for v in gmsh.model.occ.getCenterOfMass(dim, tag)]


def _kernel_measure(sub: Any, dim: int, zero: float) -> tuple[float, list[float]]:
    if dim == 0:
        p = K.BRep_Tool.Pnt_s(K.as_vertex(sub))
        return 0.0, [p.X(), p.Y(), p.Z()]
    mp = shapes.mass_properties(sub, dim)
    if dim == 1 and (mp["mass"] <= zero or K.BRep_Tool.Degenerated_s(K.as_edge(sub))):
        p = K.BRep_Tool.Pnt_s(K.as_vertex(shapes.subshapes(sub, "vertex")[0]))
        return 0.0, [p.X(), p.Y(), p.Z()]
    return mp["mass"], mp["centroid"]


def to_gmsh(shape: Any, verify: tuple[str, ...] = ("body", "face", "edge", "vertex"), rtol: float = 1e-9,
            brep_path: str | None = None) -> dict[str, Any]:
    """Import the shape into the current gmsh model (OpenCASCADE kernel, not synchronized: the caller synchronizes).

    Returns {"tags": {"body": [...], "face": [...], "edge": [...], "vertex": [...]} where tags[kind][k - 1] is the
    gmsh tag of kernel index k, "counts", "verified": the kinds compared entity by entity, "max_error": the largest
    relative size error and the largest centre distance (as a fraction of the model diagonal) seen, "seconds",
    "brep_bytes"}.

    verify: the kinds to compare (counts are always compared for all four). rtol: relative tolerance on volume /
    area / length; centres must agree within rtol times the model diagonal.
    brep_path: keep the exchange file there (the prepared-geometry cache of later PRs); a temporary file otherwise.
    """
    import gmsh

    t0 = time.monotonic()
    subs = {kind: shapes.subshapes(shape, kind) for kind in DIMS}
    if not any(subs.values()):
        raise shapes.KernelError(shapes.NO_GEOMETRY)
    path = brep_path
    if path is None:
        fd, path = tempfile.mkstemp(suffix=".brep", prefix="mesh0_kernel_")
        os.close(fd)
    saved = {name: gmsh.option.getNumber(name) for name in _NEUTRAL_OPTIONS}
    try:
        shapes.write_brep(shape, path)
        size = os.path.getsize(path)
        t_write = time.monotonic()
        for name, value in _NEUTRAL_OPTIONS.items():
            gmsh.option.setNumber(name, value)
        out = gmsh.model.occ.importShapes(path, highestDimOnly=False, format="brep")
    finally:
        for name, value in saved.items():
            gmsh.option.setNumber(name, value)
        if brep_path is None:
            try:
                os.unlink(path)
            except OSError:  # pragma: no cover
                pass
    t_import = time.monotonic()
    tags: dict[str, list[int]] = {}
    for kind, dim in DIMS.items():
        seen: dict[int, None] = {}
        for d, t in out:
            if d == dim:
                seen.setdefault(int(t), None)   # first appearance = the order gmsh bound the entities in
        tags[kind] = list(seen)
        if len(tags[kind]) != len(subs[kind]):
            raise HandoffError(f"Kernel to gmsh hand-off: the kernel shape has {len(subs[kind])} "
                               f"{kind if kind != 'body' else 'bodie'}s but gmsh imported {len(tags[kind])}.".replace("vertexs", "vertices"))
    box = shapes.bbox(shape)
    diag = math.dist(box[:3], box[3:]) or 1.0
    worst_size = worst_centre = 0.0
    for kind in verify:
        dim = DIMS[kind]
        for k, (sub, tag) in enumerate(zip(subs[kind], tags[kind]), start=1):
            # a length / area / volume below 1e-12 of the model's is round-off around zero (a pole edge)
            zero = 1e-12 * diag ** dim
            km, kc = _kernel_measure(sub, dim, zero)
            gm, gc = _gmsh_measure(gmsh, dim, tag, zero)
            e_size = abs(km - gm) / max(abs(km), abs(gm), 1e-300) if (km or gm) else 0.0
            e_centre = math.dist(kc, gc) / diag
            if not (e_size <= rtol and e_centre <= rtol):   # also catches NaN
                raise HandoffError(
                    f"Kernel to gmsh hand-off: {kind} {k} of the kernel is not gmsh {kind} {tag} "
                    f"(size {km:.12g} vs {gm:.12g}, centres {e_centre * diag:.3g} apart). The entity numbering of the "
                    "two engines does not agree on this geometry, so the import was stopped.")
            worst_size, worst_centre = max(worst_size, e_size), max(worst_centre, e_centre)
    return {"tags": tags, "counts": {"bodies": len(tags["body"]), "faces": len(tags["face"]), "edges": len(tags["edge"]),
                                     "vertices": len(tags["vertex"])},
            "verified": list(verify), "max_error": {"size": worst_size, "centre": worst_centre}, "brep_bytes": size,
            "seconds": {"write": round(t_write - t0, 3), "import": round(t_import - t_write, 3),
                        "verify": round(time.monotonic() - t_import, 3)}}


def versions() -> dict[str, Any]:
    """Versions of the two engines of a hand-off: {"ocp", "occt" (the kernel's OpenCASCADE), "gmsh", "gmsh_occt"}."""
    from . import gmsh_versions

    return {"ocp": K.ocp_version(), "occt": K.occt_version(), **gmsh_versions()}

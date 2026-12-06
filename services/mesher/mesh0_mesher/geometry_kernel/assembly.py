"""STEP assembly reader on OpenCASCADE's XDE (STEPCAFControl): the shape, and for every body the product name, the
path through the assembly tree, the colour and the names and colours of its faces. Imports OCP: worker
processes only. write_step_assembly is the matching writer (parts placed any number of times, named and coloured
faces), used to build test geometry such as corpus part G01.

One read gives both the geometry and the labels: the shape is what STEPControl_Reader transfers (the same shape
shapes.read_step returns, converted to millimetres from the unit the file declares), and the XDE document built from
that transfer says which product each solid belongs to. Bodies are listed in kernel-index order.

Names follow what gmsh's importer shows today (Geometry.OCCImportLabels): a body carries the name of its part (the
product the solid belongs to), so the solids of a multi-body part all carry the part's name. The name the file gives
a solid itself (MANIFOLD_SOLID_BREP) is kept beside it as "solid_name".
"""
from __future__ import annotations

import os
from typing import Any

from . import _ocp as K
from . import shapes


class Assembly:
    """What read_step_assembly returns. `shape` and the "shape" of each body are kernel handles; everything else is
    plain data.

    bodies[k] describes kernel body k + 1: {"shape", "name": the part's product name ("" when the file gives none),
    "solid_name": the name the file gives the solid itself, "path": names of the assemblies above the part, root first, "part": id of the part label (bodies of the same part placed twice share
    it), "color": [r, g, b] in 0..1 or None, "face_names": {face index within the body, from 1: name},
    "face_colors": {face index within the body: [r, g, b]}}.
    stats: {"assemblies", "references", "leaf_instances", "parts", "bodies", "loose_faces", "unlabelled_bodies"}."""

    def __init__(self, shape: Any, bodies: list[dict[str, Any]], stats: dict[str, int], seconds: dict[str, float]):
        self.shape = shape
        self.bodies = bodies
        self.stats = stats
        self.seconds = seconds


def _name(label: Any) -> str:
    guid = K.TDataStd_Name.GetID_s()
    # FindAttribute on a label without the attribute nulls the handle it was given, which crashes the binding
    if label.IsNull() or not label.IsAttribute(guid):
        return ""
    attr = K.TDataStd_Name()
    if label.FindAttribute(guid, attr):
        text = attr.Get()
        # an empty name (ADVANCED_FACE('', ...)) has no character buffer: converting it crashes the binding
        return str(text.ToExtString()).strip() if text.Length() > 0 else ""
    return ""


def _color(tool: Any, label: Any) -> list[float] | None:
    c = K.Quantity_Color()
    for kind in (K.XCAFDoc_ColorType.XCAFDoc_ColorSurf, K.XCAFDoc_ColorType.XCAFDoc_ColorGen):
        if tool.GetColor_s(label, kind, c):   # OCP 8 binds the label overloads as static methods only
            # OpenCASCADE keeps linear RGB; the report carries the sRGB numbers the STEP file holds (COLOUR_RGB)
            return [round(_srgb(float(v)), 4) for v in (c.Red(), c.Green(), c.Blue())]
    return None


def _srgb(linear: float) -> float:
    v = min(max(linear, 0.0), 1.0)
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def _part(label: Any, colors: Any) -> dict[str, Any]:
    """The solids of one part label (in the part's own frame) with what the file says about them and their faces."""
    shape = K.XCAFDoc_ShapeTool.GetShape_s(label)
    solids = shapes.subshapes(shape, "body")
    part: dict[str, Any] = {"name": _name(label), "color": _color(colors, label), "solids": solids,
                            "solid_names": {}, "solid_colors": {}, "face_names": [{} for _ in solids],
                            "face_colors": [{} for _ in solids]}
    subs = K.Sequence_TDF_Label()
    K.XCAFDoc_ShapeTool.GetSubShapes_s(label, subs)
    if subs.Length() == 0:
        return part
    solid_index = K.shape_map()
    for s in solids:
        solid_index.Add(s)
    face_maps: list[Any] | None = None   # per solid: face -> index within the body (built on first use)
    for i in range(1, subs.Length() + 1):
        sub = subs.Value(i)
        s = K.XCAFDoc_ShapeTool.GetShape_s(sub)
        if s is None or s.IsNull():
            continue
        name, color = _name(sub), _color(colors, sub)
        if not name and color is None:
            continue
        if s.ShapeType() == K.TopAbs_SOLID:
            k = solid_index.FindIndex(s)
            if k:
                if name:
                    part["solid_names"][k - 1] = name
                if color is not None:
                    part["solid_colors"][k - 1] = color
        elif s.ShapeType() == K.TopAbs_FACE:
            if face_maps is None:
                face_maps = []
                for solid in solids:
                    m = K.shape_map()
                    K.TopExp.MapShapes_s(solid, K.TopAbs_FACE, m)
                    face_maps.append(m)
            for k, m in enumerate(face_maps):
                j = m.FindIndex(s)
                if j:
                    if name:
                        part["face_names"][k][j] = name
                    if color is not None:
                        part["face_colors"][k][j] = color
    return part


def read_step_assembly(path: str, face_names: bool = True) -> Assembly:
    """Read a STEP file with its assembly structure, names and colours.

    face_names: also read the names the file gives to faces and solids (ADVANCED_FACE / MANIFOLD_SOLID_BREP names;
    OpenCASCADE's read.stepcaf.subshapes.name). Raises shapes.KernelError when nothing can be read."""
    import time

    if not os.path.isfile(path):
        raise shapes.KernelError(f"STEP file not found: {path}")
    t0 = time.monotonic()
    reader = K.STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    for off in (reader.SetLayerMode, reader.SetPropsMode, reader.SetGDTMode, reader.SetMatMode, reader.SetViewMode,
                reader.SetSHUOMode):
        off(False)
    # process-wide OpenCASCADE setting of the kernel's own library (gmsh links another copy)
    K.Interface_Static.SetIVal_s("read.stepcaf.subshapes.name", 1 if face_names else 0)
    if reader.ReadFile(path) != K.IFSelect_RetDone:
        raise shapes.KernelError(shapes.NO_GEOMETRY)
    t_read = time.monotonic()
    doc = K.TDocStd_Document(K.TCollection_ExtendedString("XmlXCAF"))
    ok = reader.Transfer(doc)
    shape = reader.Reader().OneShape()
    if not ok or shape is None or shape.IsNull():
        raise shapes.KernelError(shapes.NO_GEOMETRY)
    t_transfer = time.monotonic()

    main = doc.Main()
    colors = K.XCAFDoc_ColorTool
    free = K.Sequence_TDF_Label()
    K.XCAFDoc_DocumentTool.ShapeTool_s(main).GetFreeShapes(free)
    stats = {"assemblies": 0, "references": 0, "leaf_instances": 0, "parts": 0, "bodies": 0, "loose_faces": 0,
             "unlabelled_bodies": 0}
    parts: dict[int, dict[str, Any]] = {}   # label tag path -> part
    part_ids: dict[str, int] = {}
    placed = K.shape_map()                  # located solid -> index into `found`
    found: list[dict[str, Any]] = []

    def entry(label: Any) -> str:
        out, lab = [], label
        while not lab.IsRoot():
            out.append(str(lab.Tag()))
            lab = lab.Father()
        return ":".join(reversed(out))

    def walk(label: Any, loc: Any, path_names: list[str], inst_color: list[float] | None) -> None:
        if K.XCAFDoc_ShapeTool.IsAssembly_s(label):
            stats["assemblies"] += 1
            comps = K.Sequence_TDF_Label()
            K.XCAFDoc_ShapeTool.GetComponents_s(label, comps, False)
            here = path_names + [_name(label)]
            for i in range(1, comps.Length() + 1):
                comp = comps.Value(i)
                ref = K.TDF_Label()
                if K.XCAFDoc_ShapeTool.GetReferredShape_s(comp, ref):
                    stats["references"] += 1
                    walk(ref, loc.Multiplied(K.XCAFDoc_ShapeTool.GetLocation_s(comp)), here,
                         _color(colors, comp) or inst_color)
            return
        stats["leaf_instances"] += 1
        key = entry(label)
        if key not in part_ids:
            part_ids[key] = len(part_ids) + 1
            parts[part_ids[key]] = _part(label, colors)
        pid = part_ids[key]
        part = parts[pid]
        for k, solid in enumerate(part["solids"]):
            located = solid.Moved(loc)
            if placed.Contains(located):
                continue
            placed.Add(located)
            found.append({"name": part["name"], "solid_name": part["solid_names"].get(k, ""), "path": [n for n in path_names if n],
                          "part": pid, "color": part["solid_colors"].get(k) or inst_color or part["color"],
                          "face_names": part["face_names"][k], "face_colors": part["face_colors"][k]})

    for i in range(1, free.Length() + 1):
        walk(free.Value(i), K.TopLoc_Location(), [], None)
    stats["parts"] = len(parts)

    bodies: list[dict[str, Any]] = []
    for solid in shapes.subshapes(shape, "body"):
        k = placed.FindIndex(solid)
        info = found[k - 1] if k else None
        if info is None:
            stats["unlabelled_bodies"] += 1
            info = {"name": "", "solid_name": "", "path": [], "part": 0, "color": None, "face_names": {}, "face_colors": {}}
        bodies.append({"shape": solid, **info})
    stats["bodies"] = len(bodies)
    stats["loose_faces"] = shapes.count(shape, "face") - sum(shapes.count(b["shape"], "face") for b in bodies) if bodies \
        else shapes.count(shape, "face")
    return Assembly(shape, bodies, stats, {"read": round(t_read - t0, 3), "transfer": round(t_transfer - t_read, 3),
                                           "labels": round(time.monotonic() - t_transfer, 3)})


def write_step_assembly(path: str, root: str, parts: list[dict[str, Any]], instances: list[dict[str, Any]]) -> dict[str, int]:
    """Write a one-level STEP assembly (AP214, millimetres) through XDE.

    parts: [{"name": product name, "brep": path of a BREP file holding one solid, "color": [r, g, b] in 0..1 (sRGB) or
    None, "faces": [{"at": [x, y, z], "name": str or None, "color": [r, g, b] or None}]}]; a face is the one whose
    centre of mass is at "at" (within 1e-6 of the part's extent), in the coordinates of the BREP file.
    instances: [{"part": index into parts, "matrix": 12 floats (3x4 rigid matrix, row-major) or None for "as built"}];
    a part listed more than once is written once and placed by the file each time (NEXT_ASSEMBLY_USAGE_OCCURRENCE).
    Returns {"parts", "instances", "named_faces", "colored_faces"}. The file's time stamp is the clock's: callers that
    need reproducible bytes normalise the header."""
    from . import instancing

    doc = K.TDocStd_Document(K.TCollection_ExtendedString("XmlXCAF"))
    tool = K.XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    colors = K.XCAFDoc_DocumentTool.ColorTool_s(doc.Main())

    def paint(label: Any, rgb: list[float]) -> None:
        c = K.Quantity_Color(float(rgb[0]), float(rgb[1]), float(rgb[2]), K.Quantity_TypeOfColor.Quantity_TOC_sRGB)
        colors.SetColor(label, c, K.XCAFDoc_ColorType.XCAFDoc_ColorSurf)

    top = tool.NewShape()
    K.TDataStd_Name.Set_s(top, K.TCollection_ExtendedString(root))
    labels = []
    named = colored = 0
    for part in parts:
        solids = shapes.subshapes(shapes.read_brep(part["brep"]), "body")
        if len(solids) != 1:
            raise shapes.KernelError(f"Part {part['name']!r}: its BREP file holds {len(solids)} solids, one is needed.")
        solid = solids[0]
        label = tool.AddShape(solid, False, False)
        K.TDataStd_Name.Set_s(label, K.TCollection_ExtendedString(part["name"]))
        if part.get("color"):
            paint(label, part["color"])
        if part.get("faces"):
            faces = shapes.subshapes(solid, "face")
            centres = [shapes.mass_properties(f, 2)["centroid"] for f in faces]
            box = shapes.bbox(solid)
            extent = max(box[3] - box[0], box[4] - box[1], box[5] - box[2])
            for want in part["faces"]:
                dist = [sum((a - b) ** 2 for a, b in zip(c, want["at"])) ** 0.5 for c in centres]
                j = min(range(len(faces)), key=dist.__getitem__)
                if dist[j] > 1e-6 * extent:
                    raise shapes.KernelError(f"Part {part['name']!r}: no face has its centre at {want['at']} (nearest is {dist[j]:.3g} away).")
                sub = tool.AddSubShape(label, faces[j])
                if want.get("name"):
                    K.TDataStd_Name.Set_s(sub, K.TCollection_ExtendedString(want["name"]))
                    named += 1
                if want.get("color"):
                    paint(sub, want["color"])
                    colored += 1
        labels.append(label)
    for inst in instances:
        loc = K.TopLoc_Location(instancing._trsf(inst["matrix"])) if inst.get("matrix") else K.TopLoc_Location()
        tool.AddComponent(top, labels[inst["part"]], loc)
    tool.UpdateAssemblies()
    writer = K.STEPCAFControl_Writer()
    writer.SetNameMode(True)
    writer.SetColorMode(True)
    # the parameter exists only once a STEPCAF controller has been created, so it is set after the writer
    if not K.Interface_Static.SetIVal_s("write.stepcaf.subshapes.name", 1):
        raise shapes.KernelError("The STEP writer does not accept face names (write.stepcaf.subshapes.name).")
    if not writer.Transfer(doc, K.STEPControl_StepModelType.STEPControl_AsIs) or writer.Write(path) != K.IFSelect_RetDone:
        raise shapes.KernelError(f"Writing the STEP assembly {os.path.basename(path)} failed.")
    return {"parts": len(parts), "instances": len(instances), "named_faces": named, "colored_faces": colored}

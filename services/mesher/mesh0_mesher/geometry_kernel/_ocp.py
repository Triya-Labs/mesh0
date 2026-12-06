"""The only module that imports OCP (OpenCASCADE 8.0.1 through cadquery-ocp-novtk).

Import it lazily, inside a worker process (see the package docstring). Everything the kernel uses from OCP is
re-exported here, with the OCP 8 naming hidden behind small helpers: older examples use names that no longer exist
(`TopoDS.Face_s`, `TopTools_IndexedMapOfShape`, `Bnd_Box.Get`).
"""
from __future__ import annotations

import OCP
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check, BRepAlgoAPI_Defeaturing
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex, BRepBuilderAPI_Transform
from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_Shell
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools, BRepTools_ReShape, BRepTools_WireExplorer
from OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as _AncestorMap
from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as _ShapeMap
from OCP.gp import gp_Pnt, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.IGESControl import IGESControl_Reader
from OCP.Message import Message, Message_PrinterOStream
from OCP.ShapeAnalysis import ShapeAnalysis_Edge
from OCP.ShapeFix import ShapeFix_Edge
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import (TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID,
                        TopAbs_VERTEX, TopAbs_WIRE)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Iterator, TopoDS_Shape, TopoDS_Wire
from OCP.TopTools import TopTools_FormatVersion

__all__ = [
    "BRepAdaptor_Curve", "BRepAdaptor_Curve2d", "BRepAdaptor_Surface", "BRepAlgoAPI_Check",
    "BRepAlgoAPI_Defeaturing", "BRepBndLib", "BRepBuilderAPI_MakeVertex",
    "BRepBuilderAPI_Transform", "BRepCheck_Analyzer", "BRepCheck_Shell", "BRepExtrema_DistShapeShape", "BRepGProp",
    "BRepTools", "BRepTools_ReShape", "BRepTools_WireExplorer", "BRep_Builder", "BRep_Tool", "Bnd_Box",
    "GProp_GProps", "IFSelect_RetDone", "IGESControl_Reader", "STEPControl_Reader", "ShapeAnalysis_Edge",
    "ShapeFix_Edge", "TopAbs_EDGE", "TopAbs_FACE", "TopAbs_FORWARD", "TopAbs_REVERSED", "TopAbs_SHELL",
    "TopAbs_SOLID", "TopAbs_VERTEX", "TopAbs_WIRE", "TopExp", "TopExp_Explorer", "TopTools_FormatVersion", "TopoDS",
    "TopoDS_Iterator", "TopoDS_Shape", "TopoDS_Wire", "gp_Pnt", "gp_Trsf", "gp_Vec",
    "ancestor_map", "as_edge", "as_face", "as_shell", "as_solid", "as_vertex", "as_wire", "bbox_corners", "enum_name",
    "ocp_version", "occt_version", "shape_map",
]

# OpenCASCADE prints its messages ("ERR StepFile ...", "Total number of loaded entities") to stdout, which in a worker
# is the JSON-lines channel to the service. Kernel functions report through return values and exceptions instead.
Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())


def ocp_version() -> str:
    """Version of the OCP bindings, e.g. "8.0.1.1"."""
    return str(OCP.__version__)


def occt_version() -> str:
    """Version of the OpenCASCADE library the bindings wrap: the first three parts of the OCP version (cadquery-ocp
    numbers its releases <OCCT major>.<minor>.<patch>.<build>)."""
    return ".".join(ocp_version().split(".")[:3])


def shape_map() -> _ShapeMap:
    """An empty indexed map of shapes (TopTools_IndexedMapOfShape in older OCP): indices start at 1, a shape met
    twice (same TShape and location, any orientation) keeps its first index."""
    return _ShapeMap()


def ancestor_map() -> _AncestorMap:
    """An empty indexed map shape -> list of ancestor shapes, for TopExp.MapShapesAndAncestors_s."""
    return _AncestorMap()


def as_face(shape: TopoDS_Shape):
    return TopoDS.Face(shape)   # OCP 8: a plain static method, not Face_s


def as_edge(shape: TopoDS_Shape):
    return TopoDS.Edge(shape)


def as_vertex(shape: TopoDS_Shape):
    return TopoDS.Vertex(shape)


def as_solid(shape: TopoDS_Shape):
    return TopoDS.Solid(shape)


def as_shell(shape: TopoDS_Shape):
    return TopoDS.Shell(shape)


def as_wire(shape: TopoDS_Shape):
    return TopoDS.Wire(shape)


def enum_name(value: object) -> str:
    """"BRepCheck_NotClosed" for BRepCheck_Status.BRepCheck_NotClosed, "GeomAbs_Plane" for a surface type, ..."""
    return str(value).split(".")[-1]


def bbox_corners(box: Bnd_Box) -> list[float]:
    """[xmin, ymin, zmin, xmax, ymax, zmax] of a bounding box (Bnd_Box.Get is not usable from OCP 8)."""
    lo, hi = box.CornerMin(), box.CornerMax()
    return [lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z()]

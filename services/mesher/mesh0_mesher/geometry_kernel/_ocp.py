"""The only module that imports OCP (OpenCASCADE 8.0.1 through cadquery-ocp-novtk).

Import it lazily, inside a worker process (see the package docstring). Everything the kernel uses from OCP is
re-exported here, with the OCP 8 naming hidden behind small helpers: older examples use names that no longer exist
(`TopoDS.Face_s`, `TopTools_IndexedMapOfShape`, `Bnd_Box.Get`).
"""
from __future__ import annotations

import OCP
from OCP.Bnd import Bnd_Box
from OCP.BOPAlgo import BOPAlgo_Builder
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check, BRepAlgoAPI_Common, BRepAlgoAPI_Defeaturing, BRepAlgoAPI_Splitter
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeVertex,
                                BRepBuilderAPI_MakeWire, BRepBuilderAPI_Sewing, BRepBuilderAPI_Transform)
from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_Shell
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.BRepTools import BRepTools, BRepTools_ReShape, BRepTools_WireExplorer
from OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as _AncestorMap
from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as _ShapeMap
from OCP.collections import List_TopoDS_Shape, Sequence_TDF_Label
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.Geom import Geom_OffsetSurface, Geom_Plane
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.gp import gp_Ax1, gp_Ax2, gp_Ax3, gp_Circ, gp_Cylinder, gp_Dir, gp_Lin, gp_Pln, gp_Pnt, gp_Pnt2d, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.IGESControl import IGESControl_Reader
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.IMeshTools import IMeshTools_MeshAlgoType, IMeshTools_Parameters
from OCP.Interface import Interface_Static
from OCP.Message import Message, Message_PrinterOStream
from OCP.OSD import OSD_ThreadPool
from OCP.Quantity import Quantity_Color, Quantity_TypeOfColor
from OCP.ShapeAnalysis import ShapeAnalysis_Edge
from OCP.ShapeFix import ShapeFix_Edge
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.STEPCAFControl import STEPCAFControl_Reader, STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_Reader, STEPControl_StepModelType
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import (TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_IN, TopAbs_ON, TopAbs_OUT, TopAbs_REVERSED,
                        TopAbs_SHELL, TopAbs_SOLID, TopAbs_VERTEX, TopAbs_WIRE)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Iterator, TopoDS_Shape, TopoDS_Wire
from OCP.TopTools import TopTools_FormatVersion
from OCP.XCAFDoc import XCAFDoc_ColorTool, XCAFDoc_ColorType, XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

__all__ = [
    "BOPAlgo_Builder", "BRepAlgoAPI_Common", "BRepAlgoAPI_Splitter", "List_TopoDS_Shape", "BRepBuilderAPI_MakeFace", "BRepClass3d_SolidClassifier", "TopAbs_OUT",
    "gp_Ax1", "gp_Ax3", "gp_Dir", "gp_Lin", "gp_Pln", "IntCurvesFace_ShapeIntersector",
    "BRepAdaptor_Curve", "BRepAdaptor_Curve2d", "BRepAdaptor_Surface", "BRepAlgoAPI_Check",
    "BRepAlgoAPI_Defeaturing", "BRepBndLib", "BRepBuilderAPI_MakeVertex",
    "BRepBuilderAPI_Transform", "BRepCheck_Analyzer", "BRepCheck_Shell", "BRepClass_FaceClassifier",
    "BRepExtrema_DistShapeShape", "BRepGProp", "BRepLProp_SLProps", "BRepMesh_IncrementalMesh", "BRepTools", "BRepTools_ReShape", "BRepTools_WireExplorer", "BRep_Builder",
    "BRep_Tool", "Bnd_Box", "GCPnts_TangentialDeflection", "GProp_GProps", "IFSelect_RetDone", "IGESControl_Reader",
    "IMeshTools_MeshAlgoType", "IMeshTools_Parameters", "Interface_Static", "OSD_ThreadPool", "Quantity_Color",
    "Quantity_TypeOfColor", "STEPCAFControl_Reader", "STEPCAFControl_Writer", "STEPControl_Reader",
    "STEPControl_StepModelType", "Sequence_TDF_Label", "ShapeAnalysis_Edge", "ShapeFix_Edge",
    "TCollection_ExtendedString", "TDF_Label", "TDataStd_Name", "TDocStd_Document", "TopAbs_EDGE", "TopAbs_FACE",
    "TopAbs_FORWARD", "TopAbs_IN", "TopAbs_ON", "TopAbs_REVERSED", "TopAbs_SHELL", "TopAbs_SOLID", "TopAbs_VERTEX", "TopAbs_WIRE", "TopExp",
    "TopExp_Explorer", "TopLoc_Location", "TopTools_FormatVersion", "TopoDS", "TopoDS_Compound", "TopoDS_Iterator",
    "TopoDS_Shape", "TopoDS_Wire", "XCAFDoc_ColorTool", "XCAFDoc_ColorType", "XCAFDoc_DocumentTool",
    "XCAFDoc_ShapeTool", "ancestor_map", "as_edge", "as_face", "as_shell", "as_solid", "as_vertex", "as_wire",
    "BRepBuilderAPI_MakeEdge", "BRepBuilderAPI_MakePolygon", "BRepBuilderAPI_MakeWire", "BRepBuilderAPI_Sewing", "BRepOffsetAPI_MakeOffsetShape", "BRepPrimAPI_MakePrism", "BRepPrimAPI_MakeRevol",
    "GeomAPI_ProjectPointOnSurf", "Geom_OffsetSurface", "Geom_Plane", "IntCurvesFace_ShapeIntersector", "ShapeUpgrade_UnifySameDomain", "gp_Ax2", "gp_Circ", "gp_Cylinder", "gp_Lin",
    "bbox_corners", "enum_name", "gp_Pnt", "gp_Pnt2d", "gp_Trsf", "gp_Vec", "occt_version", "ocp_version", "shape_map",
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

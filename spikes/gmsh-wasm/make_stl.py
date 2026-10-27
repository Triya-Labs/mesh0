"""Write an STL of a sample part with native gmsh, as input for the STL-classification cases.

    python make_stl.py ../../services/mesher/samples/bracket.step out/bracket.stl [size]
"""
import sys

import gmsh

src, dst = sys.argv[1], sys.argv[2]
size = float(sys.argv[3]) if len(sys.argv) > 3 else 2.0
gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
gmsh.model.occ.importShapes(src)
gmsh.model.occ.synchronize()
gmsh.option.setNumber("Mesh.MeshSizeMax", size)
gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 24)
gmsh.model.mesh.generate(2)
gmsh.option.setNumber("Mesh.Binary", 1)
gmsh.write(dst)
print(f"{dst}: {len(gmsh.model.mesh.getElements(2)[1][0])} triangles")
gmsh.finalize()

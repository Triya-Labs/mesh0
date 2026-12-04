"""Milestone 1 follow-up: the split getElementQualities call returns exactly the serial values."""
import gmsh
import numpy as np

from mesh0_mesher.worker import quality


def test_parallel_qualities_match_serial():
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Verbosity", 0)
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.45)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        _, tags, _ = gmsh.model.mesh.getElements(3)
        t = np.concatenate(tags)
        assert len(t) >= quality._PARALLEL_MIN
        for name in ("volume", "minSICN", "minEdge", "minDetJac"):
            serial = np.asarray(gmsh.model.mesh.getElementQualities(t, name))
            par = quality._safe(t, name)
            assert np.array_equal(serial, par), name
    finally:
        gmsh.finalize()

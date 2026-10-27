"""Derive vtk/unv/bdf exports from the mesh's binary .msh master on demand.

Usage: python -m mesh0_mesher.worker.export_worker <mesh.msh> <output file>
"""
from __future__ import annotations

import sys


def main(src: str, dst: str) -> None:
    import gmsh

    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.open(src)
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.option.setNumber("Mesh.Binary", 0)
        gmsh.write(dst)
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

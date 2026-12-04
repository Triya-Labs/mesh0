"""PR-20 F03 server profiling: the two low-risk speed-ups give the same output as before (unused-node purge with a tag
mask, chunked deck formatting byte for byte equal to np.savetxt)."""
from __future__ import annotations

import io

import gmsh
import numpy as np
import pytest

from mesh0_mesher.worker.inp_writer import _savetxt
from mesh0_mesher.worker.mesh_worker import _purge_unused_gmsh_nodes


@pytest.mark.parametrize("shape,fmt,newline", [
    ((50_123, 11), "%d", "\n"), ((7, 16), "%d", ",\n"), ((1, 3), "%d", "\n"),
    ((45_001, 4), ["%d", "%.10g", "%.10g", "%.10g"], "\n"),
])
def test_chunked_rows_match_savetxt_byte_for_byte(shape, fmt, newline):
    rng = np.random.default_rng(7)
    if isinstance(fmt, list):
        rows = np.column_stack([np.arange(1, shape[0] + 1), rng.normal(scale=1e3, size=(shape[0], 3)) * rng.choice([1e-9, 1, 1e7], size=(shape[0], 3))])
        rows[3, 1] = -0.0
        rows[4, 2] = 123456789.123456789
    else:
        rows = rng.integers(-(2 ** 40), 2 ** 40, size=shape, dtype=np.int64)
    want, got = io.StringIO(), io.StringIO()
    np.savetxt(want, rows, fmt=fmt, delimiter=", ", newline=newline)
    _savetxt(got, rows, fmt, newline=newline, chunk=997)
    assert got.getvalue() == want.getvalue()


def test_purge_drops_exactly_the_unused_nodes():
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("p")
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.3)
        gmsh.model.mesh.generate(3)
        assert _purge_unused_gmsh_nodes() == 0
        before = set(gmsh.model.mesh.getNodes()[0].tolist())
        # orphan nodes on the volume: no element uses them
        top = int(gmsh.model.mesh.getMaxNodeTag())
        gmsh.model.mesh.addNodes(3, 1, [top + 1, top + 5], [0.5, 0.5, 0.5, 0.2, 0.2, 0.2])
        n_el = sum(len(t) for t in gmsh.model.mesh.getElements()[1])
        assert _purge_unused_gmsh_nodes() == 2
        assert set(gmsh.model.mesh.getNodes()[0].tolist()) == before
        assert sum(len(t) for t in gmsh.model.mesh.getElements()[1]) == n_el
    finally:
        gmsh.finalize()

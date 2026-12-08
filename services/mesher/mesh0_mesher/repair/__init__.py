"""The repair engine: the third engine of mesh0 (Wave C). The kernel prepares geometry, gmsh meshes it, and this
package works on the finished mesh. Plain arrays in, plain arrays and a report out: nothing here imports gmsh or OCP.

  spec.py     the Mesh-to-Spec contract (what a repaired mesh must meet, how far the surface may move)
  metrics.py  the product's tetrahedron metrics on arrays (the SICN equals gmsh's minSICN)
  patch.py    failing elements and their rings as a patch, its skin split into interface and CAD triangles, the
              cause of every failing element, and the way back into the mesh
  mmg.py      the only module that imports mmgpy, and only inside a child process under a time budget
  report.py   the report every job carries in its summary (counts before and after, operators, node moves, volume)

Rules (docs/qa-audit/WAVE_C_PLAN.md section 4):
* The loop only keeps improvements, and a part without a failing element is not touched.
* Interfaces are locked: triangles shared with another body are required, bit for bit after a repair.
* No threshold moves: the contract's defaults are the gate constants of worker/quality.py, never looser.
* MMG runs on a patch in a child process under a time budget; an overrun or a crash costs that operator, not the job.
* The FastAPI process imports none of mmgpy, scipy, OCP. spec.py and report.py are safe to import anywhere.

API 1 (PR-C1): the package, the contract, the report format and a stage that only measures. No mesh is changed yet.
"""
from __future__ import annotations

REPAIR_API = 1

__all__ = ["REPAIR_API"]

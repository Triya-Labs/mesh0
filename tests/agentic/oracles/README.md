# Oracles (lane 1B)

Python oracles that grade mesh0 output against analytical, structural and solver-level truth. Every module runs as
`python3 -m tests.agentic.oracles.<name>` from the repo root: one JSON object on stdin, one on stdout
(`{"oracle", "status": "pass"|"fail"|"skip"|"error", "checks": [{name, status, expected, actual, detail}], ...}`).
Exit code 0 for pass / skip, 1 for fail, 2 for error (bad input or an exception, with `error` and `traceback`).
The oracles read the product's files but import none of its code; element tables come from the CalculiX / gmsh
manuals (`common.py`). gmsh is used only as a calculator on the deck's own elements (SICN, Jacobians, Gauss volume).

| Module | Input (main fields) | What it checks |
| --- | --- | --- |
| `locate` | `topology`, `tessellation` (tess.m0b), `locators` | The README locator rule, line for line with `harness/locate.ts` (tested against it when present). Returns `tags`; zero / several matches fail, never guess. |
| `geometry` | `topology`, `truth` (manifest), `tolerances`, `measured`, `mapping`, `source_unit`, `scale_applied` | Topology counts, volume, area, centroid, inertia (parallel-axis over bodies, per-component tolerance), mass per material (volume × density, model unit → kg), interfaces, gaps, small features, measurements, remap statuses. Conventions are in the module docstring. |
| `inp_validate` | `inp`, `summary`, `expect` {order, hex_formulation, ties, volume, body_volumes, volume_rel, mesh_only}, `thresholds`, `tie_tol` | Keyword syntax and order, ≤ 132 chars and ≤ 16 entries per element line, CalculiX element types, unique ids, connectivity refs, node count per type, positive corner Jacobian, mid-side nodes on their edges (catches node permutations), C3D20R / C3D8 defaults (C3D8I only for `hex_formulation: incompatible`), `QUALITY_FAIL` / `QUALITY_WARN` membership re-evaluated from the spec 4.3 gate table (borderline elements within 0.1 % of a threshold are ignored) and sizes vs `summary.gates`, free and coincident nodes (tie surfaces excluded), `*SURFACE` faces are free faces, each `*TIE` names two existing, distinct, non-empty surfaces with no shared nodes and ≥ 99 % of slave nodes on the master, BODY_ sets disjoint and covering, isoparametric volumes per body and in total. |
| `ccx_check` | `inp`, `fixed` / `load.on` selectors (plane, surface, planar locator; optional `elset`), `load.force`, `analytic`, `expect`, `timeout_s` | Appends steel, a clamp, a uniform traction as consistent nodal loads, `*STATIC`, runs `ccx` with a timeout. Solver accepted (exit 0, no `*ERROR`), reaction balance, finite / bounded displacements, cantilever tip vs PL³/3EI + Timoshenko shear, slave/master displacement continuity per `*TIE`. `skip` when `ccx` is missing. |
| `mesh_metrics` | `msh` (or `m0b`), `expect` {volume, min_edge_floor, max_edge, element bounds, min_sicn, max_aspect}, `rays` | Isoparametric volume sum, SICN / Jacobian ratio / aspect percentiles, min/max edge, cells crossed along a segment (proximity). M0B gives straight-sided volume and edges only. |
| `parity` | `a`, `b` results {topology, mapping, mesh (MeshSummary), inp, seconds} | Topology exact, volumes 1e-6, mapping statuses exact, element count and DOF ±10 %, element types and gate verdict exact, deck set / surface names and ties, timings reported. |

Tests: `python3 -m pytest tests/agentic/oracles/tests` (about 30 s). Hand-written decks (`tests/decks.py`) cover good
and broken cases (inverted element, missing node, wrong node count, duplicate ids, wrong hex type, swapped mid-side
node, empty / unknown / non-coincident tie surface, interior surface face, unknown keyword, long line, analysis
keywords in a mesh export, tampered `QUALITY_WARN`). Real decks come from the service's own workers on
`services/mesher/samples/` (bracket tet10 and hex8, housing with a tied lid) via `tests/service.py`, which runs
`mesh0_mesher.worker.*` as subprocesses. Solver tests: structured C3D8I and C3D20R cantilevers within 3 % of beam
theory, C3D8 reported as locking, tied blocks carry load and untied ones fail, service C3D10 bar within 3 %.

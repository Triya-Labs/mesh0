# Findings log (running, pre-synthesis)

Raw findings as lanes report them. Wave 4 turns these into PR blueprints in GAP_AND_PR_ROADMAP.md.

| # | Source | Finding | Evidence | Provisional severity |
| --- | --- | --- | --- | --- |
| F-1 | 1B oracles | Any tied assembly gets gate verdict FAIL: the `duplicate_nodes` rule counts the deliberately separate tie-surface nodes (housing with a lid group: 1282). | PR #22 oracle tests | P1 (wrong verdict) |
| F-2 | 1B oracles | Subdivided hex meshes do not follow curved faces: C3D20R volume +0.42 % on bracket; nodes on an r 5.5 hole lie between r 5.22 and 5.75. | PR #22 | P1 |
| F-3 | 1B oracles | Consequence of F-2: mesh0 C3D8I cantilever 9 % too flexible vs analytical, while a structured C3D8I bar is within 1.3 %. | PR #22 ccx_check | P1 |
| F-4 | 1A corpus | A03 sphere fails geometry import with default healing ("Impossible to mesh periodic surface"). | `oracles.geometry` on A03 | P0 (basic primitive cannot import) |
| F-5 | 1A corpus | D02 inch STEP reports `source_units` mm: `detect_step_units` matches the MILLI unit inside the INCH conversion-based unit first (OCC itself converts correctly, so scale is right but the report is wrong). | D02 | P1 |
| F-6 | 1A corpus | F05 IGES with bad units segfaults the geometry worker (exit 139). | F05 | P0 (crash) |
| F-7 | 1A corpus | D01 IGES imports as faces only; OCC needs ~1e-4 sew tolerance to close the shell. | D01 iges | P1 |
| F-8 | 1A corpus | STL imports report body volume 0. | D01 stl, D05 | P1 |
| F-9 | 1A corpus | A05 torus bbox loose by 5.8 mm (OCC bbox, not tight); may be oracle tolerance. | A05 | P3 / oracle |
| F-10 | 1A corpus | F02 edge-only contact produces no interface entry (recorded as `truth.line_contacts`). | F02 | P2 |

## Gate 1 (2026-12-03, integration branch after #21, #22, #23)

* `tests/corpus/generate_corpus.py --check`: 30 geometries, 46 files reproduce byte for byte (4.8 MB).
* `pytest tests/corpus tests/agentic/oracles/tests`: 126 passed (incl. Python vs TypeScript locator agreement).
* `tests/agentic/run.sh harness`: 10/10 (server driver, PWA dev driver, offline preview, server-mode Vite proxy, budget timeout).
* Plan deviations accepted from 1A: D02 expects `scale_applied` 1.0 (OCC converts declared STEP units itself; the
  reported `source_units` is the thing under test); entities smaller than the locator tolerance use an `at` point;
  the 0.05 and 0.08 mm gaps are measured body to body; remap truth lists only non-kept items (MappingReport omits kept).

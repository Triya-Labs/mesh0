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

## Wave 2A import/healing (PR #24): 412 rows, 366 pass, 39 fail, 1 timeout, 6 known_gap

Confirmed in both modes: F-4, F-5, F-6 (server exit -11, PWA "null function"; backend survives), F-7, F-8, F-9, F-10.

| # | Finding | Rerun | Provisional severity |
| --- | --- | --- | --- |
| F-11 | D02 `source_unit=mm` override has no effect (still 101.6 mm edge, expected 4 mm); works on D03. | `run.sh import_healing --grep "units D02"` | P1 |
| F-12 | D02 `source_unit=in` scales by 25.4 a second time (2580 mm edge): silent wrong geometry. Likely same root as F-5. | same | P0 (silent wrong geometry) |
| F-13 | C04 with groups {base},{blocks}: faces unshared but **0 tied interfaces** (expected 2); `groups.py:_common_area` `occ.intersect` on coplanar faces returns nothing → no `*TIE`. | `--grep "conformal C04"` | P0 (assembly silently unconnected) |
| F-14 | C01 with `conformal_assembly=false` still shares the contact face; its interface area is 0. | `--grep "conformal C01"` | P1 |
| F-15 | D04 healing off: 5/13/9 faces/edges/vertices vs manifest 5/20/20; triage importer merge vs manifest. | `--grep "healing D04"` | triage |
| F-16 | D05 leaky STL: server times out at 30 s (stuck tessellating); PWA imports with no "not closed" warning. | `--grep "corrupt D05 leaky"` | P1 (hang) / P2 |
| F-17 | STL topology parity: server 32/76/46 vs PWA 18/44/29. | pwa_parity | P2 |

## Wave 2B mesh controls (PR #25): 172 rows, 135 pass, 27 fail, 8 timeout, 2 skip

Confirmed: F-4 (8 A03 rows blocked), F-2 (A05 hexes).

| # | Finding | Rerun (`tests/agentic/run.sh mesh_controls --grep …`) | Provisional severity |
| --- | --- | --- | --- |
| F-18 | Virtual topology on a 90° face pair crashes the server worker (exit -11); PWA times out. | `sizing/B05` | P0 (crash/hang) |
| F-19 | VT on a tangent pair: quadratic hangs in the high-order optimiser; linear has no effect (internal edge still meshed). | `sizing/B05` | P0 (hang) / P1 |
| F-20 | Face-scoped prism inflation warns it falls back to graded refinement, but nothing is refined: `mesh_worker.py` runs `generate(2)` before the size fields exist. | `inflation/A06` | P1 (silent no-op) |
| F-21 | Body prism layers + face sizing fail with a PLC error. | `inflation/A06` | P1 |
| F-22 | Proximity: ~1.9 cells across B01's 1 mm plate and 1.1 across the slot (target 3); default size floor 0.537 caps it; with the floor off the mesh times out. | `proximity/B01` | P1 |
| F-23 | Neither backend resolves `SizingControl.named_selection`; only the UI client (`lib/scopedControls.ts`) does, so API users silently lose the control. | `sizing/B05` | P1 |
| F-24 | PWA only: `.msh` export declares a 4-byte size_t, so 64-bit gmsh refuses it. | `msh_export/A06` | P1 |
| F-25 | Linear tets on A05 torus 4.9 % low in volume (tolerance 3 %): curvature capture too coarse at default. | `element_types/A05` | P2 |
| F-26 | PWA only, borderline: region median edge 1.42 h vs 1.4 h band. | `regions/A01` | P3 |

Harness gap (H-1): `Driver.exportText` corrupts binary `.msh` (text decoding). Oracle note: proximity graded as gap / median wall edge.

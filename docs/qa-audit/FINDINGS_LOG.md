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

## Wave 2C quality/failure/export (PR #26): 370 rows, 334 pass, 36 fail

Confirmed both modes: F-1 (tied housing FAIL, duplicate_nodes 1400), F-3 (C3D8I A06 8.3 % too flexible), F-4, F-7 (IGES deck volume wrong),
F-16 (leaky STL: server timeout, PWA wrong volume), F-13 (C04 no `*TIE`; ccx shows blocks floating). F-13 is geometry-specific:
the housing sample with a lid group ties correctly (ccx reaction −500 N); C04's blocks sit inside a larger coplanar face.

| # | Finding | Rerun (`run.sh quality_export --grep …`) | Provisional severity |
| --- | --- | --- | --- |
| F-27 | F01 "Retry with Frontal" reports success with only S6 shells ("Volume 1 produced no elements") and verdict PASS: a failed solid mesh looks valid. | `failure/F01` | P0 (silent wrong result) |
| F-28 | B04 meshes at default, but the "raise defeature threshold" retry (0.004→0.01) makes it fail (overlapping facets, surface 13). | `failure/B04` | P1 |
| F-29 | F01 with Delaunay: diagnostics give only a point, no failing face. | `failure/F01` | P2 |
| F-30 | PWA tab crashes meshing E02 v1 at default settings (4/4, fresh contexts); server meshes it (5.5k elements). | `MESH0_QA_MODES=pwa … --grep 'sweep/E02/'` | P0 (crash, PWA) |
| F-31 | PWA `.msh` unreadable by 64-bit gmsh (= F-24). | `sweep/A01_step/` | P1 |
| F-32 | F03: fineness 0.2→0.8 changes element count only ×1.03 (~795k): fineness slider ineffective on this part (recorded as pass by the lane; to triage in Wave 3). | `sweep/F03` | P2 (triage) |

## Wave 2D UI (PR #27): 75 rows, 67 pass, 8 fail

Passes worth noting: mass panel matches analytic steel/aluminium mass and inertia (A01, A02); all 28 shortcuts, 7 views,
ortho, render modes, stale marks, F01 diagnostics card and all 5 retries. F-4 confirmed in the UI (A03 mass rows blocked).
Missing stable selectors: `tests/agentic/suites/ui/README.md` (P3 testability).

| # | Finding | Rerun (`run.sh ui --grep …`) | Provisional severity |
| --- | --- | --- | --- |
| F-33 | Node mode picks the wrong node: clicking A01's front face (y=0) returns nodes on x=0 / y=100 faces, 100–118 mm from the click, both modes and both projections; id/coords match `*NODE`, so the panel looks right while naming the wrong node. | `"standard\|node-mode"`, `ui/server` | P1 |
| F-34 | Right-click menu "Select other" does nothing (pick stack emptied, selection unchanged); N key works. | `ui/select/behind` | P2 |
| F-35 | Histogram bin edge: min-angle bin 45–49.5 isolates 4,773 vs label 4,770 (float32 buffer vs float64 binning). | `histogram` | P3 |
| F-36 | Per-body colour/transparency lost on reload (display-only store state reset by `openProject`). | `body-colour` | P2 |

## Wave 2E PWA offline + parity (PR #28): 174 rows, 145 pass, 17 fail, 11 timeout, 1 skip

Confirmed: F-4 (every mode, offline too), F-30 (E02 v1 crashes the PWA renderer; server 0.8 s), F-16/F-17 (STL).
Offline: all 7 importable core geometries match the online preview exactly, no network requests, survive an offline reload.
Envelope: server 1.97 M elements in 86 s (3.1 GB RSS); PWA 895 k in 75 s (1.9 GB); PWA ≈ 2–2.5× slower.

| # | Finding | Rerun (`run.sh pwa_parity --grep …`) | Provisional severity |
| --- | --- | --- | --- |
| F-37 | Gate verdict differs between modes on B01, B05, C02, D02, E01-v1, E03-v1, F02 (set changes between runs: C03, E04 in run 1): verdicts sit on a threshold with nondeterministic meshes. | `"parity <case>"` | P2 |
| F-38 | D01 STL: server mesh times out, PWA meshes; 32 vs 18 faces. | `"parity D01-stl"` | P2 |
| F-39 | D05 closed STL: 357 k vs 252 k elements (29 % apart). | `"parity D05-stl_closed"` | P2 |
| F-40 | D05 leaky STL: server import times out; PWA makes 1 face / 2 elements with no error. | `"parity D05-stl_leaky"` | P1 |
| F-41 | PWA cannot store ~2 M-element meshes: F03 at 0.15× fails post-processing, "serialized value too large (151 MB, max 133 MB)" (IndexedDB). Server: 86 s. | `"perf F03"` | P1 |
| F-42 | The v2 mesh of all four E pairs with their canonical settings times out in both modes (mapping reports themselves match across modes). Canonical settings include virtual topology, so possibly F-18/F-19: triage in Wave 3. | `remap` rows / `"E0"` | P0 candidate (hang) |

## Gate 2 (2026-12-03, integration branch after #24–#28)

* 1,203 result rows across 5 lanes: 1,047 pass, 127 fail, 20 timeout, 6 known_gap, 3 skip, **0 error, 0 flaky**.
* Coverage: all 81 feature keys used by the lanes map onto the §5 matrix and every §5 row has at least one result
  (including both server and PWA modes for every engine feature, offline for the core set, UI for every UI row).
* No uninvestigated harness crashes. One harness gap (H-1, `exportText` on binary `.msh`) was worked around inside lanes.

## Wave 3 additions (root cause and capability)

| # | Source | Finding | Severity |
| --- | --- | --- | --- |
| C-1 | 3C | Hex Jacobian metric constant 0.2327 (gmsh minSJ on subdivided hexes); hex Jacobian gates never fire | P1 |
| C-2 | 3C | C3D8I on subdivided hexes 8–11 % too flexible and not converging; F-3 raised to **P0** | P0 |
| C-3 | 3C | Body prism layers create pyramids that are dropped from the deck with only a warning | P0 |
| C-4 | 3C | Every body-prism mesh FAILs from orphan/coincident nodes (same as N-1) | P1 |
| C-5 | 3C | Body prisms fail with PLC errors on B02, B03, B05; 4 inverted on D01 | P1 |
| C-6 | 3C | Near-degenerate elements only WARN (C02 hex SICN 4.7e-5; D04 aspect 5.3e6) | P1 |
| C-7 | 3C | Edge-ratio gate flags every prism layer element | P3 |
| C-8 | 3C → 3A | "B top" control has no faces at mesh time: body B is suppressed; misleading message, not a remap bug | P2 |
| N-1 | 3A | Body prism layer seams give duplicate/free nodes → FAIL | P1 |
| N-2 | 3A | Virtual topology leaves unused nodes (also written to the deck) → FAIL | P1 |
| N-1 (3B) | 3B | gmsh-wasm with threads > 1 stalls in the browser (not reachable today) | P3 |
| H-1 | 3B | Harness: `exportText` UTF-8-decodes binary `.msh` (harness bug, not product) | harness |

Severity changes from Wave 3: F-3 P1→P0; F-15 triage→P2; F-16/F-40 P1→P0 (server hang); F-26 → oracle tolerance; F-32 P2→P3; C-8 → P2.
Synthesised into `GAP_AND_PR_ROADMAP.md`.

# Milestone 3 results (server-first)

Scope, as planned in `MILESTONE_3_PLAN.md` (approved 2026-12-04: PR-24a only, D-F9 product fix, weekday nightly): the M3-0 WASM freeze, PR-21, PR-20, PR-22 and PR-24a.
From this milestone on, the production mesher is the server (FastAPI + native gmsh). The browser engine (`apps/web/src/engine/`, `apps/web/src/local/`) is frozen at `a2251b8`, and `pwa_parity` is not run.
Tip: `main` at `f019461`. All four server lanes were run in full on it with `MESH0_QA_MODES=server`.

## 1. Server-only progression

Server rows only (mode `server`; the ui lane counted whole). Counts are pass / fail / timeout from the first result of every row in each milestone's full run.

| Lane | Audit `065018a` | M1 `61d4563` | M2 `3dc13d5` | **M3 `f019461`** |
| --- | --- | --- | --- | --- |
| import_healing | 183 / 19 / 1 (+3 known gap) | 200 / 3 / 0 (+3 known gap) | 202 / 1 / 0 (+3 known gap) | **209 / 0 / 0** (+1 known gap) |
| mesh_controls | 68 / 13 / 4 (+1 skip) | 77 / 7 / 2 (+1 skip) | 86 / 5 / 0 | **91 / 2 / 0** |
| quality_export | 168 / 17 / 0 | 180 / 6 / 0 | 186 / 1 / 0 | **190 / 1 / 0** |
| ui | 67 / 8 / 0 (PWA engine) | 71 / 3 / 0 (+1 skip) (PWA engine) | 76 / 0 / 0 (PWA engine) | **77 / 0 / 0 (server)** |
| **Total** | **486 / 57 / 5** | **528 / 19 / 2** | **550 / 7 / 0** | **567 / 3 / 0** |

* Full-run times on 4 cores: import_healing 120 s, mesh_controls 945 s, quality_export 929 s, ui 721 s (45 min in all).
* No regressions vs M2. Fixed in M3: import_healing topology/A05 (F-9), mesh_controls element_types/A05 tet1 and hex1 (F-25) and inflation/A01/prism_body (M2-N3). The 13 new rows all pass: D06 named assembly ×6, fineness/F03, determinism/A01_prism_body, histogram all-bins, and D06 sweep ×4.
* The ui lane ran the browser engine in the audit, M1 and M2. From M3 it runs against the server (PR-22). The ids are unchanged.
* import_healing: two old placeholder rows were retired, `import.step_names/D01/server` and `import.ns_tags/D01/server`. Their stale `known_gap` entries stay in the raw file, and real checks on D06 replace them (see §2).
* Unit tests at `f019461`:
  * services/mesher pytest: **273 pass** (216 at M2).
  * apps/web `npm test`: **251 tests, 198 pass, 53 skipped** (the frozen Python ↔ WASM parity tests; `MESH0_WASM_PARITY=1` runs them).
  * `tsc -b` is clean; lint shows warnings only.
  * The Milestone 1 pytest flake did not recur.
* Oracle changes were only the approved ones: one `oracle spec update: CAD known gaps become real checks` commit (PR-24a, with its row table). F-9 was fixed in the product, with no oracle change (D-F9).
  * New rows came in `suite rows added` commits.
  * PR-20 added `curvature_auto` to the expected preset table in `ui/presets/A06`. That is additive; nothing was relaxed.
  * The oracle self-test `test_service_hex_deck_and_tampered_quality_set` now drops the first QUALITY_WARN member that is not borderline (`inp_validate.py` unchanged). The check is as strict as before.
* No tolerance was widened and no budget was raised.

### Merged PRs

| Blueprint | PR | Findings |
| --- | --- | --- |
| Milestone 2 results (docs) | #54 | — |
| Milestone 3 plan + M3-0 WASM freeze | #55 | engine/local READMEs; parity tests behind `MESH0_WASM_PARITY=1` |
| PR-21 histogram counts match isolation | #56 | F-35 |
| PR-20 sizing defaults, inflation stability, F03 server speed | #58 | F-32, F-25, M2-N3 |
| PR-22 stable selectors, ui lane on the server, `exportBytes`, tight topology bbox, server-only CI | #57 | testability gaps, H-1, F-9, CI |
| PR-24a STEP body names and NS_ body tags | #59 | 2 of 3 server CAD known gaps |

## 2. Findings

### Closed in Milestone 3
| Finding | Evidence |
| --- | --- |
| F-35 histogram vs isolation | The summary bins float64 values under the UI's own rule (`lib/gates.ts`), and the float32 `q_*` buffer moves by at most 1 ulp where rounding crossed an edge. NaN metrics stay NaN, not 0, so they are no longer isolated in bin 0. The new row `ui/quality/histogram-all-bins/A01/server` clicks 111 bins over all metrics with 0 mismatches. `ui/quality/histogram/A01` passes on the server. |
| F-25 torus volume | A05 linear tets and linear hexes are 1.23 % low (tolerance 3 %, was 4.9 %). `curvature_auto` uses 18° for linear elements and 36° for quadratic, so the default quadratic mesh does not change. |
| F-32 fineness | The fineness factor 2^(1−2f) scales the automatic curvature angle and the minimum size. On F03, 0.2 → 0.8 gives 304,597 → 2,293,607 elements (×7.53, row `fineness/F03`; was ×1.03). |
| M2-N3 inflation intermittency | Jobs with body prism layers mesh single-threaded with Delaunay and say so in the log and the summary. A01 prism_body/server passed 10/10 with identical counts, and the new `determinism/A01_prism_body` row passes (3 identical runs, valid decks). |
| F-9 torus bbox | The topology report's bbox is tight (`Geometry.OCCBoundsUseStl`), while the sizing diagonal is unchanged. A05 passes with no oracle change. |
| H-1 binary export in the harness | `Driver.exportBytes` in both drivers; the lane workarounds are removed. |
| Testability gaps | `data-testid`s on histogram bins, metric cards, outline rows, body colour and transparency, mass rows, presets, selection tools, the retry menu and mesh rows. `MISSING_SELECTORS` is empty. The ui specs read `MESH0_QA_MODES` and default to the server. |
| CAD known gaps (24a) | STEP product names become body names, and a body named `NS_<x>` becomes the named selection `<x>` on first import. Rows `import.step_names/D06/server` and `import.ns_tags/D06/server` pass. A plane split now keeps the part name on both pieces (found and fixed). |
| F03 server speed (profiled) | ×0.15 went from 105 s to 83 s with two output-neutral changes (unused-node purge with a tag mask, chunked deck formatting). ×0.1 went from 318 s to 266 s; it stays out of reach of 120 s (`services/mesher/tools/profile_f03.py`). |
| M2-N2 remap E01 | pwa_parity only (the server rows for the same flow pass); closed as won't-fix with the WASM freeze. |

### Remaining (Milestone 4 R&D, as scoped)
| Finding | Server rows still failing | Owner |
| --- | --- | --- |
| F-2 / F-3 true hex | element_types/A05/hex2 (subdivided quadratic hexes do not follow curved faces); quality_export A06 C3D8I cantilever tracker row | PR-23 |
| C-5 L scope | inflation/A06/prism_body_plus_face_sizing (layers + 1.0 face sizing gives a median edge of 1.005) | PR-11 L |
| BRepCheck report | `healing.brepcheck/D04/server` stays `known_gap` (24b: needs OCP, ~500 MB in the image) | PR-24b |

### Newly surfaced in Milestone 3
| Id | What | Where | Proposed owner |
| --- | --- | --- | --- |
| M3-N1 | gmsh segfaults in Blossom quad recombination on bracket face 14 with linear `surface_quad`. This already happens on main's defaults (36°, fineness 0.5); the unit test pins the old input. | `worker` surface-quad path | M4: catch it in the worker (one retry without Blossom, or a clean failure) |
| M3-N2 | F03 at fineness 0.8 now makes 2.29 M elements. `quality_export/F03/server/perf.budget/fineness_0.8` took 105 s of 120 s on 4 cores, so it may time out on 2-vCPU runners. Not raised. | quality_export perf rows | watch in the nightly; if it times out there, decide between a CI runner size and the fineness curve |
| M3-N3 | `mesh_controls/regions/A01/box_30_h2/server` sits on its band edge under HXT 4-thread variance: inside median 2.811 on a CI runner vs band ≤ 2.8 (local 2.798 / 2.797 / 2.764, M2 2.776). It passed in this run. It is kept out of the PR gate and in the nightly. | regions/A01 | F-37 follow-up: run region rows deterministic |
| M3-N4 | `opentelemetry-api` 1.46.0 (released 2026-12-04) broke FastAPI's request telemetry, so every API test failed on a fresh install. It is pinned below 1.46 in `requirements.txt`. | dependencies | lock file for the service (Milestone 4 hygiene) |
| M3-N5 | The frozen-engine unit tests take about 17 min on 2 vCPU (`m2-pr11-inflation` 873 s, `mesh` 483 s, `m2-pr13` 201 s). The PR gate runs the other 34 files (223 tests, 77 s), and the nightly `web-unit` job runs everything. | CI | none (by design while frozen) |
| M3-N6 | The box-crossing B05 selection caught the mirrored hole on a slow runner, because the rectangle was drawn before the top view settled. `setView` now waits for the camera direction. | ui harness | fixed in PR-22 |

## 3. CI (server-only)

* **PR gate** (`ci.yml`): `mesher` (pytest), `web` (tsc, lint, the 34 fast unit-test files, builds) and `audit-smoke` (oracles + harness + a server smoke subset: `import A01 server|corrupt F05`, `sizing/B05|suppression/C04|inflation/A01`, and the quality_export/ui server smoke greps listed in PR #57).
  * Wall time 6.0 min on 2 vCPU (web 5.7, mesher 5.0, audit-smoke 5.5).
  * Green on `main` at `f019461`.
  * The `engine` (Python ↔ WASM parity) and `pwa` (browser meshing e2e) jobs are removed. `deploy.yml` (Cloudflare Pages) is unchanged.
* **Nightly** (`nightly.yml`): weekdays 02:00 UTC + manual dispatch. It runs one job per lane with `MESH0_QA_MODES=server`, plus `web-unit` (full `npm test`), uploads raw json and failing evidence, and writes a summary table.
  * The dry run on PR #57 used about 46 runner-minutes, all jobs green: import_healing 3.1 min, mesh_controls 13.1, quality_export 12.3, ui 17.0. The rows that failed were the known ones, since fixed.
  * That is about 1,000 min/month on weekdays, or about 1,400 every night. Both are well inside the included minutes, so daily is affordable if you want it.
  * A dispatch on `main` `f019461` (run 47400607610) completed with every job green: import_healing 5 min, quality_export 14, ui 15, mesh_controls 16.5, web-unit (full `npm test`) 28 min.

All P0–P3 server and UI findings in `FINDINGS_LOG.md` are closed or owned by Milestone 4 R&D (PR-23, PR-11 L, PR-24b). The new items M3-N1 to M3-N3 are listed above.

## 4. Milestone 4 readiness brief (PR-23: structured / swept hex and mid-surface shells)

**Where we are.** Hex meshes today are tets subdivided into hexes (grade D: corner scaled Jacobian median about 0.50, quadratic mid-side nodes straight, F-2). The deck side is ready: `elements.py` maps C3D8 / C3D8I / C3D20R and S3 / S6 / S4 / S8R, the quality gates handle hexes (corner scaled Jacobian, Grandy volume), and the ccx patch tests and the A06 cantilever tracker rows exist to grade a real hex mesh. Shells exist only as skins of solids: there are no mid-surfaces, thicknesses or `*SHELL SECTION`.

**Swept / structured hex (A06, D01 qualify in the corpus).**
* Sweepability detection on the server: for each body, find a source/target face pair with the same topology connected by side faces that are ruled along one direction. The topology report already has faces, adjacency and normals.
* Meshing: gmsh transfinite curves/surfaces plus `setTransfiniteVolume` with recombination for 6-sided blocks, or `occ.extrude` with layers from a quad-meshed source face for general sweeps. The 3D size comes from the global size and from the sizing controls that resolve to the source face.
* Curved faces: quadratic hexes need mid-side nodes on the CAD (`Mesh.HighOrderOptimize` with geometry projection), or F-2 stays.
* Fallback: non-sweepable bodies keep today's tet path, with a warning naming the reason.
* Acceptance (roadmap): A06 swept hex, all hex, corner SJ ≥ 0.9, cantilever within 2 %.
* Risk: multi-body assemblies with share-topology groups need conformal quad faces across bodies, so they come second.

**Mid-surface shells (B01, B02 qualify).**
* Thin-body detection: reuse PR-12's proximity machinery (`find_proximity` wall gaps). A body is thin when opposite face pairs are parallel or offset with gap ≪ the in-plane size.
* Mid-surface: gmsh has no mid-surface operator. For prismatic plates (constant thickness, planar or extruded), mesh one face and offset its nodes by half the thickness. General mid-surfaces need OCC's `BRepOffsetAPI` through OCP, the same dependency PR-24b would bring. Decide both together.
* Deck: S3/S6 or S4/S8R with `*SHELL SECTION, ELSET=…, MATERIAL=…` and the thickness; ties between shells and solids where groups mix.
* Acceptance (roadmap): B02 mid-surface shell with `*SHELL SECTION` thickness 1.5.

**Also in Milestone 4 scope:** PR-11 L (collision-aware inflation growth, which closes A06 prism + face sizing and lets layered jobs use `curvature_auto`), PR-24b (BRepCheck and face-level NS_ via OCP), M3-N1 (Blossom crash guard), and a service lock file (M3-N4).

**Recommended order:** swept hex on single bodies first, because it has the clearest acceptance and no new dependency. Then make the OCP decision, which unlocks mid-surfaces and PR-24b together. Then shells.

## 5. How to reproduce

* Raw results: `docs/qa-audit/raw/` at `065018a`, `61d4563`, `3dc13d5` and this commit. Server rows have `mode: "server"`; PWA rows in these files are the M2 snapshot (frozen).
* Lanes: `MESH0_QA_MODES=server tests/agentic/run.sh <lane>` for import_healing, mesh_controls, quality_export and ui. Per-row commands are in each raw row's `command` field.
* Parity against the frozen engine, if ever needed: `MESH0_WASM_PARITY=1 npm test` in `apps/web`.

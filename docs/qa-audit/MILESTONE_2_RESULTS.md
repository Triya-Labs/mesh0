# Milestone 2 results

Scope: PR-17 (with M1-N1), PR-14, PR-13, PR-11 (S scope), PR-12, PR-15 (with M1-N4), PR-18 and PR-19 (with F-29, M1-N3, C-8, D05), as planned in `MILESTONE_2_PLAN.md` (approved 2026-12-04, D1 = proximity overrides the size floor).
Baseline: `065018a` (audit tip). Milestone 1: `61d4563` (`d4eaa0a` + results). Milestone 2: `3dc13d5`, merged to `main` as `a2251b8` (identical application code).
All five lanes were run in full on `3dc13d5`. Rows that failed or timed out were rerun once; both results are reported where they differ.

## 1. Before vs after

Counts are pass / fail / timeout from the full run (first result of every row).

| Lane | Audit `065018a` | M1 `61d4563` | **M2 `3dc13d5`** | Fixed vs M1 | Regressed vs M1 | New rows |
| --- | --- | --- | --- | --- | --- | --- |
| import_healing | 366 / 39 / 1 (+6 known gap) | 400 / 6 / 0 (+6 known gap) | **404 / 2 / 0** (+6 known gap) | 4 | 0 | 0 |
| mesh_controls | 135 / 27 / 8 (+2 skip) | 152 / 15 / 5 (+2 skip) | **170 / 9 / 2** (+1 skip) | 12 | 2 | 8 (all pass) |
| quality_export | 334 / 36 / 0 | 354 / 18 / 0 | **368 / 6 / 0** | 15 | 3 | 2 (both pass) |
| ui | 67 / 8 / 0 | 71 / 3 / 0 (+1 skip) | **76 / 0 / 0** | 4 | 0 | 1 (pass) |
| pwa_parity | 145 / 17 / 11 (+1 skip) | 154 / 17 / 2 (+1 skip) | **168 / 4 / 4** (+2 skip) | 13 | 3 | 4 (all pass) |
| **Total** | **1047 / 127 / 20** | **1131 / 59 / 7** | **1186 / 21 / 6** | **48** | **8** | **15** |

Full-run times on 4 cores: 366 s, 2785 s, 2701 s, 784 s and 2821 s (import_healing, mesh_controls, quality_export, ui, pwa_parity).

Of the 8 regressions, 3 are budget-edge timing (one passed on rerun), 1 is intermittent, 1 is a skip cascading from a timeout, and 3 are the M2-N1 grading change (section 2). Details are in section 2.

Unit tests at `a2251b8`: services/mesher pytest **216 pass** (146 at M1). apps/web `npm test` **248 pass** (194 at M1). `tsc -b` and lint were clean at each merge (lint warnings only). The intermittent pytest failure seen in Milestone 1 did not recur in any Milestone 2 run.

Oracle and suite changes were only the approved ones in plan §5, each in its own `oracle spec update` commit with a row table (PR-17 deterministic parity, PR-12 retry twin and proximity budgets, PR-19 D05 refusal). New rows came in separate `suite rows added` commits (PR-11 body-layer rows B02/B03/B05/D01, PR-17 determinism rows, PR-12 F01 local-size retry). No tolerance was widened and no budget was raised beyond the PR-12 per-row proximity budgets approved in §5.2.

### Merged PRs

| Blueprint | PR | Findings addressed |
| --- | --- | --- |
| PR-17 deterministic meshing, parity metadata, non-finite guard | #48 | F-37, F-17, F-26, M1-N1, M1-N2 (option b) |
| PR-14 respect healing off / conformal off | #46 | F-14, F-15 |
| PR-13 named-selection-scoped controls in the engines | #47 | F-23 |
| PR-11 (S) inflation fields before the pre-mesh, local thickness cap, no-layers retry | #49 | F-20, F-21, C-5 |
| PR-12 proximity overrides the size floor; defeature retry withdrawn | #50 | F-22, F-28 |
| PR-19 own intersection finder, suppressed-body messages, D05 refusal | #51 | F-29, C-8, M1-N3, D05 |
| PR-18 "Select other" snapshot, persistent body styles | #52 | F-34, F-36 |
| PR-15 PWA Blob storage, portable `.msh`, exact hex volume | #53 | F-41, F-24, F-31, M1-N4 |

## 2. Findings

### Resolved
| Finding | Evidence (rows now passing) |
| --- | --- |
| F-14 (conformal off), F-15 | import_healing C01 conformal_off has 0 shared faces (12 faces); D04 reheal_off is 5 / 20 / 20 |
| F-23 | mesh_controls sizing/B05 scoped_by_selection_api_direct, both modes, through the drivers without the UI |
| F-20, F-21, C-5 | A06 face-scoped control refines like graded refinement; new body-layer rows B02, B03, B05, D01 pass in both modes (layers, or a "layers removed" warning naming why; no inverted elements, no free nodes) |
| F-22 | proximity B01 server ≥ 3 cells across the plate with the default floor (81 s mesh, 1.19 M elements, 120 s budget); B02 proximity on passes in both modes |
| F-28 | B04 defeature retry no longer offered; F01 offers "Refine the failing faces" and the replayed retry passes in both modes |
| F-37, F-26 | 4 determinism rows (B05, C02, D01-step, F03): 3 server runs give identical counts and verdict |
| M1-N1 | B01 server deck has no NaN; a forced non-finite mesh retries once, then fails with "N nodes have non-finite coordinates; no deck was written" (unit test) |
| M1-N2 | parity verdict identical on all 32 parity cases (was 5 different); see section 3 |
| F-29, C-8, M1-N3 | F01 diagnostics name a failing face in both modes (Delaunay included); retries fail again with diagnostics; E02 reports "applies to a suppressed body" |
| D05 | leaky STL refuses solid meshing cleanly in both modes ("The STL surface is not closed (N open edges) …"), no `.inp` |
| F-34, F-36 | ui/select/behind/B05 and ui/view/body-colour/C04 pass; ui lane has no failures |
| F-41, F-24, F-31 | A01/A06 PWA `.msh` export reads in desktop gmsh 4.15; PWA meshes are stored as Blobs |
| M1-N4 | PWA A01 quadratic hex meshes within its 60 s budget; A01_hex_o2 PWA passes |

### Remaining, already owned by later work
| Finding | Rows still failing | Owner |
| --- | --- | --- |
| F-9 oracle bbox on A05 | import_healing topology/A05 (both modes); mesh_controls element_types/A05/tet1 (both) | PR-22 |
| F-2 / F-3 (true hex) | element_types/A05 hex1, hex2 (both modes); quality_export A06 C3D8I (both modes, tracker row) | PR-23 (out of scope) |
| C-5 (L scope) | inflation/A06/prism_body_plus_face_sizing (both modes): with body layers, the 1.0 face sizing gives a median edge of 1.005 | PR-11 L (out of scope) |
| M1-N5 | quality_export D01_stl/pwa quality.stats (precision in the 7th digit) | PR-21 |
| F03 envelope | perf F03 ×0.1 server: timed out (rerun 120 s, rss 3.0 GB), as in M1 | PR-20 |

### Targets not met and newly surfaced in Milestone 2
| Id | What | Rows | Proposed owner |
| --- | --- | --- | --- |
| M2-N1 | PWA `quality.stats` is now graded from the readable ASCII `.msh` (PR-15) instead of the `.inp`. The remaining differences are bin edges and precision, e.g. D04 min angle 1.0900e-5 vs 1.0867e-5. The meshes and verdicts are unchanged. | quality_export A06, B01, D04 /pwa quality.stats | PR-21 (with M1-N5) |
| M2-N2 | remap E01 v2 mesh times out in both modes (server 30 s, PWA 60 s budget). Cause confirmed: plan §5.1 made the after-replace mesh deterministic (1 thread, Delaunay). With the same code and the deterministic flag removed (scratch run, not committed), the server row passes. E02–E04 pass. | pwa_parity remap/E01 (both modes) | Decision for Shubham: a per-row budget for deterministic remap rows (oracle spec update), or a faster deterministic mode (PR-20) |
| M2-N3 | A01 prism_body/server failed `winding_positive_jacobian` in the full run and its rerun (53,573 elements both times), then passed 5 of 5 times in isolation at the same commit and at every Wave 2–3 merge. Intermittent under full-lane load; likely HXT 4-thread variance (F-37), not a code regression. | mesh_controls inflation/A01/prism_body/server | PR-17 follow-up: run inflation rows deterministic or add a determinism row for A01 prism_body |
| PR-15 target | F03 ×0.15 in the PWA still times out at its 240 s budget (rerun: 240 s, rss 1.2 GB). The F-41 storage failure is gone: with the budget ×3 it succeeds at 373 s. The remaining gap is wasm speed (about 5,500 elements/s vs 18,500 on the server). | pwa_parity perf F03 ×0.15/pwa | PR-20 |
| PR-12 edge | B01 proximity on in the PWA (≈1.2 M elements) timed out at 300 s twice; PR-15's thread measured 258.8 s. B01 on_floor_off/pwa also times out, and B01 off/pwa skips because it has nothing to compare with. | mesh_controls proximity/B01 on, on_floor_off, off /pwa | PR-20 |
| F03 ×0.15 server | timed out at 120 s in the full run, passed at 106 s on rerun (envelope edge). | pwa_parity perf F03 ×0.15/server | PR-20 |

## 3. Server vs PWA parity (updated)

Parity cases mesh in deterministic mode in both modes (plan §5.1, D6). The server is gmsh 4.15.2; the PWA engine is gmsh 5.0 (wasm).

| | Audit (065018a) | Milestone 1 | **Milestone 2** |
| --- | --- | --- | --- |
| Browser crashes | 1 | 0 | **0** |
| Parity timeouts | 11 | 2 | **2** perf envelope rungs (F03 ×0.15 both modes; ×0.1 skipped/timed out) + remap E01 (M2-N2) |
| Topology | differs on STL | identical on every case | **identical on every case** |
| Element counts (32 cases) | median 0.43 %, max 2.4 % | median 2.9 %, max 12 % | **median 0.55 %, max 3.7 %** (F04) |
| Gate verdict | differs on 7 | differs on 5 | **identical on all 32** |
| Deck sets | differ on 0 | QUALITY_WARN elset in one mode only on 7 parts | **4 parts** (D01 brep/iges/step, E04-v1): 0–3 warned elements, same verdict. Delaunay in gmsh 4.15.2 and 5.0 does not give the same tets. |

The C02 default tets FAIL in both modes, on one SICN ≤ 0.01 tet each, on different tets.

Verdict: parity is now a version difference, not an algorithm or a bug. The last elset diffs go away only with the same gmsh version in both modes. That is a build decision (R2-hosted wasm of 4.15, or a server on 5.0), not a code fix.

## 4. Proposed Milestone 3 plan

Decisions for Shubham first:
1. **M2-N2 (remap E01):** give deterministic remap rows a per-row budget (oracle spec update; recommended, since deterministic is a parity mode, not the user default), or keep 30 s and make deterministic mode faster in PR-20.
2. **gmsh version alignment** for the last 4 elset diffs: accept as a known version difference (recommended for now), or plan a matched build.

| Wave | PRs | Why together |
| --- | --- | --- |
| M3-1 | **PR-20** performance envelope: F03 ×0.15 PWA within 240 s, ×0.1 server within 120 s, B01 proximity PWA within 300 s, deterministic remap E01 (or decision 1) | One profiling pass over the large-mesh path in both engines |
| M3-1 | **PR-21** quality precision: M1-N5 and M2-N1 (PWA stats from `.msh` vs `.inp`, bin edges, Jacobian ratio precision) | Quality and grading only; disjoint from PR-20 |
| M3-2 | **PR-22** oracle bbox on A05 (F-9) and **CI**: run the lanes' hook rows on each PR (server mode on GitHub, PWA rows nightly), plus the A01 prism_body determinism row (M2-N3) | Needs the M3-1 timings to set CI budgets |

Out of scope unless Shubham adds them: PR-23 (true hex / C3D8I, F-2/F-3) and PR-11 L scope (A06 prism + face sizing).

Exit gate for Milestone 3: the full five lanes again. Targets: no timeouts outside the F03 ×0.1 envelope rung, the M2-N1 / M1-N5 stats rows pass, the CI job is green on `main`.

## 5. How to reproduce

* Raw results: `docs/qa-audit/raw/` at `065018a` (audit), `61d4563` (M1) and this commit (M2, with rerun results merged by row id).
* Lanes: `tests/agentic/run.sh <lane>`; per-row commands are in each raw row's `command` field.
* Single rows used above: `MESH0_QA_MODES=server tests/agentic/run.sh pwa_parity --grep "remap E01"`; `MESH0_QA_MODES=server tests/agentic/run.sh mesh_controls --grep "inflation/A01"`.

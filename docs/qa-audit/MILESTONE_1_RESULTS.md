# Milestone 1 results

Scope: PR-01 to PR-10 (PR-09 at S scope) and PR-16, as planned in `MILESTONE_1_PLAN.md`.
Integration branch `claude/project-thread-657qt5` (draft PR #33 into `main`).
Baseline: `065018a` (audit tip). After: `c2b5ff2` (all 11 PRs merged) plus `d4eaa0a` (quality-pass speed-up, below).
All five lanes were run in full on `c2b5ff2`. The rows touched by `d4eaa0a`, and one flaky row, were rerun on `d4eaa0a`.

## 1. Before vs after

| Lane | Before pass / fail / timeout | After pass / fail / timeout | Fixed | Regressed | New rows |
| --- | --- | --- | --- | --- | --- |
| import_healing | 366 / 39 / 1 (+6 known gap) | **400 / 6 / 0** (+6 known gap) | 34 | 0 | 0 |
| mesh_controls | 135 / 27 / 8 (+2 skip) | **152 / 15 / 5** (+2 skip) | 16 | 1 | 2 (both pass) |
| quality_export | 334 / 36 / 0 | **354 / 18 / 0** | 25 | 7 | 2 (both pass) |
| ui | 67 / 8 / 0 | **71 / 3 / 0** (+1 skip) | 6 | 1 | 0 |
| pwa_parity | 145 / 17 / 11 (+1 skip) | **154 / 17 / 2** (+1 skip) | 22 | 13 | 0 |
| **Total** | **1047 / 127 / 20** | **1131 / 59 / 7** | **103** | **22** | 4 |

Unit tests on the after tip: services/mesher pytest 146 pass. apps/web `npm test` 194 pass. `tsc -b` and lint are clean.

The oracles, suites and manifest were changed only as approved:
* PR-09 and PR-10 each have an "oracle spec update" commit (D1). Each carries a table of every row whose expectation changed.
* PR-03 added its row.
* `52f0c3e` aligned the mesh_controls `hex1` expectation with the approved C3D8 default.

No tolerance was widened.

### Merged PRs

| Blueprint | PR | Findings addressed |
| --- | --- | --- |
| PR-01 STEP units | #35 | F-5, F-11, F-12 |
| PR-02 coplanar ties, contact area, line contacts | #34 | F-13, F-14 (area), F-10 |
| PR-03 missing elements are an error; pyramid split with `*EQUATION` ties | #36 | F-27, C-3 |
| PR-04 bad IGES, surface IGES sewing | #39 | F-6, F-7 |
| PR-05 safe virtual topology, unused-node removal | #40 | F-18, F-19, F-42, N-2 |
| PR-06 STL pipeline | #44 | F-16, F-40, F-8, F-38, F-39, F-17 (partly) |
| PR-07 browser meshes 3D with Delaunay | #37 | F-30, N-1 (PWA) |
| PR-08 periodic faces after healing; fault-tolerant display tessellation | #41 | F-4 |
| PR-09 (S) C3D8 linear-hex default, corner scaled Jacobian | #38 | F-3 (default), C-2, C-1 |
| PR-10 trustworthy quality verdict | #43 | F-1, N-1, C-4, N-2, C-6, C-7, F-37 (threshold) |
| PR-16 node mode picks the node under the cursor | #42 | F-33 |
| Follow-up `d4eaa0a` | direct commit | Quality pass on A01 quadratic hex 35 s → 18 s (server) |

## 2. Findings

### Resolved
| Finding | Evidence (rows now passing) |
| --- | --- |
| F-5, F-11, F-12 STEP units | import_healing unit rows, both modes |
| F-13, F-10, F-14 (contact area) | import_healing coplanar/line-contact rows; tie_solver housing |
| F-27, C-3 missing elements | mesh_controls empty-volume row; ccx patch test exact with pyramid ties |
| F-6, F-7 IGES | F05 bad-units IGES fails with a message (no signal exit); D01 IGES is one solid of 78,429.2 mm³ |
| F-18, F-19, F-42 virtual topology | sizing/B05 VT rows within budget, both modes; all four E-pair v2 meshes complete |
| N-2, N-1, C-4 free / orphan nodes | no free nodes in any deck; A06 with body layers has 0 free and 0 duplicate (was 8 + 8) |
| F-16, F-40, F-8, F-38, F-39 STL | D05 leaky says "not closed" with no hang in either mode; D05 closed volume within 1 %; D01 STL meshes within budget |
| F-30 browser crash | E02 v1 no longer crashes the tab; parity timeouts 11 → 2 |
| F-4 periodic faces | A03 imports with volume and inertia within tolerance, meshes; mass rows pass |
| F-3 (default), C-1, C-2 | default linear hex C3D8 within 5 % on the cantilever; the hex Jacobian varies per element (C02 0.0039, B04 0.0051, A06 0.17) |
| F-1, C-6, C-7 | housing with lid is not FAIL (tie nodes are an info row); C02 hex and D04 FAIL; A06 body layers not FAIL |
| F-37 (threshold part) | the same B05 mesh gives the same verdict in 3 server runs |
| F-33 | node pick within one element size of the click in every view, both modes |

### Remaining (owned by Milestone 2 or later)
| Finding | Rows still failing | Owner |
| --- | --- | --- |
| F-20, F-21, C-5 inflation | A06 prism + face sizing, prism on tip face (both modes) | PR-11 |
| F-22, F-28 proximity, defeature retry | proximity B01 / B02 (fail and timeout), B04 defeature retry | PR-12 |
| F-23 scoped controls | sizing/B05 scoped_by_selection (both modes) | PR-13 |
| F-14 (conformal off), F-15 healing off | C01 conformal_off, D04 reheal_off (both modes) | PR-14 |
| F-41, F-24, F-31 PWA storage, `.msh` | A06 / A01 PWA `.msh` export; F03 ×0.15 PWA | PR-15 |
| F-37 nondeterminism, F-17 STL topology parity, F-26 | B01 corrupt runs; parity verdict flips; F03 ×0.1 server perf edge | PR-17 |
| F-34, F-36 UI state | ui/select/behind/B05, ui/view/body-colour/C04 | PR-18 |
| F-29, C-8 diagnostics | F01 algo retries (both modes) | PR-19 |
| F-9 oracle bbox on A05 | A05 topology and element_types rows | PR-22 |
| F-2 / F-3 (true hex) | C3D8I cantilever tracker row (intentionally still failing) | PR-09 L / PR-23 |
| D05 leaky export | `export.inp` on a leaky STL. No volume is made by design (the import now warns). The row expects a deck, so this needs a design call. | PR-19 |

### Newly surfaced in Milestone 1
| Id | What | Rows | Proposed owner |
| --- | --- | --- | --- |
| M1-N1 | A server F-37 run on B01 (threads=4) writes 25 collapsed tets with NaN node coordinates into the deck. The verdict correctly FAILs (`non_finite`), but the deck is still exported, and the oracle sees inverted elements and thousands of coincident nodes. | quality_export/B01/server/export.inp | PR-17 (refuse to export a non-finite mesh; retry with threads=1) |
| M1-N2 | PWA Delaunay (PR-07) vs server HXT. Element counts are 10–12 % apart on A01 and D03, and on E01/E03 v2 after replace. The QUALITY_WARN elset differs on 7 parts, and the verdict differs on 5. | 13 parity rows (section 3) | Design call (section 4) |
| M1-N3 | PWA failure diagnostics no longer name the self-intersecting face, because Delaunay reports a different error than HXT. | quality_export/F01/pwa diagnosis + 2 retries; ui/quality/diagnostics/F01 | PR-19 (our own intersection finder) |
| M1-N4 | The PWA A01 quadratic hex mesh takes just over its 60 s budget (58.8 s before). The server side was fixed by `d4eaa0a`, which splits gmsh's single-threaded `volume` quality call over threads (other measures stay serial: the Jacobian-bound ones crash when threaded). | mesh_controls A01/hex2/pwa, quality_export A01_hex_o2/pwa | PR-15 or PR-20 (wasm has 1 thread; compute hex volume from corners or raise the budget) |
| M1-N5 | On curved quadratic tets the PWA's Jacobian-ratio statistics do not match the oracle's recomputation in the 7th digit (both are ≈ 1.0). | quality_export C02/pwa and D01_stl/pwa quality.stats | PR-21 (same precision as H-1) |

`mesh_controls/size_floor/B03/on/server` failed once in the full run and passed on rerun (F-37, unrelated).
A services/mesher pytest flake (1 failure in about 6 runs, never reproduced by name) was seen during Waves 1–2. It did not recur in the last 4 runs.

## 3. Server vs PWA parity (updated)

| | Audit (065018a) | Milestone 1 (after) |
| --- | --- | --- |
| Browser crashes | 1 (E02 v1, F-30) | **0** |
| Parity timeouts | 11 | **2** (both F03 perf envelope rungs) |
| Topology on parity cases | identical on CAD, differs on STL | **identical on every parity case with checks**, including STL (our own dihedral classification, PR-06) |
| Element counts (33 cases) | median 0.43 %, max 2.4 % | median 2.9 %, max 12 % (A01). The PWA now meshes with Delaunay (PR-07), the server with HXT. Delaunay vs Delaunay is 1.6 % on D05. |
| Gate verdict | differs on 7 cases | differs on **5** (C02, D01 ×3, F03). With the PR-10 rules, the C02 PWA default tets FAIL on one SICN ≤ 0.01 Delaunay tet. |
| Deck sets | differ on 0 | the QUALITY_WARN elset is present in one mode only on 7 parts (0–3 warned elements; the verdict is still the same) |
| STL | server timed out on D01 | both modes mesh D01 STL; the leaky D05 gives the same "not closed" warning in both |

Verdict: the crash, hang and topology problems are gone. The remaining parity gap is algorithmic: Delaunay in the browser vs HXT on the server, plus F-37 on the server. Mesh sizes and the warn-level sets differ for that reason, not because of bugs in either twin.

## 4. Proposed Milestone 2 wave plan

The design call needed first (Shubham's decision; it also touches the on-hold server-vs-browser decision): use the same 3D algorithm in both modes. Options:
* (a) Delaunay everywhere, which makes counts and sets comparable and is deterministic;
* (b) keep HXT on the server and add PR-17's deterministic/parity mode for comparisons;
* (c) accept the gap and widen nothing, tracking the rows as known algorithm differences.

The recommendation is (b), because it keeps server speed and gives reproducible parity runs.

| Wave | PRs | Why together |
| --- | --- | --- |
| M2-1 | **PR-17** deterministic meshing + parity metadata (also M1-N1: never export a non-finite mesh); **PR-14** healing off / conformal off; **PR-13** scoped controls | PR-17 removes the noise every later gate depends on. PR-13 and PR-14 are small and disjoint (import options vs control resolution). |
| M2-2 | **PR-11 (S)** inflation fields before the surface mesh; **PR-12** proximity, size floor, honest defeature retry | Both change `sizing.py`/`sizing.ts` and the field setup, so they run in sequence in one wave (PR-12 rebases on PR-11), with their hooks rerun together. |
| M2-3 | **PR-15** PWA Blob storage and portable `.msh` (plus M1-N4 PWA quadratic hex budget); **PR-18** UI state; **PR-19** diagnostics (plus M1-N3 face name in the PWA, and the D05 leaky export design call) | PWA-only, UI-only and diagnostics write scopes are disjoint. |

Exit gate for Milestone 2: the full five lanes again. Targets:
* the PR-11–15 and PR-17–19 rows above pass;
* the parity verdict is identical in deterministic mode;
* no new regressions.

## 5. How to reproduce

* Before raw results: `docs/qa-audit/raw/` at `065018a`. After: the same folder at this commit.
* Lanes: `tests/agentic/run.sh <lane>` for import_healing, mesh_controls, quality_export, ui and pwa_parity. Full-run times on 4 cores: 323 s, 1489 s, 2207 s, 653 s and 2087 s.
* Per-row commands are in each raw row's `command` field.

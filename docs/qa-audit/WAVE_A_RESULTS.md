# Wave A results: gate run (PR-A6)

Scope, as planned in `WAVE_A_PLAN.md` (approved 2026-12-06, D1 to D3 as recommended): PR-A1 kernel foundation (#72),
PR-A5 virtual topology 2.0 (#73), PR-A2 instanced import (#74), PR-A4 defeaturing (#75), PR-A3 instanced meshing (#76).
Everything below was measured on `main` at `9437377` (all five merged) in the cloud container the plan names
(4 vCPU, 15 GB, Python 3.13, gmsh 4.15.2, cadquery-ocp-novtk 8.0.1.1, ccx 2.21), one job at a time. `main` moved to
`3011c19` during the run (#77, a benchmark-script fix only); the pilot and the audit lanes ran on that commit.

**Outcome: 10 of 11 gate rows pass. The impeller verdict row fails**: with the plan's whole automatic recipe the
impeller is WARN with 0 failing elements in 5 of 6 runs, and one run has 1 element at SICN 0.0093 (fail line 0.01).
Two side numbers miss their targets and are reported, not gated: the new tests take 114 s against a 90 s budget, and
the krc import peaks at 1.63 GB against a 1.5 GB target. The regression gate holds (nothing is worse than before
Wave A), but the full audit run found 15 rows that have been failing since the pilot-hardening PRs (section 4). No
threshold was changed and no failing run was dropped.

## 1. Gate table

| # | Gate (plan section 1 and 6) | Pass when | Measured | Result |
|---|---|---|---|---|
| 1 | OCP behind `geometry_kernel`, in Docker and CI | existing CI green | CI on `main` `3011c19`: pytest, web, audit smoke all green. The Docker image was not built here (no daemon in the cloud session); its size is still the PR-A1 estimate (Python environment 203 MB to 600 MB) | **pass** (image size unmeasured) |
| 2 | B-KRC import time | median of 3 cold runs under 45 s | **32.4 s** (32.4, 31.1, 33.1). Was 377 s in the pilot report, 441 s on `402d62f` | **pass** |
| 3 | B-KRC instances | at most 330 prototypes for 1,607 bodies | 313 prototypes; 114 shapes used more than once (1,408 bodies); 28 look-alikes rejected by the verification | **pass** |
| 4 | B-KRC nothing lost | 1,607 bodies, 27,798 faces, volume and area within 1e-6 | 1,607 bodies, 27,798 faces, volume 533,011.2886 (2.7e-9), area 294,704.0713 (4.5e-9) | **pass** |
| 5 | B-KRC copies are real | every body against its STEP solid: volume 1e-6, face centroids 1e-6 of the diagonal | 1,607 of 1,607 bodies, 27,798 faces; worst volume 5.6e-7, worst face centroid 1.7e-8; 0 failed | **pass** |
| 6 | B-KRC memory | peak reported (target under 1.5 GB) | 1,551 / 1,558 / 1,625 MB for the worker and its helpers together; largest single process 1,219 MB. PR-A2 measured 1,422 MB | **pass as a report; target missed by 0.13 GB** |
| 7 | B-IMP verdict | PASS or WARN in all 6 runs with no failing element | whole recipe (text defeature, then strip suppression): WARN, WARN, WARN, WARN, **FAIL (1 element)**, WARN. Strip suppression alone: WARN in 6 of 6. Baseline: FAIL, 114 failing | **FAIL** |
| 8 | B-IMP volume | absolute change under 0.5 % | +0.0076 % for the whole recipe (text +0.0092 %, strips -0.0012 %) | **pass** |
| 9 | B-IMP thresholds | gate constants identical to `402d62f` | identical (checked by the benchmark and by `test_wa5 test_6`) | **pass** |
| 10 | B-IMP deck | `inp_validate` passes, `ccx` quick check passes | deterministic run: 22 of 22 checks, ccx pass. Pilot deck of the same recipe: 27 of 27, ccx pass | **pass** |
| 11 | B-IMP selections | a selection on a blade face still resolves after defeaturing | one selection per face: all 114 surviving faces resolve (97 of 97 curved ones), 625 reported as removed, 0 lost silently. Without the kernel history only 109 resolve | **pass** |
| R | Regression | section 4 | pytest 516 of 516; server audit lanes 580 pass, 18 fail, 2 skip, 3 known gap, with **0 rows worse than on `402d62f`** (the 15 rows that are worse than the stored Milestone 3 baseline fail the same way on `402d62f`); corpus byte for byte; pilot: no verdict worse | **pass**, with a finding (A6-9) |

Rows 7 to 11 use `tests/agentic/pilot/bench_wave_a.py imp --defeature` (new in this PR: the earlier `imp` benchmark
only accepted the strip suggestion, the plan's protocol also applies the text defeature step first), `imp` and
`imp-defeature`. Rows 2 to 6 use `bench_wave_a.py krc`.

## 2. krc_actuator (1,607 bodies, 36.8 MB)

Stage table of the median run (worker, 4 threads, default healing):

| stage | seconds | part of |
|---|---|---|
| units | 0.7 | geometry ready |
| kernel (STEPCAF read and transfer) | 22.4 | geometry ready |
| instances (signatures, transforms, verification) | 3.5 | geometry ready |
| topology report | 2.7 | geometry ready |
| prepared model written | 0.6 | geometry ready |
| display tessellation | 2.3 | geometry ready |
| **geometry ready** | **32.4** | |
| gmsh import of the prepared model | 7.3 | follow-on |
| interface checks (60 s pair budget) | 89.2 | follow-on |
| contact faces and areas | 11.1 | follow-on |
| **job end** | **141.3** | |

Reported, not gated:

* Through the service (pilot, geometry jobs run on 2 threads there): geometry ready after 36.8 s, the workspace shows
  the model 31 s after the page opens, job end after 147 s. The outline lists the repeated parts as `name x count`
  (first screenshot below). The earlier pilot runs had no krc screenshot at all.
* A mesh job loads the prepared geometry in 8.2 s (73.5 s import before Wave A).
* **Default mesh: still stopped by the per-part cap**, after 105 s (13.1 min in the pilot of 2026-12-05). The board
  `ボード (4)` is a single part estimated at 1.61 M tetrahedra against the 500,000 cap; instancing cannot help a part
  that occurs once.
* Full mesh with non-default sizes (minimum 0.15 mm, maximum 5.81 mm, "Extend sizes from boundary" off,
  deterministic), re-run here: **1,488,501 C3D10, 3,180,711 nodes in 659 s, peak 2.95 GB**. 312 bodies meshed,
  1,291 copied in 5.9 s, 4 bodies of one via shape left out and named. Quality verdict **fail**: 929 elements under
  the SICN line, 545,945 warned. The same job without instanced meshing runs out of memory at 13.6 GB (PR-A3
  thread). `inp_validate` did not finish on this 300 MB deck in 38 minutes, so the deck is **not validated**, and ccx
  was not run (3.18 M nodes).
* One body of the file fails OpenCASCADE's validity check and is named in the report; 178 of 313 prototypes were not
  covered by the self-intersection check inside its time budget, and the report says so.

![krc_actuator after import](evidence/wave_a/krc_actuator_01_input.png)

## 3. Impeller (`impeller_gmn50.step`, 739 faces)

| | as imported | automatic recipe |
|---|---|---|
| faces | 739 | 106 (32 of 32 text features removed, 8 strip faces suppressed at 0.0203 mm) |
| volume | 143,966.57 mm3 | 143,977.55 mm3 (+0.0076 %) |
| preparation time | none | 79 to 88 s defeature, 29 s strip suppression (once; cached for later jobs) |
| elements (C3D10) | 42,963 | 31,368 to 31,414 |
| failing elements | **114** | **0 in 5 runs, 1 in 1 run** |
| warned elements | 10,332 | 1,680 to 2,865 |
| worst SICN | 0.00068 | 0.0114 in passing runs, 0.0093 in the failing run |
| mesh time | 20.8 s | 7.6 to 9.8 s |
| deck | valid, ccx pass | valid, ccx pass |

| Input (CAD as imported) | Output, as imported: FAIL |
|---|---|
| ![impeller input](evidence/wave_a/impeller_gmn50_01_input.png) | ![impeller mesh as imported](evidence/wave_a/impeller_gmn50_02_output.png) |

| Input after the recipe | Output after the recipe: WARN (this run) |
|---|---|
| ![impeller after the recipe](evidence/wave_a/impeller_gmn50_recipe_01_input.png) | ![impeller mesh after the recipe](evidence/wave_a/impeller_gmn50_recipe_02_output.png) |

**Why row 7 fails.** After the recipe about 24 faces between 0.03 and 0.07 mm wide and up to 16 mm long are left
(cylinder strips along the blade edges). They are wider than the collapse limit (1e-4 of the diagonal = 0.02 mm), and
PR-A5 found wider collapses unsafe for gmsh. The default 1.5 mm elements on them give tetrahedra with SICN between
0.0093 and 0.012, so the result sits on the 0.01 line: 6 more runs of the mesh worker alone gave 2 failing runs,
each with the same single element at (-9.24, -2.54, -6.56). Defeaturing is not the cause (PR-A4 saw the same element
on the kernel path without it). Strip suppression alone passed 6 of 6 here and in PR-A5; with the text still in place
the mesh is finer around these faces (42,900 elements instead of 31,400), which is the likely reason, not a proven one.

**Fix tried in this run and rejected.** A local size of 8 times the face width on every face narrower than 0.2 mm
(28 faces): 145,000 elements instead of 31,400 and still 1 failing run in 6 (2 elements at a cusp at
(-8.73, 0, -9.85), SICN 0.0075). A sizing rule does not close this; it needs either a wider collapse that gmsh can
mesh or a local mesh repair. Nothing was changed in the product.

**Open choice (plan risk R1).** Carry the impeller verdict row into Wave C, where the `mmgpy` quality repair loop
is planned, or pull a narrow sliver repair forward as a Wave A follow-up before Wave B.

## 4. Regression

* `services/mesher` pytest: **516 passed** in 375 s (336 before Wave A, 180 new). 4 vCPU.
* `apps/web`: `tsc -b` clean, lint warnings only, PR-gate unit tests 193 pass, 49 skipped (frozen parity), 0 fail.
* Server audit lanes (`MESH0_QA_MODES=server`, the nightly set), full run on `3011c19`:

| Lane | Stored baseline (Milestone 3 run, `f019461`) | This run (`3011c19`) | New rows | Worse than on `402d62f` |
| --- | --- | --- | --- | --- |
| import_healing | 209 pass (+3 known gap) | **222 pass** (+3 known gap) | 13 (G01, G02, G03), all pass | 0 |
| mesh_controls | 91 pass / 2 fail | **82 pass / 9 fail / 2 skip** | 0 | 0 |
| quality_export | 190 pass / 1 fail | **190 pass / 9 fail** | 8 (G01, G02), all pass | 0 |
| ui | 77 pass | **86 pass** | 9 (instances 4, virtual topology 3, defeature 2), all pass | 0 |
| **Total** | 567 pass / 3 fail | **580 pass / 18 fail / 2 skip** | 30, all pass | **0** |

  Lane times on 4 cores: 111 s, 500 s, 356 s and 812 s.

  **Finding A6-9: 15 rows have been failing since before Wave A and nobody had seen it.** The raw files in the
  repository were last written by the Milestone 3 run; the nightly runs on weekdays and the pilot-hardening PRs
  (#65 to #70) merged on Saturday and Sunday, so no full lane had run since. The 15 rows were re-run on `402d62f`
  itself for this report: every one fails or skips there in the same way. So
  the plan's gate ("no row that passes on `402d62f` fails") holds, and its other sentence ("the 3 known failing rows
  may not grow") was already untrue on the baseline commit. The 15 rows:

  * 12 rows hit the per-part cap of 500,000 tetrahedra (PR #67): `fineness/F03`, `proximity/B01` (2 fail, 1 skip),
    `proximity/B02` (1 fail, 1 skip) and seven `quality_export/F03` rows. These corpus meshes are larger than the
    beta cap by design. The audit has to raise the cap for itself or the rows have to change; that is an oracle
    decision, not taken here.
  * 2 rows are a product defect in the cap: `element_types/A01/hex1` and `A01_hex_o1_default`. A linear hex mesh of
    127,000 elements is refused because its 145,000 nodes exceed a node cap of 135,000 that is derived from linear
    tetrahedra, while the element cap it prints is 2,000,000 hexahedra.
  * 2 rows are a product defect in quadratic quad surface meshes: `element_types/A01/quad2` and `B02/quad2` fail
    with "Unknown element MSH type 0".

  The 3 older known failures are unchanged (`element_types/A05/hex2`, `inflation/A06/prism_body_plus_face_sizing`,
  `A06 C3D8I solver.ccx`). The raw files of this run are committed, so the stored baseline is true again.


* Corpus: `generate_corpus.py --check` reproduces all 34 geometries (50 files) byte for byte, so the 31 parts from before Wave A are unchanged; `tests/corpus` 105 passed; oracle self-tests 33 passed.
* Pilot, the 7 other models: no verdict is worse (section 5).
* Quality gate constants in `worker/quality.py` and the frozen folders `apps/web/src/engine/`, `apps/web/src/local/`:
  no difference to `402d62f`.
* **Test-time budget missed.** The five new test files take 113.9 s on 4 vCPU against the plan's 90 s for all of
  Wave A: `test_wa1_kernel` 22.6 s (107 tests), `test_wa2_assembly_instancing` 26.9 s (20), `test_wa3_instanced_mesh`
  18.5 s (18), `test_wa4_defeature` 21.7 s (16), `test_wa5_virtual_topology` 24.2 s (19). The CI pytest job still
  ends inside its 20 minute limit. Not trimmed here: cutting tests in a results PR would hide the overrun.

## 5. Pilot re-run (8 MIT STEP models, default mesh, server)

`run_pilot.py pilot-models/mit-corpus --recipe impeller_gmn50` on `3011c19`, 14.0 min in all (48 min on 2026-12-05,
which also ran the hex, shell and inflation extras; those are untouched by Wave A and were left out).

| model | 2026-12-05 (`9fac8b0`) | now | import | mesh | deck |
|---|---|---|---|---|---|
| chess_clock | WARN | WARN (0 fail, 759 warn) | 1.8 s | 4.8 s | valid, ccx pass |
| foxtrot_abstract_pca | PASS | PASS | 0.5 s | 1.1 s | valid, ccx pass |
| foxtrot_cube_hole | PASS | PASS | 0.5 s | 2.1 s | valid, ccx pass |
| gt2_pulley_20t | PASS | PASS | 0.5 s | 1.6 s | valid, ccx pass |
| heatsink_w50_l100 | WARN | WARN (0 fail, 2,330 warn) | 1.3 s | 5.2 s | valid, ccx pass |
| knight | WARN | WARN (0 fail, 760 warn) | 9.7 s | 9.6 s | valid, ccx pass |
| impeller_gmn50, as imported | FAIL (115) | FAIL (114 fail, 10,307 warn) | 15.0 s | 24.5 s | valid, ccx pass |
| impeller_gmn50, automatic recipe | not available | **WARN** (0 fail, 2,838 warn) in this run; 5 of 6 in the benchmark | 14.2 s + 108 s recipe | 13.5 s | valid, ccx pass |
| krc_actuator | part cap after 6.3 min import + 13.1 min | part cap; import 2.5 min to job end (ready at 37 s), cap message after 105 s | 147 s | no mesh | none |

8 of 8 import, 7 of 8 reach a valid deck that runs in ccx, as before. The default path gives the same verdicts:
the kernel path is opt-in in Wave A, so the impeller only improves when the recipe is applied. One UI friction item is
new in the log: on krc the "Locate" button of the part-cap card did not react within 3 s.

## 6. Scorecard delta

Baseline 3 / 4 / 6 / 5 from the capability review of 2026-12-05 (10 = best commercial tool). A score moves only on
evidence that passes in this run; half points mark a capability that exists but is opt-in or not yet reliable.

| Category | Before | After | Change | Evidence (passing) | Why not more |
|---|---|---|---|---|---|
| Feature set | 3 | **4** | +1 | Geometric defeaturing of holes, fillets, chamfers and text with exact volume report and selection history (`test_wa4` 16 tests; CalculiX tip deflection of the defeatured G02 within 2 %); strip-face collapse (`test_wa5`, CalculiX G03 within 1 %); instanced assemblies (`test_wa2`, `test_wa3`, two-cantilever CalculiX oracle); BRepCheck validity report | still no swept hex, no mid-surface shells, no connections, no mesh editing |
| Robustness | 4 | **4.5** | +0.5 | krc import 377 s to 32 s with every body verified (gate rows 2 to 5); krc meshes in full for the first time, 1.49 M elements at 2.95 GB; impeller 114 failing elements to 0 in 5 of 6 runs | impeller gate row 7 fails; default krc mesh still stops at the part cap; the full krc mesh fails quality (929 elements) and its deck is not validated; the improvements are opt-in |
| Ease of use | 6 | **6.5** | +0.5 | a 1,607-body assembly is on screen in about 37 s with repeated parts grouped; one-click strip suppression and a defeature panel with preview (UI rows `ui/server/instances`, `ui/server/defeature`, `ui/server/virtual-topology`: 9 of 9 pass) | the recipe is two manual steps and about 2 min on the impeller; nothing applies it automatically |
| Output quality | 5 | **5.5** | +0.5 | impeller after the recipe: worst SICN 0.0007 to 0.011, warned elements 10,332 to about 2,850, 27 % fewer elements, deck valid and solved | one run in six still has an element under the fail line; hex and shell output unchanged |

Target of the program: 7 / 8 / 8 / 8.

## 7. Open items handed on

| # | Item | Proposed owner |
|---|---|---|
| A6-1 | Impeller verdict row: 1 element at SICN 0.0093 in 1 of 6 runs; narrow blade-edge faces 0.03 to 0.07 mm | Wave C repair loop, or a pulled-forward sliver repair (decision) |
| A6-2 | New tests 113.9 s against the 90 s budget | trim or re-budget in the next wave's plan |
| A6-3 | krc import peak 1.63 GB against the 1.5 GB target (1.42 GB at PR-A2) | measure with PR-A4's changes to the load path; Wave E large-model work |
| A6-4 | krc default mesh stops at the per-part cap (single board part, 1.61 M tetrahedra estimated) | sizing defaults for plates with many small holes |
| A6-5 | Full krc mesh: verdict fail (929 elements), 4 via bodies left out, deck not validated (`inp_validate` does not finish on 300 MB) | validator scaling; touching instances are not conformal |
| A6-6 | The crossing-surface check uses 13.6 GB on 1,607 bodies without instancing (`worker/intersect.py`) | bound its memory |
| A6-7 | Docker image size with OCP never measured | CI job or a local build |
| A6-8 | `bench_wave_a.py imp-defeature`: the mesh job of the part as imported crashed once in the raw worker (no crash guard there); row not gated | benchmark should use the job manager |
| A6-9 | 15 audit rows fail since the pilot-hardening PRs: 12 by the part cap against large corpus meshes, 2 by a wrong node cap for linear hexes, 2 by a crash in quadratic quad surface meshes (section 4) | the two defects are fixed in PR #79 (hex node cap derived from hexes; quad straightening no longer looks up the element family by name), 4 rows pass again. Decided by Shubham on 2026-12-06: the audit runs its own services at the cap's 1,000,000 ceiling (7 of the 13 rows, 11 fail and 2 skip, pass again unchanged) and the 6 rows above the ceiling get coarser settings (PR #80: `fineness/F03` compares 0.2 with 0.5, the F03 performance levels are 0.2 / 0.4 / 0.5, `proximity/B01` asks for 2 cells across); pass rules and budgets unchanged, the pilot keeps the beta cap |

## 8. How to reproduce

```bash
tests/agentic/setup_env.sh && python3 -I tests/agentic/pilot/fetch_mit_corpus.py
cd services/mesher && python -m pytest -q --durations=0
python3 tests/agentic/pilot/bench_wave_a.py krc pilot-models/mit-corpus/krc_actuator.step --runs 3 --threads 4 --mesh --out <dir>
python3 tests/agentic/pilot/bench_wave_a.py imp pilot-models/mit-corpus/impeller_gmn50.step --defeature --out <dir>   # whole recipe (row 7)
python3 tests/agentic/pilot/bench_wave_a.py imp pilot-models/mit-corpus/impeller_gmn50.step --baseline --out <dir>    # strip suppression alone
python3 tests/agentic/pilot/bench_wave_a.py imp-defeature pilot-models/mit-corpus/impeller_gmn50.step --out <dir>     # volume and selections
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus --recipe impeller_gmn50 --out <dir>
MESH0_QA_MODES=server tests/agentic/run.sh import_healing mesh_controls quality_export ui
```

Pilot files, decks and benchmark outputs are not committed (`pilot-models/` is ignored); the five screenshots under
`evidence/wave_a/` are the exception.

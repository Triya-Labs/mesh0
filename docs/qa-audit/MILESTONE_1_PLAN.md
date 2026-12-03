# Milestone 1 remediation plan (Phase 0)

Scope: PR-01 … PR-08, PR-09 (S scope), PR-10, PR-16 from `GAP_AND_PR_ROADMAP.md`. Deferred: PR-11 (S), PR-12 … PR-15,
PR-17 … PR-19 (Milestone 2), PR-20 … PR-22 (Milestone 3), PR-23 and the L parts of PR-09/PR-11 (out of scope).
Server-vs-browser main-mesher decision stays on hold (STEP body names, `NS_` tags untouched).

Status: **waiting for approval.** No application code has been changed.

## 1. Pre-flight results (2026-12-03)

| Check | Result |
| --- | --- |
| Audit on `main` | Yes. PR #32 merged, `main` = `065018a`. `tests/corpus/`, `tests/agentic/`, `docs/qa-audit/` present. Application code is unchanged since the audit commit `03b08b9`, so every `file:line` in the roadmap is still exact. |
| `tests/agentic/setup_env.sh` | Pass. gmsh (python) 4.15.2, CalculiX 2.21, Node 22, Chromium from `/opt/pw-browsers`. |
| `tests/agentic/run.sh harness` | Pass (0 failed, 24 s). |
| Unit baselines | `services/mesher` pytest **54 passed** (2 min); `apps/web` `npm test` **112 passed** (2.5 min); `tsc --noEmit` clean. |
| "Before" snapshot | `docs/qa-audit/raw/*.json` at `065018a` is the baseline for the Milestone 1 delta report. |

## 2. Git and PR strategy

* **Integration branch:** `claude/project-thread-657qt5` (this thread's branch), cut from `main` at `065018a`. It holds
  this plan, then each merged wave. After Wave 4 and the full-lane run it goes to `main` as one PR, as the audit did.
* **One branch and one PR per blueprint**, based on the integration branch tip at the start of its wave, PR'd back into
  the integration branch. Titles: `PR-01: Read the declared STEP unit correctly`, etc. One blueprint per commit series,
  never bundled.
* **Isolation:** each blueprint runs in its own project thread (own container and clone, so the same isolation as a
  git worktree, and the pattern the audit waves used). Branch names are assigned per thread (`claude/project-thread-*`)
  rather than `fix/pr-NN-*`; the PR title carries the blueprint id. If you prefer sub-agents in local worktrees named
  `fix/pr-NN-*`, say so and the briefs stay the same.
* **Merge gate between waves (me):** review each diff against the blueprint's acceptance criteria, check both twins
  changed, rerun unit tests and the hook on the integration tip after merging the whole wave, then cut the next wave.
* **Conflict hygiene rules for every PR:**
  1. New unit tests go in **new files** (`services/mesher/tests/test_m1_prNN_*.py`, `apps/web/tests/m1-prNN-*.test.ts`),
     not appended to shared test files, so parallel PRs never conflict.
  2. Do **not** commit `docs/qa-audit/raw/*.json` or `docs/qa-audit/evidence/` changes from hook runs (`git checkout`
     them before committing). Paste before/after rows in the PR body instead. Only the Milestone 1 full run rewrites raw/.
  3. Edit only the files in your row of the ownership matrix. Anything else needs a note in the PR body explaining why.

## 3. File ownership and conflict matrix

Python is under `services/mesher/mesh0_mesher/`, TypeScript under `apps/web/src/`. "Hunk" names the function or lines.

| PR | Wave | Python files (hunk) | TypeScript files (hunk) | Tests / suites |
| --- | --- | --- | --- | --- |
| PR-01 STEP units | 1 | `worker/geometry_io.py` (`detect_step_units` :277-287, `resolve_scale` :54-64) | `engine/geometryIo.ts` (:53, :255-268) | new unit files |
| PR-02 coplanar ties | 1 | `worker/groups.py` (`_common_area`, `find_ties`), `worker/geometry_worker.py` (`build_interfaces` :222-290) | `engine/groups.ts` (:81-95), `engine/geometry.ts` (:209) | new unit files |
| PR-03 missing elements | 1 | `worker/mesh_worker.py` (`_collect_mesh` :231-266, empty-volume check :529-533, deck skip :623-624), `worker/elements.py` (pyramid split helper) | `engine/mesh.ts` (:500-503, :616), `engine/elements.ts` | new unit files; **adds** suite row `mesh_controls/inflation/A01/prism_body` in `suites/mesh_controls/inflation.test.ts` (pre-approved) |
| PR-07 PWA HXT crash | 1 | none (PWA only) | `local/localApi.ts` (`meshRequest` :158-167) | new unit file; e2e |
| PR-04 IGES | 2 | `worker/geometry_io.py` (`apply_healing_options` :36-47, import :86, sewing :94-101), `jobs.py` (exit-code message :251) | `engine/geometryIo.ts` (:28-37, :90, :98), PWA error mapping in `engine/worker.ts` | new unit files |
| PR-05 virtual topology | 2 | `worker/mesh_worker.py` (VT block :436-440, new unused-node compaction after `_collect_mesh`), `worker/sizing.py` (2D thread cap while compounds exist) | `engine/mesh.ts` (:415-419, compaction), `engine/sizing.ts` | new unit files |
| PR-09 (S) hex default + metric | 2 | `worker/elements.py` (`HEX_FORMULATIONS`, `solver_type`), `worker/quality.py` (`compute_metrics` hex branch :167, new corner-SJ helper), `worker/mesh_worker.py` (one warning at the `solver_type` loop :517-518) | `engine/elements.ts`, `engine/quality.ts` (:142), `engine/mesh.ts` (same one line), `components/workspace/Inspector.tsx` (hint text :462, :511) | new unit files; **oracle spec update** (see §6, D1) |
| PR-08 periodic faces | 3 | `worker/geometry_io.py` (healing :95-102), `worker/geometry_worker.py` (`tessellate` :292-404, call at :426) | `engine/geometryIo.ts` (:98), `engine/geometry.ts` (:252-260) | new unit files |
| PR-10 verdict | 3 | `worker/quality.py` (`evaluate_gates`, `node_checks`, `gate_summary`, constants), `worker/mesh_worker.py` (move gate evaluation after `_tie_surfaces` :544 → after :605) | `engine/quality.ts` (:290, :312-328), `engine/mesh.ts` (:535), verdict text in the quality panel | new unit files; **oracle spec update** (see §6, D1) |
| PR-06 STL pipeline | 4 | `worker/geometry_io.py` (STL branch :150-165), `worker/geometry_worker.py` (mass props :93, mesh-source display at :303), `worker/sizing.py` (curvature :61-63) | `engine/geometryIo.ts` (:140-160), `engine/geometry.ts` (:64-68, :252-260), `engine/sizing.ts` (:61) | new unit files |
| PR-16 node picking | 4 | none (UI) | `components/viewport/MeshSkin.tsx` only | e2e / ui suite |

**Overlaps found on inspection, and how the waves avoid them:**

1. *Unused-node removal is listed in both PR-05 and PR-10.* Assigned to **PR-05** as one generic compaction step (drop
   nodes no element uses, remap ids for node sets and surfaces) in both twins. It removes the VT leftovers (N-2) and the
   prism-layer orphans (N-1/C-4: each orphan coincides with a used node, no crack). PR-10 does not touch compaction.
2. *PR-09 and PR-10 both edit `quality.py` / `quality.ts` and the oracle's gate twin.* PR-09 owns the hex metric
   (`compute_metrics`), PR-10 owns the rules and verdict (`evaluate_gates` onward). PR-10 runs a wave later because its
   thresholds use PR-09's metric.
3. *`mesh_worker._run` / `mesh.ts` are touched by PR-03, PR-05, PR-09, PR-10.* PR-03 (Wave 1) and PR-10 (Wave 3) are in
   different waves; PR-05 and PR-09 share Wave 2 but touch disjoint hunks (VT block and post-collect compaction vs one
   warning next to `solver_type`). Expected merge: clean or a trivial textual resolve that I do at the gate.
4. *`load_geometry` healing block is touched by PR-04 and PR-08; `tessellate` by PR-08 and PR-06.* Kept in Waves 2 → 3 → 4.
5. *Dependencies of acceptance criteria:* PR-05's PWA rows for the E-pair v2 meshes need PR-07 (E02 v1 crashes the PWA
   tab today); PR-10's "B05 same verdict in 3 runs" needs PR-05 (B05 VT). Both already satisfied by the wave order.
6. *Shared files across waves:* `models.py` / `lib/types.ts` are not changed by any Milestone 1 PR (the hex default
   lives in the `HEX_FORMULATIONS` tables, not in `GlobalMeshSettings`).

So the suggested waves stand unchanged:

| Wave | PRs (parallel) | Starts from |
| --- | --- | --- |
| 1 | PR-01, PR-02, PR-03, PR-07 | `065018a` + this plan |
| 2 | PR-04, PR-05, PR-09 (S) | integration tip after Wave 1 |
| 3 | PR-08, PR-10 | integration tip after Wave 2 |
| 4 | PR-06, PR-16 | integration tip after Wave 3 |

## 4. Verification commands per PR

Every PR runs the common block, then its hooks. Hooks run both modes unless `MESH0_QA_MODES` is set.

```
# common block (≈ 5 min)
(cd services/mesher && python -m pytest -q)
(cd apps/web && npm test && npx tsc --noEmit && npm run lint)
tests/agentic/run.sh oracles          # only if a file under tests/agentic/oracles/ changed
```

| PR | Regression hooks (must flip to pass) | Extra checks |
| --- | --- | --- |
| PR-01 | `run.sh import_healing --grep "units D02"` | D02: `source_units in`, `scale_applied 1`; override `mm` → 4 mm edge, `in` → 101.6 mm |
| PR-02 | `run.sh import_healing --grep "conformal C04\|conformal C01"`; `run.sh quality_export --grep C04` | `inp_validate` 2 `*TIE`; `ccx_check` reaction = load; housing-with-lid tie rows still pass (`--grep 'tie_solver/housing'`) |
| PR-03 | `run.sh quality_export --grep failure/F01`; new `run.sh mesh_controls --grep inflation/A01/prism_body`; `--grep inflation/A04` | no deck with skipped elements; per-body ELSET volume = body volume |
| PR-07 | `MESH0_QA_MODES=pwa run.sh quality_export --grep 'sweep/E02/'`; `run.sh pwa_parity --grep "parity E02-v1"` | `run.sh pwa_parity --grep "perf F03"` (Delaunay must keep F03 inside its budget); `npm run test:e2e` |
| PR-04 | `run.sh import_healing --grep "F05\|D01"`; `run.sh quality_export --grep D01` | no signal exit in either mode; D01 IGES one solid, 78,429.2 mm³ |
| PR-05 | `run.sh mesh_controls --grep sizing/B05`; `run.sh pwa_parity --grep "E0"` | no free nodes in the deck; worker timing within budget |
| PR-09 | `run.sh quality_export --grep 'tie_solver/A06'`; `run.sh mesh_controls --grep "element_types/A05"`; `run.sh quality_export --grep 'hex/'` | `ccx_check` default hex cantilever within 5 %; hex Jacobian min varies per element (≈ 0.0001–0.14 on the corpus) |
| PR-08 | `run.sh import_healing --grep A03`; `run.sh mesh_controls --grep A03` | A03 volume and inertia within tolerance, UI mass rows |
| PR-10 | `run.sh quality_export --grep 'tie_solver/housing'`, `--grep 'sweep/C02'`, `--grep 'sweep/D04'`; `run.sh mesh_controls --grep "inflation/A06\|sizing/B05"`; `run.sh pwa_parity --grep "parity B05"` | housing not FAIL; C02 hex and D04 FAIL; B05 same verdict in 3 server runs |
| PR-06 | `run.sh import_healing --grep "corrupt D05 leaky"`; `run.sh pwa_parity --grep "parity D01-stl\|parity D05"` | D05 closed volume within 1 %; D01 STL Server/PWA counts within 10 % |
| PR-16 | `run.sh ui --grep "standard\|node-mode"`; `run.sh ui --grep ui/server` | `npm run test:e2e`; picked node within one element size on A01, all views |

Between waves (on the integration tip, after merging): the common block plus every hook of the wave just merged and
of the earlier waves' cheap hooks (import_healing greps, ≈ 10 min). End of Milestone 1: all five lanes
(`import_healing`, `mesh_controls`, `quality_export`, `ui`, `pwa_parity`, ≈ 2 h serial), then
`docs/qa-audit/MILESTONE_1_RESULTS.md` with the before/after delta against the `065018a` raw files.

## 5. PR-10 thresholds, measured against the corpus

Measured on the current code (server, default settings unless noted) plus the audit's raw verdict rows.

**SICN FAIL floor.** Lowest SICN on any default C3D10 corpus mesh is 0.0137 (B04 sliver hole), next 0.033 (B03);
every other part is at 0.04 or above (capability.md tier table). The degenerate cases the gate must catch: D04 surface triangle SICN 3.3e-7,
C02 linear hex SICN 8.9e-4 (corner SJ 1.2e-4), B04 linear hex SICN 0.0077.

* **Proposal: FAIL when SICN ≤ 0.01** (element count > 0 → verdict FAIL). No default tet mesh in the corpus newly
  FAILs; D04 and C02 hex FAIL as the acceptance requires. Margin on B04 is thin (0.0137); a stricter alternative is
  0.005, which still catches D04 and C02 but not the B04 hex.
* **Non-finite metrics FAIL.** New observation (O-1 below): a degenerate element can have NaN SICN, which slips past
  today's `sicn <= 0` rule. Any volume element with non-finite SICN or Jacobian counts as FAIL in both twins.
* **Hex Jacobian:** with PR-09's corner scaled Jacobian, the existing `JACOBIAN_FAIL = 0.025` / `JACOBIAN_WARN = 0.1`
  apply unchanged. Clean parts have min 0.12–0.14 (pass the FAIL rule); C02 (1.2e-4) and B04 (0.005) FAIL.

**Layer-aware edge ratio.** Body prism layers at the default 5 × 0.2 mm, growth 1.2:

| Part | Wedges | Edge ratio p50 / p99 / max | Today: `aspect_warn` (> 10) / `aspect_hard` (> 30) |
| --- | --- | --- | --- |
| A02 cylinder | 16,810 | 12.9 / 21.1 / 23.9 | 13,501 / 0 |
| A04 tube | 16,600 | 22.5 / 36.0 / 44.6 | 16,568 / 3,445 |
| A06 bar | 5,800 | 21.7 / 31.9 / 34.3 | 5,794 / 952 |

* **Proposal: wedges in inflation layers warn only above edge ratio 100** (no separate hard level). All three parts
  then have 0 layer warnings, with 2× margin over the worst measured layer (44.6); a user-chosen first layer that is
  100× thinner than the surface size still warns. Tets keep 10 / 30.

**Relative WARN threshold.** Verdict-flip analysis on the 33 default-sweep parts meshed in both modes
(`raw/quality_export.json`), counting a part as "warn" when warned elements exceed the threshold:

| Threshold | Parts whose verdict differs Server vs PWA | Parts that WARN |
| --- | --- | --- |
| > 0 (today) | 8 (A01, A06, C01, C02, C04, D02, D03, E03) | 22 |
| > 0.01 % | 6 (A02, A06, C01, C04, E03, F02) | 17 |
| **> 0.05 %** | **1 (A05: 2 curved-element Jacobian warnings in the PWA only)** | 9 (A05, B01, B03, B04, D01 ×3, F03, F04) |
| > 0.1 % | 2 (A05, D01) | 9 |

* **Proposal: verdict WARN when warned elements > 0.05 % of elements** (on meshes under 2,000 elements this means
  any warned element). FAIL rules stay absolute: one failing element is a FAIL. The panel still lists every rule's
  count and says when warnings are below the threshold.
* **Tie nodes:** coincident nodes that lie on tie surfaces are reported as an `info` row (`tie_nodes`), not FAIL.
* **Duplicate detection:** a KD-tree or spatial hash in both twins, as in the blueprint.

## 6. Decisions and confirmations needed before Wave 1

* **D1. Oracle spec updates for PR-09 and PR-10 (blocking constraint found).** The audit's oracles carry an
  independent copy of today's gate rules and hex defaults, so these two PRs cannot pass without changing them:
  * `tests/agentic/oracles/inp_validate.py` `HEX_TYPES[(1, "default")] = "C3D8I"` and the
    `quality_export/tie_solver` "C3D8I" row (which asks for `hex_formulation: default`) encode the old default.
  * `tests/agentic/oracles/elements.py` `THRESHOLDS` / `gate_status` take the hex Jacobian from gmsh `min_sj` (the
    constant 0.2327) and have no SICN floor, NaN rule or layer-aware aspect.
  * `tests/agentic/suites/quality_export/common.ts` (`:168-185`) recomputes the verdict as "any warned element → WARN".

  This is a change of specification, not a loosening: no tolerance is widened and every new rule is at least as
  strict for FAIL. Proposal: PR-09 and PR-10 may edit exactly these three places, in a separate commit titled
  "oracle spec update", with a table in the PR body of every suite row whose expectation changes. The C3D8I cantilever
  row becomes an explicit `hex_formulation: incompatible` row and stays failing (honest tracker for F-3 until PR-23);
  a new "default linear hex" row expects C3D8 within 5 % (measured today: C3D8 0.969 of analytic on A06).
* **D2. PR-09 behaviour for an explicit "incompatible" choice.** Proposal: only the *default* linear hex changes
  (C3D8 plus a warning that subdivision hexes are poor and quadratic C3D20R is recommended). If the user explicitly
  picks "incompatible", C3D8I is still written, with a warning about the 8–11 % flexibility error. The quadratic
  default is already C3D20R (default order is 2), so nothing changes there.
* **D3. Thresholds** in §5: SICN ≤ 0.01 FAIL, non-finite FAIL, layer wedge edge ratio > 100 WARN, verdict WARN above
  0.05 % warned elements.
* **D4. Execution as project threads** (one per PR, as for the audit) instead of local sub-agents, with the
  thread-assigned branch names noted in §2.
* **PR-07 risk to watch (no decision needed):** Delaunay in the browser for all 3D meshes changes PWA element counts
  (E02: 5,414 Delaunay vs 5,535 server HXT, 2.2 %, inside the 10 % parity tolerance) and may slow large meshes (F03:
  HXT 34 s of gmsh time today). The PR must report the F03 perf rows; if Delaunay leaves the budget, I will come back
  with numbers before merging.

## 7. Observations made during Phase 0 (not in the findings log yet)

* **O-1:** B01 at default server settings (threads 4) produced, in 1 of 4 runs, 25 zero-volume tets with NaN SICN and
  36 duplicate nodes; only `jacobian_fail` flagged them. The NaN rule (§5) is added to PR-10; the nondeterminism is
  F-37 / PR-17 (Milestone 2).
* **O-2:** `skewness_warn` drives almost every WARN verdict in the default sweep (B01: 27 elements with skewness
  > 0.9 while min SICN is 0.34). Worth a look in Milestone 2 alongside PR-17; not changed in Milestone 1.

## 8. After approval

1. I send the coordinator four self-contained Wave 1 briefs (base commit, write scope from §3, hooks from §4,
   acceptance from the roadmap, the conflict hygiene rules) and one thread starts per PR.
2. Each PR returns before/after hook output and changed files in its body. I review, merge into the integration
   branch, rerun the gate checks, then send the next wave's briefs.
3. After Wave 4: full five-lane run, `MILESTONE_1_RESULTS.md`, Milestone 2 wave proposal, then stop for your review.

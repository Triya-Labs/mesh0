# Milestone 2 remediation plan (Phase 0)

Scope: PR-11 (S scope only), PR-12, PR-13, PR-14, PR-15, PR-17, PR-18, PR-19 from `GAP_AND_PR_ROADMAP.md`, plus the
Milestone 1 follow-ups M1-N1 (in PR-17), M1-N3 (in PR-19) and M1-N4 (in PR-15).
Deferred: PR-20, PR-21 (with M1-N5), PR-22 (Milestone 3). Out of scope: PR-23 and the L part of PR-11.
The server (native gmsh) mesher is the main solver; the PWA/wasm build is reference/experimental. When a fix has to
choose, the server behaviour leads and the PWA follows it as a twin.

Status: **approved by Shubham 2026-12-04** as written, with D1 = proximity overrides the size floor (B01/B02 proximity budgets per §5.2).

Pre-approved by Shubham (2026-12-04), carried into this plan unchanged:
* **M1-N2 = option (b).** HXT stays the server's default 3D algorithm. PR-17 adds a deterministic mode
  (one thread, Delaunay) that the parity checks and audits use.
* **M1-N1.** Never write a deck with non-finite coordinates. Retry once deterministically, then fail the job loudly.
* **M1-N4.** Compute hex volume from the element's corner coordinates in both engines. The 60 s PWA budget stays.
* **D05.** A leaky STL that gives no solid makes solid meshing refuse with an actionable message. The audit row changes
  in its own `oracle spec update` commit.

## 1. Pre-flight results (2026-12-04)

| Check | Result |
| --- | --- |
| Milestone 1 on `main` | Yes. PR #33 merged as `61d4563`. `d4eaa0a` (last M1 code commit) and `3a87333` (results doc) are ancestors of `main`. Between `d4eaa0a` and `main` only `docs/qa-audit/` changed (raw results, evidence), so no application, suite or oracle file moved after the M1 results were measured. |
| Base for Milestone 2 | `main` at `61d4563`. |
| `tests/agentic/setup_env.sh` | Pass: gmsh (python) 4.15.2, CalculiX 2.21, Node 22, Chromium from `/opt/pw-browsers`. Needs the apt-over-https fix noted in project memory. |
| Unit baselines on `61d4563` | `services/mesher` pytest **146 passed** (2 min); `apps/web` `npm test` **194 passed** (3.2 min); `tsc -b` clean; lint has warnings only (no errors); `tests/agentic/run.sh harness` **10 passed** (24 s). These match the Milestone 1 results. |
| "Before" snapshot | `docs/qa-audit/raw/*.json` at `61d4563` is the Milestone 1 "after" and the Milestone 2 "before". `065018a` stays the audit baseline for the three-way table in `MILESTONE_2_RESULTS.md`. |

Line numbers in the roadmap point at `03b08b9` and have moved since Milestone 1. This plan's `file:line` pointers are
on `61d4563`.

## 2. Git and PR strategy

Same pattern as Milestone 1, which worked without a merge conflict that needed a human:

* **Integration branch:** `claude/project-thread-zyepqt` (this thread's branch), cut from `main` at `61d4563`. It holds
  this plan, then each merged wave. After Wave M2-3 and the five-lane run it goes to `main` as one PR.
* **One branch and one PR per blueprint**, based on the integration tip at the start of its wave and PR'd back into it.
  Titles: `PR-17: Deterministic meshing option and parity metadata`, etc. One blueprint per PR, never bundled.
* **Isolation:** each PR runs in its own project thread, which has its own container and clone. That gives the same
  isolation as a git worktree, and it is the pattern Shubham prefers. Branch names are assigned per thread
  (`claude/project-thread-*`); the PR title carries the blueprint id.
* **Merge gate between waves (this thread):**
  1. Review each diff against its blueprint's acceptance criteria and the ownership matrix.
  2. Check that both engines changed (except PR-15's storage part and PR-18).
  3. Merge the wave in the order given in §3.
  4. Rerun the common block and every hook of the wave on the integration tip.
  5. Cut the next wave.
* **Conflict hygiene (every PR):**
  1. New unit tests go in **new files**: `services/mesher/tests/test_m2_prNN_*.py` and `apps/web/tests/m2-prNN-*.test.ts`.
  2. Do **not** commit `docs/qa-audit/raw/*.json` or `docs/qa-audit/evidence/` from hook runs (`git checkout` them first).
     Paste before/after rows in the PR body instead. Only the Milestone 2 full run rewrites `raw/`.
  3. Edit only the files in your row of the ownership matrix. Anything else needs a note in the PR body that says why.
  4. Any change under `tests/agentic/suites/` or `tests/agentic/oracles/` that changes an expectation goes in one
     commit titled `oracle spec update: …`, with a table of every changed row and its rationale (the D1 rule from
     Milestone 1). Adding new rows goes in its own `suite rows added: …` commit. No tolerance is widened.
  5. If the `services/mesher` pytest flake from Milestone 1 recurs, put the test name and the full failure output in
     the PR body before any rerun.

## 3. File ownership and conflict matrix

Python is under `services/mesher/mesh0_mesher/`, TypeScript under `apps/web/src/`. "Hunk" names the function or lines.

| PR | Wave | Python files (hunk) | TypeScript files (hunk) | Tests / suites |
| --- | --- | --- | --- | --- |
| PR-17 deterministic + parity metadata + M1-N1 | M2-1 | `models.py` (`GlobalMeshSettings.deterministic`; new optional `MeshSummary` fields), `worker/sizing.py` (`apply_global` thread block :83-87 and 3D algorithm :72), `worker/mesh_worker.py` (`main` retry loop :989-1033; new non-finite check after `_collect_mesh` :832; summary dict :977-984) | `lib/types.ts` (same fields), `engine/sizing.ts` (:82-86), `engine/mesh.ts` (`runMesh` :985-1015, non-finite check after `collectMesh`, summary :972), `local/localApi.ts` (summary object :315-320), `local/browserMesh.ts` (report what it forced) | new unit files; **oracle spec update** (§5) plus new `determinism` rows |
| PR-14 healing off / conformal off | M2-1 | `worker/geometry_io.py` (`load_geometry` duplicate removal :167-172) | `engine/geometryIo.ts` (:300-304) | new unit files |
| PR-13 named-selection-scoped controls | M2-1 | new `worker/scoped_controls.py` (`resolve_scoped_controls`), one call at the top of `mesh_worker._run` (:716), `models.py` (docstrings only, :250, :268) | new `engine/scopedControls.ts` (moved from `lib/`), one call at the top of `engine/mesh.ts` `run` (:690); `lib/scopedControls.ts` re-exports it; `store/workspace.ts` (job-send calls :603, :618 removed) | new unit files |
| PR-11 (S) inflation fields before pre-mesh, local cap | M2-2 (first) | `worker/mesh_worker.py` (prism block :774-799 reordered, `_prism_layers` :47-129 local cap, `main` adds a no-layers retry), `worker/sizing.py` (`smallest_local_size` :33-37 counts converted inflation) | `engine/mesh.ts` (:750-776, `prismLayers` :333-399, `runMesh`), `engine/sizing.ts` (`smallestLocalSize` :29-39) | new unit files; **suite rows added** B02/B03/B05/D01 body layers |
| PR-12 proximity vs floor, honest defeature retry | M2-2 (rebased on PR-11) | `worker/sizing.py` (`apply_global` :51-57, `proximity_groups` :201-225), `worker/mesh_worker.py` (one log line near :745) | `engine/sizing.ts` (:48-60, :216-235), `components/workspace/Diagnostics.tsx` (retry list :76-105) | new unit files; **oracle spec update** (§5, suite twin of the retry card) |
| PR-15 PWA Blob storage, portable `.msh`, M1-N4 | M2-3 | `worker/quality.py` (`compute_metrics` volume :181, new `hex_volume` helper) | `local/localApi.ts` (storage :312-314, `exportBlob` :392-415), `engine/mesh.ts` (`exportMesh` :1017-1032 gains `msh` ASCII/64-bit re-encode), `engine/worker.ts` (export message), `engine/quality.ts` (`compute` volume :166, `hexVolume`) | new unit files; e2e |
| PR-18 UI state | M2-3 | `models.py` (new `Project.display` field), `routers/projects.py` (patch display) | `components/viewport/CadModel.tsx` (:226 pointerout), `components/viewport/SelectionMenu.tsx` (:35), `store/workspace.ts` (`selectOther` :400-405, `setBodyStyle` :425-433, `openProject` :260), `local/localApi.ts` (project display, outside the storage hunk), `lib/types.ts` | new unit files; ui suite |
| PR-19 diagnostics, suppressed bodies, D05 refusal, M1-N3 | M2-3 | new `worker/intersect.py` (AABB triangle-pair finder), `worker/diagnostics.py` (parse the finder's log line), `worker/mesh_worker.py` (suppressed-body classification before the stale check :749-760; no-solid refusal at :727-729; finder call in `main` on a PLC error) | new `engine/intersect.ts`, `engine/diagnostics.ts`, `engine/mesh.ts` (:701-710, :720-730, `runMesh`) | new unit files; **oracle spec update** (§5, D05) |

**Overlaps found on inspection, and how the waves handle them:**

1. *PR-17 and PR-13 in Wave M2-1.* They do **not** overlap in `sizing.py`: PR-13 resolves the scoped controls once in a
   new module before anything reads them, so `build_fields` and `_prism_layers` stay untouched. They share only
   `mesh_worker._run` / `mesh.ts run` (PR-13: one call on the first lines; PR-17: the non-finite check after collection
   and the summary dict, 100+ lines away), `models.py` (PR-13: two docstrings; PR-17: new fields) and possibly
   `lib/types.ts`. **Merge order: PR-17 first, then PR-14 (disjoint), then PR-13 rebased on the tip.** Expected: a clean
   rebase or a trivial textual resolve, which I do at the gate.
2. *`main()` / `runMesh` retry loop is touched by PR-17 (M2-1), PR-11 (M2-2) and PR-19 (M2-3).* One PR per wave, in
   that order. PR-17 restructures the loop into a single "at most one retry" policy (§6, D6); PR-11 adds the
   "without layers" case to that policy; PR-19 only runs the intersection finder in the failure path.
3. *PR-11 and PR-12 both edit `sizing.py`/`sizing.ts` (`smallest_local_size`, `apply_global`).* Sequenced inside
   Wave M2-2: PR-11 merges first, PR-12 is rebased on it, and both sets of hooks are rerun together on the merged tip.
4. *`engine/mesh.ts` in Wave M2-3:* PR-15 edits `exportMesh` (end of file), PR-19 edits `run`/`runMesh`. Disjoint hunks.
5. *`local/localApi.ts` in Wave M2-3:* PR-15 owns the mesh-storage and export functions; PR-18 adds project display
   persistence in `updateProject`/`getProject`. Disjoint hunks. Merge PR-15 first.
6. *`store/workspace.ts`:* PR-13 (M2-1) removes the job-send resolve calls; PR-18 (M2-3) edits selection and display.
   Different waves.
7. *`models.py` / `lib/types.ts`:* PR-17 (M2-1) adds settings and summary fields, PR-18 (M2-3) adds `Project.display`.
   Different waves, additive.
8. *Acceptance dependencies:* PR-11's B03 fallback and PR-19's F01 face naming both rely on PR-17's single retry
   policy. PR-12's B01 rows need PR-15's Blob storage for the PWA when the proximity mesh passes ~0.9 M elements
   (F-41). That is why PR-12's PWA proximity rows are judged at the Milestone 2 gate, not at the M2-2 gate (§4).

Waves (unchanged from the approved shape):

| Wave | PRs | Starts from | Merge order |
| --- | --- | --- | --- |
| M2-1 | PR-17, PR-14, PR-13 (parallel) | `61d4563` + this plan | PR-17 → PR-14 → PR-13 |
| M2-2 | PR-11 (S), then PR-12 rebased on it | integration tip after M2-1 | PR-11 → PR-12 |
| M2-3 | PR-15, PR-18, PR-19 (parallel) | integration tip after M2-2 | PR-15 → PR-19 → PR-18 |

## 4. Verification commands per PR

Every PR runs the common block, then its hooks. Hooks run both modes unless `MESH0_QA_MODES` is set.

```
# common block (≈ 6 min)
(cd services/mesher && python -m pytest -q)
(cd apps/web && npm test && npx tsc -b && npm run lint)
tests/agentic/run.sh oracles          # only if a file under tests/agentic/oracles/ changed
```

| PR | Regression hooks (must flip to pass) | Must stay green |
| --- | --- | --- |
| PR-17 | `run.sh pwa_parity --grep "parity"` with the deterministic setting (verdict identical on C02, D01 ×3, F03; deck sets identical on the 7 QUALITY_WARN parts); new `run.sh pwa_parity --grep "determinism"` (3 server runs, same counts and verdict on B05, C02, D01-step, F03); `run.sh quality_export --grep 'sweep/B01/server'` (M1-N1: no NaN deck); `run.sh mesh_controls --grep regions/A01` (F-26) | `run.sh pwa_parity --grep "perf F03"` (server default stays HXT, threads 4: no slowdown); a unit test that forces non-finite nodes and asserts one retry, then a loud failure with no `.inp` written |
| PR-14 | `run.sh import_healing --grep "conformal C01\|D04"` | `run.sh import_healing --grep "conformal"` (C04 and the housing still share faces with conformal on); `run.sh quality_export --grep 'tie_solver/housing'` |
| PR-13 | `run.sh mesh_controls --grep sizing/B05` (`scoped_by_selection_api_direct`, both modes) | `run.sh ui --grep "scope\|named"` (the UI path still works); `npm test` `scoped.test.ts` |
| PR-11 | `run.sh mesh_controls --grep "inflation/A06"` (face scope refines, body layers + face sizing mesh); new `run.sh mesh_controls --grep "inflation/B0\|inflation/D01"` (B02, B03, B05 mesh with layers or with a "layers removed on body N" warning; D01 has no inverted elements) | `run.sh mesh_controls --grep "inflation/A04\|inflation/A01"`; `run.sh quality_export --grep 'tie_solver/A06'` |
| PR-12 | `run.sh mesh_controls --grep "proximity/B01"` (≥ 3 cells across the plate with proximity on and the default floor); `run.sh quality_export --grep 'failure/B04'` | `run.sh mesh_controls --grep "size_floor/\|proximity/A04"`; then **rerun PR-11's hooks on the merged M2-2 tip** |
| PR-15 | `run.sh pwa_parity --grep "perf F03"` (×0.15 in the PWA); `run.sh mesh_controls --grep "msh_export/A06"`; `MESH0_QA_MODES=pwa run.sh quality_export --grep "sweep/A01_step/\|A01_hex_o2"`; `MESH0_QA_MODES=pwa run.sh mesh_controls --grep "element_types/A01"` (M1-N4: hex2 inside 60 s) | `npm run test:e2e`; unit test: corner-formula hex volume equals gmsh `volume` to 1e-9 relative on straight-sided hexes, both engines |
| PR-18 | `run.sh ui --grep "ui/select/behind/B05\|ui/view/body-colour/C04"` | `run.sh ui --grep "standard"`; `npm run test:e2e` |
| PR-19 | `run.sh quality_export --grep 'failure/F01'` (both modes name a failing face; all retries "fail again with diagnostics"); `run.sh ui --grep "ui/quality/diagnostics/F01\|retry-coarsen"`; `run.sh quality_export --grep 'sweep/D05_stl_leaky'` and `run.sh pwa_parity --grep "parity D05-stl_leaky"` (clean refusal, after the D05 oracle commit) | `run.sh import_healing --grep "corrupt D05 leaky"`; `run.sh pwa_parity --grep "parity D05-stl_closed\|parity D01-stl"`; unit test for the E02 suppressed-body message |

**Gate between waves** (on the integration tip, after merging): the common block, every hook of the wave just merged,
and the cheap hooks of earlier waves (`import_healing` greps, `mesh_controls --grep "sizing/B05\|inflation/A06"`,
≈ 15 min).

**End of Milestone 2:** all five lanes (`import_healing`, `mesh_controls`, `quality_export`, `ui`, `pwa_parity`,
≈ 2 h serial), then `docs/qa-audit/MILESTONE_2_RESULTS.md` with the three-way table (`065018a` → `d4eaa0a` → M2 tip),
findings closed, the updated parity table, newly surfaced issues and the Milestone 3 plan. Then stop for review.

## 5. Oracle spec updates, listed up front for approval

Each is one isolated commit in the PR named, with this table copied into the commit message. Nothing else under
`tests/agentic/suites/` or `tests/agentic/oracles/` changes an expectation.

### 5.1 PR-17: parity runs use deterministic mode (`oracle spec update: deterministic parity mode`)

| Rows | Change | Rationale |
| --- | --- | --- |
| `pwa_parity/scenario/<case>/{server,pwa}` and `pwa_parity/parity/<case>/pwa`, all 33 cases | The shared scenario sets `global_settings.deterministic = true` before the default mesh, in both modes. Tolerances unchanged: topology exact, volume and area 1e-6, elements ±10 %, verdict exact, deck structure exact. | Approved option (b): parity compares like with like (one thread, Delaunay). The server default (HXT, 4 threads) is still covered by every other lane. |
| `pwa_parity/remap-parity/{E01,E03}/pwa` | Same setting for the v1 mesh and the after-replace mesh. | Same reason: the 11–13 % count gaps are HXT vs Delaunay. |
| `pwa_parity/perf/*` | **No change.** Stays on the server default. | Perf rows measure the default path. |
| New: `pwa_parity/determinism/{B05,C02,D01-step,F03}/server` | Added (separate `suite rows added` commit): three deterministic server runs give identical element counts and verdict. | Blueprint acceptance ("same verdict across 3 server runs"). |

### 5.2 PR-12: the suite's copy of the retry card (`oracle spec update: defeature retry withdrawn`)

`tests/agentic/suites/quality_export/failure.test.ts` keeps its own copy of the Diagnostics card's retry list
(`retryPlans`, :36-54), so it must follow the product change in §6 (D2).

| Rows | Change | Rationale |
| --- | --- | --- |
| `quality_export/{B04,F01}/{server,pwa}/mesh.failure_retry/defeature` (4 rows) | The twin stops building the `defeature` plan, so the rows report "option not offered" through the existing path at :117 (no new pass rule). | The retry only raised the size floor and made B04 fail (F-28). With no real defeaturing, it is withdrawn from the card. |
| New: `quality_export/F01/{server,pwa}/mesh.failure_retry/local_size` | Added: replays the card's new "local size on the named faces" suggestion with the existing grading (meshes a valid deck, or fails again with diagnostics). | The replacement suggestion the blueprint asks for. |
| `mesh_controls/proximity/B01/*`, `proximity/B02/*` | **Depends on D1.** If D1 = proximity overrides the floor: the proximity variants get a per-row budget of 120 s (server) and 300 s (PWA) instead of the corpus budget (30 s / 60 s), with the measured element count in the row. No cells-across threshold changes. If D1 = floor wins: no change, and the B01 "on" rows stay failing as tracked. | The audit measured 1.19 M C3D10 and 54 s for B01 at 3 cells across (capability.md §8): the cost of the request, not a hang. |

### 5.3 PR-19: leaky STL refuses solid meshing (`oracle spec update: D05 leaky export refusal`)

| Rows | Change | Rationale |
| --- | --- | --- |
| `quality_export/D05_stl_leaky/{server,pwa}/export.inp` | Expectation changes from "a deck whose volume matches the truth" to "the mesh job fails within budget, no `.inp` is written, and the message says the STL is not closed and how to fix it". Row ids stay the same. | Approved decision: a leaky STL has no volume, so a solid deck can only be wrong. Today the job "succeeds" with a 6,180-triangle surface deck of volume 0. |
| `quality_export/D05_stl_leaky/{server,pwa}/{quality.verdict,quality.dof,quality.stats}` | Same refusal expectation (no mesh to grade). They pass today only because they grade that surface deck. | Keeps the row ids comparable across milestones. |
| `pwa_parity/parity/D05-stl_leaky/pwa` | The server side's expected outcome changes from `mesh: succeeded` to `mesh: failed`, and parity compares the failure category as it already does for F01. | Same decision, both modes. `scenario/D05-stl_leaky/*` already accept "mesh may fail cleanly", so they do not change. |
| `import_healing/import.stl/D05/leaky/*` | **No change.** | Import still succeeds with the "not closed" warning. |

### 5.4 PR-11: new suite rows (`suite rows added: body layers on B02/B03/B05/D01`)

Rows added (no existing expectation changes): `mesh_controls/inflation/{B02,B03,B05,D01}/prism_body/{server,pwa}`.
Each passes when the job meshes with all layers, or meshes and warns "layers removed on body N" (naming why), and in
both cases the deck validates with no inverted elements and no free nodes. A PLC failure or a silent skip fails.

## 6. Micro-decisions found during inspection (my recommendation first)

**D1. PR-12: does the proximity size override the size floor?** Recommend **yes, for gaps at least as wide as the
floor**. The floor exists to ignore features smaller than the defeaturing threshold, not thin walls: a 1 mm plate
is a real wall with a 0.537 mm floor. Gaps narrower than the floor stay floored, with a log line "proximity limited by
the size floor to N cells across on M faces". Cost: B01 at 3 cells is about 1.2 M quadratic tets and around 54 s on
the server, so the B01/B02 proximity rows need their own budget (§5.2). The alternative (floor always wins, warn) keeps
budgets but leaves F-22 open. This is the one choice on the decision card.

**D2. PR-12: the "Raise the defeature threshold" retry.** Recommend **withdraw it** from the card until real
defeaturing exists. It changes only the size floor and the small-feature report, and on B04 it turns a working mesh
into a failure. For intersection and overlapping-facet failures the card suggests a local size on the named faces
instead (which PR-19 makes possible in both modes).

**D3. PR-19: which inputs refuse?** Recommend **mesh sources (STL/OBJ) only**: when a solid element type is asked for
and a triangle-mesh import produced no closed volume, the job fails with "The STL surface is not closed (N open
edges), so it has no volume to fill with solid elements. Close the holes in the source, or mesh it as a surface." CAD
surface models (IGES/STEP with faces only) keep today's warned surface-mesh fallback, which other rows rely on.

**D4. PR-18: what is persisted with the project?** Recommend **body colour and opacity only**, in a new
`Project.display.body_styles` keyed by body fingerprint (server: stored with the project; PWA: in IndexedDB). Not in
`MeshSettings`, so a colour change never marks a mesh out of date. Hidden bodies stay session-only, so a project never
reopens with invisible bodies. The pick stack is snapshot when the context menu opens.

**D5. PR-13: what remains client-side?** Recommend the **engines resolve every job**, and the UI no longer resolves
before sending (`workspace.ts` :603, :618). The store keeps writing the selection's current entities into the
control when settings change (:756), only so the inspector and remap show the right entities; the engines ignore
that copy when `named_selection` points at an existing set. A control whose set was deleted keeps its last entities
(same rule as today).

**D6. PR-17: retry policy and what "deterministic" means.**
* `deterministic: true` = one thread for 1D/2D/3D, Delaunay for 3D tets (hex already uses Delaunay), and the same
  options otherwise. Default `false` on the server; the PWA reports itself as deterministic because it already runs
  that way.
* `MeshSummary` gains `deterministic`, `threads_used`, `algorithm_3d_used`, `gmsh_version` and `retries` (list of
  reasons). They are optional, so old summaries still load.
* A job gets **at most one automatic retry**, deterministic, for any of: an HXT volume failure (today's
  HXT → Delaunay retry), or non-finite node coordinates (M1-N1). If the retry also yields non-finite nodes the job
  fails with "N nodes have non-finite coordinates; no deck was written" and nothing is exported. The check runs
  after collection and before metrics, so no deck, `.msh` or `.m0b` is written from a bad mesh. The PWA gets the same
  guard (one thread, so the retry case is rare there).
* PR-17's first task is the **C02 check** asked for in the decision: mesh C02 default tets three times deterministically
  on the server and once in the PWA. If both modes give the same SICN ≤ 0.01 tet and verdict, parity is clean and the
  FAIL is a correct Delaunay result. If they differ, try `Mesh.OptimizeNetgen` / an extra `Mesh.Optimize` pass in
  deterministic mode only, and report both results in the PR. No gate threshold changes.

**D7. PR-11: the local thickness cap.** Recommend, for S scope: before extruding, compare the stack height with
(a) half the narrowest `find_proximity` gap touching a selected face and (b) the smallest radius of a concave
selected face. If the stack does not fit, that body falls back to graded refinement with a warning that names the
limit. If extrusion still ends in a PLC error, the single retry (D6) remeshes **without layers** on all bodies and warns
"inflation layers removed: they intersect on body N". Collision-aware growth stays out of scope (L).

**D8. PR-15: hex volume formula.** The exact volume of a trilinear hex from its 8 corners (the closed form used by
Grandy 1997), applied to linear and quadratic hexes in both engines. That is exact here because mesh0's hexes always
have straight mid-side nodes. Other element types keep gmsh's `volume`. Parity: the two engines share the formula, and
a unit test checks it against gmsh on straight-sided hexes.

## 7. Risks

* **PR-17 may not make counts match across modes.** gmsh 4.15.2 (server) vs 5.0 (wasm) still differ. Delaunay vs
  Delaunay was 1.6 % on D05, inside the ±10 % tolerance. Pinning one gmsh version stays a Milestone 3+ item.
* **PR-12 with D1 = yes makes B01/B02 proximity meshes large in the PWA.** They rely on PR-15's Blob storage, so the PWA
  proximity rows are judged after M2-3.
* **PR-19's finder on big surface meshes.** The AABB pair search runs only after a PLC failure and stops after the
  first 50 intersecting pairs, so it cannot slow a successful mesh.

# Milestone 3 plan (Phase 0): server-first

Status: **approved by Shubham 2026-12-04** with PR-24a only (24b deferred to Milestone 4); D-F9 = (a) product fix; D-CI = weekday nightly + manual dispatch, budgets unchanged.

Mission (Shubham, 2026-12-04): FastAPI + native gmsh (`services/mesher/`) is the production mesher. The browser WASM engine (`apps/web/src/engine/`, `apps/web/src/local/`) is frozen at `a2251b8` for reference. Milestone 3 work, audit runs and CI target the server and the React UI only (`MESH0_QA_MODES=server`). `pwa_parity` is not run.

Dropped as won't-fix (WASM-only): M1-N5, M2-N1, F03 ×0.15/pwa, proximity/B01/pwa, gmsh 4.15.2 vs 5.0 alignment, M2-N2 (verified below: pwa_parity only).

## 1. Pre-flight

| Check | Result |
| --- | --- |
| `main` | `a2251b8` (Merge PR-15 #53). The docs PR #54 (Milestone 2 results, docs and raw json only) is open and CI-green; it does not touch code. |
| Working tree | clean apart from audit evidence files that the lanes rewrite (never committed). |
| Unit tests at `a2251b8` | pytest 216 pass; `npm test` 248 pass; `tsc -b` and lint clean. |

### 1.1 Python ↔ WASM parity tests to quarantine

`services/mesher/tests`: **none.** No Python test runs the TS engine; some files only name their TS twin in the docstring. Nothing to quarantine there.

`apps/web/tests`: every parity test runs the Python worker through `tests/helpers.ts` (`runPythonWorker`, `python()`), guarded by `PYTHON_SKIP`. The prep commit changes that one constant so the parity tests skip unless `MESH0_WASM_PARITY=1` is set (they can still be run by hand against the frozen snapshot). Tests that only exercise the frozen engine keep running; they stay green because the engine does not change.

| File | Parity tests (skipped by the prep commit) |
| --- | --- |
| diagnostics.test.ts | parity with the Python rules (+ one guarded block) |
| formats.test.ts | fmtG vs printf; safeName vs the Python writer; `.inp` byte-identical to `write_inp`; M0B round trip through the Python unpacker; hex formulation names |
| geometry.test.ts | `<sample>: topology identical to the Python worker` (per sample) + one guarded block |
| groups.test.ts | grouped topology, deck ties and remap identical to the Python worker |
| m1-pr01-step-units.test.ts | STEP length unit identical to the Python parser |
| m1-pr02-coplanar-ties.test.ts | C04 / C01 / F02 topologies identical |
| m1-pr04-iges.test.ts | units check, rewrite and sew ladder; F05 / D01 / D04 topologies |
| m1-pr05-virtual-topology.test.ts | 3 guarded parity blocks |
| m1-pr06-stl-pipeline.test.ts | buildShell bit-identical; D01/D05 topology report; D01/D05 counts within 10 % |
| m1-pr08-periodic-faces.test.ts | A03 topology; healing skips pole-edge bodies; display tessellation skips |
| m1-pr09-hex-default.test.ts | formulation names; corner scaled Jacobian on random hexes; bracket default hex |
| m1-pr10-quality-verdict.test.ts | gates, node checks and verdict match the Python twin |
| m2-pr12-proximity-floor.test.ts | sizes, groups and notes agree |
| m2-pr13-scoped-controls.test.ts | Python and TS resolve scoped controls identically |
| m2-pr14-healing-conformal-off.test.ts | C01 / D04 topologies identical |
| m2-pr15-hex-volume-msh.test.ts | hex volume matches the Python twin |
| m2-pr17-deterministic.test.ts | deterministic = one thread + Delaunay, same rule |
| m2-pr19-diagnostics.test.ts | same pairs in the same order; log line parsing; noVolumeMessage; dropSuppressed; E02 canonical settings |
| mesh.test.ts | default bracket mesh agrees; proximity pairs agree; size floor matches |
| operations.test.ts | split topology identical; geometry hash matches the service (+ one guarded block) |
| quality.test.ts | element angles, gates, node checks and percentiles match quality.py |
| remap.test.ts | `<label>: identical to remap.py`; geometry hash matches the service (+ one guarded assertion) |
| units.test.ts | `units: <label> - identical to the Python worker` |

Measured with the gate in place (scratch run at `a2251b8`): `npm test` 248 tests, **195 pass, 53 skipped, 0 fail** (4.9 min, down from 5.5).

### 1.2 F-35 (histogram vs isolation) — still present on the server

Reproduced on `a2251b8` by meshing A01 with the server worker at default settings and recounting each bin from the float32 `q_*` buffer with the UI's `binRange`/`inRange` rule:

```
A01 default, 28,399 elements
min_angle bin 9:  label 4,384, isolated 4,371
min_angle bin 10: label 4,583, isolated 4,596   (all other metrics and bins match)
```

Root cause unchanged: `worker/quality.py` `summarize` bins float64 values (`np.histogram`), the viewer isolates on the float32 buffer written in `mesh_worker`. The `ui` lane stayed green because it checks only three bins per metric (fullest, first, last) in local mode, and the server smoke row checks only the fullest bin of the first metric. Neither touches min_angle bins 9/10.

### 1.3 Where remap/E01 (M2-N2) runs

Only in `pwa_parity/remap/E01/*` (deterministic mesh v2). The server rows that exercise the same E01 replace flow pass at default settings: `mesh_controls/persistence/E01/{reheal,replace,mesh_after_replace,rescale_x2}/server`, `import_healing/split.replay/E01/replace_v2/server`, `quality_export/E01/server/*`, `ui/quality/stale-replace/E01`. So M2-N2 is pwa_parity-only and is closed as won't-fix.

### 1.4 Other Phase 0 findings that change the scope

1. **The `ui` lane runs the PWA engine.** `MESH0_QA_MODES` is read by import_healing, mesh_controls and quality_export, not by ui. Of the ui lane's 19 test groups, 16 open the app with `openUi('local')`, which meshes in the browser. Only `server_smoke.test.ts` (3 rows) uses the server. A server-only ui lane therefore needs the ui specs ported to `openUi(mode)` with server as the default. This goes into PR-22 (same files as the `data-testid` migration).
2. **`pwa_parity` has no mode switch,** so the F03 perf ladder rows cannot run server-only. PR-20 profiles F03 ×0.15 / ×0.1 with a direct worker script, not through the lane.
3. **F-9 can be fixed in the product, with no oracle change.** The topology report's bbox comes from OCC's loose box. With gmsh's `Geometry.OCCBoundsUseStl = 1`, the A05 torus box is `[-70, -70, -9.98, 70, 70, 9.98]` (truth ±70 / ±10; max error 0.02 mm vs the 1.4 mm tolerance). See decision D-F9.
4. **STEP body names already work on the server.** A STEP with `PRODUCT('Bracket')` and `PRODUCT('Pin')` imports with bodies named "Bracket" and "Pin", healing on or off. The known-gap row was never wired to a real check, and the corpus has no named STEP (D01 has none, and no `NS_` tags). Face-level names and `BRepCheck` are not reachable through gmsh. See PR-24.

## 2. Waves and git strategy

* **M3-0 Prep (WASM freeze):** one small PR into `main`, merged first.
* **Wave M3-1:** PR-20, PR-21, PR-22 in parallel threads, one branch each from the M3-0 tip, PRs into `main`. Merge order **PR-21 → PR-20 → PR-22**: PR-21 is smallest; PR-22 is last because it migrates the ui specs and the CI gate that every other PR's rows run in.
* **Wave M3-2 (if approved):** PR-24 after M3-1.
* Then the full four-lane server audit and `MILESTONE_3_RESULTS.md`. Stop for review.

Each PR keeps the Milestone 2 rules: new unit tests in new files (`services/mesher/tests/test_m3_prNN_*.py`, `apps/web/tests/m3-prNN-*.test.ts`); expectation changes in one `oracle spec update: ...` commit with a row table; new rows in a separate `suite rows added: ...` commit; raw/evidence not committed; at most one automatic retry per job (PR-17 policy).

## 3. File ownership and conflicts

| File / area | M3-0 | PR-20 | PR-21 | PR-22 | PR-24 |
| --- | --- | --- | --- | --- | --- |
| `apps/web/src/engine/README.md` (new), `apps/web/src/local/README.md` (new) | **W** | | | | |
| `apps/web/tests/helpers.ts` (`PYTHON_SKIP` gate) | **W** | | | | |
| `services/mesher/mesh0_mesher/worker/sizing.py` (`resolve_sizes`, `apply_global`, `threads_for`) | | **W** | | | |
| `worker/mesh_worker.py` | | **W** (inflation → single-thread 3D, log line) | | | |
| `worker/quality.py` (`summarize`), `mesh_worker` `q_*` buffer writer | | | **W** | | |
| `worker/geometry_worker.py` (topology bbox) | | | | **W** (F-9, D-F9 option a) | **W** (names, NS_, validity) |
| `models.py` | | **W** (`GlobalMeshSettings.curvature_auto`) | | | **W** (`Topology` fields) |
| `apps/web/src/lib/types.ts` | | W (one field) | | | W (topology fields) |
| `apps/web/src/components/workspace/Inspector.tsx` | | W (global settings: curvature auto) | | W (body panel, mass rows testids) | |
| other UI components (Dock quality cards, Outline, SelectionTools, Diagnostics, presets) | | | | **W** (testids) | |
| `tests/agentic/suites/ui/*` | | | new file `histogram_server.test.ts` | **W** (selectors, `openUi(mode)`) | |
| `tests/agentic/harness/drivers.ts` + lane `exportBinary`/`exportBytes` helpers | | | | **W** (H-1) | |
| `tests/agentic/oracles/geometry.py` | | | | only if D-F9 = b | |
| `tests/agentic/suites/mesh_controls/*` | | rows commit (new rows) | | | |
| `tests/agentic/suites/import_healing/corrupt.test.ts`, corpus + manifest | | | | | **W** |
| `.github/workflows/ci.yml`, new `nightly.yml` | | | | **W** | |
| `services/mesher/requirements.txt`, `Dockerfile` | | | | | W (24b only) |

Overlaps: `Inspector.tsx` (PR-20 global-settings hunk vs PR-22 body/mass hunks: disjoint hunks, PR-22 merges main after PR-20), `lib/types.ts` (one-line additions), `geometry_worker.py` (PR-22 bbox line vs PR-24 name/validity code; PR-24 comes after). The frozen `apps/web/src/engine/` and `apps/web/src/local/` are written by nobody.

## 4. PR blueprints

### M3-0 Prep: WASM freeze
* `apps/web/src/engine/README.md` and `local/README.md`: "Frozen at `a2251b8` (Milestone 2) as a reference twin; the server is the production mesher; do not change without a decision."
* `tests/helpers.ts`: `PYTHON_SKIP = process.env.MESH0_WASM_PARITY === '1' && hasPython() ? false : '<frozen notice>'`.
* CI is changed in PR-22, not here. The existing `engine` job keeps running `npm test` (parity now skips).
* Verify: `(cd services/mesher && python -m pytest -q)`; `(cd apps/web && npm test && npx tsc -b && npm run lint)`; skipped count in the PR body.

### PR-20 Sizing defaults, inflation stability, server scaling (F-32, F-25, M2-N3)
* **F-25 / F-32.** New `GlobalMeshSettings.curvature_auto: bool = True`. When on, `sizing.py` derives the curvature angle: base 18° for linear elements and 36° for quadratic, multiplied by `2^(1 − 2·fineness)` (×2 at fineness 0, ×1 at the 0.5 default, ×0.5 at 1), clamped to 3–90°. `hmin` gets the same factor. With auto off, `curvature_normal_angle` is used as today. Default fineness is unchanged for quadratic meshes, so the default quadratic mesh does not move; only linear meshes and non-default fineness change. The frozen PWA ignores the new field and keeps today's behaviour (accepted divergence). UI: an "Auto" toggle beside the curvature angle in Inspector global settings.
* **M2-N3.** When any enabled inflation control uses prism layers, mesh in deterministic mode for 3D (one thread, Delaunay), record it in `threads_used` / `algorithm_3d_used` and log "prism layers: meshing single-threaded for a reproducible layer stack". Today's single retry policy is unchanged.
* **F03 server profiling.** A direct worker script times F03 at ×0.15 and ×0.1 (stage timings from the log). Only low-risk wins that do not change mesh quality (for example avoiding repeated field evaluation or quality passes) are taken; otherwise the finding is documented.
* Suite rows (separate commit): `mesh_controls/fineness/F03/server` (element count at fineness 0.8 ≥ 1.5 × count at 0.2); `mesh_controls/determinism/A01_prism_body/server` (3 runs: same counts, verdict, deck valid with positive Jacobian winding).
* Hooks (`MESH0_QA_MODES=server tests/agentic/run.sh ...`): `mesh_controls --grep "element_types/A05"` (tet1 within 3 %; hex1 expected to pass too, hex2 stays F-2); `mesh_controls --grep "fineness/F03|determinism/A01"`; `mesh_controls --grep "inflation/"` (all prism rows, with times against budgets); no-regression `quality_export --grep "sweep/"` and `mesh_controls --grep "size_floor/|proximity/"`.
* Acceptance: A05 tet1 within 3 %; F03 count rises with fineness; A01 prism_body/server passes 10/10 in a loop; no inflation row exceeds its budget.

### PR-21 Histogram counts on the same precision as isolation (F-35)
* `quality.py` `summarize`: bin the float32-rounded values against the same float64 edges the UI uses (`range_min + i·w`, half-open, edge bins open-ended), so counts equal isolation by construction. NaN metrics: check whether the `q_*` writer's NaN→0 makes bin 0 isolate degenerate elements the label does not count, and fix it if it does (write NaN, which `inRange` already excludes; the colour map handles it).
* New unit test `test_m3_pr21_histogram.py`: A01 default and a quadratic part; for every metric and bin, the summary count equals the recount from the float32 buffer.
* Suite rows (separate commit): `ui/quality/histogram-all-bins/A01/server` in a new `ui/histogram_server.test.ts`. It clicks every non-empty bin of every metric in server mode and asserts recount = bin count = label count.
* Hooks: `MESH0_QA_MODES=server tests/agentic/run.sh ui --grep "histogram"`; no-regression `quality_export --grep "quality.stats"` (server rows).
* Acceptance: every bin of every metric isolates exactly its label count on the server.

### PR-22 Testability, harness and server-only CI (data-testids, H-1, F-9, CI)
* **Selectors:** `data-testid` on histogram bins (`hist-bin` + `data-metric`, `data-bin`, `data-count`), metric cards, outline body rows (`data-body-tag`), body colour/transparency controls (+ `aria-label`), mass rows (`mass-<field>` + `data-value`), physics presets, selection tools, the diagnostics retry menu and mesh list rows. These are the items in `tests/agentic/suites/ui/README.md` and `ui_lib.ts` `MISSING_SELECTORS`. Migrate the ui specs to them and empty `MISSING_SELECTORS`.
* **ui lane mode:** the ui specs read `MESH0_QA_MODES` and default to server; local mode stays available for the frozen PWA. Row ids are unchanged; the mode is recorded in the row.
* **H-1:** `Driver.exportBytes(pid, mid, fmt)` in both drivers; replace the lane-local `exportBinary` (mesh_controls) and `exportBytes` (quality_export) helpers.
* **F-9:** see D-F9. Option (a): the topology report's bbox uses `Geometry.OCCBoundsUseStl = 1` for the report only, so sizing (`model_bbox` diagonal) does not change, and no oracle change is needed. Option (b): one `oracle spec update: F-9 bbox on doubly curved faces` commit. It changes `tests/agentic/oracles/geometry.py` so that, for corpus entries flagged `doubly_curved` in the manifest (A05 only), the bbox check accepts a box that contains the truth box and exceeds it by at most 3 % of the diagonal (A05 today: 5.77 mm of a 199 mm diagonal, 2.9 %). Row table: `import_healing/topology/A05/{server,pwa}`.
* **CI** (section 6).
* Hooks: `MESH0_QA_MODES=server tests/agentic/run.sh ui` (whole lane, server); `tests/agentic/run.sh harness`; `MESH0_QA_MODES=server tests/agentic/run.sh import_healing --grep "topology A05"`; `mesh_controls --grep "msh_export"` and `quality_export --grep "export"` (H-1 paths).
* Acceptance: the ui lane passes in server mode with stable selectors; A05 topology passes; the PR gate is green on the PR itself; one nightly run (manual dispatch) completes.

### PR-24 (optional) Server-native CAD known gaps

| Part | What | Effort | Files | New dependency |
| --- | --- | --- | --- | --- |
| **24a** STEP body names + body-level `NS_` | Already read by gmsh (`Geometry.OCCImportLabels`). Add a generated corpus STEP (`D06_named_assembly.step`: 3 products, one named `NS_fixed_support`). Body names show in the topology; a body product named `NS_<x>` becomes a named selection `<x>` on import. Replace the server known-gap rows `import.step_names/D01/server` and `import.ns_tags/D01/server` with real rows on D06. | S (≈ half a day) | `geometry_worker.py`, `routers/geometry.py` (create the selection on first import), `tests/corpus/generate_corpus.py` + `manifest.json` (new entry), `import_healing/corrupt.test.ts` | none |
| **24b** face-level `NS_` tags + `BRepCheck` report | gmsh does not expose STEP face names or BRepCheck. Use OCP (`cadquery-ocp` 7.8.1, the OCCT line in gmsh 4.15) in a separate subprocess (to avoid two OCCT builds in one process). It reads the STEP with `STEPControl_Reader`, maps each `ADVANCED_FACE` name to its face through the transfer reader, runs `BRepCheck_Analyzer` per body/face, and matches faces to gmsh tags by fingerprint (the remap code's centroid/area/bbox). Topology gets `validity` (per body: valid / not closed / invalid faces) and `cad_selections`. Corpus: D06 with face tags, D04 truth for the validity report (D04's open shells are BRepCheck-valid but not closed), plus one deliberately invalid face file. | M (≈ 2 days) | new `worker/cad_metadata.py`, `geometry_worker.py`, `models.py`, `lib/types.ts`, Diagnostics/Outline display, corpus, `requirements.txt`, `Dockerfile`, suite rows | `cadquery-ocp`: about 515 MB installed with its dependencies (OCP itself 169 MB), so the service image grows by about that |

Either way, only the **3 server** known-gap rows can flip to pass. The 3 PWA rows stay `known_gap` because the PWA is frozen. Changing the server rows' expectations from `known_gap` to real checks is one `oracle spec update` commit with a row table.

## 5. Oracle spec updates planned

| Commit | PR | Rows | Change |
| --- | --- | --- | --- |
| `oracle spec update: F-9 bbox on doubly curved faces` | PR-22, **only if D-F9 = b** | `import_healing/topology/A05/{server,pwa}` | bbox check for manifest entries flagged `doubly_curved` (A05) accepts a containing box up to the OCC curved-face slack; every other entry keeps `bbox_rel = 1e-2` |
| `oracle spec update: CAD known gaps become real checks` | PR-24 | `import_healing/import.step_names/D01/server` → `.../D06/server`, `import.ns_tags/D01/server` → `.../D06/server` (24a); `healing.brepcheck/D04/server` (24b) | `known_gap` → real expectation; PWA rows unchanged |

No tolerance is widened anywhere else. New rows (PR-20 fineness and determinism, PR-21 histogram) go in `suite rows added` commits.

## 6. CI (GitHub Actions, server-only)

The repository is private, so standard GitHub-hosted Linux runners have 2 vCPU (the audit numbers below were measured on 4). Included minutes: 2,000/month on Free, 3,000 on Pro ([GitHub billing docs](https://docs.github.com/en/billing/concepts/product-billing/github-actions)).

**PR gate** (`ci.yml`, on pull_request and push to main), parallel jobs, target < 15 min wall:

| Job | Steps | Est. on 2 vCPU |
| --- | --- | --- |
| mesher | pip (cached) + apt gmsh libs; `pytest -q` | 7–8 min |
| web | `npm ci` (cached); `tsc -b`; lint; `npm test` (parity skipped); `build`; `build:server` | 6–8 min |
| audit-smoke | setup_env (apt incl. calculix, pip, npm cached, Playwright Chromium cached); `run.sh oracles harness`; then `MESH0_QA_MODES=server run.sh import_healing --grep "topology A01|corrupt F05"`, `mesh_controls --grep "sizing/B05|regions/A01|inflation/A01"`, `quality_export --grep "sweep/A01/server|failure/F01/server"`, `ui --grep "server/"` | 10–13 min |

Removed from the PR gate: the `engine` job (Python ↔ WASM parity) and the `pwa` job (PWA end-to-end meshes in the browser). `deploy.yml` (Cloudflare Pages) is unchanged: the frozen PWA still deploys.

**Nightly** (`nightly.yml`, cron 02:00 UTC + manual dispatch): four jobs in parallel, one per lane, `MESH0_QA_MODES=server tests/agentic/run.sh <lane>`, raw json and failing evidence uploaded as artifacts, summary in the job page. Server-mode lane time measured on 4 cores from the M2 run: import_healing ≈ 3 min, mesh_controls ≈ 20–25 min, quality_export ≈ 25–30 min, ui ≈ 12 min (after the server port). On 2 vCPU, expect roughly 1.5–2× that: longest job ≈ 50–60 min, about 2 runner-hours per night. 30 nights is about 3,600 min, above the included minutes on Free or Pro. Rows with tight budgets (B01 proximity at 81 s of 120 s) may time out on 2 vCPU. See D-CI.

**Caching:** `actions/setup-python` pip cache keyed on `requirements.txt`; `actions/setup-node` npm cache keyed on `package-lock.json`; `~/.cache/ms-playwright` keyed on the Playwright version; apt packages are installed each run (≈ 1 min). The corpus is committed, so no generation step.

## 7. Verification per PR (server mode)

| PR | Commands |
| --- | --- |
| all | `(cd services/mesher && python -m pytest -q)`; `(cd apps/web && npm test && npx tsc -b && npm run lint)` |
| M3-0 | the above, with skipped-test counts |
| PR-20 | `MESH0_QA_MODES=server tests/agentic/run.sh mesh_controls --grep "element_types/A05\|fineness/F03\|determinism/A01\|inflation/"`; `MESH0_QA_MODES=server tests/agentic/run.sh quality_export --grep "sweep/"`; `MESH0_QA_MODES=server tests/agentic/run.sh mesh_controls --grep "size_floor/\|proximity/"`; A01 prism_body/server 10× loop; F03 profiling script output |
| PR-21 | `MESH0_QA_MODES=server tests/agentic/run.sh ui --grep "histogram"`; `MESH0_QA_MODES=server tests/agentic/run.sh quality_export --grep "quality.stats"` |
| PR-22 | `MESH0_QA_MODES=server tests/agentic/run.sh ui`; `tests/agentic/run.sh oracles harness`; `MESH0_QA_MODES=server tests/agentic/run.sh import_healing --grep "topology A05"`; `MESH0_QA_MODES=server tests/agentic/run.sh mesh_controls --grep "msh_export"`; `MESH0_QA_MODES=server tests/agentic/run.sh quality_export --grep "export"`; the PR's own CI gate; one manual nightly dispatch |
| PR-24 | `MESH0_QA_MODES=server tests/agentic/run.sh import_healing --grep "known gaps\|step_names\|ns_tags\|brepcheck"`; no-regression `MESH0_QA_MODES=server tests/agentic/run.sh import_healing` |
| gate | full `MESH0_QA_MODES=server tests/agentic/run.sh import_healing mesh_controls quality_export ui`, then `MILESTONE_3_RESULTS.md` |

## 8. Decisions for Shubham

* **PR-24 go / no-go.** Recommended: **go on 24a** (S, no new dependency, flips 2 server rows); **defer 24b** to Milestone 4, because it adds about 500 MB of OCP to the service image for face tags and a BRepCheck report. Alternatively, go on both, accepting the dependency.
* **D-F9.** (a) fix the product: tight bbox in the topology report, no oracle change (recommended; nothing is loosened); (b) the oracle spec update you named.
* **D-CI.** Nightly as asked, about 3,600 runner-minutes/month on 2 vCPU. Recommended: nightly cron on weekdays plus manual dispatch (about 2,600 min/month), with budgets unchanged; a row that times out only because of the 2 vCPU runner is reported as such in the nightly summary. Alternatively, a larger paid runner (4 vCPU matches the audit timings), or nightly every day and pay for the overage.

## 9. Risks

* The 18° linear default makes linear meshes finer: more elements and time on linear rows (budgets are checked in PR-20's hooks; quadratic defaults do not move).
* Single-threaded prism meshing is slower on large inflation jobs (B02/B03/B05/D01 timings are reported against budgets).
* Porting the ui lane to server mode may expose UI paths that only worked with the local backend; those are real server-mode findings and are reported, not skipped.
* The pytest flake from Milestone 1 has not recurred; if it does, the test name and output go in the PR body.

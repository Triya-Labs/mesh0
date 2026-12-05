# Pre-Beta Plan: hardening, MIT STEP pilot, Help docs (Phase 0)

Status: **awaiting Shubham's approval**. No worktrees or code changes start before it.
Base: `main` at `42c1ba0` (merge of #60), which contains `f019461` (PR-24a). Clean tree.
Ground rules carried from Milestone 3: server-first; `apps/web/src/engine/` and `apps/web/src/local/` stay frozen at
`a2251b8`; no `pwa_parity`; no OCP / CadQuery or other new solver dependencies; no tolerance or budget changes.

---

## 1. Phase 0 findings

### M3-N1 Blossom segfault (reproduced, deterministic)

`surface_quad`, linear, bracket sample, worker run directly (`python -m mesh0_mesher.worker.mesh_worker`), 3 runs each:

| curvature_auto | 0.1 | 0.2 | 0.3 | 0.4 | 0.5 | 0.6 | 0.8 |
|---|---|---|---|---|---|---|---|
| true (default) | **SIGSEGV** | **SIGSEGV** | ok | ok | ok | ok | ok |
| false (36°) | ok | ok | ok | ok | **SIGSEGV** | ok | ok |

So the "36°, fineness 0.5" case from MILESTONE_3_RESULTS is `curvature_auto: false`; with the automatic angle the crash
moves to fineness 0.1–0.2. Forcing `Mesh.RecombinationAlgorithm` on the three crashing inputs:

| algorithm | result |
|---|---|
| 0 simple | all three mesh (S3 + S4), rc 0 |
| 1 Blossom (current) | SIGSEGV on all three |
| 2 / 3 simple full-quad / Blossom full-quad | worker error (rc 2) |

Quality verdict is `fail` for both simple and Blossom on this part (bracket quads fail the same gates at fineness 0.5
with Blossom too), so the fallback does not make the verdict worse. Today a crash surfaces as "The meshing engine
crashed (signal 11)" from `jobs.exit_message`; the job fails cleanly but without a retry.

### M3-N3 regions/A01

`tests/agentic/suites/mesh_controls/inflation.test.ts` (`regions/A01`) meshes with the default 4-thread HXT; the
`box_30_h2` inside median sits on the 1.4 h = 2.8 edge. The settings model already has `deterministic: true`
(1 thread, Delaunay 3D, F-37/D6). Fix: set `s.deterministic = true` for both region rows. The band stays as it is.

### M3-N4 Python dependencies

`services/mesher/requirements.txt` holds ranges (plus the `opentelemetry-api<1.46` pin); `pyproject.toml` repeats them.
CI (`ci.yml` mesher + audit jobs, `nightly.yml`) and `tests/agentic/setup_env.sh` run `pip install -r requirements.txt`;
CI uses Python 3.12, the cloud container 3.13, `requires-python >=3.11`. `uv 0.11` is installed here; CI has only pip.

### M3-N2 F03 fineness 0.8 headroom

Nightly run `47400607610` (main `f019461`, 2-vCPU runner, success), `quality_export/F03/server/perf.budget/fineness_0.8`:
**94.6 s of the 120 s budget** (mesh 50.6 s, 2.29 M elements, verdict pass). Headroom 25.4 s (21 %). Fineness 0.2 and
0.5 took 29.9 s and 32.5 s. PR-1 adds the timings of the other nightly runs since PR-22 and states the verdict.

### UI helpers both PR-2 and PR-3 reuse (read-only)

- `tests/agentic/suites/ui/ui_lib.ts`: `openUi('server')` (starts API + Vite dev in server mode), `loadCorpus`,
  `waitCanvas` / `waitCameraStill`, `setView` (waits for the view direction, M3-N6), `cadDisplay`, `shot`,
  `waitMeshLoaded`, `openQualityTab`, `tid()` for the PR-22 `data-testid`s.
- `tests/agentic/harness/drivers.ts`: `serverDriver` (createProject, importGeometry, mesh, exportText/Bytes),
  `fileFromPath` for arbitrary files.
- Python oracles: `tests/agentic/oracles/inp_validate.py` (`validate()`), `ccx_check.py` (`find_ccx`, deck run).
- PR-22 test ids include `generate-mesh`, `hist-bin`, `isolate-chip`, `quality-metric-card`, `diagnostics-card`,
  `diagnostics-retry`, `retry-option`, `select-tangent`, `quick-named-selection`, `mesh-out-of-date`, `mass-panel`.
- The PR gate's ui step runs `tests/agentic/run.sh ui --grep "server/"`: a new ui-lane test whose name contains
  `server/` runs in the PR gate **without editing ci.yml**. PR-2 and PR-3 use that, so only PR-1 edits workflows.

### Web app routing

`App.tsx` has two routes (`/` Dashboard, `/p/:id` Workspace, react-router 8). `TopBar.tsx` (71 lines) holds back,
usage, Share and panel toggles. The "?" key and the toolbar HelpCircle open the existing *Keyboard shortcuts* dialog
(`lib/shortcuts.ts` `SHORTCUT_GROUPS`). The app has one theme (dark tokens, `color-scheme: dark`); there is no light
theme, so Help uses the same tokens.

### Download access and licenses

`raw.githubusercontent.com` and `media.githubusercontent.com` (Git LFS content) both answer 200 here;
`codeload.github.com` (zip archives) is blocked and the GitHub REST API refuses repositories outside this project, so the
fetcher uses raw/media URLs at pinned SHAs only. I checked every repo's LICENSE text at the pinned SHA and each file's
STEP header myself.

---

## 2. MIT pilot corpus (8 files, 5 repos)

| # | id | repo @ pinned SHA | path | license (verified) | size | why |
|---|---|---|---|---|---|---|
| 1 | `impeller_gmn50` | rickb3n/EM_GMN50_3D_Models @ `e44f4a7edb18d41307e1d87795cdb859f52480b8` | `Girante_GMN50_v2.step` | MIT, © 2026 Riccardo Beniamino | 2.33 MB | curved blades, NURBS (Autodesk AP214) |
| 2 | `krc_actuator` | KoshiroRobot/KRC-Actuator @ `5abb8482171ed2bd76223d1bfe3baabb3d0889c9` | `cad/KRC_Actuator.zip` → `KRC_Actuator.step` | MIT, © 2026 Koshiro Robot Creator | 4.9 MB zip / 36.8 MB STEP, ~1487 solids | large multi-body assembly, tight clearances, `*TIE` |
| 3 | `chess_clock` | KoalbyMQP/Hardware-Parts @ `168224b00089b72e359ddeb55ecad32c48786bf7` | `Chess/Chess clock/CLOCK.step` (LFS) | MIT, © 2025 3D Printed Humanoid Robot Project at WPI | 217 KB, 3 products | small multi-part, STEP product names |
| 4 | `knight` | same | `Chess/Pieces/Knight/Knight.step` (LFS) | same | 696 KB | organic free-form surfaces |
| 5 | `foxtrot_abstract_pca` | Formlabs/foxtrot @ `69fb37688892246e670fc08eb60b7d3a92d70d3f` | `examples/abstract_pca.step` | MIT OR Apache-2.0 (LICENSE-MIT + LICENSE-APACHE, README) | 19 KB | trimmed-NURBS test fixture (OCC 6.8) |
| 6 | `foxtrot_cube_hole` | same | `examples/cube_hole.step` | same | 9 KB | minimal trimmed hole |
| 7 | `heatsink_w50_l100` | earthtojake/step.parts @ `c6113328a5695b976a010a203a90fe86191769bf` | `catalog/step/extruded_heatsink_profile_w50_l0100.step` (LFS) | MIT (project-original, see rule) | 215 KB | thin fins, proximity |
| 8 | `gt2_pulley_20t` | same | `catalog/step/gt2_pulley_20t_bore5_w6.step` (LFS) | MIT (project-original, see rule) | 24 KB | teeth, flanges, small features |

The fetcher pins each file's sha256 too (first 16 hex: 108a9c32124e4558, 3ceb5b17b630754f (zip) / 85ad9c97aecfdece
(step), 73f2ee1b871970af, f4b9f346801b17de, ce657edd78efaa32, e94a62c2551e6758, 081f54b5a1cfbfa0, 93ca4c8cffe3471c;
full values go in the script).

**step.parts MIT-original rule (checked by the fetcher at the pinned SHA):** `THIRD_PARTY_NOTICES.md` still says
original material is MIT; the part's `catalog/parts.json` entry has no `stepSource` and no `productPage`; the id is
absent from `catalog/new-parts-review.csv` (which lists derived parts with their `sourceLicense`); the STEP header has
no `SPDX-License-Identifier`, KiCad or FreeCAD marker. Both picks pass. (`heatsink_125x35x50mm_3xfixationm3` also has no
`stepSource` but carries a KiCad library name, so a null `stepSource` alone is not enough.)

### Requested sources that could not be used

| repo | license | finding | outcome |
|---|---|---|---|
| UCSDMorimotoLab/unified-actuation-hardware @ `5277578` | MIT | all 10 STEP files are vendor catalog models: Maxon EC-MAX16 motor (Creo 2016, vendor author), Maxon GP16A gearheads, Nanotec LA281 actuator (Inventor 2018) | **excluded**: the repo's MIT grant cannot relicense vendor CAD |
| KoalbyMQP/Hardware-Parts: `…/3421-0014-0060 assembly.STEP` | MIT | the only SolidWorks export in the repo; a vendor part number, SolidWorks 2016 export dated 2022 (before the repo), next to McMaster parts | **excluded** for the same reason; SolidWorks dialect is not covered by the corpus |
| archimedes-market/parametric-bracket-library @ `5b28513` | MIT | no STEP committed: CadQuery generator only; generating needs CadQuery/OCP | **excluded** (ground rule: no OCP) |
| MIT-Senseable-City-Lab/octopus-fabrication @ `125ed4c` | MIT | only STL (5 files), no STEP | **excluded** from the STEP corpus (could be an STL bonus row) |

So the thin-walled housing, gusseted bracket and SolidWorks dialect targets have no clean MIT STEP source among the
named repos. The private drop folder covers them: anyone can put their own STEP files in `pilot-models/private/`.

---

## 3. File-ownership matrix (Wave 1)

| path | PR-1 hardening | PR-2 pilot | PR-3 help |
|---|---|---|---|
| `services/mesher/mesh0_mesher/jobs.py`, `worker/sizing.py`, `worker/mesh_worker.py` | **edit** | – | – |
| `services/mesher/tests/test_m4_blossom_guard.py` (new) | **new** | – | – |
| `services/mesher/requirements.lock` (new), `requirements.txt` (header only) | **edit** | – | – |
| `Makefile` (`lock` target, `setup-api` from the lock) | **edit** | – | – |
| `.github/workflows/ci.yml`, `.github/workflows/nightly.yml` | **edit** | – | – |
| `tests/agentic/setup_env.sh` | **edit** | – | – |
| `tests/agentic/suites/mesh_controls/inflation.test.ts` (regions block only) | **edit** | – | – |
| `.gitignore` | – | **edit** | – |
| `pilot-models/README.md` (new) | – | **new** | – |
| `tests/agentic/pilot/**` (new: `fetch_mit_corpus.py`, `run_pilot.py`, `pilot_session.ts`, `report.py`, `README.md`) | – | **new** | – |
| `tests/agentic/suites/ui/pilot_smoke.test.ts` (new) | – | **new** | – |
| `apps/web/**` (App, TopBar, Dashboard, new `pages/Help.tsx`, `components/help/*`, `public/docs/*.png`, `scripts/capture_help_screenshots.ts`, `package.json` script, `tests/help.test.ts`) | – | – | **edit/new** |
| `tests/agentic/suites/ui/help_docs.test.ts` (new) | – | – | **new** |
| read-only for all: `ui_lib.ts`, `harness/*`, `oracles/*`, `apps/web/src/engine/`, `apps/web/src/local/`, `docs/qa-audit/raw/*.json` | | | |

Rules that keep them disjoint: only PR-1 edits workflows, Makefile and setup; PR-1 and PR-2 never touch `apps/web/`;
nobody edits `ui_lib.ts` (new helpers live in the PR's own files); the new ui tests use plain node assertions, not
`row()`, so they write no `docs/qa-audit/raw/*.json` rows; no PR commits raw rows. Merge order: PR-1, PR-3, PR-2 (any
order works; this one lets PR-2's smoke run on the locked environment).

---

## 4. PR-1 Pre-beta hardening (`fix/pre-beta-hardening`)

1. **M3-N1 guard.** In `jobs.py`, when a mesh job's worker dies on a signal and its settings asked for Blossom
   (`surface_quad`, or `quad_recombine_surface` on a surface mesh), relaunch it once with an internal
   `recombination_fallback` flag in `input.json`. `sizing.py` then sets `Mesh.RecombinationAlgorithm 0` (simple) and the
   worker adds the summary warning "Blossom quad recombination crashed; meshed with simple recombination instead".
   The retry shows in the job log. If the retry also crashes, the job fails with an actionable message (switch to
   triangles, change fineness, or turn the curvature angle back to automatic) instead of the bare signal text.
   Tests (`test_m4_blossom_guard.py`): (a) bracket, `surface_quad`, `curvature_auto: false`, fineness 0.5 through the
   job manager → succeeded, `S4` in the counts, warning present; (b) both attempts crash (monkeypatched worker
   module) → failed job with the actionable message, no unhandled exception; (c) a non-quad job that crashes is not
   retried.
2. **M3-N3.** `s.deterministic = true` in the `regions/A01` rows; record medians for 3 runs (expect identical
   numbers). If the deterministic median lands outside the band, the row stays red and the PR says so; the band
   does not move. Move `regions/A01` into the PR gate grep only if 3/3 runs agree and the median is ≤ 2.7.
3. **M3-N4 lock.** `uv pip compile services/mesher/requirements.txt --universal --python-version 3.11
   --generate-hashes -o services/mesher/requirements.lock` (dry run here: 34 packages, `fastapi==0.165.1`,
   `gmsh==4.15.2`, `opentelemetry-api==1.45.3`, numpy split by Python version). CI and `setup_env.sh` keep plain pip:
   `pip install --require-hashes -r services/mesher/requirements.lock`; `cache-dependency-path` points at the lock.
   `requirements.txt` stays the editable input; `make lock` regenerates. CI adds a freshness check (`uv` via
   `pip install uv`, then compile to a temp file and `diff`).
4. **M3-N2.** PR body table of F03 fineness 0.8 seconds from every nightly since PR-22 and a verdict: today 94.6 s /
   120 s (21 % headroom). Follow-up only if a run passes 108 s (90 %).

Verify:
```
cd services/mesher && python -m pytest -q                       # full service suite
python -m pytest -q services/mesher/tests/test_m4_blossom_guard.py
for i in 1 2 3; do MESH0_QA_MODES=server tests/agentic/run.sh mesh_controls --grep "regions/A01"; done
python3 -m venv /tmp/v && /tmp/v/bin/pip install --require-hashes -r services/mesher/requirements.lock && (cd services/mesher && /tmp/v/bin/python -m pytest -q)
uv pip compile services/mesher/requirements.txt --universal --python-version 3.11 --generate-hashes -o /tmp/l && diff <(grep -v '^#' /tmp/l) <(grep -v '^#' services/mesher/requirements.lock)
```
plus a green PR CI run.

---

## 5. PR-2 MIT STEP pilot harness (`feat/real-world-step-pilot`)

- `.gitignore`: `pilot-models/*` and `!pilot-models/README.md`. README: the public corpus (`fetch_mit_corpus.py`),
  private files in `pilot-models/private/`, results in `pilot-models/results/`; nothing in there is ever committed.
- `fetch_mit_corpus.py`: the 8 entries above as data (repo, SHA, path, LFS flag, zip member, sha256, license check).
  For each repo: fetch `LICENSE` (or `LICENSE-MIT`) at the SHA and match the MIT text (and Apache-2.0 for foxtrot);
  for step.parts apply the MIT-original rule. Download via raw/media URLs; zip members extracted by name only (no path
  traversal); check sha256 and the `ISO-10303-21;` header; write `pilot-models/mit-corpus/SOURCES.md`
  (repo, path, SHA, license, size, sha256). `--dry-run` checks licenses only. A failed check skips that file and
  says why; it never substitutes another source.
- `run_pilot.py <folder> [--try-hex --try-shell --try-inflation] [--out pilot-models/results]`: for each `.step/.stp`
  it runs `pilot_session.ts` (Node, reuses `openUi('server')`, `serverDriver`, `fileFromPath`, `setView`,
  `waitCameraStill`, `cadDisplay`, `waitMeshLoaded`, `openQualityTab`), which imports, records import metrics (wall
  time, units, body/face/edge/vertex counts, body names / `NS_` tags, small features, healing warnings, interfaces
  and gaps < 0.1 mm), meshes C3D10 fineness 0.5 (wall time, peak RSS of the worker via `/proc` polling, elements, DOF,
  verdict, worst EQ/SICN/Jacobian/aspect/dihedral, diagnostics, retries) and takes
  `<model>_01_input.png` (iso, shaded + edges, outline panel), `<model>_02_output.png` (mesh edges, quality card +
  histogram, or the diagnostics card with failed faces) and, when notable, `<model>_03_quality_or_contact.png`
  (worst bin isolated, or body colours on assemblies). Before each shot: camera direction settled, two
  `requestAnimationFrame`s, and a non-blank pixel check (reject and retry a uniform canvas). Stress modes run as
  separate jobs whose failure is recorded, not raised. Python then runs `inp_validate.validate()` and a `ccx`
  check on each deck. Each model has a wall-time cap (default 15 min) so the 36.8 MB assembly cannot stall the run.
- Report: `pilot_results.json` and `PILOT_REPORT.md` (summary table, per-model gallery
  `| Input (Imported CAD) | Output (Mesh & Quality) |` with metrics, friction log by category, Milestone 4
  recommendation computed from the friction counts).
- Smoke: `tests/agentic/suites/ui/pilot_smoke.test.ts`, test name `pilot/smoke server/ C04 B04`, runs `run_pilot.py`
  on corpus C04 and B04 into a temp folder, asserts the report, JSON rows and non-empty, non-blank PNGs.

Verify:
```
python3 -I tests/agentic/pilot/fetch_mit_corpus.py --dry-run
python3 -I tests/agentic/pilot/fetch_mit_corpus.py && cat pilot-models/mit-corpus/SOURCES.md
MESH0_QA_MODES=server tests/agentic/run.sh ui --grep "pilot/smoke"
git status --porcelain --ignored pilot-models   # only README tracked
```

---

## 6. PR-3 Help docs page (`feat/help-docs-page`)

- **Entry points:** a "Help" button (`data-testid="open-help"`, BookOpen icon) in the Workspace top bar and on the
  Dashboard. In the workspace Help opens as a full-screen view driven by a `?help=<chapter>` search parameter, so the
  Workspace stays mounted (selection, camera, mesh, panels kept) and browser Back or Esc closes it. `/help` is a
  standalone route for direct links. The keyboard-shortcuts dialog gets a "Full guide" link to chapter 7.
- **Chapters** (left nav, anchors `#quickstart` … `#shortcuts-faq`, `data-testid="help-chapter-<id>"`):
  1. Quickstart: Import STEP → Inspect → Mesh → Check quality → Export `.inp`
  2. Workspace & viewport tour: body tree, toolbar, standard / orthographic views, render modes, body colours and
     transparency, hide / isolate, Node mode
  3. Importing & preparing geometry: STEP / IGES / BREP / STL, units & scaling, healing and topology report, small
     features, plane splits, contacts / overlaps / gaps < 0.1 mm, measuring, body groups (shared topology vs `*TIE`)
  4. Selection tools & mesh controls: tangent chain, same radius / size, invert, select behind, box select, named
     selections; element types; local sizing; regions of influence; inflation; proximity & size floor; virtual
     topology; suppression; physics presets; geometry replace / remap report
  5. Quality diagnostics & fixing failures: Pass / Warn / Fail, histogram click-to-isolate, out-of-date banner,
     failed faces and retry actions
  6. Exporting to CalculiX / Abaqus: deck layout, `C3D10` / `C3D20R` / `C3D8`, `QUALITY_WARN` / `QUALITY_FAIL`,
     `*TIE`
  7. Keyboard shortcuts & FAQ: table generated from `SHORTCUT_GROUPS` (never out of sync), pitfalls (open STLs, inch
     STEP override, multi-group `*TIE`)
  Content is checked against the current UI while writing; anything the app does not do is left out, not described.
- **Screenshots** (`apps/web/public/docs/`, 1440×900 viewport, PNG via a palette quantiser, target ≤ 350 KB each and
  ≤ 2.5 MB total): `01-workspace-overview.png` (C04), `02-geometry-prep-contacts.png` (C04 interfaces / units panel),
  `03-selection-and-sizing.png` (B05 tangent chain + local sizing), `04-mesh-result-and-quality.png` (A01 mesh + quality
  card + histogram), `05-histogram-isolate-and-node-mode.png` (isolated bin + node readout),
  `06-failure-diagnostics.png` (F01 failed faces + retry menu), `07-export-and-shortcuts.png` (shortcut dialog / export
  menu). `scripts/capture_help_screenshots.ts` (npm script `docs:screenshots`) boots server mode through `openUi`, uses
  only `data-testid` selectors and the settle helpers, and is re-runnable. Images stay out of the service-worker
  precache.
- **Test:** `tests/agentic/suites/ui/help_docs.test.ts`, name `help/docs server/`: opens Help from the top bar of a
  loaded workspace, visits every chapter anchor, checks every `<img>` has `complete && naturalWidth > 0`, zero console
  errors, closes Help and checks the workspace kept its project and camera. A node unit test checks the chapter list
  and that every shortcut in `SHORTCUTS` appears in chapter 7.

Verify:
```
cd apps/web && npx tsc -b && npm run lint && npm test && npm run build
cd apps/web && npm run docs:screenshots && du -ch public/docs/*.png
MESH0_QA_MODES=server tests/agentic/run.sh ui --grep "help/docs"
```

---

## 7. Gates

**Wave 1 merge gate:** PR CI green on each PR (service pytest, web unit subset, `tsc -b`, lint, build, server smoke
including the new `pilot/smoke` and `help/docs` rows); locally the full `npm test` (~17 min) once on the last PR,
the M3-N1 regression test and the 3-run `regions/A01` check. PRs are opened ready to merge, assigned to shubhs650 with
review requested; I merge only with your go-ahead in the thread, as for Milestones 1–3.

**Wave 2:** `fetch_mit_corpus.py` then `run_pilot.py pilot-models/mit-corpus --try-hex --try-shell --try-inflation`
in this cloud container; `PILOT_REPORT.md` + screenshots are copied to the project files (not the repo) and a text
summary of the friction log goes to chat. **Stop there** for your Milestone 4 call.

Risks: the 36.8 MB KRC assembly (~1487 solids) may exceed import or mesh time caps; that is a pilot result, not a
blocker. LFS downloads depend on `media.githubusercontent.com` staying reachable.

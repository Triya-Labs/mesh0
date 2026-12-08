# Real-world STEP pilot (PR-2)

Tooling to run real industrial STEP files through mesh0 end to end, server mode, and look at every model before and
after meshing. Inputs and results live in the gitignored `pilot-models/` folder (see `pilot-models/README.md`);
nothing a pilot run produces is committed.

| file | what it does |
|---|---|
| `fetch_mit_corpus.py` | downloads the 8-file MIT starter corpus at pinned commits, checks licences, sha256 and the STEP header, writes `SOURCES.md` |
| `run_pilot.py` | runs every `.step` / `.stp` of a folder, then `inp_validate` and a quick `ccx` check, then the report |
| `pilot_session.ts` | one model in the real UI (FastAPI + Vite dev in server mode + Chromium): import, mesh, deck, screenshots, stress modes |
| `report.py` | `PILOT_REPORT.md` from `pilot_results.json` (summary, gallery, friction log, Milestone 4 priority) |
| `bench_wave_a.py` | Wave A benchmarks, one sub-command each. `krc` (`bench_krc.py`, B-KRC): N cold geometry jobs on one large assembly (time to geometry ready, stage table, memory of the worker and its children), every body checked against its solid of the file, the gates of `docs/qa-audit/WAVE_A_PLAN.md` §6, plus the mesh job's load time and optionally a default mesh; writes `BENCH_KRC.md`. `imp` (`bench_imp.py`, B-IMP): the virtual-topology rows on the impeller; with `--defeature` the plan's whole automatic recipe (text defeature step first, then the suggestion), which is the gate run's verdict row. `imp-defeature` (`bench_imp_defeature.py`): volume and named-selection rows. `krcmesh` (`bench_instmesh.py`): mesh jobs on an instanced import |
| `bench_wave_b.py` | Wave B benchmarks, every job through the product's job manager (the FastAPI app in process, workers as child processes; open item A6-8). `analyser` (PR-B1): every corpus file that declares `mesh_expect.sweep_class` is imported and the report's sweep classes are compared with the manifest (gate), further files such as the pilot models are reported; writes `bench_wave_b_analyser.json`. `hex` (B-HEX): the plan's protocol (5 normal runs and 1 deterministic run per part and order) on every part whose sweep class is swept so far (one-to-one, stacked, revolve, blocks), the parts that carry small features also after their Wave A recipe (`B04+recipe`, `G02+recipe`, and `G03+recipe` with the import's virtual-topology suggestion accepted: it keeps tetrahedra, so that row fails as measured, PR-B6); `oracle` (B-ORACLE): A06 and A04 against theory, H01 and H03 (swept in two blocks, PR-B4: no tie in the deck) each against a converged C3D10 mesh; the two instanced cantilevers of PR-B5 against theory and each other. `assemblies` (PR-B5): a hex job on multi-body files graded body by body with `report.grade_hex`, corpus C01, C04, C05, D06 and G01 (instanced) gated, further files such as the pilot models reported (`--large <name>` imports a file in large-assembly mode); writes `bench_wave_b_assemblies.json` |
| `bench_wave_c.py` | Wave C benchmarks, through the job manager like `bench_wave_b.py` (whose helpers it uses). `repair` (C-REPAIR, skeleton of PR-C1): every part is meshed `--runs` times normally and once deterministically with `repair: "off"` and `repair: "auto"`; per run the verdict, failing and warned elements, the repair report (failing elements before and after by cause, operators, largest node move, volume change, time of the stage) and the deck's hash. Gated from PR-C1: `untouched` (a run in which the stage changed nothing gives the deck of `repair: "off"` bit for bit) and `never_worse`; `rescue` (FAIL without repair, PASS or WARN with it) is reported until the repair API has operators (PR-C2), then gated. Corpus rows: G03 as imported, A06 and C04; further files (the impeller, pilot models) on the command line. `wrap` (C-WRAP, PR-C4) and the krc row of `hex` (PR-C7) exit 3 as not built; `hex` runs the rows carried from Wave B (B03, G03 and B04 after their recipes) with `bench_wave_b.py`'s B-HEX protocol; writes `bench_wave_c_repair.json` |
| `test_pilot.py` | offline unit tests (`python3 -m pytest -q tests/agentic/pilot/test_pilot.py`) |

The smoke test `tests/agentic/suites/ui/pilot_smoke.test.ts` (`pilot/smoke server/ C04 B04`) runs the whole chain on
two corpus files in about a minute and is part of the PR gate's `ui --grep "server/"` step.

## Usage

```bash
tests/agentic/setup_env.sh                                       # once: gmsh, ccx, node modules, Chromium check
python3 -I tests/agentic/pilot/fetch_mit_corpus.py               # pilot-models/mit-corpus/ + SOURCES.md
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus # -> pilot-models/results/PILOT_REPORT.md
```

Options of `run_pilot.py`:

| option | default | meaning |
|---|---|---|
| `--out DIR` | `pilot-models/results` | where the report, JSON, screenshots, decks, logs and ccx work folders go |
| `--only a,b` | all | model ids (file stem) or file names |
| `--try-hex` / `--try-shell` / `--try-inflation` | off | extra jobs after the default mesh: hexahedral, linear surface triangles (S3), 3 prism layers on every body; a failure is recorded, never raised. The hex job is graded per body in the report's "Hex per body" section: swept inside the bar (scaled Jacobian min 0.35, median 0.85), swept under it, or tetrahedra with the sweep's reason |
| `--cap-min N` | 15 | wall-time cap per model; the session's process group is killed and what it recorded stays in the report |
| `--import-budget-s` / `--mesh-budget-s` / `--stress-budget-s` | 600 / 600 / 300 | per-job budgets (the job is cancelled at its budget) |
| `--ccx-timeout-s` / `--ccx-max-nodes` | 300 / 400 000 | the quick solver check is skipped above this many nodes |
| `--recipe a,b` | none | these models get a second row `<id>_recipe`: the automatic preparation recipe is applied after import through the service (the "Text and logos" defeature step, geometry rebuilt, then the virtual-topology suggestion of the rebuilt part accepted), and the report shows what each step did and the volume change |
| `--report-only` | | rebuild `PILOT_REPORT.md` from `<out>/pilot_results.json` |

## What each model gets

1. **Import & healing** (the project's default healing, gap tolerance 0.1 model units): wall time, units (and the unit
   the file declares), body / face / edge / vertex counts, STEP body names and `NS_` tags, small features by kind,
   healing warnings, contact / overlap / tied interfaces, gaps.
2. **Default mesh** through the workspace's Generate button: quadratic tets (C3D10), fineness 0.5, automatic sizes.
   Wall time, peak worker RSS (`VmHWM` of the gmsh worker process, sampled from `/proc` every 200 ms), elements, DOF,
   verdict, failed / warned counts and the gate rules that fired, worst EQ / SICN / Jacobian / aspect / dihedral
   angles, warnings, automatic retries, failure diagnostics.
3. **Deck checks**: `tests/agentic/oracles/inp_validate.validate()` on the exported `.inp` (structure, ids, winding,
   sets, surfaces, `*TIE`, counts against the summary), then `ccx_quick`: steel on `EALL`, nodes in the lowest 2 % of
   the z extent held, gravity along -z, static step. It reports solver errors and warnings, negative Jacobians, and a
   singular matrix (a body that nothing holds, for example an assembly whose bodies do not touch). It is a smoke
   check of the deck, not an accuracy check.
4. **Screenshots** (1440 x 900, isometric view, shaded with edges): `<id>_01_input.png` (CAD + outline + geometry
   inspector), `<id>_02_output.png` (mesh with edges + quality cards + histograms, or the diagnostics card with the
   failing entities located), and when notable `<id>_03_quality_or_contact.png` (worst histogram bin isolated on a
   Warn / Fail mesh, or the bodies of an assembly in distinct colours). Before each shot the camera must reach the
   view direction and stay still, two animation frames pass, and a canvas that samples as one colour is retaken.

## Friction log and Milestone 4 recommendation

`report.py` turns the results into friction items in six categories (Import/Healing, Contacts/*TIE,
Meshing/Timeouts, Quality Verdict, Export/Solver, UI/UX). Items that a Milestone 4 track would remove count toward
that track (swept hex, mid-surface shells, OCP / BRepCheck, contact / inflation); the table in the report shows
the counts, the models behind them and the mapping, so the recommendation can be checked against the items.

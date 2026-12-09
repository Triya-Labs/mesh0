# Real-world STEP pilot (PR-2)

Tooling to run real industrial STEP files through mesh0 end to end, server mode, and look at every model before and
after meshing. Inputs and results live in the gitignored `pilot-models/` folder (see `pilot-models/README.md`);
nothing a pilot run produces is committed.

| file | what it does |
|---|---|
| `fetch_pilot_corpus.py` | downloads the pilot suite (62 models, 8 repositories) at pinned commits into `pilot-models/pilot-corpus/`: licence text per repository, the vendor rule, pinned sha256 and STEP header per file; writes `SOURCES.md` (with the CC-BY attribution) and `suite.json` (category and licence per model). `--write-doc` rewrites `docs/qa-audit/PILOT_SUITE.md` |
| `pilot_suite.json` | the suite's data: repositories, models, files left out and why, the listing of every STEP file of the sources. The rule that fixes the suite: `docs/qa-audit/PILOT_SUITE.md` |
| `fetch_mit_corpus.py` | the 8 models of the first pilot into `pilot-models/mit-corpus/` (`fetch_pilot_corpus.py --suite first8`) |
| `run_pilot.py` | runs every `.step` / `.stp` of a folder, then `inp_validate` and a quick `ccx` check, then the report. `--batch`: without the browser; `--resume`: picks up a stopped run; `--suite`: the benchmark of the pilot suite |
| `pilot_session.ts` | one model in the real UI (FastAPI + Vite dev in server mode + Chromium): import, mesh, deck, screenshots, stress modes |
| `batch_session.py` | one model without the browser (`--batch`): the service in process, import, default mesh and deck through the job manager; the same row as `pilot_session.ts` without screenshots |
| `report.py` | `PILOT_REPORT.md` from `pilot_results.json` (summary, gallery, friction log, Milestone 4 priority), and the benchmark: `PILOT_BENCHMARK.md` and `pilot_benchmark.json` (gate C-PILOT, the table, per category, rescued against a baseline) |
| `bench_wave_a.py` | Wave A benchmarks, one sub-command each. `krc` (`bench_krc.py`, B-KRC): N cold geometry jobs on one large assembly (time to geometry ready, stage table, memory of the worker and its children), every body checked against its solid of the file, the gates of `docs/qa-audit/WAVE_A_PLAN.md` §6, plus the mesh job's load time and optionally a default mesh; writes `BENCH_KRC.md`. `imp` (`bench_imp.py`, B-IMP): the virtual-topology rows on the impeller; with `--defeature` the plan's whole automatic recipe (text defeature step first, then the suggestion), which is the gate run's verdict row. `imp-defeature` (`bench_imp_defeature.py`): volume and named-selection rows. `krcmesh` (`bench_instmesh.py`): mesh jobs on an instanced import |
| `bench_wave_b.py` | Wave B benchmarks, every job through the product's job manager (the FastAPI app in process, workers as child processes; open item A6-8). `analyser` (PR-B1): every corpus file that declares `mesh_expect.sweep_class` is imported and the report's sweep classes are compared with the manifest (gate), further files such as the pilot models are reported; writes `bench_wave_b_analyser.json`. `hex` (B-HEX): the plan's protocol (5 normal runs and 1 deterministic run per part and order) on every part whose sweep class is swept so far (one-to-one, stacked, revolve, blocks), the parts that carry small features also after their Wave A recipe (`B04+recipe`, `G02+recipe`, and `G03+recipe` with the import's virtual-topology suggestion accepted: it keeps tetrahedra, so that row fails as measured, PR-B6); `oracle` (B-ORACLE): A06 and A04 against theory, H01 and H03 (swept in two blocks, PR-B4: no tie in the deck) each against a converged C3D10 mesh; the two instanced cantilevers of PR-B5 against theory and each other. `assemblies` (PR-B5): a hex job on multi-body files graded body by body with `report.grade_hex`, corpus C01, C04, C05, D06 and G01 (instanced) gated, further files such as the pilot models reported (`--large <name>` imports a file in large-assembly mode); writes `bench_wave_b_assemblies.json` |
| `bench_wave_c.py` | Wave C benchmarks, through the job manager like `bench_wave_b.py` (whose helpers it uses). `repair` (C-REPAIR; PR-C1 skeleton, PR-C2 operators): every part is meshed `--runs` times normally and once deterministically with `repair: "off"` and `repair: "auto"`; per run the verdict, failing and warned elements, the repair report (failing elements before and after by cause, operators, largest node move, volume change, time of the stage) and the deck's hash. Gated from PR-C1: `untouched` (a run in which the stage changed nothing gives the deck of `repair: "off"` bit for bit) and `never_worse`; `rescue` (FAIL without repair, PASS or WARN with it) is gated since the repair API has operators (PR-C2). Since PR-D7 `never_worse` is graded as worded in decision D4 of the Wave D plan (`mesh0_mesher.repair.report.never_worse`): the failing count never higher, failing plus warned never higher except where the finer re-mesh takes a mesh from FAIL to not FAIL, the verdict never worse; the part's `never_worse_readings` give each reading and the Wave C plan's first wording (`as_first_worded`, false whenever a rescued element becomes a warned one) as a reported column, and `--table <file>` writes the counts of every part meshed both ways as the small table `services/mesher/tests/test_wd7_carried.py` reads. PR-C2 added two rows on the deterministic repaired run: `conformal` (every inner face of the deck used at most twice, the skin closed) and `deck` (`inp_validate` and the pilot's quick CalculiX run). Corpus rows: G03 as imported and I01 (rescue), A06 and C04 (nothing to repair); further files (the impeller, pilot models) on the command line, gated like rescue parts with `--gate-files`. The curve guard's benchmark rows (PR-C3) need no command of their own: the ODRI foot structure is `repair --no-corpus <odri_foot_structure.step>` (24 failing elements without repair, 0 with it; the guard's row is in the report's operators), and the impeller's carried row A6-1 is `bench_wave_a.py imp --defeature`, whose table has a curve guard column since PR-C3. `wrap` (C-WRAP, PR-C4): D05 leaky, F01, I02 (gated), I03 and files on the command line (reported) are meshed once without the wrap (the job fails and offers it) and `--runs` times with `wrap: true` at default settings; per run the verdict, the wrap report (volume delta, largest distance, seconds) and, from the deck with the audit's code, a closed skin, the volume, `inp_validate` and the quick CalculiX run; writes `bench_wave_c_wrap.json`. `hex` runs the rows carried from Wave B (B03, G03 and B04 after their recipes) with `bench_wave_b.py`'s B-HEX protocol, and with `--krc <krc_actuator.step>` the krc row (PR-C7): the assembly in hex at the Wave A sizes (min 0.15, max 5.81, extend off), `--krc-runs` normal and as many deterministic runs, gated on every run ending with every body meshed, set aside because its surface mesh crosses itself, or named as left without a mesh (never a crash); `--krc-control` adds the tetrahedral control (deterministic, `repair: "off"`: 1,488,501 C3D10 expected, the count of Wave A and B, measured before the repair loop existed), `--only ""` skips the corpus rows; the jobs run under the product's own time limit (30 minutes and 4 s per distinct body of an instanced job, at most 2 hours) unless `MESH0_JOB_TIMEOUT_S` is set; writes `bench_wave_c_krc.json`. `stress` (PR-C7): `--impeller <step>` runs `--jobs` (10) impeller recipe jobs `--at-once` (2) at a time, gate 10 of 10 end with a mesh; `--jaw <step>` meshes the SO-ARM moving jaw `--jaw-runs` times, gate: a mesh or a named reason, never a bare signal; writes `bench_wave_c_stress.json`. `repair` writes `bench_wave_c_repair.json` |
| `bench_wave_d.py` | Wave D benchmarks, through the job manager like `bench_wave_b.py` (whose helpers it uses). `mid` (D-MID; PR-D1, PR-D2): J01 to J05 are imported 6 times, every body is set to "Shell" (the one user step), and the topology report and the recipe's `midsurface` step are graded against `truth.midsurface` of the manifest: one stitched shell, free edges, faces, thickness per face, area, walls, faces without a partner, mass delta, the same digest in every run; H03, A05 and A06 must be refused by the name of the reason with nothing built. Files on the command line (the pilot ducts) are reported per sheet body. J04 and J05 (PR-D2, general junctions) are graded the same way against one row per wall thickness, and J04's tapered face against the closed form of its thickness at every vertex. The duct files end with a line of totals (sheet bodies, shells by method, refusals by reason); writes `bench_wave_d_mid.json`. `shell` (D-SHELL; PR-D3): per part J01, J02, J03 one load case with named probes and gauge points (`SHELL_CASES`: the face held, the face loaded, read through the named selections "fixed" and "load", which the shell job carries to the mid-surface). The solid reference is a swept C3D20R mesh at two sizes and counts only when the two agree within 0.5 % at every probe and gauge (decision D1); the body is then set to "Shell" and meshed 5 times plus once deterministic (a second deterministic job must give the same deck). Rows: accuracy (every probe and gauge within 2 % of the reference; a finer shell mesh is solved once and reported beside it), mesh (at least 90 % quadrilaterals, none inverted, verdict PASS or WARN), deck (`inp_validate` with the shell checks), oracle (a plain strip 100 x 20 x 2 as an S8R cantilever within 1.5 % of beam theory; B01, which has a slot and a hole, is reported), and with `--control` an open box at two wall thicknesses, which shows how the difference to the solid scales with wall / span. `--write-reference <file>` writes the references the tests read (`services/mesher/tests/fixtures/wd3_shell_references.json`). thickness (PR-D2): J04 as a shell, one default and one deterministic run: a plain section per constant wall with the manifest's thickness and area, every node of the tapered face on its `*NODAL THICKNESS` card within 1e-6 of the closed form, and the plate as a cantilever held at either end within 2 % of the beam integral of its own outline (held at the end of the taper CalculiX 2.21 prints a wrong total reaction, which that case does not read). The row of PR-D4 (shell to solid, J06) is listed as not built; about 25 min on 4 vCPU; writes `bench_wave_d_shell.json`. `conn` (D-CONN) runs `bench_fasteners.py` (recognition rows, PR-D5) and then `bench_connections.py` (deck rows, PR-D6), each with the arguments it knows; both below |
| `bench_fasteners.py` | Fastener recognition (Wave D PR-D5; gate D-CONN, recognition rows). Corpus rows through a geometry job: J07 (9 of 9 joints with every part, axis, shank radius and grip length of `truth.fasteners`, no other group) and G01 (12 of 12 bolts are candidates by name and shape). The three pilot assemblies (`so101_assembly`, `odri_biped_6dof` gated, `krc_actuator` reported) each through a geometry job with default settings, graded against the committed name list `fastener_names.json` (which product names are screws, nuts, washers, inserts, standoffs, pins; written by reading every distinct name of each file): recall = bodies named as screws that are in a pre-selected group (at least 95 %), false = pre-selected groups holding a body that is not a fastener by name (at most 5 %); joints and screws that sit in one body and hold nothing are counted apart; a second pass by the kernel with every name blanked (shape and context alone). `--no-pilot` runs the corpus rows only, `--gate` sets the exit code; writes `bench_fasteners.json` and `BENCH_FASTENERS.md` |
| `bench_connections.py` | Connection manager (Wave D PR-D6; gate D-CONN, deck rows), through the job manager like `bench_wave_b.py`. The one user step is the page's "Idealise selected" (every pre-selected group, no preload given). `J07 deck`: 9 beam bolts, 18 couplings, 9 pre-tension nodes, the 34 fastener bodies left out by name, `inp_validate` with its connection rows, the recipe step. `J07 fused`: CalculiX on that deck (shared nodes), preload step then locked step, every bolt within 1 %. `J07 contact` (decision D2's "runs cleanly"): each flange with its washers in a body group of its own, contact chosen for the pair; preload and locked step, every bolt within 1 %, the contact pair carries the sum within 1 %, no singular matrix; then the same with 20 kN along the axis and 5 kN across on the hub. `J07 moved bolt`: a revised file made from J07 by the kernel (one bolt with its washers, nut and holes 10 degrees further round), replaced in the same project: every accepted bolt attached again, 9 beam bolts. `C01 contact`: contact with friction solves. The three pilot assemblies are reported (beam bolts, fasteners only left out, not idealised by reason, verdicts), never gated. `--no-pilot`, `--no-solve` (deck rows only, about a minute), `--only j07,c01,<model>`, `--gate`; writes `bench_connections.json` and `BENCH_CONNECTIONS.md` |
| `test_pilot.py` | offline unit tests (`python3 -m pytest -q tests/agentic/pilot/test_pilot.py`) |

The smoke tests of `tests/agentic/suites/ui/pilot_smoke.test.ts` (`pilot/smoke server/ C04 B04`: the whole chain with the
browser on two corpus files in about a minute; `pilot/batch server/ A01 C04 benchmark and resume`: the batch mode, the
benchmark files, both solver paths and a resume) are part of the PR gate's `ui --grep "server/"` step.

## Usage

```bash
tests/agentic/setup_env.sh                                       # once: gmsh, ccx, node modules, Chromium check
python3 -I tests/agentic/pilot/fetch_mit_corpus.py               # the first pilot's 8: pilot-models/mit-corpus/ + SOURCES.md
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus # -> pilot-models/results/PILOT_REPORT.md (browser, screenshots)
python3 tests/agentic/pilot/run_pilot.py --suite                 # the 62-model suite in batch mode -> PILOT_BENCHMARK.md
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
| `--report-only` | | rebuild `PILOT_REPORT.md` (and for a batch run the benchmark) from `<out>/pilot_results.json` |
| `--batch` | off | no browser, no screenshots, default mesh only: one `batch_session.py` process per model |
| `--resume` | off (on with `--suite`) | take over the finished rows of an earlier run into the same `--out` (`<out>/rows/<id>.json`): same file by sha256, same commit, same options. A model whose run was killed has no finished row and runs again |
| `--suite` | | the benchmark of the pilot suite: fetch what is missing, then `--batch --resume` on `pilot-models/pilot-corpus`, results in `pilot-models/results/suite`, compared with `docs/qa-audit/raw/pilot_baseline.json` |
| `--set KEY=VALUE` | | batch mode: one mesh setting of the default job (JSON value, dotted key for a nested object), for example `--set global_settings.repair=off` (the mesh settings live under `global_settings`; a key without that prefix changes nothing) |
| `--baseline FILE` | the committed baseline with `--suite` | a `pilot_benchmark.json` to compare with: the "rescued" and "lost" lists |
| `--gate` | off | batch mode: exit 1 when gate C-PILOT does not pass |
| `--ccx-iterative-above N` | not set | puts every deck under the node rule: above N nodes the quick check takes CalculiX's iterative solver first. Not set: the rule below (decks of tetrahedra by estimated memory, other decks above 150 000 nodes) |

## The pilot suite and its benchmark (Wave C, PR-C5)

```bash
python3 tests/agentic/pilot/run_pilot.py --suite      # fetch + run + PILOT_BENCHMARK.md; about 2 hours on 4 vCPU, resumable
python3 tests/agentic/pilot/run_pilot.py --suite --out <dir> --set global_settings.repair=off --baseline docs/qa-audit/raw/pilot_baseline.json
python3 tests/agentic/pilot/report.py bench <dir>/pilot_results.json --baseline docs/qa-audit/raw/pilot_baseline.json
```

The suite is 62 open-licensed models, fixed by the written rule of `docs/qa-audit/PILOT_SUITE.md` before any repair
code ran on it: a model is left out only for licence, vendor origin, size or a cap per source, never for failing. The
benchmark counts, over all models and per category: import %, PASS / WARN / FAIL %, models without a mesh, decks that
pass `inp_validate`, decks that CalculiX solves, and "solvable" (all of it: the first row of gate C-PILOT, at least
90 %; the second is at most 5 % of the models with verdict FAIL). A wrapped model counts only under 1 % volume delta.
`pilot_benchmark.json` is the trend record; the nightly workflow runs the benchmark and keeps it as an artifact.
`docs/qa-audit/raw/pilot_baseline.json` is the benchmark of the suite on `main` before the repair loop, the wrap and
the crash containment of Wave C: every later run names the models it rescued against it.

The quick CalculiX check chooses its solver by element type and estimated memory (decision D5 a of the Wave D plan,
PR-D7). A deck of tetrahedra only takes the direct solver first while `direct_memory_gb` estimates it under 12 GB and
`ITERATIVE CHOLESKY` first otherwise. The estimate uses the nodes and how solid the part is (tetrahedra per skin
triangle): at about 150,000 nodes a thin-walled part took 3.2 GB and a solid pulley 11.4 GB; on the 13 decks it was
fitted to (65,866 to 275,400 nodes) it is 0.93 to 1.32 times the measured peak. Any other deck keeps the node rule of
Wave C's decision D4 (b): the direct solver up to 150,000 nodes, the iterative one above. When the first solver gives
no answer (the time limit, or the equation solver dying without a CalculiX `*ERROR`), the other solver gets one run.
A direct run on a deck of tetrahedra, and a direct run as the second try, is held to 12 GB. The row names the solver
that answered, the rule that chose the first one (`solver_rule`) and every attempt. The iterative solver does not stop
at a singular matrix, so with it a displacement over ten model diagonals is a finding. By size alone (Wave C) the
iterative solver ran first above 150,000 nodes and answered 0 of 10 such decks of tetrahedra in 300 s; the direct
solver answers them in 51 to 249 s.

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

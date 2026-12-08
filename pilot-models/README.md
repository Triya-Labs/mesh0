# pilot-models/: local drop folder for real-world STEP pilots

Everything in this folder except this README is gitignored. CAD files, meshes, decks, screenshots and reports
**never get committed**, whether they come from the public MIT corpus or from your own (private or proprietary)
models.

```
pilot-models/
  README.md          tracked (this file)
  mit-corpus/        the first pilot's 8 models + SOURCES.md   (fetch_mit_corpus.py)
  pilot-corpus/      the pilot suite: 62 models + SOURCES.md + suite.json   (fetch_pilot_corpus.py)
  private/           your own STEP files                    (copy them in by hand)
  results/           PILOT_REPORT.md, pilot_results.json, screenshots/, decks/   (run_pilot.py)
```

## One-time setup

```bash
tests/agentic/setup_env.sh     # gmsh, CalculiX (ccx), mesher requirements, web node_modules (Chromium for screenshots)
```

## Public MIT corpus

```bash
python3 -I tests/agentic/pilot/fetch_mit_corpus.py --dry-run   # check the licences only
python3 -I tests/agentic/pilot/fetch_mit_corpus.py             # download 8 files (~40 MB) + SOURCES.md
```

Eight STEP files from five repos at pinned commits, each with a verified MIT (or MIT OR Apache-2.0) LICENSE and a
pinned sha256. `mit-corpus/SOURCES.md` lists repo, path, commit, licence, size and hash for every file. Any check
that fails skips that file; the fetcher never substitutes another source.

## The pilot suite (62 models)

```bash
python3 -I tests/agentic/pilot/fetch_pilot_corpus.py --dry-run   # licences and rules only
python3 -I tests/agentic/pilot/fetch_pilot_corpus.py             # 62 files (~110 MB) + SOURCES.md + suite.json
python3 tests/agentic/pilot/run_pilot.py --suite                 # fetch what is missing, run in batch mode, PILOT_BENCHMARK.md
```

Sixty-two STEP files from eight repositories (MIT, Apache-2.0, BSD-3-Clause, and CC-BY 3.0 for the FreeCAD library's
sheet metal, pressure components, castings and fans), fixed by the rule in `docs/qa-audit/PILOT_SUITE.md`.
`pilot-corpus/SOURCES.md` carries the attribution the CC-BY licence asks for. The files are never committed.

## Your own STEP files

```bash
mkdir -p pilot-models/private && cp ~/cad/*.step pilot-models/private/
python3 tests/agentic/pilot/run_pilot.py pilot-models/private --out pilot-models/results/private
```

The run is fully local: a throwaway FastAPI mesher and a headless Chromium on 127.0.0.1, nothing is uploaded
anywhere. Results land under `pilot-models/results/`, which is ignored too.

## Running the pilot

```bash
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus                       # default C3D10, fineness 0.5
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus --only knight,gt2_pulley_20t
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus --try-hex --try-shell --try-inflation
```

Per model: import and healing metrics, a default mesh with quality verdict and worst metrics, optional stress modes,
`inp_validate` and a `ccx` check of the exported deck, and UI screenshots (`<model>_01_input.png`,
`<model>_02_output.png`, sometimes `<model>_03_quality_or_contact.png`). Read
`pilot-models/results/PILOT_REPORT.md`. See `tests/agentic/pilot/README.md` for every option.

Check that nothing here is tracked:

```bash
git status --porcelain --ignored pilot-models   # only "!! pilot-models/<subdir>/" lines; README is tracked
```

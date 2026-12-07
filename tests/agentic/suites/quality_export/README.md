# Lane 2C: quality, failure diagnostics and export

Part of the mesh0 QA audit (`docs/qa-audit/EXECUTION_PLAN.md` §5, contract in `tests/agentic/README.md`). Every test
runs in both modes (server: FastAPI + native gmsh; pwa: in-browser gmsh-wasm on Vite dev) through the harness drivers,
and writes rows to `docs/qa-audit/raw/quality_export.json`. No production code is edited or imported, except the app's
pure `lib/meshStatus.ts` rule, which the stale test calls read-only.

```
tests/agentic/run.sh quality_export                                   # everything (about 25 min on 4 vCPU)
tests/agentic/run.sh quality_export --grep 'sweep/C04/'               # one geometry, both modes
MESH0_QA_MODES=server tests/agentic/run.sh quality_export --grep 'failure/F01'
apps/web/node_modules/.bin/tsc -p tests/agentic/suites/quality_export # type-check
```

| File | Features (row `feature`) | What is graded |
| --- | --- | --- |
| `sweep.test.ts` | `export.inp`, `quality.verdict`, `quality.dof`, `quality.stats`, `export.msh`, `export.hex_default`, `export.quality_sets` | Every meshable corpus geometry (all formats of D01 / D05, E-tier v1, D04 as a shell) at default settings: full `inp_validate` (with the manifest volume), gate verdict recomputed from the deck's elements by the oracle's gate table plus free / coincident nodes outside tie surfaces, dof = 3 × deck nodes, and `metric_stats.py`. A06 / A01 hex meshes for each `hex_formulation` × order: on the server these are swept hexahedra (`hex_method: auto`, all hexahedra asked for), and every row has a `_legacy` copy with `hex_method: subdivision` (server only). B03 / F04 QUALITY_FAIL / QUALITY_WARN sets. |
| `stale.test.ts` | `ui.stale` | A01: hash recorded, settings change / revert / display-only change, re-heal, remesh. E01: Replace v1 → v2 then remesh. |
| `failure.test.ts` | `mesh.failure_diagnosis`, `mesh.failure_retry` | F01 fails cleanly with diagnostics naming the bottom face or a face piercing it (checked by geometry); each retry of the Diagnostics card replayed through the API. F02 / F04 / B04 must mesh; B04's defeature and heal retries must not break it. |
| `tie_solver.test.ts` | `groups.share_topology`, `groups.tie`, `export.tie`, `solver.ccx`, `quality.verdict` | C04 without groups (conformal) and with {base} / {blocks} (two `*TIE`, ccx load transfer); E02 groups across Replace; the housing sample with a lid group as a control; A06 cantilever in ccx for C3D10, C3D20R, C3D8I, C3D8: the hex rows are swept on the server (C3D20R within 1.5 %), with `_legacy` copies on subdivision hexes. |
| `perf.test.ts` | `perf.budget`, `perf.scaling` | F03 at fineness 0.2 / 0.5 / 0.8 and F04 at 0.5 / 0.8 within the manifest budgets; element counts, timings, PWA JS heap. |

`metric_stats.py` recomputes the nine quality metrics the app reports (element quality, SICN, gamma, edge ratio,
skewness, Jacobian ratio, min / max angle, tet shape factor) from the `.msh` export with gmsh as a calculator, and
compares min / max / mean / std / tail (p99.9 or p0.1), histogram bins and the below-threshold count with the summary.
When the `.msh` cannot be read (the PWA writes a 32-bit binary MSH, see the `export.msh` row) it falls back to the
`.inp` deck and widens the absolute tolerance to 1e-6 (the deck's printed coordinate precision).

Scratch decks, meshes and ccx work directories go to `$TMPDIR/mesh0-qa-2c` (`MESH0_QA_2C_SCRATCH`), not to the repo.
Infra errors are retried once per test (the driver is restarted); a pass on the retry is recorded as `flaky`.

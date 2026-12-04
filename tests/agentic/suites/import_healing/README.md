# Lane 2A: import and healing

Grades geometry import, healing, units and plane splits in both modes (server = FastAPI + native gmsh, pwa = gmsh-wasm
in Chromium) against `tests/corpus/manifest.json`. Results: `docs/qa-audit/raw/import_healing.json` (contract in
`tests/agentic/README.md`); failure evidence (PWA screenshot + page/worker events) in `docs/qa-audit/evidence/import_healing/`.

```bash
tests/agentic/run.sh import_healing                    # everything, both modes (about 10 min)
tests/agentic/run.sh import_healing --grep "D02"       # one geometry, both modes
MESH0_QA_MODES=server tests/agentic/run.sh import_healing
apps/web/node_modules/.bin/tsc -p tests/agentic/suites/import_healing   # type-check
```

Every row's `command` reruns the node test that wrote it.

| File | Features (row `feature`) | Geometries |
| --- | --- | --- |
| `import_topology.test.ts` | `import.step/iges/brep/stl` (IGES/BREP: parity with the STEP import), `topology`, `inertia`, `mass` (API volume × density), `units.scale` (declared unit), `small_features` (counts, each manifest item by kind/value/`at`, threshold), `interfaces` (contacts, overlaps, gaps, gaps that must not be reported, shared faces), `measure` (every manifest measurement through the measure API) | every corpus file except F05 and the leaky STL |
| `healing_units.test.ts` | `healing.visible` (each toggle re-applied by reprocess, echoed in `healing_applied`), `conformal` (shared faces, conformal off, body groups), `units.scale` (source_unit / scale_factor / target_unit overrides, E03 inch twin), `interfaces` (gap_tolerance) | D04, D01 IGES, B03, B04, C01, C04, D02, D03, A01, E03, C03 |
| `split_replay.test.ts` | `split.plane` (keep both / positive / negative, oblique), `split.replay` (after re-heal, unit change, replace v1 → v2 with the mapping report) | A01, A06, D02, E01–E03 |
| `corrupt.test.ts` | `import.errors` (clean rejection, no crash, backend still works after), `import.stl` leaky, `import.step_names` and `import.ns_tags` on D06 (server), known gaps (`healing.brepcheck`, Milestone 4; CAD names on the frozen PWA) | F05 (4 files), D05 leaky, D06 |
| `common.ts` | drivers per mode (PWA holds the browser lock), rows, oracle plumbing, `refOf` (locator → EntityRef with the app's fingerprint) | |

Rules followed: oracles grade (geometry, locate), the suite only reshapes their checks into rows; a product disagreement
is a `fail` row with expected / actual; a geometry that cannot import gets `fail` rows with `blocked_by` for the
features it blocks; expectations not in the manifest are analytic and say so in the row's `notes`.

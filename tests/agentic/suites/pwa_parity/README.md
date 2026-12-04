# Lane 2E: PWA offline and Server vs PWA parity

Owns `tests/agentic/suites/pwa_parity/`, `docs/qa-audit/raw/pwa_parity.json`, `docs/qa-audit/evidence/pwa_parity/`.
Run: `tests/agentic/run.sh pwa_parity` (about 45 min), or one part with `--grep` (test names below).
Type-check: `apps/web/node_modules/.bin/tsc -p tests/agentic/suites/pwa_parity`.

| File | Test names | Rows |
| --- | --- | --- |
| `parity.test.ts` | `parity <case>` | `scenario/<case>/server`, `scenario/<case>/pwa` (one PARITY_MATRIX row each), `parity/<case>/pwa` (the `oracles/parity` diff) |
| `offline.test.ts` | `offline service worker`, `offline <case>`, `offline reload …` | `offline/service-worker/pwa-offline`, `offline/<case>/pwa-preview-online`, `offline/<case>/pwa-offline`, `offline/reload/pwa-offline` |
| `perf.test.ts` | `perf F03`, `perf F04`, `perf largest within budget` | `perf/<G>/<rung>/<mode>`, `perf/largest/<mode>` |
| `remap.test.ts` | `remap E01` … `remap E04` | `remap/<E>/<mode>`, `remap-parity/<E>/pwa` |
| `determinism.test.ts` | `determinism B05`, `determinism C02`, `determinism D01-step`, `determinism F03` | `determinism/<case>/server` (three deterministic server runs: same counts and verdict) |

A *case* is one file of the corpus: `A02`, or `A01-step` / `A01-brep`, `D01-iges`, `D05-stl_leaky`, `F05-zero_byte`,
`E01-v1` … for geometries with several files.

**Scenario** (`common.ts` `runScenario`, identical for every driver): create project → import under the mode's budget
→ topology → default settings → mesh under budget → export `.inp`. Each step records its own status, so a failure in
one mode is compared with the other mode step by step. Sampled every 250 ms: page JS heap (CDP, PWA only) and RSS of
the Chromium renderer (page + gmsh-wasm workers) or of the Python service (uvicorn + mesher subprocesses).

**Grading.** A scenario row passes when the mode does what the manifest expects (imports and meshes; or, for F05,
D04, F01 and the leaky STL, fails cleanly with a message), within budget and without page crash, worker error or
crash signature (`segfault`, exit 139, wasm `unreachable`, OOM). Parity rows use `oracles/parity` with the plan's
tolerances (topology exact, volumes and area 1e-6, elements and DOF ±10 %, element types and verdict exact, deck
element types / sets / surfaces / ties). Offline rows compare against an online run of the **same preview build**
with zero element tolerance, and fail if any request fails while offline (an asset missing from the SW cache).
Perf rungs refine F03 / F04 (manual max/min = suggested × 0.7 … 0.1) until a rung fails or times out.
The remap test resolves `E0x.settings.json` with `harness/locate.ts` and the app's own `fingerprintOf`, applies the
split, re-heals with the body groups, replaces with v2 and meshes; only server vs PWA agreement is graded (2B grades
the statuses against `truth.remap`).

Scratch (decks, topology dumps) goes to `.out/` (gitignored). Failure evidence (screenshot + console/events) goes to
`docs/qa-audit/evidence/pwa_parity/`.

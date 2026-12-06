# Audit harness (lane 1C)

TypeScript on `node --test` (Node 22 runs the `.ts` files directly). Contract: `../README.md`. Import from
`./index.ts` in suites:

```ts
import { serverDriver, pwaDriver, withDrivers, budgetFor, laneResults, runRow, runOracle, locate, loadManifest, corpusFile } from '../../harness/index.ts'

await withDrivers(['server', 'pwa'], async (drivers) => {
  for (const d of drivers) {
    const p = await d.createProject('A02')
    const geo = await d.importGeometry(p.id, corpusFile(entry('A02')), budgetFor(d.mode, entry('A02')))
    // geo.status: 'succeeded' | 'failed' | 'cancelled' | 'timeout'
  }
})
```

| File | What |
| --- | --- |
| `servers.ts` | `startApi()` (uvicorn, free port, temp `MESH0_DATA_DIR`, per-part cap at its 1,000,000 ceiling unless `MESH0_MAX_TETS_PER_PART` is set or `MESH0_QA_PRODUCT_CAP=1`: `auditPartCap()`; the value is recorded in the raw file's `env`), `startViteDev({ backend: 'local' \| 'server', apiUrl })`, `ensurePwaBuild()` + `startPreview()`, `withTargets()`. Children run in their own process group and are killed on stop, exit, SIGINT and SIGTERM. Logs: `.cache/logs/`. |
| `build_pwa.ts` | Builds the PWA into `.cache/dist-pwa` with `apps/web/vite.config.ts` unchanged plus one inline module that sets `window.__mesh0QA = { api }`, so the offline driver can call the built app's api. `apps/web/dist` is never touched. Rebuilt when an input is newer. |
| `drivers.ts` | `Driver` (README contract plus `tessellation`, `job`, `cancelJob`, `importGeometry`, `meshAndWait`, `target`, `page`, `watcher`). `serverDriver()` mirrors `remoteApi` over HTTP; `pwaDriver()` runs Chromium on Vite dev and calls the page's own `api` (localApi); `pwaDriver({ offline: true })` uses the preview build, waits for the service worker to control the page, cuts the network and reloads. `exportText` in the PWA runs the app's `download()` and captures the Blob. |
| `browser.ts` | `launchBrowser()`, `newContext()` (init script reporting WebGL context loss and Worker errors), `watchPage()`, `goOffline()`, `captureFailure()` (screenshot + events/console JSON), `sampleHeap()`, `withBrowserLock()` (`tests/agentic/.locks/browser.lock`). |
| `locks.ts` | O_EXCL pid locks (a dead owner's lock is taken over) and counting slots; server drivers hold one of 2 `server-job` slots per running job. |
| `budget.ts` | 30 s server / 60 s browser, manifest `budget_s` override, `MESH0_QA_BUDGET_SCALE`, `withDeadline()`. `waitJob` cancels on budget and returns `status: 'timeout'` with `status_after_cancel`. |
| `oracle.ts` | `runOracle(name, input)`: `python3 -m tests.agentic.oracles.<name>`, JSON in/out; crash, bad output or timeout → `status: 'error'`. |
| `results.ts` | `laneResults(lane)` writes `docs/qa-audit/raw/<lane>.json` (merged by row id, atomic); `runRow()` maps throws to `error`/`timeout` and retries an error once (`flaky` on a pass). |
| `locate.ts` | Locator → tag on the tessellation (rule in the file header). Twin of `oracles/locate.py`. |
| `corpus.ts` | `loadManifest()`, `entry()`, `entries()`, `corpusFile()` (sha256-checked), `sampleFile()`. |

Tests: `unit.test.ts` (no servers) and `smoke.test.ts` (Gate 1: both drivers on `bracket.step`, offline preview,
Vite dev in server mode, budget timeout, teardown). Run `tests/agentic/run.sh harness` (about 35 s). Type-check:
`apps/web/node_modules/.bin/tsc -p tests/agentic/harness`.

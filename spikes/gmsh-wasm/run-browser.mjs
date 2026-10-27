// Drives headless Chromium: replays the native traces in a Web Worker, then repeats the bracket mesh
// with the network switched off (served by the service worker only).
// node run-browser.mjs [trace[:threads] ...]   (OUT=out/other.json to change the report path)
import { createRequire } from 'node:module'
import { writeFileSync } from 'node:fs'
import { serve } from './serve.mjs'

const { chromium } = createRequire(import.meta.url)('playwright')
const server = await serve(8123)
const browser = await chromium.launch()
const context = await browser.newContext()
const page = await context.newPage()
page.on('console', (m) => m.type() === 'error' && console.error('[page]', m.text()))
const URL = 'http://127.0.0.1:8123/spikes/gmsh-wasm/browser/index.html'

const runs = process.argv.slice(2).length ? process.argv.slice(2) : ['native-geometry', 'native-mesh:1', 'native-mesh:4', 'native-flange-1mm:1', 'native-flange-1mm:4']
const results = {}

await page.goto(URL)
results.serviceWorker = await page.evaluate(() => window.swReady)
await page.reload() // now controlled by the service worker
for (const r of runs) {
  const [trace, threads] = r.split(':')
  const res = await page.evaluate(([t, n]) => window.runTrace(t, n ? Number(n) : null), [trace, threads])
  if (res.error) throw new Error(`${r}: ${res.error}`)
  results[r] = res.report
  const g = res.report.byFn.find((x) => x.fn === 'model.mesh.generate')
  console.error(`${r}: ${JSON.stringify(res.report.tally)} generate wasm ${g?.wasm.toFixed(2)}s / native ${g?.native.toFixed(2)}s, job ${res.report.jobWallSeconds.toFixed(2)}s, heap ${res.report.peakHeapMB} MB, isolated=${res.report.crossOriginIsolated}`)
}

// offline: the whole pipeline must run from the service-worker cache
await context.setOffline(true)
await page.reload()
const off = await page.evaluate(() => window.runTrace('native-mesh', 1))
results.offline = off.error ? { error: off.error } : { tally: off.report.tally, wasmSummary: off.report.wasmSummary, jobWallSeconds: off.report.jobWallSeconds }
console.error(`offline: ${off.error ?? JSON.stringify(off.report.tally)}`)

writeFileSync(new globalThis.URL(process.env.OUT ?? 'out/wasm-browser.json', import.meta.url), JSON.stringify(results, null, 1))
await browser.close()
server.close()

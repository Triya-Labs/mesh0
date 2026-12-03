/** Chromium for the audit: launcher, page watchers (console errors, page errors, crashes, WebGL context loss, worker
 * errors), offline toggle once the service worker controls the page, failure evidence and heap sampling. Also the
 * cross-process browser lock that serialises browser lanes. */
import { mkdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import type { Browser, BrowserContext, Page } from 'playwright'
import { acquire } from './locks.ts'
import { LOCKS, playwright } from './paths.ts'

export interface WatchEvent { kind: 'console' | 'pageerror' | 'crash' | 'webgl-context-lost' | 'worker-error' | 'requestfailed'; text: string; at: number }

export interface Watcher {
  events: WatchEvent[]
  /** events that mean the page is broken: page errors, crashes, WebGL loss, worker errors, console errors */
  errors(): WatchEvent[]
  /** console lines of every level, newest last */
  console: string[]
  clear(): void
}

/** Chromium with the flags the app needs headless (SharedArrayBuffer via COOP/COEP works without flags). */
export async function launchBrowser(opts: { headless?: boolean } = {}): Promise<Browser> {
  const exe = process.env.MESH0_QA_CHROMIUM
  return playwright().chromium.launch({ headless: opts.headless ?? true, ...(exe ? { executablePath: exe } : {}), args: ['--enable-unsafe-swiftshader', '--use-angle=swiftshader'] })
}

export async function newContext(browser: Browser): Promise<BrowserContext> {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, acceptDownloads: true })
  await ctx.addInitScript(INIT_SCRIPT)
  return ctx
}

/** Runs in every page before its scripts: report WebGL context loss and Worker error/messageerror events through a
 * console line the watcher recognises. */
const INIT_SCRIPT = `(() => {
  const tag = '[mesh0-qa]'
  const getContext = HTMLCanvasElement.prototype.getContext
  HTMLCanvasElement.prototype.getContext = function (type, ...rest) {
    if (/webgl/.test(String(type)) && !this.__qaWatched) {
      this.__qaWatched = true
      this.addEventListener('webglcontextlost', () => console.error(tag + ' webgl-context-lost'))
    }
    return getContext.call(this, type, ...rest)
  }
  if (typeof Worker === 'function') {
    const W = Worker
    globalThis.Worker = class extends W {
      constructor(url, opts) {
        super(url, opts)
        this.addEventListener('error', (e) => console.error(tag + ' worker-error ' + String(url) + ': ' + (e.message || 'error')))
        this.addEventListener('messageerror', () => console.error(tag + ' worker-error ' + String(url) + ': messageerror'))
      }
    }
  }
})()`

/** Collect everything a page reports. Console errors from known-noisy sources can be filtered with `ignore`. */
export function watchPage(page: Page, opts: { ignore?: RegExp[] } = {}): Watcher {
  const events: WatchEvent[] = []
  const consoleLines: string[] = []
  const push = (kind: WatchEvent['kind'], text: string) => events.push({ kind, text, at: Date.now() })
  page.on('console', (m) => {
    const text = m.text()
    consoleLines.push(`[${m.type()}] ${text}`)
    if (consoleLines.length > 5000) consoleLines.splice(0, 1000)
    if (text.startsWith('[mesh0-qa] webgl-context-lost')) push('webgl-context-lost', text)
    else if (text.startsWith('[mesh0-qa] worker-error')) push('worker-error', text)
    else if (m.type() === 'error') push('console', text)
  })
  page.on('pageerror', (e) => push('pageerror', `${e.name}: ${e.message}`))
  page.on('crash', () => push('crash', 'page crashed (renderer process gone, often OOM)'))
  page.on('worker', (w) => w.on('close', () => { /* normal: job workers exit when done */ }))
  page.on('requestfailed', (r) => { if (!/\/api\/jobs\/.*\/events/.test(r.url())) push('requestfailed', `${r.failure()?.errorText ?? 'failed'} ${r.url()}`) })
  const ignored = (e: WatchEvent) => (opts.ignore ?? []).some((re) => re.test(e.text))
  return {
    events,
    console: consoleLines,
    errors: () => events.filter((e) => e.kind !== 'requestfailed' && !ignored(e)),
    clear: () => { events.length = 0; consoleLines.length = 0 },
  }
}

/** Wait until a service worker controls the page (registration ready and the page reloaded under it if needed),
 * then cut the network for the whole context. Returns a function that restores it. */
export async function goOffline(page: Page): Promise<() => Promise<void>> {
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => undefined))
  if (!(await page.evaluate(() => !!navigator.serviceWorker.controller))) {
    await page.reload()
    await page.waitForFunction(() => !!navigator.serviceWorker.controller, undefined, { timeout: 30_000 })
  }
  const ctx = page.context()
  await ctx.setOffline(true)
  return () => ctx.setOffline(false)
}

/** Screenshot + console/events dump for a failed step. Returns the written paths (repo-relative when under ROOT). */
export async function captureFailure(page: Page | null, watcher: Watcher | null, dir: string, name: string, extra: Record<string, unknown> = {}): Promise<string[]> {
  mkdirSync(dir, { recursive: true })
  const out: string[] = []
  const safe = name.replace(/[^\w.-]+/g, '_')
  if (page && !page.isClosed()) {
    const png = join(dir, `${safe}.png`)
    try { await page.screenshot({ path: png, timeout: 10_000 }); out.push(png) } catch { /* page unusable */ }
  }
  const log = join(dir, `${safe}.log.json`)
  writeFileSync(log, JSON.stringify({ name, at: new Date().toISOString(), url: page && !page.isClosed() ? page.url() : null, events: watcher?.events ?? [], console: watcher?.console.slice(-500) ?? [], ...extra }, null, 2))
  out.push(log)
  return out
}

export interface HeapSample { usedJSHeapSize: number; totalJSHeapSize: number; jsHeapSizeLimit: number; at: number }

/** JS heap of the page (Chromium performance.memory; precise via CDP when available). */
export async function sampleHeap(page: Page): Promise<HeapSample> {
  try {
    const cdp = await page.context().newCDPSession(page)
    await cdp.send('Performance.enable')
    const { metrics } = await cdp.send('Performance.getMetrics')
    await cdp.detach()
    const m = Object.fromEntries(metrics.map((x: { name: string; value: number }) => [x.name, x.value]))
    const limit = await page.evaluate(() => (performance as unknown as { memory?: { jsHeapSizeLimit: number } }).memory?.jsHeapSizeLimit ?? 0)
    return { usedJSHeapSize: m.JSHeapUsedSize ?? 0, totalJSHeapSize: m.JSHeapTotalSize ?? 0, jsHeapSizeLimit: limit, at: Date.now() }
  } catch {
    const mem = await page.evaluate(() => (performance as unknown as { memory?: HeapSample }).memory)
    return { usedJSHeapSize: mem?.usedJSHeapSize ?? 0, totalJSHeapSize: mem?.totalJSHeapSize ?? 0, jsHeapSizeLimit: mem?.jsHeapSizeLimit ?? 0, at: Date.now() }
  }
}

// ---- browser lock -----------------------------------------------------------------------------------

export const BROWSER_LOCK = resolve(LOCKS, 'browser.lock')

/** Take tests/agentic/.locks/browser.lock, run fn, release. Re-entrant within one process (nested calls and the
 * tests of one file share it). Browser lanes use it so their timings do not compete with each other. */
let held = 0
let release: (() => void) | null = null
let waiting: Promise<void> | null = null
export async function withBrowserLock<T>(fn: () => Promise<T>, opts: { timeoutMs?: number } = {}): Promise<T> {
  if (held === 0) {
    waiting ??= acquire(BROWSER_LOCK, opts.timeoutMs).then((r) => { release = r })
    await waiting
  }
  held++
  try {
    return await fn()
  } finally {
    if (--held === 0) { release?.(); release = null; waiting = null }
  }
}

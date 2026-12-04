/** Lane 2D helpers: one Chromium page on Vite dev (local engine, or VITE_BACKEND=server against a fresh FastAPI),
 * corpus import through the harness Driver, read-only access to the app's live zustand store
 * (`import('/src/store/workspace.ts')`, one module instance per URL under Vite dev), camera projection for real
 * pointer input on the canvas, and evidence screenshots under docs/qa-audit/evidence/ui/.
 *
 * Store access is read-only for assertions. Where the UI has no stable selector, specs act through roles, titles,
 * aria labels or visible text; the workarounds are listed in MISSING_SELECTORS (reported in raw/ui.json notes). */
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import type { Browser, BrowserContext, Page } from 'playwright'
import {
  EVIDENCE, asTessellation, captureFailure, corpusFile, entry, launchBrowser, laneResults, locate, newContext, pwaFromPage, runRow,
  serverDriver, startApi, startViteDev, watchPage, withBrowserLock,
  type ApiTarget, type CorpusEntry, type Driver, type GeometryTopology, type Locator, type Outcome, type Results, type RowMeta, type Target, type Watcher,
} from '../../harness/index.ts'

export const LANE = 'ui'
export const UI_EVIDENCE = resolve(EVIDENCE, 'ui')
mkdirSync(UI_EVIDENCE, { recursive: true })

let results: Results | null = null
export function uiResults(): Results {
  results ??= laneResults(LANE)
  return results
}

/** Selectors the specs had to improvise because the UI had no data-testid (EXECUTION_PLAN §1.4, P3 testability gap).
 * Empty since PR-22: every element the specs act on carries a data-testid (see README "Stable selectors"). Picking an
 * entity on the canvas stays a projected pointer click by design (a WebGL canvas has no DOM per entity). */
export const MISSING_SELECTORS: Record<string, string> = {}

/** Backend of the ui lane: MESH0_QA_MODES (server by default; `pwa` or `local` opens the frozen in-browser engine). */
export function uiMode(env = process.env.MESH0_QA_MODES): 'local' | 'server' {
  const modes = (env ?? 'server').split(',').map((m) => m.trim().toLowerCase()).filter(Boolean)
  if (!modes.length || modes.includes('server')) return 'server'
  return modes.some((m) => m === 'pwa' || m === 'local') ? 'local' : 'server'
}
export const UI_MODE = uiMode()

/** `[data-testid="…"]` plus optional data-* attribute matches. */
export function tid(id: string, attrs: Record<string, string | number> = {}): string {
  return `[data-testid="${id}"]` + Object.entries(attrs).map(([k, v]) => `[data-${k}="${v}"]`).join('')
}

export interface UiSession {
  mode: 'local' | 'server'
  page: Page
  watcher: Watcher
  driver: Driver
  target: Target
  api?: ApiTarget
  close(): Promise<void>
}

/** Vite dev + Chromium page (+ FastAPI for server mode). The Driver runs the app's own api in the page (local) or
 * talks HTTP to the same FastAPI the page proxies to (server). */
export async function openUi(mode: 'local' | 'server' = UI_MODE, browser?: Browser): Promise<UiSession> {
  let api: ApiTarget | undefined
  let target: Target | undefined
  let ownBrowser: Browser | null = null
  let ctx: BrowserContext | null = null
  try {
    if (mode === 'server') api = await startApi()
    target = await startViteDev(mode === 'server' ? { backend: 'server', apiUrl: api!.url } : { backend: 'local' })
    const b = browser ?? (ownBrowser = await launchBrowser())
    ctx = await newContext(b)
    const page = await ctx.newPage()
    page.setDefaultTimeout(30_000)
    const watcher = watchPage(page, { ignore: [/Download the React DevTools/, /favicon/] })
    await page.goto(target.url + '/', { waitUntil: 'load', timeout: 90_000 })
    const t = target, c = ctx
    const close = async () => {
      await c.close().catch(() => undefined)
      await ownBrowser?.close().catch(() => undefined)
      await t.stop().catch(() => undefined)
      await api?.stop().catch(() => undefined)
    }
    const driver = mode === 'server' ? await serverDriver({ api }) : pwaFromPage(page, watcher, target, { offline: false, close: async () => undefined })
    return { mode, page, watcher, driver, target, api, close }
  } catch (e) {
    await ctx?.close().catch(() => undefined)
    await ownBrowser?.close().catch(() => undefined)
    await target?.stop().catch(() => undefined)
    await api?.stop().catch(() => undefined)
    throw e
  }
}

/** Evaluate `fn(state, module)` against the live store in the page. fn is serialised: no closures. */
export async function store<T>(page: Page, fn: string, arg: unknown = null): Promise<T> {
  return page.evaluate(async ({ fn, arg }) => {
    const src = '/src/store/workspace.ts'
    const m = await import(/* @vite-ignore */ src)
    const f = eval(`(${fn})`) as (s: unknown, m: unknown, a: unknown) => unknown
    const v = await f(m.useWorkspace.getState(), m, arg)
    return v === undefined ? null : JSON.parse(JSON.stringify(v, (_k, x) => (x === Infinity ? 'Infinity' : x === -Infinity ? '-Infinity' : x)))
  }, { fn, arg }) as Promise<T>
}

export interface Loaded { pid: string; entry: CorpusEntry; topo: GeometryTopology; tess: ReturnType<typeof asTessellation>; tag(name: string): number }

/** Create a project, import a corpus geometry through the Driver, open the workspace page and wait until the store
 * holds its topology and tessellation and the camera has settled. */
export async function loadCorpus(s: UiSession, id: string, opts: { format?: string } = {}): Promise<Loaded> {
  const e = entry(id)
  const p = await s.driver.createProject(`ui ${id}`)
  const job = await s.driver.importGeometry(p.id, corpusFile(e, opts.format), 90_000)
  if (job.status !== 'succeeded') throw new ImportFailed(id, `${job.status}: ${job.error ?? ''}`)
  await s.page.goto(`${s.target.url}/p/${p.id}`, { waitUntil: 'load' })
  await waitStore(s.page, `(s) => !!s.topology && !!s.tessellation && !s.geometryLoading`, null, 60_000)
  await waitCanvas(s.page)
  const topo = await s.driver.topology(p.id)
  const tess = asTessellation(await s.driver.tessellation(p.id))
  const locs = (e.locators ?? {}) as Record<string, Locator>
  return {
    pid: p.id, entry: e, topo, tess,
    tag: (name) => {
      const l = locs[name]
      if (!l) throw new Error(`${id} has no locator ${name}`)
      return locate(topo, l, tess).tag
    },
  }
}

export class ImportFailed extends Error {
  geometry: string
  constructor(geometry: string, detail: string) { super(`${geometry} failed to import: ${detail}`); this.name = 'ImportFailed'; this.geometry = geometry }
}

/** Wait for the canvas and a still camera (CameraControls animates with smoothTime 0.18 s). */
export async function waitCanvas(page: Page): Promise<void> {
  await page.locator('canvas').first().waitFor({ state: 'visible' })
  await waitCameraStill(page)
}

export async function camera(page: Page): Promise<{ position: number[]; direction: number[]; ortho: boolean; zoom: number; up: number[] }> {
  return page.evaluate(async () => {
    const src = '/src/components/viewport/viewBridge.ts'
    const { view } = await import(/* @vite-ignore */ src)
    const c = view.camera
    c.updateMatrixWorld()
    const e = c.matrixWorld.elements
    // camera looks down its local -Z
    const d = [-e[8], -e[9], -e[10]]
    const n = Math.hypot(d[0], d[1], d[2])
    return { position: [c.position.x, c.position.y, c.position.z], direction: d.map((x: number) => x / n), ortho: !!c.isOrthographicCamera, zoom: c.zoom, up: [e[4], e[5], e[6]] }
  })
}

export async function waitCameraStill(page: Page, timeoutMs = 10_000): Promise<void> {
  const t0 = Date.now()
  let last = ''
  let still = 0
  while (Date.now() - t0 < timeoutMs) {
    const ok = await page.evaluate(async () => {
      const src = '/src/components/viewport/viewBridge.ts'
      return !!(await import(/* @vite-ignore */ src)).view.camera
    })
    if (ok) {
      const c = await camera(page)
      const k = JSON.stringify([c.position.map((v) => v.toFixed(4)), c.direction.map((v) => v.toFixed(5)), c.zoom.toFixed(4), c.ortho])
      still = k === last ? still + 1 : 0
      last = k
      if (still >= 3) return
    }
    await page.waitForTimeout(120)
  }
}

/** Page pixel coordinates of a world point through the live camera (canvas offset included). */
export async function toScreen(page: Page, xyz: number[]): Promise<{ x: number; y: number }> {
  const r = await page.evaluate(async (p) => {
    const src = '/src/components/viewport/viewBridge.ts'
    const { view } = await import(/* @vite-ignore */ src)
    const c = view.camera
    c.updateMatrixWorld()
    // project without THREE: clip = P * V * p
    const V = c.matrixWorldInverse.elements, P = c.projectionMatrix.elements
    const mul = (m: number[], v: number[]) => [0, 1, 2, 3].map((i) => m[i] * v[0] + m[4 + i] * v[1] + m[8 + i] * v[2] + m[12 + i] * v[3])
    const clip = mul(P, mul(V, [p[0], p[1], p[2], 1]))
    const ndc = [clip[0] / clip[3], clip[1] / clip[3]]
    const canvas = document.querySelector('canvas')!.getBoundingClientRect()
    return { x: canvas.left + ((ndc[0] + 1) / 2) * view.size.width, y: canvas.top + ((1 - ndc[1]) / 2) * view.size.height }
  }, xyz)
  return r
}

/** Turn to a standard view through the views menu next to the view cube (projection too, when given) and wait
 * for the camera. */
export async function setView(page: Page, v: string, ortho?: boolean): Promise<void> {
  const views = page.getByRole('button', { name: 'Views', exact: true })
  if ((await views.getAttribute('aria-expanded')) !== 'true') await views.click()
  if (ortho !== undefined) {
    const cur = (await store<string>(page, `(s) => s.display.projection`)) === 'orthographic'
    if (cur !== ortho) { await page.getByRole('menuitemcheckbox').click(); await page.waitForTimeout(150) }
  }
  await page.locator(`[data-view="${v}"]`).click()
  await page.waitForTimeout(100)
  // On a slow runner the camera can still sit at the old view for the first still-polls, so wait for the target
  // direction first (standard views have a fixed forward and up), then for a still camera.
  const want = VIEW_DIRS[v]
  if (want) {
    const t0 = Date.now()
    while (Date.now() - t0 < 10_000) {
      const c = await camera(page)
      if (c.direction.every((x, i) => Math.abs(x - want.forward[i]) < 2e-3) && c.up.every((x, i) => Math.abs(x - want.up[i]) < 2e-3)) break
      await page.waitForTimeout(100)
    }
  }
  await waitCameraStill(page)
}

/** Camera forward and up of the fixed standard views (the home view is a free iso direction, not listed). */
export const VIEW_DIRS: Record<string, { forward: number[]; up: number[] }> = {
  front: { forward: [0, 1, 0], up: [0, 0, 1] },
  back: { forward: [0, -1, 0], up: [0, 0, 1] },
  right: { forward: [-1, 0, 0], up: [0, 0, 1] },
  left: { forward: [1, 0, 0], up: [0, 0, 1] },
  top: { forward: [0, 0, -1], up: [0, 1, 0] },
  bottom: { forward: [0, 0, 1], up: [0, -1, 0] },
}

/** Show the CAD model (not the mesh) so faces and bodies can be picked: the CAD / Mesh toggle in the toolbar. */
export async function cadDisplay(page: Page): Promise<void> {
  if ((await store<string>(page, `(s) => s.display.mode`)) === 'mesh') await page.getByRole('button', { name: 'CAD', exact: true }).click()
}

export async function shot(page: Page, name: string): Promise<string> {
  const p = resolve(UI_EVIDENCE, `${name}.png`)
  await page.screenshot({ path: p })
  return p
}

/** The command that reruns one row, with the backend it ran on (the row id is the same in both modes). */
export function rowCommand(id: string, mode: 'local' | 'server' = UI_MODE): string {
  return `MESH0_QA_MODES=${mode === 'server' ? 'server' : 'pwa'} tests/agentic/run.sh ui --grep ${JSON.stringify(id)}`
}

/** Run one row with failure evidence (screenshot + console) captured into evidence/ui. */
export function row(s: UiSession | null, meta: Omit<RowMeta, 'mode'> & { mode?: RowMeta['mode'] }, fn: (attempt: number) => Promise<Outcome>) {
  const wrapped = async (attempt: number): Promise<Outcome> => {
    const n0 = PICK_ANOMALIES.length
    const o = await fn(attempt)
    const extra = PICK_ANOMALIES.slice(n0)
    const out: Outcome = { ...o, metrics: { ui_backend: s?.mode ?? UI_MODE, ...o.metrics } }
    return extra.length ? { ...out, notes: [o.notes ?? '', `pick anomalies (hover reported the entity, the click did not select it; retried on another pixel): ${JSON.stringify(extra).slice(0, 1500)}`].filter(Boolean).join('\n') } : out
  }
  return runRow(uiResults(), { mode: 'ui', command: rowCommand(meta.id, s?.mode), ...meta }, wrapped, {
    onError: async (e, attempt) => captureFailure(s?.page ?? null, s?.watcher ?? null, UI_EVIDENCE, `${meta.id}-error-${attempt}`, { error: String((e as Error)?.stack ?? e) }),
  })
}

/** Rows for features a geometry import failure blocks (status fail, blocked_by noted, per the wave-2 brief). */
export function blockedRows(ids: Omit<RowMeta, 'mode'>[], err: Error) {
  return Promise.all(ids.map((m) => runRow(uiResults(), { mode: 'ui', command: rowCommand(m.id), ...m }, async () => ({ status: 'fail', expected: 'geometry imports', actual: err.message, notes: `blocked_by: import of ${m.geometry}` }))))
}

export const setsEqual = (a: number[], b: number[]) => a.length === b.length && [...a].sort((x, y) => x - y).every((v, i) => v === [...b].sort((x, y) => x - y)[i])
export const sorted = (a: number[]) => [...a].sort((x, y) => x - y)

/** Each spec file runs under the cross-lane browser lock. */
export async function withUi<T>(mode: 'local' | 'server', fn: (s: UiSession) => Promise<T>): Promise<T> {
  return withBrowserLock(async () => {
    const s = await openUi(mode)
    try { return await fn(s) } finally { await s.close() }
  })
}

// ---- real pointer picking ---------------------------------------------------------------------------

/** Triangle centroids of a tessellated face, largest triangles first (candidate cursor positions). */
export function faceSamples(L: Loaded, tag: number, max = 40): number[][] {
  const t = L.tess!
  const f = t.meta.faces.find((x) => x.tag === tag)
  if (!f) return []
  const P = t.buffers.positions as Float32Array, I = t.buffers.indices as Uint32Array
  const out: { c: number[]; a: number }[] = []
  for (let k = f.start; k < f.start + f.count; k += 3) {
    const p = [I[k], I[k + 1], I[k + 2]].map((i) => [P[3 * i], P[3 * i + 1], P[3 * i + 2]])
    const u = [0, 1, 2].map((j) => p[1][j] - p[0][j]), v = [0, 1, 2].map((j) => p[2][j] - p[0][j])
    const a = Math.hypot(u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
    out.push({ c: [0, 1, 2].map((j) => (p[0][j] + p[1][j] + p[2][j]) / 3), a })
  }
  out.sort((x, y) => y.a - x.a)
  const step = Math.max(1, Math.floor(out.length / max))
  return out.filter((_, i) => i % step === 0).slice(0, max).map((x) => x.c)
}

async function canvasBox(page: Page) {
  return (await page.locator('canvas').first().boundingBox())!
}

/** Clicks that did not select what the hover reported under the cursor (reported in row notes). */
export const PICK_ANOMALIES: unknown[] = []

/** Hover the cursor over a face (trying standard views and sample points until the app reports that face under the
 * cursor), then click it for real. Returns the view and pixel used. Throws when no view shows the face. */
export async function pickFace(s: UiSession, L: Loaded, tag: number, opts: { additive?: boolean; views?: string[]; dim?: 2 | 3; body?: number } = {}): Promise<{ view: string; x: number; y: number }> {
  const views = opts.views ?? ['home', 'top', 'front', 'right', 'back', 'left', 'bottom']
  const box = await canvasBox(s.page)
  const want = opts.dim === 3 ? { dim: 3, tag: opts.body! } : { dim: 2, tag }
  for (const v of views) {
    await setView(s.page, v)
    for (const p of faceSamples(L, tag)) {
      const q = await toScreen(s.page, p)
      if (q.x < box.x + 40 || q.y < box.y + 80 || q.x > box.x + box.width - 140 || q.y > box.y + box.height - 160) continue // toolbars, gizmo
      await s.page.mouse.move(q.x, q.y)
      const h = await store<{ dim: number; tag: number } | null>(s.page, `(s) => s.hovered`)
      if (h && h.dim === want.dim && h.tag === want.tag) {
        const before = await selected(s.page)
        if (opts.additive) await s.page.keyboard.down('Shift')
        await s.page.mouse.click(q.x, q.y)
        if (opts.additive) await s.page.keyboard.up('Shift')
        await s.page.waitForTimeout(60)
        const after = await selected(s.page)
        if (after.some((e) => e.dim === want.dim && e.tag === want.tag)) return { view: v, x: q.x, y: q.y }
        // hovered but the click did not select it (seen on silhouette pixels): note it, undo any stray additive pick, try the next sample
        PICK_ANOMALIES.push({ want, view: v, x: q.x, y: q.y, hovered: h, before, after })
        const stray = after.filter((e) => !before.some((b) => b.dim === e.dim && b.tag === e.tag))
        if (opts.additive && stray.length) { await s.page.keyboard.down('Shift'); await s.page.mouse.click(q.x, q.y); await s.page.keyboard.up('Shift') }
      }
    }
  }
  throw new Error(`no standard view shows ${want.dim === 3 ? 'body' : 'face'} ${want.tag} under the cursor`)
}

/** Real Shift+drag (or plain drag in box mode) on the canvas between two page points. */
export async function dragBox(page: Page, a: { x: number; y: number }, b: { x: number; y: number }, opts: { shift?: boolean } = {}): Promise<void> {
  if (opts.shift) await page.keyboard.down('Shift')
  await page.mouse.move(a.x, a.y)
  await page.mouse.down()
  for (let i = 1; i <= 8; i++) await page.mouse.move(a.x + ((b.x - a.x) * i) / 8, a.y + ((b.y - a.y) * i) / 8)
  await page.mouse.up()
  if (opts.shift) await page.keyboard.up('Shift')
  await page.waitForTimeout(100)
}

export async function selected(page: Page): Promise<{ dim: number; tag: number }[]> {
  return store(page, `(s) => s.selected`)
}

export async function clearSelection(page: Page): Promise<void> {
  // shortcuts are ignored while an input / select has focus (Workspace.tsx useShortcuts)
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur?.())
  await page.mouse.move(5, 5)
  await page.keyboard.press('Escape')
  await page.waitForTimeout(50)
}

// ---- screenshot pixels (8-bit RGB/RGBA non-interlaced PNG, as Chromium writes them) -----------------

export interface Pixels { width: number; height: number; at(x: number, y: number): [number, number, number] }

export function decodePng(buf: Buffer): Pixels {
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  const { inflateSync } = process.getBuiltinModule('node:zlib') as typeof import('node:zlib')
  let p = 8, width = 0, height = 0, ctype = 0
  const idat: Buffer[] = []
  while (p < buf.length) {
    const len = buf.readUInt32BE(p), type = buf.toString('ascii', p + 4, p + 8)
    const data = buf.subarray(p + 8, p + 8 + len)
    if (type === 'IHDR') { width = data.readUInt32BE(0); height = data.readUInt32BE(4); ctype = data[9]; if (data[8] !== 8 || data[12] !== 0) throw new Error('unsupported PNG') }
    else if (type === 'IDAT') idat.push(data)
    else if (type === 'IEND') break
    p += 12 + len
  }
  const bpp = ctype === 6 ? 4 : ctype === 2 ? 3 : (() => { throw new Error(`PNG colour type ${ctype}`) })()
  const raw = inflateSync(Buffer.concat(idat))
  const stride = width * bpp
  const out = Buffer.alloc(height * stride)
  for (let y = 0; y < height; y++) {
    const f = raw[y * (stride + 1)]
    const src = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1))
    for (let x = 0; x < stride; x++) {
      const a = x >= bpp ? out[y * stride + x - bpp] : 0
      const b = y > 0 ? out[(y - 1) * stride + x] : 0
      const c = x >= bpp && y > 0 ? out[(y - 1) * stride + x - bpp] : 0
      let v = src[x]
      if (f === 1) v += a
      else if (f === 2) v += b
      else if (f === 3) v += (a + b) >> 1
      else if (f === 4) { const pp = a + b - c, pa = Math.abs(pp - a), pb = Math.abs(pp - b), pc = Math.abs(pp - c); v += pa <= pb && pa <= pc ? a : pb <= pc ? b : c }
      out[y * stride + x] = v & 255
    }
  }
  return { width, height, at: (x, y) => { const i = Math.round(y) * stride + Math.round(x) * bpp; return [out[i], out[i + 1], out[i + 2]] } }
}

/** Screenshot to evidence and decoded pixels in one go. */
export async function shotPixels(page: Page, name: string): Promise<{ path: string; px: Pixels }> {
  const path = resolve(UI_EVIDENCE, `${name}.png`)
  const buf = await page.screenshot({ path })
  return { path, px: decodePng(buf) }
}

export const colourDist = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2])

/** *NODE block of a deck: id → xyz. */
export function parseNodes(deck: string): Map<number, number[]> {
  const out = new Map<number, number[]>()
  let on = false
  for (const line of deck.split('\n')) {
    if (line.startsWith('*')) { on = /^\*NODE\b/i.test(line); continue }
    if (!on || !line.trim()) continue
    const p = line.split(',').map((x) => Number(x.trim()))
    out.set(p[0], p.slice(1, 4))
  }
  return out
}

/** Poll fn(state, module, arg) in the page (read-only) until it returns a truthy value; returns that value. */
export async function waitStore<T>(page: Page, fn: string, arg: unknown = null, timeoutMs = 60_000, everyMs = 300): Promise<T> {
  const t0 = Date.now()
  let last: unknown = null
  while (Date.now() - t0 < timeoutMs) {
    try { last = await store<T>(page, fn, arg) } catch (e) { last = String(e) }
    if (last) return last as T
    await page.waitForTimeout(everyMs)
  }
  throw new Error(`waitStore: ${fn.slice(0, 120)} still falsy after ${timeoutMs} ms (last: ${JSON.stringify(last)?.slice(0, 200)})`)
}

/** Expression: no job running or queued. */
export const IDLE = "!Object.values(s.jobs).some((j) => j.status === 'running' || j.status === 'queued')"

/** Wait until a mesh is open and nothing runs. */
export async function waitMeshLoaded(page: Page, timeoutMs = 120_000): Promise<void> {
  await waitStore(page, `(s) => !!s.meshBuffers && ${IDLE}`, null, timeoutMs)
  await waitCameraStill(page)
}

/** Open the dock's Quality tab (its tab button toggles the dock closed when that tab is already showing). */
export async function openQualityTab(page: Page): Promise<void> {
  const st = await store<{ open: boolean; tab: string }>(page, `(s) => ({ open: s.dockOpen, tab: s.dockTab })`)
  if (!(st.open && st.tab === 'quality')) await page.locator(tid('dock-tab-quality')).click()
  await page.locator(tid('quality-metric-card')).first().waitFor()
}

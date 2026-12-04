/** One scenario, two backends. `serverDriver` calls the FastAPI service over HTTP exactly as remoteApi does;
 * `pwaDriver` runs Chromium on the web app and calls the app's own api (localApi: gmsh-wasm workers + IndexedDB)
 * inside the page. Both implement Driver, so suites write each scenario once and parity is a property of the harness. */
import { readFileSync } from 'node:fs'
import { basename } from 'node:path'
import type { Browser, BrowserContext, Page } from 'playwright'
import type { EntityRef, GeometryTopology, HealingSettings, Job, Measurement, MeshSettings, MeshSummary, Project } from '../../../apps/web/src/lib/types.ts'
import { DEFAULT_BUDGET_MS } from './budget.ts'
import { goOffline, launchBrowser, newContext, watchPage, type Watcher } from './browser.ts'
import { acquireSlot, SERVER_JOB_SLOTS, type Release } from './locks.ts'
import { startApi, startPreview, startViteDev, type ApiTarget, type Target } from './servers.ts'

export type Mode = 'server' | 'pwa'
export type { EntityRef, GeometryTopology, HealingSettings, Job, Measurement, MeshSettings, MeshSummary, Project }

/** A job as waitJob returns it: the backend's Job, or status 'timeout' when the budget ran out (the job was cancelled). */
export type DriverJob = Omit<Job, 'status'> & {
  status: Job['status'] | 'timeout'
  /** set on timeout: the budget, and the status the backend reported after the cancel request */
  budget_ms?: number
  status_after_cancel?: Job['status'] | 'unknown'
}

export type ExportFormat = 'inp' | 'msh' | 'vtk' | 'unv' | 'bdf'

export interface Driver {
  mode: Mode
  /** 'pwa-offline' when the PWA driver runs with the network cut */
  label: 'server' | 'pwa' | 'pwa-offline'
  createProject(name: string): Promise<Project>
  uploadGeometry(pid: string, file: { name: string; bytes: Uint8Array }): Promise<Job>
  reprocessGeometry(pid: string, healing: HealingSettings): Promise<Job>
  topology(pid: string): Promise<GeometryTopology>
  project(pid: string): Promise<Project>
  measure(pid: string, a: EntityRef, b: EntityRef): Promise<Measurement>
  getSettings(pid: string): Promise<MeshSettings>
  putSettings(pid: string, s: MeshSettings): Promise<MeshSettings>
  createMesh(pid: string, name: string, s: MeshSettings): Promise<Job>
  mesh(pid: string, mid: string): Promise<MeshSummary>
  exportText(pid: string, mid: string, fmt: 'inp' | 'msh' | 'vtk'): Promise<string>
  /** Raw bytes of an export (H-1): mesh0's .msh is binary, which exportText would corrupt. Server: the export
   * endpoint over HTTP. PWA: the app's own download() with the Blob's bytes. */
  exportBytes(pid: string, mid: string, fmt: ExportFormat): Promise<Uint8Array>
  /** Resolves when the job is succeeded/failed/cancelled; on budget it cancels the job and returns status 'timeout'. */
  waitJob(jobId: string, budgetMs: number): Promise<DriverJob>
  close(): Promise<void>

  // ---- extensions beyond the README contract (used by the harness and available to suites) ----
  /** Viewport tessellation (M0B): per-face triangles, used by locate.ts to resolve face/edge locators exactly. */
  tessellation(pid: string): Promise<ArrayBuffer>
  job(jobId: string): Promise<Job>
  cancelJob(jobId: string): Promise<Job>
  /** Upload and wait: the finished geometry job (status 'timeout' past the budget). */
  importGeometry(pid: string, file: { name: string; bytes: Uint8Array }, budgetMs?: number): Promise<DriverJob>
  /** Mesh and wait: the finished mesh job and, on success, its summary. */
  meshAndWait(pid: string, name: string, s: MeshSettings, budgetMs?: number): Promise<{ job: DriverJob; mesh: MeshSummary | null }>
  /** Default per-job budget of this mode (server 30 s, browser 60 s). */
  defaultBudgetMs: number
  /** Server: the uvicorn target. PWA: the Vite target, the page and its watcher. */
  target: Target
  page?: Page
  watcher?: Watcher
}

const TERMINAL = new Set(['succeeded', 'failed', 'cancelled'])

export function fileFromPath(path: string, name = basename(path)): { name: string; bytes: Uint8Array } {
  return { name, bytes: new Uint8Array(readFileSync(path)) }
}

export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown
  constructor(status: number, detail: unknown) {
    super(`${status}: ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

/** Shared wait loop: poll every 250 ms; on budget, cancel and report what the backend said afterwards. */
async function pollJob(get: (id: string) => Promise<Job>, cancel: (id: string) => Promise<unknown>, jobId: string, budgetMs: number): Promise<DriverJob> {
  const deadline = Date.now() + budgetMs
  let last: Job | null = null
  while (Date.now() < deadline) {
    last = await get(jobId)
    if (TERMINAL.has(last.status)) return last
    await new Promise((r) => setTimeout(r, Math.min(250, Math.max(10, deadline - Date.now()))))
  }
  try { await cancel(jobId) } catch { /* already finished, or the backend cannot cancel */ }
  let after: Job['status'] | 'unknown' = 'unknown'
  const settle = Date.now() + 10_000
  while (Date.now() < settle) {
    try { last = await get(jobId); after = last.status } catch { break }
    if (TERMINAL.has(after)) break
    await new Promise((r) => setTimeout(r, 200))
  }
  if (last && last.status === 'succeeded') return last // finished in the very last poll interval
  return { ...(last ?? ({ id: jobId } as Job)), status: 'timeout', budget_ms: budgetMs, status_after_cancel: after, error: `budget of ${budgetMs} ms exceeded; cancelled (backend status ${after})` }
}

function withHelpers(d: Omit<Driver, 'importGeometry' | 'meshAndWait'>): Driver {
  return {
    ...d,
    async importGeometry(pid, file, budgetMs = d.defaultBudgetMs) {
      const job = await d.uploadGeometry(pid, file)
      return d.waitJob(job.id, budgetMs)
    },
    async meshAndWait(pid, name, s, budgetMs = d.defaultBudgetMs) {
      const job = await d.createMesh(pid, name, s)
      const done = await d.waitJob(job.id, budgetMs)
      const mid = (done.result as { mesh_id?: string } | null)?.mesh_id
      return { job: done, mesh: done.status === 'succeeded' && mid ? await d.mesh(pid, mid) : null }
    },
  }
}

// ---- server -------------------------------------------------------------------------------------------

/** HTTP driver for the FastAPI service. Starts its own uvicorn (fresh data dir) unless `api` is given.
 * Job-starting calls take one of SERVER_JOB_SLOTS cross-process slots, released when waitJob sees the job end. */
export async function serverDriver(opts: { api?: ApiTarget } = {}): Promise<Driver> {
  const target = opts.api ?? (await startApi())
  const base = target.url
  const slots = new Map<string, Release>()

  async function request<T>(path: string, init: RequestInit = {}, as: 'json' | 'text' | 'buffer' = 'json'): Promise<T> {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (init.body && !(init.body instanceof FormData)) headers['Content-Type'] = 'application/json'
    const res = await fetch(base + path, { ...init, headers: { ...headers, ...(init.headers as Record<string, string>) } })
    if (!res.ok) {
      let detail: unknown = await res.text()
      try { detail = JSON.parse(detail as string) } catch { /* plain text */ }
      throw new ApiError(res.status, (detail as { detail?: unknown })?.detail ?? detail)
    }
    if (res.status === 204) return undefined as T
    if (as === 'text') return (await res.text()) as T
    if (as === 'buffer') return (await res.arrayBuffer()) as T
    return JSON.parse((await res.text()).replace(/\bNaN\b/g, 'null')) as T
  }
  const json = (body: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(body) })

  async function startJob(start: () => Promise<Job>): Promise<Job> {
    const release = await acquireSlot('server-job', SERVER_JOB_SLOTS)
    try {
      const job = await start()
      if (TERMINAL.has(job.status)) release()
      else slots.set(job.id, release)
      return job
    } catch (e) {
      release()
      throw e
    }
  }
  const job = (id: string) => request<Job>(`/api/jobs/${id}`)
  const cancelJob = (id: string) => request<Job>(`/api/jobs/${id}/cancel`, { method: 'POST' })

  return withHelpers({
    mode: 'server',
    label: 'server',
    target,
    defaultBudgetMs: DEFAULT_BUDGET_MS.server,
    createProject: (name) => request<Project>('/api/projects', json({ name })),
    uploadGeometry: (pid, file) => startJob(() => {
      const fd = new FormData()
      fd.append('file', new Blob([file.bytes as BlobPart]), file.name)
      return request<Job>(`/api/projects/${pid}/geometry`, { method: 'POST', body: fd })
    }),
    reprocessGeometry: (pid, healing) => startJob(() => request<Job>(`/api/projects/${pid}/geometry/reprocess`, json(healing))),
    topology: (pid) => request<GeometryTopology>(`/api/projects/${pid}/geometry/topology`),
    tessellation: (pid) => request<ArrayBuffer>(`/api/projects/${pid}/geometry/tessellation`, {}, 'buffer'),
    project: (pid) => request<Project>(`/api/projects/${pid}`),
    measure: (pid, a, b) => request<Measurement>(`/api/projects/${pid}/geometry/measure`, json({ a, b })),
    getSettings: (pid) => request<MeshSettings>(`/api/projects/${pid}/mesh-settings`),
    putSettings: (pid, s) => request<MeshSettings>(`/api/projects/${pid}/mesh-settings`, { method: 'PUT', body: JSON.stringify(s) }),
    createMesh: (pid, name, s) => startJob(() => request<Job>(`/api/projects/${pid}/meshes`, json({ name, settings: s }))),
    mesh: (pid, mid) => request<MeshSummary>(`/api/projects/${pid}/meshes/${mid}`),
    exportText: (pid, mid, fmt) => request<string>(`/api/projects/${pid}/meshes/${mid}/export/${fmt}`, {}, 'text'),
    exportBytes: async (pid, mid, fmt) => new Uint8Array(await request<ArrayBuffer>(`/api/projects/${pid}/meshes/${mid}/export/${fmt}`, {}, 'buffer')),
    job,
    cancelJob,
    async waitJob(jobId, budgetMs) {
      try {
        return await pollJob(job, cancelJob, jobId, budgetMs)
      } finally {
        slots.get(jobId)?.()
        slots.delete(jobId)
      }
    },
    async close() {
      for (const r of slots.values()) r()
      slots.clear()
      if (!opts.api) await target.stop()
    },
  })
}

// ---- PWA ------------------------------------------------------------------------------------------------

/** The page-side accessor: the QA hook of the preview build, else the dev server's own module (same instance the
 * app uses). Serialised by Playwright, so it must be self-contained. */
const PAGE_API = async (): Promise<Record<string, (...a: unknown[]) => Promise<unknown>>> => {
  const w = window as unknown as { __mesh0QA?: { api: Record<string, (...a: unknown[]) => Promise<unknown>> } }
  if (w.__mesh0QA) return w.__mesh0QA.api
  const src = '/src/lib/api.ts'
  return (await import(/* @vite-ignore */ src)).api
}

export interface PwaOptions {
  /** run on the preview build with the network cut once the service worker controls the page */
  offline?: boolean
  /** reuse a browser (the driver then only closes its own context) */
  browser?: Browser
  /** reuse a running Vite dev (local backend) or preview target */
  target?: Target
  headless?: boolean
}

/** Browser driver: Chromium on Vite dev (local backend), or on the preview build when `offline`. */
export async function pwaDriver(opts: PwaOptions = {}): Promise<Driver> {
  const ownTarget = !opts.target
  const target = opts.target ?? (opts.offline ? await startPreview() : await startViteDev({ backend: 'local' }))
  let browser: Browser | null = null
  let context: BrowserContext | null = null
  try {
    browser = opts.browser ?? (await launchBrowser({ headless: opts.headless }))
    context = await newContext(browser)
    const page = await context.newPage()
    const watcher = watchPage(page)
    await page.goto(target.url + '/', { waitUntil: 'load', timeout: 90_000 })
    if (opts.offline) {
      await goOffline(page)
      await page.reload({ waitUntil: 'load' }) // the app now comes from the service worker's cache only
    }
    const mode = await page.evaluate(async (getApi) => {
      const api = await (eval(`(${getApi})`) as () => Promise<{ mode: string }>)()
      return api.mode
    }, PAGE_API.toString())
    if (mode !== 'local') throw new Error(`pwaDriver: the page's api is in '${mode}' mode, expected 'local'`)
    return pwaFromPage(page, watcher, target, { offline: !!opts.offline, close: async () => {
      await context?.close().catch(() => undefined)
      if (!opts.browser) await browser?.close().catch(() => undefined)
      if (ownTarget) await target.stop()
    } })
  } catch (e) {
    await context?.close().catch(() => undefined)
    if (!opts.browser) await browser?.close().catch(() => undefined)
    if (ownTarget) await target.stop()
    throw e
  }
}

const b64 = (u: Uint8Array) => Buffer.from(u.buffer, u.byteOffset, u.byteLength).toString('base64')

/** A Driver over a page that already runs the app (exported for UI suites that drive the page themselves too). */
export function pwaFromPage(page: Page, watcher: Watcher, target: Target, o: { offline: boolean; close: () => Promise<void> }): Driver {
  const getApi = PAGE_API.toString()
  /** Call api[method](...args) in the page; ApiError comes back as ApiError. */
  async function call<T>(method: string, args: unknown[]): Promise<T> {
    const r = await page.evaluate(async ({ getApi, method, args }) => {
      const api = await (eval(`(${getApi})`) as () => Promise<Record<string, (...a: unknown[]) => Promise<unknown>>>)()
      try {
        const v = await api[method](...args)
        return { ok: true as const, v: v === undefined ? null : JSON.parse(JSON.stringify(v)) }
      } catch (e) {
        const err = e as { status?: number; detail?: unknown; message?: string }
        return { ok: false as const, status: err.status ?? 0, detail: err.detail ?? err.message ?? String(e) }
      }
    }, { getApi, method, args })
    if (!r.ok) throw new ApiError(r.status, r.detail)
    return r.v as T
  }
  const job = (id: string) => call<Job>('job', [id])
  const cancelJob = (id: string) => call<Job>('cancelJob', [id])
  /** Bytes of the Blob the app's download() hands to URL.createObjectURL (anchor click suppressed: no file dialog). */
  async function downloadBlob(pid: string, mid: string, fmt: string): Promise<Uint8Array> {
    const r = await page.evaluate(async ({ getApi, pid, mid, fmt }) => {
      const api = await (eval(`(${getApi})`) as () => Promise<{ download(p: string, m: string, f: string): Promise<void> }>)()
      const create = URL.createObjectURL
      const click = HTMLAnchorElement.prototype.click
      let blob: Blob | null = null
      URL.createObjectURL = (b: Blob | MediaSource) => { if (b instanceof Blob) blob = b; return create.call(URL, b) }
      HTMLAnchorElement.prototype.click = function () { /* suppressed: no file dialog in the audit */ }
      try {
        await api.download(pid, mid, fmt)
      } catch (e) {
        const err = e as { status?: number; detail?: unknown; message?: string }
        return { ok: false as const, status: err.status ?? 0, detail: err.detail ?? err.message ?? String(e) }
      } finally {
        URL.createObjectURL = create
        HTMLAnchorElement.prototype.click = click
      }
      if (!blob) return { ok: false as const, status: 0, detail: 'download() produced no Blob' }
      const u = new Uint8Array(await (blob as Blob).arrayBuffer())
      let s = ''
      for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode(...u.subarray(i, i + 0x8000))
      return { ok: true as const, v: btoa(s) }
    }, { getApi, pid, mid, fmt })
    if (!r.ok) throw new ApiError(r.status, r.detail)
    return new Uint8Array(Buffer.from(r.v, 'base64'))
  }

  return withHelpers({
    mode: 'pwa',
    label: o.offline ? 'pwa-offline' : 'pwa',
    target,
    page,
    watcher,
    defaultBudgetMs: DEFAULT_BUDGET_MS.browser,
    createProject: (name) => call<Project>('createProject', [{ name }]),
    async uploadGeometry(pid, file) {
      const r = await page.evaluate(async ({ getApi, pid, name, data }) => {
        const api = await (eval(`(${getApi})`) as () => Promise<Record<string, (...a: unknown[]) => Promise<unknown>>>)()
        const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0))
        try {
          return { ok: true as const, v: JSON.parse(JSON.stringify(await api.uploadGeometry(pid, new File([bytes], name)))) }
        } catch (e) {
          const err = e as { status?: number; detail?: unknown; message?: string }
          return { ok: false as const, status: err.status ?? 0, detail: err.detail ?? err.message ?? String(e) }
        }
      }, { getApi, pid, name: file.name, data: b64(file.bytes) })
      if (!r.ok) throw new ApiError(r.status, r.detail)
      return r.v as Job
    },
    reprocessGeometry: (pid, healing) => call<Job>('reprocessGeometry', [pid, healing]),
    topology: (pid) => call<GeometryTopology>('topology', [pid]),
    async tessellation(pid) {
      const data = await page.evaluate(async ({ getApi, pid }) => {
        const api = await (eval(`(${getApi})`) as () => Promise<{ tessellation(p: string): Promise<ArrayBuffer> }>)()
        const u = new Uint8Array(await api.tessellation(pid))
        let s = ''
        for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode(...u.subarray(i, i + 0x8000))
        return btoa(s)
      }, { getApi, pid })
      const buf = Buffer.from(data, 'base64')
      return buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength)
    },
    project: (pid) => call<Project>('project', [pid]),
    measure: (pid, a, b) => call<Measurement>('measure', [pid, a, b]),
    getSettings: (pid) => call<MeshSettings>('getSettings', [pid]),
    putSettings: (pid, s) => call<MeshSettings>('putSettings', [pid, s]),
    createMesh: (pid, name, s) => call<Job>('createMesh', [pid, name, s]),
    mesh: (pid, mid) => call<MeshSummary>('mesh', [pid, mid]),
    /** The app has no text accessor for exports in local mode: run its own download() and catch the Blob it hands
     * to URL.createObjectURL (the anchor click is suppressed for the call). */
    async exportText(pid, mid, fmt) {
      return new TextDecoder().decode(await downloadBlob(pid, mid, fmt))
    },
    exportBytes: (pid, mid, fmt) => downloadBlob(pid, mid, fmt),
    job,
    cancelJob,
    waitJob: (jobId, budgetMs) => pollJob(job, cancelJob, jobId, budgetMs),
    close: o.close,
  })
}

/** Both drivers, closed together. */
export async function withDrivers<T>(modes: Mode[], fn: (drivers: Driver[]) => Promise<T>, pwa: PwaOptions = {}): Promise<T> {
  const settled = await Promise.allSettled(modes.map((m) => (m === 'server' ? serverDriver() : pwaDriver(pwa))))
  const up = settled.flatMap((s) => (s.status === 'fulfilled' ? [s.value] : []))
  try {
    const failed = settled.find((s) => s.status === 'rejected') as PromiseRejectedResult | undefined
    if (failed) throw failed.reason
    return await fn(up)
  } finally {
    await Promise.all(up.map((d) => d.close().catch(() => undefined)))
  }
}

/** Lane 2E shared code: the one scenario both drivers run (import → topology → default mesh → .inp), resource
 * sampling (wall clock, page JS heap, renderer / server RSS), the case list over the corpus, and helpers that turn a
 * scenario into result rows. Grading is done by `oracles/parity` and by the manifest's expectations, never by eye. */
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import type { Browser } from 'playwright'
import {
  ApiError, budgetFor, captureFailure, corpusFile, entries, EVIDENCE, launchBrowser, pwaDriver, runOracle, sampleHeap, serverDriver,
  type CorpusEntry, type Driver, type DriverJob, type GeometryTopology, type MeshSummary, type OracleResult, type PwaOptions, type RowMode, type Target,
} from '../../harness/index.ts'

export const LANE = 'pwa_parity'
export const HERE = import.meta.dirname
/** scratch (decks, topology dumps), gitignored */
export const OUT = resolve(HERE, '.out')
export const EVID = resolve(EVIDENCE, LANE)

/** One upload of the corpus: a geometry and one of its files. */
export interface Case { id: string; geometry: string; file: string; entry: CorpusEntry }

/** Every importable file of the corpus, one case each. Multi-format geometries (D01, D05, F05) get one case per file;
 * E pairs run their v1 here (replace is the `remap` test); settings files are not geometry. */
export function corpusCases(): Case[] {
  const out: Case[] = []
  for (const e of entries()) {
    const keys = Object.keys(e.files).filter((k) => k !== 'settings' && k !== 'step_v2')
    for (const k of keys) {
      const suffix = keys.length > 1 || k === 'step_v1' ? `-${k.replace(/^step_/, '')}` : ''
      out.push({ id: `${e.id}${suffix}`, geometry: e.id, file: k, entry: e })
    }
  }
  return out
}

export function rerun(test: string): string {
  return `tests/agentic/run.sh ${LANE} --grep ${JSON.stringify(test)}`
}

// ---- resource sampling ----------------------------------------------------------------------------------

interface Proc { pid: number; ppid: number; rssKb: number; cmd: string }
function procs(): Proc[] {
  const out: Proc[] = []
  for (const d of readdirSync('/proc')) {
    if (!/^\d+$/.test(d)) continue
    try {
      const stat = readFileSync(`/proc/${d}/stat`, 'utf8')
      const after = stat.slice(stat.lastIndexOf(')') + 2).split(' ')
      const status = readFileSync(`/proc/${d}/status`, 'utf8')
      const rss = Number(/VmRSS:\s+(\d+)/.exec(status)?.[1] ?? 0)
      const cmd = readFileSync(`/proc/${d}/cmdline`, 'utf8').replace(/\0/g, ' ')
      out.push({ pid: Number(d), ppid: Number(after[1]), rssKb: rss, cmd })
    } catch { /* exited */ }
  }
  return out
}

/** RSS (MB) of this process's descendants by kind: Chromium renderers (page + workers, where gmsh-wasm lives) and the
 * Python service (uvicorn + its mesher subprocesses). Linux only; 0 elsewhere. */
export function rssByKind(): { renderer_mb: number; python_mb: number } {
  let all: Proc[]
  try { all = procs() } catch { return { renderer_mb: 0, python_mb: 0 } }
  const kids = new Map<number, Proc[]>()
  for (const p of all) kids.set(p.ppid, [...(kids.get(p.ppid) ?? []), p])
  const desc: Proc[] = []
  const stack = [process.pid]
  while (stack.length) for (const c of kids.get(stack.pop()!) ?? []) { desc.push(c); stack.push(c.pid) }
  let r = 0, py = 0
  for (const p of desc) {
    if (/--type=renderer/.test(p.cmd)) r += p.rssKb
    else if (/python/.test(p.cmd)) py += p.rssKb
  }
  return { renderer_mb: r / 1024, python_mb: py / 1024 }
}

/** Polls heap / RSS every 250 ms while a step runs; stop() returns the peaks in MB. */
export function startSampler(d: Driver): { stop(): Promise<{ heap_peak_mb: number | null; rss_peak_mb: number }> } {
  let heap = 0, rss = 0, running = true, sawHeap = false
  const kind = d.mode === 'server' ? 'python_mb' : 'renderer_mb'
  const loop = (async () => {
    while (running) {
      rss = Math.max(rss, rssByKind()[kind])
      if (d.page && !d.page.isClosed()) {
        try { const h = await sampleHeap(d.page); heap = Math.max(heap, h.usedJSHeapSize / 2 ** 20); sawHeap = true } catch { /* page busy or gone */ }
      }
      await new Promise((ok) => setTimeout(ok, 250))
    }
  })()
  return {
    async stop() {
      running = false
      await loop
      rss = Math.max(rss, rssByKind()[kind])
      return { heap_peak_mb: sawHeap ? round(heap, 1) : null, rss_peak_mb: round(rss, 1) }
    },
  }
}

export const round = (x: number, n = 3) => Math.round(x * 10 ** n) / 10 ** n

// ---- the scenario -------------------------------------------------------------------------------------------

export type StepStatus = 'succeeded' | 'failed' | 'cancelled' | 'timeout' | 'error' | 'not_run'

export interface ScenarioResult {
  case: string
  label: Driver['label']
  import: { status: StepStatus; error: string | null; seconds: number }
  mesh: { status: StepStatus; error: string | null; seconds: number; diagnostics: unknown }
  export: { status: StepStatus; error: string | null; seconds: number; bytes: number }
  topology: GeometryTopology | null
  summary: MeshSummary | null
  inp: string | null
  heap_peak_mb: number | null
  rss_peak_mb: number
  /** page errors, crashes, WebGL loss and worker errors seen during the case (PWA) */
  page_errors: string[]
  crashed: boolean
  total_seconds: number
}

const msg = (e: unknown) => (e instanceof ApiError ? e.message : (e as Error)?.message ?? String(e)).slice(0, 2000)
const jobErr = (j: DriverJob) => (j.error ?? j.message ?? null)?.toString().slice(0, 2000) ?? null

export function caseDir(label: string): string {
  const dir = resolve(OUT, label)
  mkdirSync(dir, { recursive: true })
  return dir
}

/** import → topology → default mesh → .inp, each step under the mode's budget for this geometry. Never throws for a
 * product failure: every step reports its own status so both modes can be compared step by step. */
export async function runScenario(d: Driver, c: Case, opts: { mesh?: boolean } = {}): Promise<ScenarioResult> {
  const budget = budgetFor(d.mode, c.entry)
  const dir = caseDir(d.label)
  const t0 = performance.now()
  d.watcher?.clear()
  const sampler = startSampler(d)
  const r: ScenarioResult = {
    case: c.id, label: d.label,
    import: { status: 'not_run', error: null, seconds: 0 },
    mesh: { status: 'not_run', error: null, seconds: 0, diagnostics: null },
    export: { status: 'not_run', error: null, seconds: 0, bytes: 0 },
    topology: null, summary: null, inp: null, heap_peak_mb: null, rss_peak_mb: 0, page_errors: [], crashed: false, total_seconds: 0,
  }
  try {
    const p = await d.createProject(`2E ${c.id} ${d.label}`)
    const file = corpusFile(c.entry, c.file)
    let t = performance.now()
    try {
      const job = await d.importGeometry(p.id, { name: file.name, bytes: file.bytes }, budget)
      r.import = { status: job.status as StepStatus, error: job.status === 'succeeded' ? null : jobErr(job), seconds: (performance.now() - t) / 1000 }
    } catch (e) {
      // a synchronous upload rejection (HTTP 4xx, or the local api throwing) is a failed import with a message
      r.import = { status: e instanceof ApiError && e.status >= 400 && e.status < 500 ? 'failed' : 'error', error: msg(e), seconds: (performance.now() - t) / 1000 }
    }
    if (r.import.status !== 'succeeded') return r
    r.topology = await d.topology(p.id)
    writeFileSync(join(dir, `${c.id}.topology.json`), JSON.stringify(r.topology))
    if (opts.mesh === false) return r
    t = performance.now()
    // parity compares like with like: deterministic mode (one thread, Delaunay) in both modes (M2 plan §5.1, D6). The
    // server default (HXT, 4 threads) stays covered by the perf rows and every other lane.
    const settings = deterministic(await d.getSettings(p.id))
    const { job, mesh } = await d.meshAndWait(p.id, `2E ${c.id}`, settings, budget)
    r.mesh = { status: job.status as StepStatus, error: job.status === 'succeeded' ? null : jobErr(job), seconds: (performance.now() - t) / 1000, diagnostics: (job.result as { diagnostics?: unknown } | null)?.diagnostics ?? null }
    if (!mesh) return r
    r.summary = mesh
    t = performance.now()
    try {
      const inp = await d.exportText(p.id, mesh.id, 'inp')
      const path = join(dir, `${c.id}.inp`)
      writeFileSync(path, inp)
      r.inp = path
      r.export = { status: 'succeeded', error: null, seconds: (performance.now() - t) / 1000, bytes: inp.length }
    } catch (e) {
      r.export = { status: 'failed', error: msg(e), seconds: (performance.now() - t) / 1000, bytes: 0 }
    }
    return r
  } catch (e) {
    // a renderer crash (often OOM in a gmsh-wasm worker) kills the page mid-step: a product failure, not a harness error
    if (!d.page || !(d.page.isClosed() || /Target crashed|Target page, context or browser has been closed/i.test(String((e as Error)?.message)))) throw e
    const step = r.import.status === 'not_run' ? r.import : r.mesh.status === 'not_run' ? r.mesh : r.export
    step.status = 'failed'
    step.error = `page crashed during this step: ${msg(e).split('\n')[0]}`
    r.crashed = true
    return r
  } finally {
    const peaks = await sampler.stop()
    r.heap_peak_mb = peaks.heap_peak_mb
    r.rss_peak_mb = peaks.rss_peak_mb
    r.total_seconds = (performance.now() - t0) / 1000
    if (d.watcher) {
      const errs = d.watcher.errors()
      r.page_errors = errs.map((e) => `${e.kind}: ${e.text}`.slice(0, 500)).slice(0, 20)
      r.crashed = r.crashed || errs.some((e) => e.kind === 'crash') || !!d.page?.isClosed()
    }
  }
}

/** The settings with deterministic meshing on (one thread, Delaunay for 3D tets): what parity runs mesh with. */
export function deterministic<S extends { global_settings: object }>(s: S): S {
  return { ...s, global_settings: { ...s.global_settings, deterministic: true } }
}

/** What the manifest says should happen for this case. */
export function expectation(c: Case): { should_import: boolean; should_mesh: boolean; why: string } {
  const me = (c.entry.mesh_expect ?? {}) as { should_mesh?: boolean; why?: string }
  if (c.geometry === 'F05') return { should_import: false, should_mesh: false, why: 'corrupt input: clean failed job with a message, never a hang or crash' }
  if (c.id === 'D05-stl_leaky') return { should_import: true, should_mesh: false, why: 'leaky STL: clear error or warning, no hang (mesh may fail cleanly)' }
  if (c.geometry === 'D04') return { should_import: true, should_mesh: false, why: me.why ?? 'open shell' }
  if (c.geometry === 'F01') return { should_import: true, should_mesh: false, why: 'self-intersecting: mesh fails cleanly with diagnostics' }
  return { should_import: true, should_mesh: me.should_mesh !== false, why: '' }
}

const CRASH_RE = /segmentation|sigsegv|exit(ed)? (code )?(139|-11)|signal 11|core dumped|worker (crashed|terminated|died)|RuntimeError: (memory access out of bounds|unreachable)|out of memory/i

/** Grade a scenario against the manifest: did the mode do what the corpus says it should, cleanly and within budget? */
export function gradeScenario(c: Case, r: ScenarioResult): { status: 'pass' | 'fail' | 'timeout' | 'error'; notes: string[] } {
  const ex = expectation(c)
  const notes: string[] = []
  if (r.crashed) return { status: 'fail', notes: ['the page crashed (renderer gone, often OOM)', ...r.page_errors] }
  const steps = [r.import, r.mesh, r.export]
  if (steps.some((s) => s.status === 'timeout')) return { status: 'timeout', notes: steps.filter((s) => s.status === 'timeout').map((s) => s.error ?? 'timeout') }
  if (steps.some((s) => s.status === 'error')) return { status: 'error', notes: steps.filter((s) => s.status === 'error').map((s) => s.error ?? 'error') }
  const crashText = [r.import.error, r.mesh.error, ...r.page_errors].filter(Boolean).join('\n')
  if (CRASH_RE.test(crashText)) notes.push(`crash signature in the failure: ${crashText.slice(0, 300)}`)
  if (r.page_errors.some((e) => e.startsWith('worker-error'))) notes.push('worker error event in the page')
  if (!ex.should_import) {
    if (r.import.status === 'succeeded') return { status: 'fail', notes: ['corrupt input imported as if valid'] }
    if (!r.import.error) return { status: 'fail', notes: ['import failed without a message'] }
    return { status: notes.length ? 'fail' : 'pass', notes: [...notes, `import failed: ${r.import.error.slice(0, 200)}`] }
  }
  if (r.import.status !== 'succeeded') return { status: 'fail', notes: [...notes, `import ${r.import.status}: ${r.import.error ?? ''}`.slice(0, 400)] }
  if (!ex.should_mesh) {
    if (r.mesh.status === 'succeeded') notes.push('mesh succeeded although the corpus expects a failure (recorded, graded by 2C)')
    else if (!r.mesh.error) return { status: 'fail', notes: [...notes, 'mesh failed without a message'] }
    return { status: notes.some((n) => n.startsWith('crash')) ? 'fail' : 'pass', notes }
  }
  if (r.mesh.status !== 'succeeded') return { status: 'fail', notes: [...notes, `mesh ${r.mesh.status}: ${r.mesh.error ?? ''}`.slice(0, 400)] }
  if (r.export.status !== 'succeeded') return { status: 'fail', notes: [...notes, `export failed: ${r.export.error}`] }
  return { status: notes.length ? 'fail' : 'pass', notes }
}

/** The metrics one PARITY_MATRIX row needs. */
export function scenarioMetrics(r: ScenarioResult): Record<string, number | string | null> {
  const t = r.topology
  const s = r.summary
  return {
    import_s: round(r.import.seconds), mesh_s: round(r.mesh.seconds), export_s: round(r.export.seconds), total_s: round(r.total_seconds),
    import_status: r.import.status, mesh_status: r.mesh.status,
    bodies: t?.bodies.length ?? null, faces: t?.faces.length ?? null, edges: t?.edges.length ?? null, vertices: t?.vertices.length ?? null,
    volume: t ? round(t.bodies.reduce((a, b) => a + b.volume, 0), 6) : null,
    elements: s?.num_elements ?? null, nodes: s?.num_nodes ?? null, dof: s?.dof ?? null,
    element_types: s ? Object.keys(s.element_counts).sort().join(',') : null,
    verdict: s?.gates?.verdict ?? null,
    gmsh_mesh_s: s?.mesh_seconds != null ? round(s.mesh_seconds) : null,
    inp_bytes: r.export.bytes || null,
    heap_peak_mb: r.heap_peak_mb, rss_peak_mb: r.rss_peak_mb,
    page_errors: r.page_errors.length, crashed: r.crashed ? 1 : 0,
  }
}

/** A compact, JSON-safe view of a scenario for `actual`. */
export function scenarioActual(r: ScenarioResult): Record<string, unknown> {
  return {
    import: r.import, mesh: { ...r.mesh, diagnostics: r.mesh.diagnostics ?? undefined }, export: r.export,
    source_units: r.topology?.source_units ?? null, scale_applied: r.topology?.scale_applied ?? null,
    interfaces: r.topology ? r.topology.interfaces.length : null, gaps: r.topology ? r.topology.gaps.length : null,
    small_features: r.topology ? r.topology.small_features.length : null, warnings: r.topology?.warnings.slice(0, 5) ?? null,
    gates: r.summary?.gates ? { verdict: r.summary.gates.verdict, failed: r.summary.gates.failed_elements, warned: r.summary.gates.warned_elements } : null,
    page_errors: r.page_errors,
  }
}

/** Parity oracle on two scenarios (a = reference). When neither side produced comparable data, compares step outcomes. */
export async function parityOf(a: ScenarioResult, b: ScenarioResult, tolerances?: Record<string, number>): Promise<{ status: 'pass' | 'fail' | 'error'; oracle: OracleResult | null; notes: string[]; diffs: string[] }> {
  const notes: string[] = []
  const diffs: string[] = []
  for (const step of ['import', 'mesh', 'export'] as const) {
    if (a[step].status !== b[step].status) diffs.push(`${step}: ${a.label} ${a[step].status} vs ${b.label} ${b[step].status}`)
  }
  const side = (r: ScenarioResult) => ({ mode: r.label, topology: r.topology ?? undefined, mesh: r.summary ?? undefined, inp: r.inp ?? undefined, seconds: { import: r.import.seconds, mesh: r.mesh.seconds } })
  let oracle: OracleResult | null = null
  if ((a.topology && b.topology) || (a.summary && b.summary)) {
    oracle = await runOracle('parity', { a: side(a), b: side(b), tolerances })
    if (oracle.status === 'error') return { status: 'error', oracle, notes: [oracle.error ?? 'parity oracle error'], diffs }
    for (const ch of oracle.checks) if (ch.status === 'fail') diffs.push(`${ch.name}: ${JSON.stringify(ch.expected)?.slice(0, 200)} vs ${JSON.stringify(ch.actual)?.slice(0, 200)}${ch.detail ? ` (${ch.detail})` : ''}`)
  } else {
    notes.push('no topology on either side: compared step outcomes only')
  }
  return { status: diffs.length ? 'fail' : 'pass', oracle, notes, diffs }
}

// ---- drivers with crash recovery -------------------------------------------------------------------------

let browser: Browser | null = null
export async function sharedBrowser(): Promise<Browser> {
  if (!browser || !browser.isConnected()) browser = await launchBrowser()
  return browser
}
export async function closeBrowser(): Promise<void> { if (browser) await closeWithin(browser.close(), 15_000); browser = null }

/** Closing a context whose renderer crashed can hang in Playwright: give up after `ms` (the process exit hook kills
 * every child anyway). */
export async function closeWithin(p: Promise<unknown>, ms: number): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined
  await Promise.race([p.catch(() => undefined), new Promise((ok) => { timer = setTimeout(ok, ms) })])
  clearTimeout(timer)
}

/** A lazily started driver that is replaced when its page crashed or its target died (so one OOM does not take down
 * the rest of the corpus). */
export class DriverSlot {
  private d: Driver | null = null
  private readonly make: () => Promise<Driver>
  restarts = 0
  constructor(make: () => Promise<Driver>) { this.make = make }
  async get(): Promise<Driver> {
    if (this.d && this.d.page && (this.d.page.isClosed() || this.d.watcher?.events.some((e) => e.kind === 'crash'))) {
      await closeWithin(this.d.close(), 15_000)
      this.d = null
      this.restarts++
    }
    this.d ??= await this.make()
    return this.d
  }
  async close(): Promise<void> { if (this.d) await closeWithin(this.d.close(), 15_000); this.d = null }
}

export function serverSlot(): DriverSlot { return new DriverSlot(() => serverDriver()) }
export function pwaSlot(opts: Omit<PwaOptions, 'browser'> = {}): DriverSlot { return new DriverSlot(async () => pwaDriver({ ...opts, browser: await sharedBrowser() })) }

/** Screenshot + console of a PWA driver for a row that did not pass. */
export async function evidenceFor(d: Driver, name: string, extra: Record<string, unknown> = {}): Promise<string[]> {
  if (!d.page) {
    mkdirSync(EVID, { recursive: true })
    const p = join(EVID, `${name.replace(/[^\w.-]+/g, '_')}.log.json`)
    writeFileSync(p, JSON.stringify({ name, target_logs: d.target.logs().slice(-6000), ...extra }, null, 2))
    return [p]
  }
  const crashed = d.page.isClosed() || !!d.watcher?.events.some((e) => e.kind === 'crash')
  return captureFailure(crashed ? null : d.page, d.watcher ?? null, EVID, name, extra)
}

export type { Target, RowMode }

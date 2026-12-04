/** Lane 2C (quality, failure diagnostics, export) shared helpers: lazy drivers per mode, binary export, the
 * per-mesh validation bundle (inp_validate + metric_stats + verdict + DOF) and row bookkeeping.
 * Write paths: tests/agentic/suites/quality_export/, docs/qa-audit/raw/quality_export.json,
 * docs/qa-audit/evidence/quality_export/. Scratch decks go to $TMPDIR/mesh0-qa-2c (not committed). */
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { after } from 'node:test'
import type { Browser } from 'playwright'
import {
  acquire, asTessellation, BROWSER_LOCK, budgetFor, captureFailure, corpusFile, entry, EVIDENCE, laneResults, launchBrowser, locate,
  pwaDriver, ROOT, runOracle, runRow, serverDriver,
  type CorpusEntry, type Driver, type DriverJob, type GeometryTopology, type Locator, type MeshSettings, type MeshSummary, type Mode, type OracleResult, type Outcome, type Release, type ResultRow, type RowMeta,
} from '../../harness/index.ts'

export const LANE = 'quality_export'
export const results = laneResults(LANE)
export const SCRATCH = resolve(process.env.MESH0_QA_2C_SCRATCH ?? join(tmpdir(), 'mesh0-qa-2c'))
export const EVID = resolve(EVIDENCE, LANE)

/** Modes to run (MESH0_QA_MODES=server or pwa to run one side only). */
export const MODES: Mode[] = (process.env.MESH0_QA_MODES ?? 'server,pwa').split(',').map((s) => s.trim()).filter((s): s is Mode => s === 'server' || s === 'pwa')

export const safe = (s: string) => s.replace(/[^\w.-]+/g, '_')
export function scratch(id: string): string {
  const d = join(SCRATCH, safe(id))
  mkdirSync(d, { recursive: true })
  return d
}

// ---- lazy drivers ------------------------------------------------------------------------------------------

let browser: Browser | null = null
const drivers = new Map<Mode, Promise<Driver>>()
let lockRelease: Release | null = null

/** One driver per mode per test file, started on first use (a --grep that selects nothing boots nothing). The PWA
 * driver holds the browser lock for its lifetime. */
export function driver(mode: Mode): Promise<Driver> {
  let d = drivers.get(mode)
  if (!d) {
    d = (async () => {
      if (mode === 'server') return serverDriver()
      lockRelease ??= await acquire(BROWSER_LOCK)
      browser ??= await launchBrowser()
      return pwaDriver({ browser })
    })()
    drivers.set(mode, d)
    d.catch(() => drivers.delete(mode))
  }
  return d
}

/** Drop a driver after an infrastructure error (crashed page or server), so the next test starts a fresh one. */
export async function resetDriver(mode: Mode): Promise<void> {
  const d = drivers.get(mode)
  drivers.delete(mode)
  if (d) await d.then((x) => x.close()).catch(() => undefined)
}

after(async () => {
  for (const d of drivers.values()) await d.then((x) => x.close()).catch(() => undefined)
  drivers.clear()
  await browser?.close().catch(() => undefined)
  browser = null
  lockRelease?.()
  lockRelease = null
})

// ---- product access the Driver contract does not cover --------------------------------------------------

/** Raw bytes of an export (the .msh export is binary, which exportText cannot carry). */
export async function exportBytes(d: Driver, pid: string, mid: string, fmt: 'msh' | 'inp' | 'vtk'): Promise<Buffer> {
  if (d.mode === 'server') {
    const r = await fetch(`${d.target.url}/api/projects/${pid}/meshes/${mid}/export/${fmt}`)
    if (!r.ok) throw new Error(`export ${fmt}: HTTP ${r.status} ${await r.text()}`)
    return Buffer.from(await r.arrayBuffer())
  }
  const r = await d.page!.evaluate(async ({ pid, mid, fmt }) => {
    const w = window as unknown as { __mesh0QA?: { api: { download(p: string, m: string, f: string): Promise<void> } } }
    const src = '/src/lib/api.ts'
    const api = w.__mesh0QA?.api ?? (await import(/* @vite-ignore */ src)).api
    const create = URL.createObjectURL
    const click = HTMLAnchorElement.prototype.click
    let blob: Blob | null = null
    URL.createObjectURL = (b: Blob | MediaSource) => { if (b instanceof Blob) blob = b; return create.call(URL, b) }
    HTMLAnchorElement.prototype.click = function () { /* no file dialog */ }
    try { await api.download(pid, mid, fmt) } catch (e) { return { ok: false as const, detail: String((e as Error)?.message ?? e) } } finally {
      URL.createObjectURL = create
      HTMLAnchorElement.prototype.click = click
    }
    if (!blob) return { ok: false as const, detail: 'download() produced no Blob' }
    const u = new Uint8Array(await (blob as Blob).arrayBuffer())
    let s = ''
    for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode(...u.subarray(i, i + 0x8000))
    return { ok: true as const, v: btoa(s) }
  }, { pid, mid, fmt })
  if (!r.ok) throw new Error(`export ${fmt} (pwa): ${r.detail}`)
  return Buffer.from(r.v, 'base64')
}

/** metric_stats.py (this lane's helper), JSON in / out like the oracles. */
export function runMetricStats(input: unknown, timeoutMs = 180_000): Promise<OracleResult> {
  return new Promise((done) => {
    const child = spawn('python3', [resolve(import.meta.dirname, 'metric_stats.py')], { cwd: ROOT, stdio: ['pipe', 'pipe', 'pipe'] })
    let out = ''
    let err = ''
    const timer = setTimeout(() => child.kill('SIGKILL'), timeoutMs)
    child.stdout.on('data', (b: Buffer) => { out += b })
    child.stderr.on('data', (b: Buffer) => { err = (err + b).slice(-4000) })
    child.on('close', (code) => {
      clearTimeout(timer)
      try { done(JSON.parse(out.replace(/\bNaN\b/g, 'null').replace(/-?\bInfinity\b/g, 'null')) as OracleResult) } catch { done({ oracle: 'metric_stats', status: 'error', checks: [], error: `exit ${code}: ${out.slice(0, 500)} ${err}` }) }
    })
    child.stdin.end(JSON.stringify(input))
  })
}

// ---- scenario steps -------------------------------------------------------------------------------------

export interface Imported { pid: string; job: DriverJob; topo: GeometryTopology | null; tess: ArrayBuffer | null }

export async function importEntry(d: Driver, e: CorpusEntry, format?: string): Promise<Imported> {
  const p = await d.createProject(`${e.id} ${d.label}`)
  const job = await d.importGeometry(p.id, corpusFile(e, format), budgetFor(d.mode, e))
  if (job.status !== 'succeeded') return { pid: p.id, job, topo: null, tess: null }
  return { pid: p.id, job, topo: await d.topology(p.id), tess: await d.tessellation(p.id) }
}

export function tagOf(im: Imported, loc: Locator): number {
  return locate(im.topo!, loc, asTessellation(im.tess)).tag
}

export function withGlobal(s: MeshSettings, g: Partial<MeshSettings['global_settings']>): MeshSettings {
  const c = structuredClone(s)
  c.global_settings = { ...c.global_settings, ...g }
  return c
}

/** Everything the lane grades on one successful mesh. */
export interface Validation {
  inp: OracleResult
  stats: OracleResult
  deckNodes: number
  dof: { reported: number | null; expected: number; summaryNodes: number }
  verdict: { reported: string | null; recomputed: string | null; reasons: string[]; consistent_with_rules: boolean }
  files: { inp: string; msh: string; summary: string }
  inpText: string
}

const VERDICT_FAIL_RULES = ['inverted', 'sicn_fail', 'non_finite', 'jacobian_fail']
/** PR-10 spec: the verdict WARNs only when more than this fraction of the elements warns (FAIL stays absolute). */
const WARN_FRACTION = 0.0005

export async function validateMesh(d: Driver, pid: string, mesh: MeshSummary, id: string, expect: Record<string, unknown> = {}, extra: Record<string, unknown> = {}): Promise<Validation> {
  const dir = scratch(id)
  const inpText = await d.exportText(pid, mesh.id, 'inp')
  const files = { inp: join(dir, 'mesh.inp'), msh: join(dir, 'mesh.msh'), summary: join(dir, 'summary.json') }
  writeFileSync(files.inp, inpText)
  writeFileSync(files.msh, await exportBytes(d, pid, mesh.id, 'msh'))
  writeFileSync(files.summary, JSON.stringify(mesh, null, 1))
  const [inp, stats] = await Promise.all([
    runOracle('inp_validate', { inp: files.inp, summary: files.summary, expect, ...extra }, { timeoutMs: 300_000 + 2 * mesh.num_elements }),
    runMetricStats({ msh: files.msh, inp: files.inp, summary: files.summary }),
  ])
  const st = (inp.stats ?? {}) as { nodes?: number; rule_counts?: Record<string, number>; warned_elements?: number; elements?: number }
  const check = (n: string) => inp.checks.find((c) => c.name === n)
  const deckNodes = Number(st.nodes ?? (inpText.match(/^\*NODE[\s\S]*?(?=^\*)/m)?.[0].split('\n').length ?? 2) - 2)
  // verdict from the deck: FAIL on any recomputed fail rule, free nodes, or coincident nodes outside tie surfaces
  const rc = st.rule_counts ?? {}
  const reasons: string[] = []
  for (const r of VERDICT_FAIL_RULES) if ((rc[r] ?? 0) > 0) reasons.push(`${r}=${rc[r]}`)
  const free = Number(check('free_nodes')?.actual ?? 0)
  const coinc = Number(check('coincident_nodes')?.actual ?? 0)
  if (free > 0) reasons.push(`free_nodes=${free}`)
  if (coinc > 0) reasons.push(`coincident_nodes(outside ties)=${coinc}`)
  const warnRules = Object.entries(rc).filter(([k, v]) => !VERDICT_FAIL_RULES.includes(k) && v > 0)
  // WARN when the recomputed warned elements exceed WARN_FRACTION of the deck's elements
  const warnedEl = Number(st.warned_elements ?? 0), nEl = Number(st.elements ?? 0)
  const overWarn = warnedEl > WARN_FRACTION * nEl
  const recomputed = inp.status === 'error' || !st.rule_counts ? null : reasons.length ? 'fail' : overWarn ? 'warn' : 'pass'
  if (!reasons.length) reasons.push(...warnRules.map(([k, v]) => `${k}=${v}`), ...(warnRules.length ? [`warned_elements=${warnedEl}/${nEl} (${overWarn ? 'above' : 'not above'} ${WARN_FRACTION * 100} %)`] : []))
  const g = mesh.gates
  const ownFail = !!g && (g.failed_elements > 0 || g.rules.some((r) => r.level === 'fail' && r.count > 0))
  const ownVerdict = !g ? null : ownFail ? 'fail' : g.warned_elements > WARN_FRACTION * mesh.num_elements ? 'warn' : 'pass'
  return {
    inp, stats, deckNodes, inpText, files,
    dof: { reported: mesh.dof ?? null, expected: 3 * deckNodes, summaryNodes: mesh.num_nodes },
    verdict: { reported: g?.verdict ?? null, recomputed, reasons, consistent_with_rules: ownVerdict === (g?.verdict ?? null) },
  }
}

export const failedChecks = (r: OracleResult) => r.checks.filter((c) => c.status === 'fail').map((c) => ({ name: c.name, expected: c.expected, actual: c.actual, detail: c.detail }))
export const oracleStatus = (r: OracleResult): Outcome['status'] | 'error' => (r.status === 'error' ? 'error' : r.status === 'fail' ? 'fail' : r.status === 'skip' ? 'skip' : 'pass')

/** Record a row whose outcome was computed outside runRow (one mesh feeds several rows). */
export function addRow(meta: RowMeta & { test: string }, o: Omit<Outcome, 'status'> & { status: ResultRow['status'] }, seconds = 0): ResultRow {
  return results.add({
    id: meta.id, feature: meta.feature, geometry: meta.geometry, mode: meta.mode,
    command: meta.command ?? `tests/agentic/run.sh ${LANE} --grep '${meta.test}'`,
    status: o.status, expected: o.expected ?? null, actual: o.actual ?? null, metrics: { seconds, ...(o.metrics ?? {}) },
    evidence: o.evidence ?? [], notes: o.notes ?? '',
  })
}

export function row(test: string, id: string, feature: string, geometry: string, mode: RowMeta['mode'], fn: (attempt: number) => Promise<Outcome>) {
  return runRow(results, { id, feature, geometry, mode, command: `tests/agentic/run.sh ${LANE} --grep '${test}'` }, fn, {
    onError: async (e, attempt) => {
      const d = mode === 'server' || mode === 'pwa' ? await drivers.get(mode)?.catch(() => null) : null
      const ev = d?.page ? await captureFailure(d.page, d.watcher ?? null, EVID, `${id}-attempt${attempt}`, { error: String((e as Error)?.stack ?? e) }) : []
      if (mode === 'pwa' && d?.page?.isClosed()) await resetDriver('pwa')
      return ev
    },
  })
}

export { entry }

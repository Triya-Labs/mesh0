/** Shared plumbing of the mesh-controls lane (2B): drivers for both modes kept for one test file, corpus import per
 * (mode, geometry), locator → EntityRef with fingerprint, meshing with exports on disk, the local probe, and result rows.
 *
 * Modes: MESH0_QA_MODES=server,pwa (default both). Scratch files: tests/agentic/suites/mesh_controls/.cache (ignored).
 * Rows: docs/qa-audit/raw/mesh_controls.json via the harness writer; every row id starts with `mesh_controls/<area>/<ID>`
 * and its test is named `<area>/<ID>`, so `tests/agentic/run.sh mesh_controls --grep <area>/<ID>` re-runs it. */
import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { after } from 'node:test'
import {
  acquire, asTessellation, BROWSER_LOCK, importWeb, budgetFor, corpusFile, EVIDENCE, entry, locate, pwaDriver, ROOT, runOracle, runRow, serverDriver, laneResults,
  type CorpusEntry, type Driver, type DriverJob, type EntityRef, type GeometryTopology, type Locator, type MeshSettings, type MeshSummary, type Outcome, type Release, type ResultRow,
} from '../../harness/index.ts'
import type { Tessellation } from '../../../../apps/web/src/lib/m0b.ts'
import { fingerprintOf } from '../../../../apps/web/src/engine/remap.ts'
import type { HealingSettings } from '../../../../apps/web/src/lib/types.ts'

export const LANE = 'mesh_controls'
export const HERE = import.meta.dirname
export const SCRATCH = resolve(HERE, '.cache')
export const EVID = resolve(EVIDENCE, LANE)
export const results = laneResults(LANE)

type Mode = 'server' | 'pwa'
export const MODES: Mode[] = (process.env.MESH0_QA_MODES ?? 'server,pwa').split(',').map((s) => s.trim()).filter((s): s is Mode => s === 'server' || s === 'pwa')

// ---- drivers (one of each per test file) ------------------------------------------------------------------

const live = new Map<Mode, Promise<Driver>>()
let browserLock: Release | null = null
export function driver(mode: Mode): Promise<Driver> {
  if (!live.has(mode)) {
    live.set(mode, (async () => {
      if (mode === 'server') return serverDriver()
      browserLock ??= await acquire(BROWSER_LOCK)
      return pwaDriver()
    })())
  }
  return live.get(mode)!
}
after(async () => {
  for (const p of live.values()) await (await p.catch(() => null))?.close().catch(() => undefined)
  live.clear()
  browserLock?.()
  browserLock = null
})

/** Run fn once per mode (sequentially: the PWA and the server compete for the same 4 cores otherwise). */
export async function eachMode(fn: (d: Driver, mode: Mode) => Promise<void>): Promise<void> {
  for (const m of MODES) await fn(await driver(m), m)
}

// ---- corpus geometry per (mode, id) ------------------------------------------------------------------------

export interface Geo {
  ok: boolean
  error: string | null
  pid: string
  e: CorpusEntry
  topo: GeometryTopology | null
  tess: Tessellation | null
  seconds: number
  /** the project's settings right after import (createMesh stores the settings it was sent, so read them only once) */
  settings0: MeshSettings | null
}

const geos = new Map<string, Promise<Geo>>()
/** Import a corpus file into a fresh project (cached per mode, geometry and format). */
export function geometry(d: Driver, id: string, format?: string): Promise<Geo> {
  const key = `${d.label}/${id}/${format ?? ''}`
  if (!geos.has(key)) geos.set(key, importFresh(d, id, format))
  return geos.get(key)!
}

export async function importFresh(d: Driver, id: string, format?: string, healing?: Partial<HealingSettings>): Promise<Geo> {
  const e = entry(id)
  const p = await d.createProject(`${LANE} ${id}`)
  const t0 = performance.now()
  if (healing) {
    const s = await d.getSettings(p.id)
    await d.putSettings(p.id, { ...s, healing: { ...s.healing, ...healing } })
  }
  const job = await d.importGeometry(p.id, corpusFile(e, format), budgetFor(d.mode, e))
  const seconds = (performance.now() - t0) / 1000
  if (job.status !== 'succeeded') return { ok: false, error: `import ${job.status}: ${job.error ?? job.message ?? ''}`.trim(), pid: p.id, e, topo: null, tess: null, seconds, settings0: null }
  const topo = await d.topology(p.id)
  const tess = asTessellation(await d.tessellation(p.id))
  return { ok: true, error: null, pid: p.id, e, topo, tess, seconds, settings0: await d.getSettings(p.id) }
}

/** The row outcome for a feature that cannot be tested because its geometry did not import. */
export function blocked(g: Geo, expected: unknown = null): Outcome {
  return { status: 'fail', expected, actual: { blocked_by: g.error }, notes: `blocked_by: ${g.e.id} geometry import failed (${g.error})` }
}

// ---- entity references -----------------------------------------------------------------------------------

export function tagOf(g: Geo, loc: Locator | string): number {
  const l = typeof loc === 'string' ? g.e.locators?.[loc] : loc
  if (!l) throw new Error(`${g.e.id} has no locator ${String(loc)}`)
  return locate(g.topo!, l, g.tess).tag
}

/** EntityRef with the fingerprint the app's store would attach (engine/remap.ts:fingerprintOf). */
export function refOf(topo: GeometryTopology, dim: 0 | 1 | 2 | 3, tag: number): EntityRef {
  return { dim, tag, fingerprint: fingerprintOf(topo, dim, tag) }
}

export function ref(g: Geo, loc: Locator | string): EntityRef {
  const l = typeof loc === 'string' ? g.e.locators?.[loc] : loc
  if (!l) throw new Error(`${g.e.id} has no locator ${String(loc)}`)
  return refOf(g.topo!, l.dim, locate(g.topo!, l, g.tess).tag)
}

// ---- settings builders -----------------------------------------------------------------------------------

let seq = 0
const uid = (p: string) => `${p}_${++seq}`

export function sizing(kind: 'body' | 'face' | 'edge' | 'vertex', entities: EntityRef[], size: number, extra: Partial<MeshSettings['sizing_controls'][number]> = {}) {
  return { id: uid('siz'), name: `${kind} ${size}`, enabled: true, kind, entities, element_size: size, growth_rate: 1.2, influence_distance: null, num_divisions: null, ...extra }
}
export function inflation(scope: 'faces' | 'body', entities: EntityRef[], o: { first: number; growth: number; layers: number; method: 'prism_layers' | 'graded_refinement' }) {
  return { id: uid('inf'), name: `${o.method} ${scope}`, enabled: true, scope, entities, first_layer_thickness: o.first, growth_rate: o.growth, num_layers: o.layers, method: o.method }
}

/** The project's settings as they were right after import (no controls), deep-copied, with overrides applied to
 * global_settings. */
export async function defaults(d: Driver, g: Geo, global: Partial<MeshSettings['global_settings']> = {}): Promise<MeshSettings> {
  const s = structuredClone(g.settings0 ?? (await d.getSettings(g.pid)))
  s.global_settings = { ...s.global_settings, ...global }
  return s
}

// ---- meshing and exports ---------------------------------------------------------------------------------

export interface Meshed {
  job: DriverJob
  mesh: MeshSummary | null
  inp: string | null
  msh: string | null
  seconds: number
  error: string | null
}

/** Mesh, then write the .inp and the binary .msh under .cache/<mode>/<name>. */
export async function meshFiles(d: Driver, g: Geo, name: string, s: MeshSettings, opts: { msh?: boolean; budgetMs?: number } = {}): Promise<Meshed> {
  const t0 = performance.now()
  const { job, mesh } = await d.meshAndWait(g.pid, name, s, opts.budgetMs ?? budgetFor(d.mode, g.e))
  const seconds = (performance.now() - t0) / 1000
  if (!mesh) return { job, mesh, inp: null, msh: null, seconds, error: `mesh ${job.status}: ${job.error ?? job.message ?? ''}`.trim() }
  const dir = resolve(SCRATCH, d.label, g.e.id)
  mkdirSync(dir, { recursive: true })
  const safe = name.replace(/[^\w.-]+/g, '_')
  const inp = resolve(dir, `${safe}.inp`)
  writeFileSync(inp, await d.exportText(g.pid, mesh.id, 'inp'))
  let msh: string | null = null
  if (opts.msh !== false) {
    msh = resolve(dir, `${safe}.msh`)
    const bytes = await exportBinary(d, g.pid, mesh.id, 'msh')
    if (mshSizeT(bytes) === 4) {
      // gmsh-wasm (32-bit) writes size_t as 4 bytes; 64-bit gmsh refuses such a file (see the msh_export rows), so the
      // probe reads an ASCII copy written by gmsh-wasm itself
      writeFileSync(resolve(dir, `${safe}.wasm32.msh`), bytes)
      writeFileSync(msh, await wasmMshToAscii(bytes))
    } else writeFileSync(msh, bytes)
  }
  return { job, mesh, inp, msh, seconds, error: null }
}

/** sizeof(size_t) declared by a binary MSH 4.1 header ("$MeshFormat\n4.1 1 <size_t>"), or null for ASCII / other. */
export function mshSizeT(bytes: Uint8Array): number | null {
  const head = Buffer.from(bytes.subarray(0, 64)).toString('latin1')
  const m = /\$MeshFormat\s+([\d.]+)\s+(\d)\s+(\d+)/.exec(head)
  return m && m[2] === '1' ? Number(m[3]) : null
}

let wasm: Promise<Record<string, any>> | null = null // eslint-disable-line @typescript-eslint/no-explicit-any
/** Re-write a gmsh-wasm binary .msh as ASCII with gmsh-wasm in Node (the measurement tool, not the product path). */
export async function wasmMshToAscii(bytes: Uint8Array): Promise<Uint8Array> {
  wasm ??= importWeb<{ default: (o: object) => Promise<Record<string, any>> }>('@loumalouomega/gmsh-wasm').then((m) => m.default({ print: () => undefined, printErr: () => undefined })) // eslint-disable-line @typescript-eslint/no-explicit-any
  const g = await wasm
  g.initialize()
  g.option.setNumber('General.Terminal', 0)
  try {
    try { g.FS.mkdirTree('/qa') } catch { /* exists */ }
    g.FS.writeFile('/qa/in.msh', bytes)
    g.open('/qa/in.msh')
    g.option.setNumber('Mesh.SaveAll', 1)
    g.option.setNumber('Mesh.Binary', 0)
    g.write('/qa/out.msh')
    return g.FS.readFile('/qa/out.msh') as Uint8Array
  } finally {
    g.finalize()
  }
}

/** A binary export. The harness's exportText decodes as text, which corrupts mesh0's binary .msh; the server is read
 * over HTTP and the PWA through the app's own download() with the Blob's bytes. */
export async function exportBinary(d: Driver, pid: string, mid: string, fmt: string): Promise<Uint8Array> {
  if (d.mode === 'server') {
    const r = await fetch(`${d.target.url}/api/projects/${pid}/meshes/${mid}/export/${fmt}`)
    if (!r.ok) throw new Error(`export ${fmt}: HTTP ${r.status} ${await r.text()}`)
    return new Uint8Array(await r.arrayBuffer())
  }
  const b64 = await d.page!.evaluate(async ({ pid, mid, fmt }) => {
    const w = window as unknown as { __mesh0QA?: { api: { download(p: string, m: string, f: string): Promise<void> } } }
    const src = '/src/lib/api.ts'
    const api = w.__mesh0QA?.api ?? (await import(/* @vite-ignore */ src)).api
    const create = URL.createObjectURL
    const click = HTMLAnchorElement.prototype.click
    let blob: Blob | null = null
    URL.createObjectURL = (b: Blob | MediaSource) => { if (b instanceof Blob) blob = b; return create.call(URL, b) }
    HTMLAnchorElement.prototype.click = function () { /* no file dialog */ }
    try { await api.download(pid, mid, fmt) } finally { URL.createObjectURL = create; HTMLAnchorElement.prototype.click = click }
    if (!blob) throw new Error('download() produced no Blob')
    const u = new Uint8Array(await (blob as Blob).arrayBuffer())
    let s = ''
    for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode(...u.subarray(i, i + 0x8000))
    return btoa(s)
  }, { pid, mid, fmt })
  return new Uint8Array(Buffer.from(b64, 'base64'))
}

// ---- local probe (probe.py) ------------------------------------------------------------------------------

export interface Stats { n: number; min: number; p10: number; median: number; mean: number; p90: number; max: number }
export type ProbeResult = Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any

/** Run probe.py on a .msh with a list of queries; one result per query, in order. */
export async function probe(msh: string, queries: Record<string, unknown>[], timeoutMs = 120_000): Promise<ProbeResult[]> {
  return (await probeAll({ msh, queries }, timeoutMs)).results
}

/** Deck queries of probe.py (deck_sets, deck_nodes_in_box) on an .inp. */
export async function deckProbe(inp: string, queries: Record<string, unknown>[]): Promise<ProbeResult[]> {
  return (await probeAll({ inp, deck_queries: queries })).deck
}

function probeAll(input: Record<string, unknown>, timeoutMs = 120_000): Promise<{ results: ProbeResult[]; deck: ProbeResult[] }> {
  return new Promise((done, fail) => {
    const child = spawn(process.env.MESH0_QA_PYTHON ?? 'python3', ['-m', 'tests.agentic.suites.mesh_controls.probe'], { cwd: ROOT, stdio: ['pipe', 'pipe', 'pipe'] })
    let out = '', err = ''
    const timer = setTimeout(() => child.kill('SIGKILL'), timeoutMs)
    child.stdout.on('data', (b: Buffer) => { out += b })
    child.stderr.on('data', (b: Buffer) => { err = (err + b).slice(-4000) })
    child.on('close', (code) => {
      clearTimeout(timer)
      try {
        const r = JSON.parse(out)
        if (r.error) return fail(new Error(`probe: ${r.error}`))
        const bad = [...r.results, ...(r.deck ?? [])].find((x: ProbeResult) => x.error)
        if (bad) return fail(new Error(`probe query ${bad.kind}: ${bad.error}`))
        done({ results: r.results, deck: r.deck ?? [] })
      } catch {
        fail(new Error(`probe exit ${code}: ${out.slice(0, 500)} ${err}`))
      }
    })
    child.stdin.end(JSON.stringify(input))
  })
}

/** inp_validate graded on the named checks only (2C owns the rest); the others' failures go to notes. */
export async function validateDeck(inp: string, expect: Record<string, unknown>, checks: string[]) {
  const r = await runOracle('inp_validate', { inp, expect, quality: false })
  if (r.status === 'error') throw new Error(`inp_validate: ${r.error}`)
  const mine = r.checks.filter((c) => checks.includes(c.name))
  const missing = checks.filter((n) => !r.checks.some((c) => c.name === n))
  const failed = mine.filter((c) => c.status === 'fail')
  const others = r.checks.filter((c) => !checks.includes(c.name) && c.status === 'fail').map((c) => c.name)
  return { ok: failed.length === 0, failed, mine, missing, others, stats: (r as Record<string, unknown>).stats }
}

// ---- rows ----------------------------------------------------------------------------------------------

export function rowId(area: string, geometry: string, variant: string, mode: string): string {
  return [LANE, area, geometry, variant, mode].filter(Boolean).join('/')
}

/** Record one row; the command re-runs the test `<area>/<geometry>` that produced it. */
export function row(area: string, geometry: string, variant: string, d: Driver, feature: string, fn: () => Promise<Outcome>): Promise<ResultRow> {
  const id = rowId(area, geometry, variant, d.label)
  return runRow(results, { id, feature, geometry, mode: d.label, command: `tests/agentic/run.sh ${LANE} --grep ${area}/${geometry}` }, async () => {
    const o = await fn()
    if (o.status === 'fail' && !o.evidence?.length) {
      mkdirSync(EVID, { recursive: true })
      const path = resolve(EVID, `${id.slice(LANE.length + 1).replace(/\//g, '__')}.json`)
      writeFileSync(path, JSON.stringify({ id, expected: o.expected ?? null, actual: o.actual ?? null, notes: o.notes ?? '' }, null, 2) + '\n')
      return { ...o, evidence: [path] }
    }
    return o
  })
}

export const within = (v: number | null | undefined, lo: number, hi: number) => v != null && Number.isFinite(v) && v >= lo && v <= hi
export const rel = (a: number, b: number) => Math.abs(a - b) / Math.max(Math.abs(b), 1e-30)
export const r4 = (v: number | null | undefined) => (v == null ? null : Number(v.toPrecision(4)))
export function brief(s: Stats | null | undefined) {
  return s ? { n: s.n, min: r4(s.min), median: r4(s.median), p90: r4(s.p90), max: r4(s.max) } : null
}

/** Lane 2A (import and healing): shared plumbing for the suite's test files.
 *
 * One driver per mode per test file (server: own uvicorn; pwa: Chromium on Vite dev holding the browser lock), opened
 * lazily and closed in `after`. Every check is a result row in docs/qa-audit/raw/import_healing.json through runRow.
 * Ground truth comes from tests/corpus/manifest.json and is graded by the Python oracles (geometry, locate); this file
 * only reshapes their checks into rows. Product disagreements are `fail` rows, never worked around.
 *
 * Env: MESH0_QA_MODES=server,pwa (default both). */
import { resolve } from 'node:path'
import { after } from 'node:test'
import {
  acquire, BROWSER_LOCK, captureFailure, corpusFile, EVIDENCE, laneResults, locate, pwaDriver, runOracle, runRow, serverDriver,
  type CorpusEntry, type Driver, type DriverJob, type GeometryTopology, type HealingSettings, type Locator, type OracleCheck,
  type OracleResult, type Outcome, type Release, type ResultRow, type RowMeta,
} from '../../harness/index.ts'
import { fingerprintOf } from '../../../../apps/web/src/engine/remap.ts'
import type { EntityRef } from '../../../../apps/web/src/lib/types.ts'

export const LANE = 'import_healing'
export const results = laneResults(LANE)
export const EVID = resolve(EVIDENCE, LANE)
export type Mode = 'server' | 'pwa'
export const MODES: Mode[] = ((process.env.MESH0_QA_MODES ?? 'server,pwa').split(',').map((s) => s.trim()).filter(Boolean)) as Mode[]

// ---- drivers --------------------------------------------------------------------------------------------------

const drivers = new Map<Mode, Promise<Driver>>()
let browserRelease: Release | null = null

/** The file's driver for a mode, started on first use. The PWA driver holds the browser lock until `after`. */
export function driver(mode: Mode): Promise<Driver> {
  let d = drivers.get(mode)
  if (!d) {
    d = (async () => {
      if (mode === 'server') return serverDriver()
      browserRelease ??= await acquire(BROWSER_LOCK)
      return pwaDriver()
    })()
    drivers.set(mode, d)
    d.catch(() => drivers.delete(mode)) // a failed boot is retried by the next test
  }
  return d
}

after(async () => {
  for (const d of drivers.values()) await d.then((x) => x.close()).catch(() => undefined)
  drivers.clear()
  browserRelease?.()
  browserRelease = null
})

// ---- rows -----------------------------------------------------------------------------------------------------

/** `tests/agentic/run.sh import_healing --grep "<test name>"` reruns the node test that wrote the row. */
export const rerun = (testName: string) => `tests/agentic/run.sh ${LANE} --grep ${JSON.stringify(testName)}`

export function meta(feature: string, geometry: string, mode: Mode, test: string, variant?: string): RowMeta {
  return { id: [LANE, feature, geometry, variant, mode].filter(Boolean).join('/'), feature, geometry, mode, command: rerun(test) }
}

/** runRow with failure evidence: a PWA screenshot and the page's console/worker events. */
export function row(m: RowMeta, d: Driver | null, fn: (attempt: number) => Promise<Outcome>): Promise<ResultRow> {
  return runRow(results, m, fn, {
    onError: async (e, attempt) => captureFailure(d?.page ?? null, d?.watcher ?? null, EVID, `${m.id.replaceAll('/', '__')}.attempt${attempt}`, {
      error: String((e as Error)?.stack ?? e), target_logs: d?.target.logs().slice(-6000),
    }),
  })
}

/** A fail row for a feature that cannot be graded because an earlier step failed (brief: status fail, blocked_by). */
export function blocked(m: RowMeta, blockedBy: string, expected: unknown, actual: unknown = null): ResultRow {
  return results.add({ ...m, command: m.command ?? rerun(m.id), status: 'fail', expected, actual, metrics: {}, evidence: [], notes: `blocked_by: ${blockedBy}` })
}

/** A known_gap row (STEP body names, NS_ tags, BRepCheck). */
export function knownGap(m: RowMeta, why: string): ResultRow {
  return results.add({ ...m, command: m.command ?? rerun(m.id), status: 'known_gap', expected: null, actual: null, metrics: {}, evidence: [], notes: why })
}

/** Reduce oracle checks (selected by name) to a row outcome: any fail -> fail; all skip or none -> skip. */
export function fromChecks(checks: OracleCheck[], select: (name: string) => boolean, extra: Partial<Outcome> = {}): Outcome {
  const cs = checks.filter((c) => select(c.name))
  const failed = cs.filter((c) => c.status === 'fail')
  const graded = cs.filter((c) => c.status !== 'skip')
  const status = failed.length ? 'fail' : graded.length ? 'pass' : 'skip'
  const pick = (k: 'expected' | 'actual') => Object.fromEntries(cs.map((c) => [c.name, c[k] ?? null]))
  const notes = [
    failed.length ? `failed: ${failed.map((c) => `${c.name}${c.detail ? ` (${c.detail})` : ''}`).join('; ')}` : '',
    !cs.length ? 'no oracle check applies (no truth for this feature)' : '',
    extra.notes ?? '',
  ].filter(Boolean).join('\n')
  return { status, expected: pick('expected'), actual: pick('actual'), ...extra, notes }
}

/** An oracle that could not decide is a harness error (runRow retries it once). */
export function decided(r: OracleResult): OracleResult {
  if (r.status === 'error') throw new Error(`oracle ${r.oracle} error: ${r.error}`)
  return r
}

// ---- product calls --------------------------------------------------------------------------------------------

export interface Imported {
  d: Driver
  pid: string
  job: DriverJob
  topo: GeometryTopology | null
  tess: ArrayBuffer | null
  seconds: number
}

/** New project, upload one corpus file, wait (budget from the manifest), fetch topology and tessellation. */
export async function importFile(d: Driver, e: CorpusEntry, format: string, budgetMs: number): Promise<Imported> {
  const p = await d.createProject(`${e.id} ${format} ${d.label}`)
  const t0 = performance.now()
  const job = await d.importGeometry(p.id, corpusFile(e, format), budgetMs)
  const seconds = (performance.now() - t0) / 1000
  if (job.status !== 'succeeded') return { d, pid: p.id, job, topo: null, tess: null, seconds }
  return { d, pid: p.id, job, topo: await d.topology(p.id), tess: await d.tessellation(p.id), seconds }
}

/** Re-heal / re-import with the project's healing settings patched (the API takes the whole HealingSettings). */
export async function reprocess(d: Driver, pid: string, patch: Partial<HealingSettings>, budgetMs: number): Promise<{ job: DriverJob; topo: GeometryTopology | null; healing: HealingSettings }> {
  const s = await d.getSettings(pid)
  const healing = { ...s.healing, ...patch } as HealingSettings
  const started = await d.reprocessGeometry(pid, healing)
  const job = await d.waitJob(started.id, budgetMs)
  return { job, topo: job.status === 'succeeded' ? await d.topology(pid) : null, healing }
}

/** Locator -> EntityRef with the app's own fingerprint (as the UI builds references). */
export function refOf(topo: GeometryTopology, tess: ArrayBuffer | null, loc: Locator): EntityRef {
  const l = locate(topo, loc, tess)
  return { dim: l.dim, tag: l.tag, fingerprint: fingerprintOf(topo, l.dim, l.tag) }
}

/** Manifest tolerances use other names than the geometry oracle; translate the ones that map. */
export function oracleTolerances(e: CorpusEntry): Record<string, unknown> {
  const t = { ...(e.tolerances ?? {}) } as Record<string, unknown>
  if (t.centroid_abs_frac_diag != null) t.centroid_rel = t.centroid_abs_frac_diag
  if (t.angle_deg != null) t.angle_abs = t.angle_deg
  return t
}

export function geometryOracle(topo: GeometryTopology, e: CorpusEntry, extra: Record<string, unknown> = {}, truth: Record<string, unknown> = e.truth): Promise<OracleResult> {
  return runOracle('geometry', { topology: topo, truth, tolerances: oracleTolerances(e), ...extra }).then(decided)
}

/** Short, row-sized summary of a topology report. */
export function topoSummary(t: GeometryTopology | null): Record<string, unknown> | null {
  if (!t) return null
  return {
    bodies: t.bodies.length, faces: t.faces.length, edges: t.edges.length, vertices: t.vertices.length,
    volumes: t.bodies.map((b) => +b.volume.toPrecision(10)), area: t.stats?.area ?? null,
    source_units: t.source_units ?? null, scale_applied: t.scale_applied ?? null, units: t.units,
    warnings: t.warnings, small_features: t.small_features.length,
    interfaces: t.interfaces.map((i) => ({ kind: i.kind, area: i.area, volume: i.volume, tied: !!i.tied, faces: i.face_tags.length })),
    gaps: t.gaps.map((g) => g.distance),
    operations: t.operations ?? [],
  }
}

export const jobSummary = (j: DriverJob) => ({ status: j.status, error: j.error ?? null, message: j.message ?? null })

/** The page's broken-state events since the last clear (PWA only): worker errors, crashes, page errors. */
export function pageErrors(d: Driver): string[] {
  return (d.watcher?.errors() ?? []).map((e) => `${e.kind}: ${e.text}`.slice(0, 400))
}

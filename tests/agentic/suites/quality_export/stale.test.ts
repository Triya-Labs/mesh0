/** Lane 2C: out-of-date (stale) mesh flag through API state, both modes. The rule is the app's own pure function
 * (apps/web/src/lib/meshStatus.ts: geometry hash differs, or the settings snapshot differs ignoring display-only
 * fields), imported read-only and fed with what each backend stores: project.geometry.hash, mesh.geometry_hash and
 * mesh.settings. A01: settings change, revert, display-only change, re-heal, remesh. E01: Replace v1 -> v2, remesh. */
import { describe, test as it } from 'node:test'
import { meshStaleness } from '../../../../apps/web/src/lib/meshStatus.ts'
import { corpusFile, entry, type MeshSettings, type MeshSummary, type Mode } from '../../harness/index.ts'
import { addRow, driver, importEntry, MODES, resetDriver, withGlobal } from './common.ts'

interface Step { name: string; expected: unknown; actual: unknown; ok: boolean; notes?: string }

async function attempt2(mode: Mode, fn: () => Promise<Step[]>): Promise<{ steps: Step[]; notes: string; seconds: number } | { error: string }> {
  const errs: string[] = []
  for (let a = 1; a <= 2; a++) {
    const t0 = performance.now()
    try {
      const steps = await fn()
      return { steps, notes: a === 2 ? `flaky: ${errs[0]}` : '', seconds: (performance.now() - t0) / 1000 }
    } catch (e) {
      errs.push(`attempt ${a}: ${String((e as Error)?.stack ?? e).slice(0, 1500)}`)
      await resetDriver(mode)
    }
  }
  return { error: errs.join('\n') }
}

const flag = (m: Pick<MeshSummary, 'settings' | 'geometry_hash'>, hash: string | null | undefined, s: MeshSettings) => {
  const r = meshStaleness(m, hash, s)
  return { outOfDate: r.outOfDate, geometryChanged: r.geometryChanged, settingsChanged: r.settingsChanged, reasons: r.reasons }
}

async function scenarioA01(mode: Mode): Promise<Step[]> {
  const d = await driver(mode)
  const e = entry('A01')
  const im = await importEntry(d, e, 'step')
  if (im.job.status !== 'succeeded') throw new Error(`A01 import ${im.job.status}: ${im.job.error}`)
  const steps: Step[] = []
  const s0 = withGlobal(await d.getSettings(im.pid), { fineness: 0.3 }) // coarse: the scenario meshes twice
  await d.putSettings(im.pid, s0)
  const { mesh: m0 } = await d.meshAndWait(im.pid, 'm0', s0)
  if (!m0) throw new Error('A01 mesh failed')
  const h0 = (await d.project(im.pid)).geometry?.hash
  steps.push({ name: 'hash_recorded', expected: { mesh_geometry_hash: h0 }, actual: { mesh_geometry_hash: m0.geometry_hash ?? null }, ok: !!h0 && m0.geometry_hash === h0 })
  let cur = await d.getSettings(im.pid)
  let f = flag(m0, h0, cur)
  steps.push({ name: 'fresh_after_mesh', expected: { outOfDate: false }, actual: f, ok: !f.outOfDate })

  cur = await d.putSettings(im.pid, withGlobal(cur, { fineness: 0.6 }))
  f = flag(m0, (await d.project(im.pid)).geometry?.hash, cur)
  steps.push({ name: 'settings_change', expected: { outOfDate: true, settingsChanged: true, geometryChanged: false, reasons: ['Global mesh settings changed'] }, actual: f, ok: f.outOfDate && f.settingsChanged && !f.geometryChanged && f.reasons.includes('Global mesh settings changed') })

  cur = await d.putSettings(im.pid, withGlobal(cur, { fineness: 0.3 }))
  f = flag(m0, (await d.project(im.pid)).geometry?.hash, cur)
  steps.push({ name: 'settings_revert', expected: { outOfDate: false }, actual: f, ok: !f.outOfDate })

  cur = await d.putSettings(im.pid, withGlobal(cur, { threads: cur.global_settings.threads === 1 ? 2 : 1 }))
  f = flag(m0, (await d.project(im.pid)).geometry?.hash, cur)
  steps.push({ name: 'display_only_change', expected: { outOfDate: false, why: 'thread count does not change the mesh' }, actual: f, ok: !f.outOfDate })

  const healing = { ...cur.healing, tolerance: cur.healing.tolerance === 1e-6 ? 1e-7 : 1e-6 }
  const rj = await d.reprocessGeometry(im.pid, healing)
  const rd = await d.waitJob(rj.id, d.defaultBudgetMs)
  if (rd.status !== 'succeeded') throw new Error(`re-heal ${rd.status}: ${rd.error}`)
  const h1 = (await d.project(im.pid)).geometry?.hash
  cur = await d.getSettings(im.pid)
  f = flag(m0, h1, cur)
  steps.push({ name: 'reheal_marks_stale', expected: { hash_changed: true, outOfDate: true, geometryChanged: true }, actual: { hash_changed: h1 !== h0, ...f }, ok: h1 !== h0 && f.outOfDate && f.geometryChanged })

  const { mesh: m1 } = await d.meshAndWait(im.pid, 'm1', cur)
  if (!m1) throw new Error('A01 remesh failed')
  const f1 = flag(m1, h1, await d.getSettings(im.pid))
  const f0 = flag(m0, h1, await d.getSettings(im.pid))
  steps.push({ name: 'remesh_clears', expected: { new_mesh_outOfDate: false, old_mesh_outOfDate: true }, actual: { new_mesh: f1, old_mesh: f0, m1_hash: m1.geometry_hash === h1 }, ok: !f1.outOfDate && f0.outOfDate && m1.geometry_hash === h1 })
  return steps
}

async function scenarioE01(mode: Mode): Promise<Step[]> {
  const d = await driver(mode)
  const e = entry('E01')
  const im = await importEntry(d, e, 'step_v1')
  if (im.job.status !== 'succeeded') throw new Error(`E01 v1 import ${im.job.status}: ${im.job.error}`)
  const steps: Step[] = []
  const s0 = withGlobal(await d.getSettings(im.pid), { fineness: 0.3 })
  await d.putSettings(im.pid, s0)
  const { mesh: m0 } = await d.meshAndWait(im.pid, 'v1', s0)
  if (!m0) throw new Error('E01 v1 mesh failed')
  const h0 = (await d.project(im.pid)).geometry?.hash
  const rj = await d.importGeometry(im.pid, corpusFile(e, 'step_v2'))
  if (rj.status !== 'succeeded') throw new Error(`E01 replace ${rj.status}: ${rj.error}`)
  const p1 = await d.project(im.pid)
  const cur = await d.getSettings(im.pid)
  const f = flag(m0, p1.geometry?.hash, cur)
  steps.push({ name: 'replace_marks_stale', expected: { hash_changed: true, outOfDate: true, geometryChanged: true, mapping_report: 'present (reason replace)' }, actual: { hash_changed: p1.geometry?.hash !== h0, mapping_reason: p1.geometry?.mapping?.reason ?? null, ...f }, ok: p1.geometry?.hash !== h0 && f.outOfDate && f.geometryChanged && p1.geometry?.mapping?.reason === 'replace' })
  const { mesh: m1 } = await d.meshAndWait(im.pid, 'v2', cur)
  if (!m1) throw new Error('E01 v2 mesh failed')
  const f1 = flag(m1, (await d.project(im.pid)).geometry?.hash, await d.getSettings(im.pid))
  steps.push({ name: 'remesh_clears', expected: { outOfDate: false }, actual: f1, ok: !f1.outOfDate })
  return steps
}

for (const mode of MODES) {
  describe(`quality_export stale ${mode}`, () => {
    for (const [geo, fn] of [['A01', scenarioA01], ['E01', scenarioE01]] as const) {
      const test = `quality_export/stale/${geo}/${mode}`
      it(test, async () => {
        const r = await attempt2(mode, () => fn(mode))
        if ('error' in r) {
          addRow({ test, id: `quality_export/${geo}/${mode}/ui.stale`, feature: 'ui.stale', geometry: geo, mode }, { status: 'error', notes: r.error })
          return
        }
        for (const s of r.steps) {
          addRow({ test, id: `quality_export/${geo}/${mode}/ui.stale/${s.name}`, feature: 'ui.stale', geometry: geo, mode }, { status: s.ok ? (r.notes ? 'flaky' : 'pass') : 'fail', expected: s.expected, actual: s.actual, notes: [s.notes ?? '', r.notes].filter(Boolean).join('\n') }, r.seconds)
        }
      })
    }
  })
}

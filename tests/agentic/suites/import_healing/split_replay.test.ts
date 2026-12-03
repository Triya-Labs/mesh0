/** Lane 2A: split by plane with each `keep`, and its re-application after a re-heal, a unit change and a geometry
 * replace (v1 → v2), in each mode.
 *
 * A split is an operation in the mesh settings, applied by rebuilding the geometry (reprocess), as the app's Apply
 * button does. Expected piece volumes are the manifest's scenarios (A01) or analytic (a plane through a prism). After
 * replay the operation must report `applied`, the pieces must be the same, and a replace must report the operation as
 * found (kept / remapped) in the mapping report. Settings files: tests/corpus/E/E0x.settings.json (op body by locator). */
import { test } from 'node:test'
import { budgetFor, corpusFile, entry, type CorpusEntry, type GeometryTopology, type HealingSettings, type Locator, type Outcome } from '../../harness/index.ts'
import type { SplitOperation } from '../../../../apps/web/src/lib/types.ts'
import { blocked, driver, importFile, jobSummary, meta, MODES, refOf, reprocess, row, topoSummary, type Imported, type Mode } from './common.ts'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { CORPUS } from '../../harness/index.ts'

type Truth = Record<string, any>
type Keep = SplitOperation['keep']
const near = (a: number, b: number, rel = 1e-6) => Math.abs(a - b) <= rel * Math.max(Math.abs(a), Math.abs(b), 1e-300)
const vols = (t: GeometryTopology) => t.bodies.map((b) => b.volume).sort((a, b) => a - b)

function splitOp(t: GeometryTopology, tess: ArrayBuffer | null, body: Locator, point: number[], normal: number[], keep: Keep, id = 'op_split'): SplitOperation {
  return { id, name: `Split ${id}`, kind: 'split', enabled: true, body: refOf(t, tess, body), point, normal, keep, scale: t.scale_applied ?? 1, outdated: false }
}

/** Save the operations and rebuild the geometry with them (the app's Apply). */
async function applyOps(mode: Mode, imp: Imported, ops: SplitOperation[], e: CorpusEntry, patch: Partial<HealingSettings> = {}) {
  const s = await imp.d.getSettings(imp.pid)
  await imp.d.putSettings(imp.pid, { ...s, operations: ops })
  return reprocess(imp.d, imp.pid, patch, budgetFor(mode, e))
}

interface SplitExpect { bodies: number; volumes: number[]; shared_faces?: number }

function gradeSplit(t: GeometryTopology | null, want: SplitExpect, opId: string, note = ''): Outcome {
  if (!t) return { status: 'fail', expected: want, actual: null, notes: 'no topology after the rebuild' }
  const op = (t.operations ?? []).find((o) => o.id === opId)
  const got = { bodies: t.bodies.length, volumes: vols(t), op_status: op?.status ?? null, op_message: op?.message ?? null, shared_faces: t.interfaces.filter((i) => i.kind === 'contact' && !i.tied).reduce((s, i) => s + i.face_tags.length, 0) }
  const wantV = [...want.volumes].sort((a, b) => a - b)
  const bad: string[] = []
  // 'remapped': applied to the body found again under another tag (worker/operations.py)
  if (got.op_status !== 'applied' && got.op_status !== 'remapped') bad.push(`operation status ${got.op_status} (${got.op_message ?? ''})`)
  if (got.bodies !== want.bodies) bad.push(`bodies ${got.bodies} ≠ ${want.bodies}`)
  if (got.volumes.length !== wantV.length || got.volumes.some((v, k) => !near(v, wantV[k]))) bad.push(`volumes ${JSON.stringify(got.volumes)} ≠ ${JSON.stringify(wantV)}`)
  if (want.shared_faces != null && got.shared_faces !== want.shared_faces) bad.push(`shared cut faces ${got.shared_faces} ≠ ${want.shared_faces}`)
  return { status: bad.length ? 'fail' : 'pass', expected: { ...want, op_status: 'applied | remapped' }, actual: got, notes: [bad.join('; '), note].filter(Boolean).join('\n') }
}

/** Import, apply one split, grade it; returns the import for replay steps (null when blocked). */
async function splitCase(mode: Mode, e: CorpusEntry, variant: string, testName: string, make: (imp: Imported) => SplitOperation, want: SplitExpect, note = ''): Promise<Imported | null> {
  const d = await driver(mode)
  let imp: Imported | null = null
  let ok = false
  await row(meta('split.plane', e.id, mode, testName, variant), d, async () => {
    imp = await importFile(d, e, Object.keys(e.files)[0], budgetFor(mode, e))
    if (!imp.topo) return { status: imp.job.status === 'timeout' ? 'timeout' : 'fail', expected: want, actual: jobSummary(imp.job), notes: 'blocked_by: import' }
    const op = make(imp)
    const r = await applyOps(mode, imp, [op], e)
    if (r.job.status !== 'succeeded') return { status: r.job.status === 'timeout' ? 'timeout' : 'fail', expected: want, actual: jobSummary(r.job) }
    const o = gradeSplit(r.topo, want, op.id, note)
    ok = o.status === 'pass'
    return o
  })
  return ok ? imp : null
}

function aCases(mode: Mode) {
  const A01 = entry('A01'), A06 = entry('A06')
  const sc = (A01.truth as Truth).scenarios
  const L1 = A01.locators!, L6 = A06.locators!

  test(`split A01 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `split A01 ${mode}`
    const mid = sc.split_mid, pos = sc.split_keep_positive
    const imp = await splitCase(mode, A01, 'keep_both_z50', name, (i) => splitOp(i.topo!, i.tess, L1[mid.op.body], mid.op.point, mid.op.normal, 'both'), mid.expect)
    await splitCase(mode, A01, 'keep_positive_z30', name, (i) => splitOp(i.topo!, i.tess, L1[pos.op.body], pos.op.point, pos.op.normal, 'positive'), pos.expect)
    await splitCase(mode, A01, 'keep_negative_z30', name, (i) => splitOp(i.topo!, i.tess, L1[pos.op.body], pos.op.point, pos.op.normal, 'negative'), { bodies: 1, volumes: [300_000] }, 'analytic: 100 × 100 × 30')

    // replay of the keep-both split after a re-heal and after a change of model unit
    const d = await driver(mode)
    const steps: { variant: string; patch: Partial<HealingSettings>; want: SplitExpect; note: string }[] = [
      { variant: 'reheal_tolerance_1e-6', patch: { tolerance: 1e-6 }, want: mid.expect, note: 're-heal with another tolerance: the split is replayed unchanged' },
      { variant: 'reheal_healing_off', patch: { enabled: false }, want: mid.expect, note: 're-heal with healing off: the split is replayed unchanged' },
      { variant: 'unit_target_m', patch: { target_unit: 'm' }, want: { bodies: 2, volumes: [5e-4, 5e-4], shared_faces: 1 }, note: 'model unit metre: the split point follows the scale (z = 0.05 m), halves of 1e-3 m³' },
      { variant: 'unit_scale_factor_2', patch: { scale_factor: 2 }, want: { bodies: 2, volumes: [4e6, 4e6], shared_faces: 1 }, note: 'scale 2: the split point follows (z = 100), halves of 8e6 mm³' },
    ]
    for (const s of steps) {
      const m = meta('split.replay', 'A01', mode, name, s.variant)
      if (!imp) { blocked(m, 'split.plane A01 keep_both_z50 did not pass', s.want); continue }
      await row(m, d, async () => {
        const defaults = (await d.getSettings(imp.pid)).healing
        const r = await reprocess(d, imp.pid, { ...defaults, enabled: true, tolerance: 1e-8, target_unit: 'mm', scale_factor: 1, ...s.patch }, budgetFor(mode, A01))
        if (r.job.status !== 'succeeded') return { status: r.job.status === 'timeout' ? 'timeout' : 'fail', expected: s.want, actual: jobSummary(r.job) }
        const o = gradeSplit(r.topo, s.want, 'op_split', s.note)
        const mapping = (await d.project(imp.pid)).geometry?.mapping
        const opItems = (mapping?.items ?? []).filter((i) => i.owner_kind === 'operation')
        const lost = opItems.filter((i) => i.status === 'unmatched' || i.status === 'ambiguous')
        return { ...o, status: lost.length ? 'fail' : o.status, actual: { ...(o.actual as object), mapping_counts: mapping?.counts ?? null, operation_items: opItems }, notes: [o.notes, lost.length ? `mapping report loses the split: ${JSON.stringify(lost)}` : ''].filter(Boolean).join('\n') }
      })
    }
  })

  test(`split A06 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `split A06 ${mode}`
    await splitCase(mode, A06, 'keep_both_x50', name, (i) => splitOp(i.topo!, i.tess, L6.body, [50, 10, 10], [1, 0, 0], 'both'), { bodies: 2, volumes: [20_000, 60_000], shared_faces: 1 }, 'analytic: 20 × 20 section, 50 / 150 mm')
    await splitCase(mode, A06, 'keep_negative_x150', name, (i) => splitOp(i.topo!, i.tess, L6.body, [150, 10, 10], [1, 0, 0], 'negative'), { bodies: 1, volumes: [60_000] }, 'analytic: the 150 mm on the -x side')
    await splitCase(mode, A06, 'keep_positive_oblique', name, (i) => splitOp(i.topo!, i.tess, L6.body, [100, 10, 10], [1, 1, 0], 'positive'), { bodies: 1, volumes: [40_000] }, 'analytic: an oblique plane through the centroid halves the bar (point symmetry)')
  })
}

function d02Cases(mode: Mode) {
  const D02 = entry('D02')
  test(`split D02 unit ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `split D02 unit ${mode}`
    const V = (D02.truth as Truth).volume as number
    const imp = await splitCase(mode, D02, 'keep_both_mid', name, (i) => splitOp(i.topo!, i.tess, D02.locators!.body, [50.8, 50.8, 50.8], [0, 0, 1], 'both'), { bodies: 2, volumes: [V / 2, V / 2], shared_faces: 1 }, 'inch cube, split at mid-height (50.8 mm)')
    const d = await driver(mode)
    const u = (D02.truth as Truth).units.overrides as { healing: Partial<HealingSettings>; expect: { volume: number } }[]
    for (const [k, o] of u.entries()) {
      const variant = `unit_${Object.entries(o.healing).map(([a, b]) => `${a}=${b}`).join('_')}`
      const want: SplitExpect = { bodies: 2, volumes: [o.expect.volume / 2, o.expect.volume / 2], shared_faces: 1 }
      const m = meta('split.replay', 'D02', mode, name, variant)
      if (!imp) { blocked(m, 'split.plane D02 keep_both_mid did not pass', want); continue }
      await row(m, d, async () => {
        const defaults = (await d.getSettings(imp.pid)).healing
        const r = await reprocess(d, imp.pid, { ...defaults, source_unit: 'auto', scale_factor: 1, ...o.healing }, budgetFor(mode, D02))
        if (r.job.status !== 'succeeded') return { status: r.job.status === 'timeout' ? 'timeout' : 'fail', expected: want, actual: jobSummary(r.job) }
        const out = gradeSplit(r.topo, want, 'op_split', `manifest override ${k}: the split point follows the unit change and still halves the cube`)
        const sc = r.topo?.scale_applied ?? null
        const unitIgnored = sc != null && o.healing.source_unit != null && Math.abs(sc - (o.expect as any).scale_applied) > 1e-9
        return { ...out, actual: { ...(out.actual as object), scale_applied: sc }, notes: [out.notes, unitIgnored ? `the unit override itself did not take effect (scale_applied ${sc}, expected ${(o.expect as any).scale_applied}); see units.scale/D02 override rows` : ''].filter(Boolean).join('\n') }
      })
    }
  })
}

/** E01–E03: the settings file's split, applied on v1, replayed on v2 after Replace. */
function eCases(mode: Mode) {
  for (const id of ['E01', 'E02', 'E03']) {
    const e = entry(id)
    test(`split ${id} replace ${mode}`, { timeout: 10 * 60_000 }, async () => {
      const name = `split ${id} replace ${mode}`
      const d = await driver(mode)
      const file = JSON.parse(readFileSync(resolve(CORPUS, (e.truth as Truth).remap?.settings ?? `E/${id}.settings.json`), 'utf8'))
      const op0 = file.settings.operations[0]
      const tr = e.truth as Truth
      let imp: Imported | null = null
      let v1Pieces: GeometryTopology | null = null
      const want: SplitExpect = { bodies: tr.bodies + 1, volumes: [] }
      await row(meta('split.plane', id, mode, name, 'v1'), d, async () => {
        imp = await importFile(d, e, 'step_v1', budgetFor(mode, e))
        if (!imp.topo) return { status: imp.job.status === 'timeout' ? 'timeout' : 'fail', expected: 'v1 imports', actual: jobSummary(imp.job) }
        const op: SplitOperation = { ...splitOp(imp.topo, imp.tess, op0.body.locator, op0.point, op0.normal, op0.keep, op0.id), name: op0.name }
        const r = await applyOps(mode, imp, [op], e)
        if (!r.topo) return { status: r.job.status === 'timeout' ? 'timeout' : 'fail', expected: want, actual: jobSummary(r.job) }
        v1Pieces = r.topo
        const total = vols(r.topo).reduce((s, v) => s + v, 0)
        const o = gradeSplit(r.topo, { ...want, volumes: vols(r.topo) }, op0.id)
        const volOk = near(total, tr.volume, 1e-6)
        const cut = r.topo.bodies.some((b) => op0.normal[0] === 1 && (Math.abs(b.bbox[3] - op0.point[0]) < 1e-4 || Math.abs(b.bbox[0] - op0.point[0]) < 1e-4))
        return { ...o, status: o.status === 'pass' && volOk && cut ? 'pass' : 'fail', expected: { bodies: want.bodies, total_volume: tr.volume, a_piece_bounded_by_the_plane: `x = ${op0.point[0]}` }, actual: { ...(o.actual as object), total_volume: total }, notes: [o.notes, volOk ? '' : 'piece volumes do not sum to the part', cut ? '' : 'no piece ends at the plane'].filter(Boolean).join('\n') }
      })
      const m = meta('split.replay', id, mode, name, 'replace_v2')
      const i = imp as Imported | null
      if (!i || !v1Pieces) return void blocked(m, `split.plane ${id} v1 did not pass`, 'split replayed on v2')
      await row(m, d, async () => {
        const job = await d.importGeometry(i.pid, corpusFile(e, 'step_v2'), budgetFor(mode, e))
        if (job.status !== 'succeeded') return { status: job.status === 'timeout' ? 'timeout' : 'fail', expected: 'v2 replace succeeds', actual: jobSummary(job) }
        const t = await d.topology(i.pid)
        const a = v1Pieces!
        // pieces that must not change: E02 / E03 are the same geometry (all pieces); E01 moves a hole beyond the plane
        const leftOf = (g: GeometryTopology) => g.bodies.filter((b) => b.bbox[3] <= op0.point[0] + 1e-4).map((b) => b.volume).sort((x, y) => x - y)
        const same = id === 'E01' ? leftOf(a) : vols(a)
        const now = id === 'E01' ? leftOf(t) : vols(t)
        const o = gradeSplit(t, { bodies: tr.bodies + 1, volumes: id === 'E01' ? vols(t) : same }, op0.id)
        const piecesOk = same.length === now.length && same.every((v, k) => near(v, now[k]))
        const mapping = (await d.project(i.pid)).geometry?.mapping
        const opItems = (mapping?.items ?? []).filter((x) => x.owner_kind === 'operation')
        const lost = opItems.filter((x) => x.status === 'unmatched' || x.status === 'ambiguous')
        const ok = o.status === 'pass' && piecesOk && !lost.length && mapping?.reason === 'replace'
        return {
          status: ok ? 'pass' : 'fail',
          expected: { bodies: tr.bodies + 1, op_status: 'applied | remapped', unchanged_pieces: same, operation_in_mapping: 'kept or remapped (not listed when kept)', mapping_reason: 'replace' },
          actual: { ...(o.actual as object), unchanged_pieces: now, mapping_reason: mapping?.reason ?? null, mapping_counts: mapping?.counts ?? null, operation_items: opItems, report: topoSummary(t) },
          notes: [o.notes, piecesOk ? '' : 'pieces changed although their geometry did not', lost.length ? `mapping report loses the split: ${JSON.stringify(lost)}` : '', mapping?.reason === 'replace' ? '' : `mapping reason ${mapping?.reason}`].filter(Boolean).join('\n'),
        }
      })
    })
  }
}

for (const mode of MODES) {
  aCases(mode)
  d02Cases(mode)
  eCases(mode)
}

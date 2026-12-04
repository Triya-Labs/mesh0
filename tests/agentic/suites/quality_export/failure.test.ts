/** Lane 2C: meshing failure diagnosis and the retry options, both modes.
 *  F01 (self-intersecting): the mesh fails cleanly within budget with job.result.diagnostics (message, category, hint,
 *      failing faces); the named faces are the bottom face or a side face that pierces it (z < 0), checked by geometry,
 *      not tag. Each retry the Diagnostics card offers is replayed through the API exactly as the card builds it
 *      (components/workspace/Diagnostics.tsx): other 3D algorithms, a face sizing at the suggested size on the failing
 *      faces, a finer face sizing on them for intersections ("local_size"), stronger healing (re-heal). A retry passes when it ends in a terminal state within budget and either
 *      meshes a valid deck or fails again with diagnostics. The "raise the defeature threshold" retry is withdrawn from
 *      the card (Milestone 2 D2, F-28): its rows report "not offered".
 *  F02 (edge-only contact), F04 (1000:1 needle): default mesh must not fail; if it does, diagnostics must be present.
 *  B04 (pin hole + sliver): the re-heal retries the card offers rebuild the geometry and mesh, and must not make the
 *      working default mesh fail; a withdrawn retry reports "not offered". */
import { describe, test as it } from 'node:test'
import type { JobDiagnostics } from '../../../../apps/web/src/lib/types.ts'
import { budgetFor, entry, type DriverJob, type GeometryTopology, type MeshSettings, type Mode } from '../../harness/index.ts'
import { addRow, driver, failedChecks, importEntry, MODES, resetDriver, tagOf, validateMesh, type Imported } from './common.ts'

type Outcome = { status: 'pass' | 'fail'; expected: unknown; actual: unknown; notes?: string; metrics?: Record<string, number | string | null> }
type Rows = Record<string, Outcome>

const diag = (j: DriverJob | null) => ((j?.result as { diagnostics?: JobDiagnostics } | null)?.diagnostics ?? null)

function diagnosticsShape(j: DriverJob): { ok: boolean; problems: string[] } {
  const d = diag(j)
  const problems: string[] = []
  if (j.status !== 'failed') problems.push(`job status ${j.status}, expected failed`)
  if (!d) problems.push('no job.result.diagnostics')
  else {
    if (!d.message) problems.push('empty message')
    if (!d.hint) problems.push('empty hint')
    if (!d.category) problems.push('no category')
    if (!d.entities?.some((e) => e.dim === 2)) problems.push('no failing face named')
  }
  return { ok: !problems.length, problems }
}

/** The Diagnostics card's retries, as settings / healing changes (Diagnostics.tsx retries()). */
function retryPlans(s: MeshSettings, topo: GeometryTopology, d: JobDiagnostics | null) {
  const gs = s.global_settings
  const h = s.healing
  const faces = (d?.entities ?? []).filter((e) => e.dim === 2)
  const plans: { key: string; kind: 'mesh' | 'reheal'; settings?: MeshSettings; healing?: MeshSettings['healing']; disabled?: string }[] = []
  for (const a of (['delaunay', 'hxt', 'frontal'] as const).filter((x) => x !== gs.algorithm_3d)) {
    plans.push({ key: `algo-${a}`, kind: 'mesh', settings: { ...structuredClone(s), global_settings: { ...gs, algorithm_3d: a } } })
  }
  const size = topo.suggested?.max_size ?? null
  const coarsen = structuredClone(s)
  coarsen.sizing_controls.push({ id: 'siz_qa_coarsen', name: 'Coarsen failing faces', enabled: true, kind: 'face', entities: faces.map((f) => ({ dim: 2, tag: f.tag })), element_size: Number(Number(size).toPrecision(3)), growth_rate: 1.2 } as MeshSettings['sizing_controls'][number])
  plans.push({ key: 'coarsen', kind: 'mesh', settings: coarsen, disabled: !faces.length ? 'no failing faces named' : !size ? 'no suggested size' : undefined })
  // the card's replacement for the defeature retry on intersections: a finer face sizing on the named faces
  // (Diagnostics.tsx "Refine the failing faces": global size / LOCAL_SIZE_DIVISOR = 10, growth 1.2)
  if (d?.category === 'intersection') {
    const local = structuredClone(s)
    local.sizing_controls.push({ id: 'siz_qa_local', name: 'Refine failing faces', enabled: true, kind: 'face', entities: faces.map((f) => ({ dim: 2, tag: f.tag })), element_size: Number((Number(size) / 10).toPrecision(3)), growth_rate: 1.2 } as MeshSettings['sizing_controls'][number])
    plans.push({ key: 'local_size', kind: 'mesh', settings: local, disabled: !faces.length ? 'no failing faces named' : !size ? 'no suggested size' : undefined })
  }
  // D2: the card no longer offers "Raise the defeature threshold" (it only raised the size floor; F-28)
  plans.push({ key: 'defeature', kind: 'reheal', disabled: 'withdrawn from the Diagnostics card (no real defeaturing; it only raised the size floor)' })
  const allOn = h.enabled && h.fix_degenerated && h.fix_small_edges && h.fix_small_faces && h.sew_faces && h.make_solids
  const tol = allOn ? Math.min(1e-3, h.tolerance * 10) : h.tolerance
  plans.push({ key: 'heal', kind: 'reheal', healing: { ...h, enabled: true, fix_degenerated: true, fix_small_edges: true, fix_small_faces: true, sew_faces: true, make_solids: true, tolerance: tol }, disabled: allOn && tol <= h.tolerance ? 'tolerance already at the cap' : undefined })
  return plans
}

async function runRetry(mode: Mode, im: Imported, base: MeshSettings, plan: ReturnType<typeof retryPlans>[number], geo: string, test: string): Promise<Outcome> {
  const d = await driver(mode)
  const e = entry(geo)
  const t0 = performance.now()
  let settings = plan.settings ?? structuredClone(base)
  if (plan.kind === 'reheal') {
    const rj = await d.reprocessGeometry(im.pid, plan.healing!)
    const rd = await d.waitJob(rj.id, budgetFor(mode, e))
    if (rd.status !== 'succeeded') return { status: rd.status === 'failed' && rd.error ? 'pass' : 'fail', expected: 'terminal state within budget; a clean error if the rebuild fails', actual: { reheal: rd.status, error: rd.error }, notes: 'the rebuild itself failed' }
    settings = { ...(await d.getSettings(im.pid)), healing: plan.healing! }
  }
  const { job, mesh } = await d.meshAndWait(im.pid, `retry ${plan.key}`, settings, budgetFor(mode, e))
  const seconds = (performance.now() - t0) / 1000
  if (job.status === 'timeout') return { status: 'fail', expected: 'terminal state within budget', actual: { status: 'timeout', status_after_cancel: job.status_after_cancel }, metrics: { seconds } }
  if (!mesh) {
    const sh = diagnosticsShape(job)
    return { status: sh.ok ? 'pass' : 'fail', expected: 'meshes a valid deck, or fails again with diagnostics', actual: { meshed: false, category: diag(job)?.category ?? null, problems: sh.problems, error: String(job.error ?? '').slice(0, 300) }, metrics: { seconds } }
  }
  const v = await validateMesh(d, im.pid, mesh, `${test}-${plan.key}`)
  const fails = failedChecks(v.inp).filter((c) => c.name !== 'coincident_nodes_vs_summary')
  const solid = Object.keys(mesh.element_counts).some((t) => t.startsWith('C3D'))
  const wantSolid = settings.global_settings.element_type === 'tetrahedral' || settings.global_settings.element_type === 'hexahedral'
  if (wantSolid && !solid) fails.unshift({ name: 'solid_elements', expected: 'C3D* elements for a volume mesh', actual: mesh.element_counts, detail: `job succeeded with no volume elements; warnings: ${mesh.warnings.join(' | ')}` })
  return {
    status: fails.length ? 'fail' : 'pass', expected: 'meshes a valid deck, or fails again with diagnostics',
    actual: { meshed: true, elements: mesh.num_elements, element_counts: mesh.element_counts, verdict: mesh.gates?.verdict ?? null, deck_failures: fails, min_edge: minEdge(v) },
    notes: wantSolid && !solid ? 'a volume mesh request ended as succeeded with only shell elements (the volume got no elements) and gate verdict ' + (mesh.gates?.verdict ?? '?') : '',
    metrics: { seconds, elements: mesh.num_elements, min_edge: minEdge(v) },
  }
}

function minEdge(v: Awaited<ReturnType<typeof validateMesh>>): number | null {
  return ((v.stats.info ?? {}) as { min_edge?: number }).min_edge ?? null
}

async function f01(mode: Mode, test: string): Promise<Rows> {
  const d = await driver(mode)
  const e = entry('F01')
  const rows: Rows = {}
  const im = await importEntry(d, e)
  if (im.job.status !== 'succeeded') {
    const o: Outcome = { status: 'fail', expected: 'geometry imports (the failure is in 3D meshing)', actual: { import: im.job.status, error: im.job.error }, notes: 'blocked_by: import' }
    return { 'mesh.failure_diagnosis': o, 'mesh.failure_retry': o }
  }
  const s = await d.getSettings(im.pid)
  const t0 = performance.now()
  const { job } = await d.meshAndWait(im.pid, 'default', s, budgetFor(mode, e))
  const seconds = (performance.now() - t0) / 1000
  const sh = diagnosticsShape(job)
  const dg = diag(job)
  const bottom = tagOf(im, e.locators!.bottom)
  const named = (dg?.entities ?? []).filter((x) => x.dim === 2).map((x) => im.topo!.faces.find((f) => f.tag === x.tag))
  const plausible = named.filter((f) => f && (f.tag === bottom || f.bbox[2] < -1e-6))
  rows['mesh.failure_diagnosis'] = {
    status: sh.ok && plausible.length > 0 && job.status === 'failed' ? 'pass' : 'fail',
    expected: { status: 'failed (not timeout, not succeeded)', diagnostics: 'message, category, hint', faces: 'bottom face or a side face piercing it (bbox z < 0)' },
    actual: { status: job.status, category: dg?.category ?? null, entities: dg?.entities ?? null, point: dg?.point ?? null, bottom_tag: bottom, named_face_bboxes: named.map((f) => f && { tag: f.tag, bbox: f.bbox }), problems: sh.problems, message: dg?.message },
    metrics: { seconds },
  }
  for (const plan of retryPlans(s, im.topo!, dg)) {
    if (plan.disabled) {
      rows[`mesh.failure_retry/${plan.key}`] = { status: 'pass', expected: 'option offered or disabled with a reason', actual: { offered: false, disabled: plan.disabled } }
      continue
    }
    // every retry starts from the original geometry: a fresh import of the same file (same engine, same tags), so a
    // previous re-heal does not leak into the next retry
    const fresh = await importEntry(d, e)
    rows[`mesh.failure_retry/${plan.key}`] = await runRetry(mode, fresh, await d.getSettings(fresh.pid), plan, 'F01', test)
  }
  return rows
}

async function mustMesh(mode: Mode, geo: string, test: string): Promise<Rows> {
  const d = await driver(mode)
  const e = entry(geo)
  const im = await importEntry(d, e)
  if (im.job.status !== 'succeeded') return { 'mesh.failure_diagnosis': { status: 'fail', expected: 'imports and meshes', actual: { import: im.job.status, error: im.job.error }, notes: 'blocked_by: import' } }
  const s = await d.getSettings(im.pid)
  const t0 = performance.now()
  const { job, mesh } = await d.meshAndWait(im.pid, 'default', s, budgetFor(mode, e))
  const seconds = (performance.now() - t0) / 1000
  const rows: Rows = {}
  if (mesh) rows['mesh.failure_diagnosis'] = { status: 'pass', expected: 'default mesh succeeds (no failure to diagnose)', actual: { status: job.status, elements: mesh.num_elements, verdict: mesh.gates?.verdict }, metrics: { seconds, elements: mesh.num_elements } }
  else {
    const sh = diagnosticsShape(job)
    rows['mesh.failure_diagnosis'] = { status: 'fail', expected: 'default mesh succeeds', actual: { status: job.status, diagnostics: diag(job), diagnostics_complete: sh.ok, problems: sh.problems, error: String(job.error ?? '').slice(0, 300) }, metrics: { seconds } }
  }
  if (geo === 'B04') {
    const base = mesh ? await validateMesh(d, im.pid, mesh, `${test}-default`) : null
    const before = base ? minEdge(base) : null
    for (const plan of retryPlans(s, im.topo!, diag(job)).filter((p) => p.kind === 'reheal')) {
      if (plan.disabled) {
        rows[`mesh.failure_retry/${plan.key}`] = { status: 'pass', expected: 'option offered or disabled with a reason', actual: { offered: false, disabled: plan.disabled } }
        continue
      }
      const fresh = await importEntry(d, e)
      const o = await runRetry(mode, fresh, await d.getSettings(fresh.pid), plan, geo, test)
      const after = (o.actual as { min_edge?: number | null })?.min_edge ?? null
      if (mesh && o.status === 'pass' && (o.actual as { meshed?: boolean })?.meshed === false) {
        o.status = 'fail'
        o.notes = `the default mesh succeeds, but the "${plan.key}" retry makes the same geometry fail to mesh`
      } else if (plan.key === 'defeature' && o.status === 'pass' && before != null && after != null && after < before * 0.98) {
        o.status = 'fail'
        o.notes = `raising small_feature_fraction ${s.healing.small_feature_fraction} -> ${plan.healing!.small_feature_fraction} made the smallest edge smaller (${before.toFixed(4)} -> ${after.toFixed(4)})`
      }
      o.expected = { ...(o.expected as object ?? {}), ...(plan.key === 'defeature' ? { min_edge_not_below: before, small_feature_fraction: plan.healing!.small_feature_fraction } : {}) } as unknown
      rows[`mesh.failure_retry/${plan.key}`] = o
    }
  }
  return rows
}

const CASES: [string, (m: Mode, t: string) => Promise<Rows>][] = [
  ['F01', f01],
  ['F02', (m, t) => mustMesh(m, 'F02', t)],
  ['F04', (m, t) => mustMesh(m, 'F04', t)],
  ['B04', (m, t) => mustMesh(m, 'B04', t)],
]

for (const mode of MODES) {
  describe(`quality_export failure ${mode}`, () => {
    for (const [geo, fn] of CASES) {
      const test = `quality_export/failure/${geo}/${mode}`
      it(test, async () => {
        const errs: string[] = []
        for (let a = 1; a <= 2; a++) {
          const t0 = performance.now()
          try {
            const rows = await fn(mode, test)
            const secs = (performance.now() - t0) / 1000
            for (const [k, o] of Object.entries(rows)) {
              addRow({ test, id: `quality_export/${geo}/${mode}/${k}`, feature: k.split('/')[0], geometry: geo, mode }, { ...o, status: a === 2 && o.status === 'pass' ? 'flaky' : o.status, notes: [o.notes ?? '', a === 2 ? errs[0] : ''].filter(Boolean).join('\n') }, Number(o.metrics?.seconds ?? secs))
            }
            return
          } catch (e) {
            errs.push(`attempt ${a}: ${String((e as Error)?.stack ?? e).slice(0, 1500)}`)
            await resetDriver(mode)
          }
        }
        addRow({ test, id: `quality_export/${geo}/${mode}/mesh.failure_diagnosis`, feature: 'mesh.failure_diagnosis', geometry: geo, mode }, { status: 'error', notes: errs.join('\n') })
      })
    }
  })
}

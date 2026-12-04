/** Lane 2E, part 4: replace / re-heal parity on the E pairs. Both modes run the same steps on v1: resolve the pair's
 * canonical settings (E0x.settings.json, every reference given by a locator) to tags with harness/locate.ts and the
 * app's own fingerprint function, apply the split and re-heal, then replace v1 with v2. The mapping reports after the
 * re-heal and after the replace, the topology after replace and the default mesh after replace go through
 * `oracles/parity` (mapping statuses exact by owner and dim). Whether each status is *right* is graded by lane 2B
 * against `truth.remap`; here only server vs PWA agreement is graded. Re-run: run.sh pwa_parity --grep remap */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { after, describe, test } from 'node:test'
import { fingerprintOf } from '../../../../apps/web/src/engine/remap.ts'
import {
  asTessellation, budgetFor, CORPUS, corpusFile, entry, laneResults, locate, runOracle, runRow, withBrowserLock,
  type Driver, type EntityRef, type GeometryTopology, type Locator, type MeshSettings,
} from '../../harness/index.ts'
import { closeBrowser, deterministic, LANE, pwaSlot, rerun, round, serverSlot } from './common.ts'

const results = laneResults(LANE)
const server = serverSlot()
const pwa = pwaSlot()
after(async () => { await Promise.all([server.close(), pwa.close()]); await closeBrowser() })

interface Named { name: string; locator: Locator }
interface PairSettings { settings: Record<string, unknown> & { operations?: (Record<string, unknown> & { body: Named })[] } }

function refOf(topo: GeometryTopology, tess: ArrayBuffer, n: Named): EntityRef {
  const { dim, tag } = locate(topo, n.locator, asTessellation(tess))
  return { dim, tag, fingerprint: fingerprintOf(topo as never, dim, tag) }
}

interface RemapRun {
  steps: Record<string, string>
  reheal: unknown
  replace: unknown
  topology: GeometryTopology | null
  mesh: unknown
  errors: string[]
}

async function pairRun(d: Driver, gid: string): Promise<RemapRun> {
  const e = entry(gid)
  const budget = budgetFor(d.mode, e)
  const spec = JSON.parse(readFileSync(resolve(CORPUS, e.files.settings.path), 'utf8')) as PairSettings
  const raw = spec.settings as Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
  const out: RemapRun = { steps: {}, reheal: null, replace: null, topology: null, mesh: null, errors: [] }
  const p = await d.createProject(`2E remap ${gid} ${d.label}`)
  const v1 = corpusFile(e, 'step_v1')
  const j1 = await d.importGeometry(p.id, { name: v1.name, bytes: v1.bytes }, budget)
  out.steps.import_v1 = j1.status
  if (j1.status !== 'succeeded') { out.errors.push(`v1: ${j1.error}`); return out }

  // 1. split on v1 as imported (operations resolve on v1 without operations)
  let topo = await d.topology(p.id)
  let tess = await d.tessellation(p.id)
  const base = await d.getSettings(p.id)
  const healing = { ...base.healing, ...(raw.healing ?? {}), body_groups: [] }
  const ops = (raw.operations ?? []).map((op: Record<string, any>) => ({ enabled: true, ...op, body: refOf(topo, tess, op.body), scale: topo.scale_applied ?? 1 })) // eslint-disable-line @typescript-eslint/no-explicit-any
  // deterministic mode for the after-replace mesh, like the v1 mesh of the parity scenario (M2 plan §5.1)
  let s: MeshSettings = { ...base, global_settings: { ...base.global_settings, ...(raw.global_settings ?? {}), deterministic: true }, healing, operations: ops }
  await d.putSettings(p.id, s)
  const j2 = await d.waitJob((await d.reprocessGeometry(p.id, healing)).id, budget)
  out.steps.split = j2.status
  if (j2.status !== 'succeeded') { out.errors.push(`split: ${j2.error}`); return out }

  // 2. every other reference resolves on v1 with the split applied
  topo = await d.topology(p.id)
  tess = await d.tessellation(p.id)
  const refs = (list: Named[] = []) => list.map((n) => refOf(topo, tess, n))
  const groups = (raw.healing?.body_groups ?? []).map((g: { id: string; name: string; bodies: Named[] }) => ({ ...g, bodies: refs(g.bodies) }))
  s = {
    ...(await d.getSettings(p.id)),
    healing: { ...healing, body_groups: groups },
    sizing_controls: (raw.sizing_controls ?? []).map((c: Record<string, any>) => ({ enabled: true, growth_rate: 1.2, influence_distance: null, num_divisions: null, ...c, entities: refs(c.entities) })), // eslint-disable-line @typescript-eslint/no-explicit-any
    inflation_controls: (raw.inflation_controls ?? []).map((c: Record<string, any>) => ({ enabled: true, growth_rate: 1.2, method: 'prism_layers', ...c, entities: refs(c.entities) })), // eslint-disable-line @typescript-eslint/no-explicit-any
    named_selections: (raw.named_selections ?? []).map((c: Record<string, any>) => ({ color: null, ...c, entities: refs(c.entities) })), // eslint-disable-line @typescript-eslint/no-explicit-any
    virtual_topology: (raw.virtual_topology ?? []).map((v: Record<string, any>) => ({ id: v.id, name: v.name, dim: v.dim, tags: refs(v.entities).map((r) => r.tag) })), // eslint-disable-line @typescript-eslint/no-explicit-any
    bodies: refs(raw.bodies).map((r) => r.tag),
  }
  await d.putSettings(p.id, s)
  // 3. re-heal with the body groups: the first mapping report (reason reheal)
  const j3 = await d.waitJob((await d.reprocessGeometry(p.id, s.healing)).id, budget)
  out.steps.reheal = j3.status
  out.reheal = (await d.project(p.id)).geometry?.mapping ?? null
  if (j3.status !== 'succeeded') { out.errors.push(`reheal: ${j3.error}`); return out }
  // 4. replace v1 with v2 (reason replace)
  const v2 = corpusFile(e, 'step_v2')
  const j4 = await d.importGeometry(p.id, { name: v2.name, bytes: v2.bytes }, budget)
  out.steps.replace = j4.status
  out.replace = (await d.project(p.id)).geometry?.mapping ?? null
  if (j4.status !== 'succeeded') { out.errors.push(`replace: ${j4.error}`); return out }
  out.topology = await d.topology(p.id)
  // 5. mesh v2 with the remapped settings
  const { job, mesh } = await d.meshAndWait(p.id, `${gid} v2`, deterministic(await d.getSettings(p.id)), budget)
  out.steps.mesh_v2 = job.status
  out.mesh = mesh
  if (job.status !== 'succeeded') out.errors.push(`mesh v2: ${job.error}`)
  return out
}

describe('replace / re-heal parity (E pairs)', () => {
  for (const gid of ['E01', 'E02', 'E03', 'E04']) {
    const name = `remap ${gid}`
    test(name, { timeout: 20 * 60_000 }, async () => {
      const runs: Partial<Record<'server' | 'pwa', RemapRun>> = {}
      for (const [mode, slot] of [['server', server], ['pwa', pwa]] as const) {
        const work = () => runRow(results, { id: `${LANE}/remap/${gid}/${mode}`, feature: 'remap.report', geometry: gid, mode, command: rerun(name) }, async () => {
          const t0 = performance.now()
          const r = await pairRun(await slot.get(), gid)
          runs[mode] = r
          const counts = (m: unknown) => (m as { counts?: unknown } | null)?.counts ?? null
          // product failures are rows, not throws: a step that failed is a fail row with its message
          return {
            status: !r.errors.length ? 'pass' : Object.values(r.steps).every((x) => x === 'succeeded' || x === 'timeout') ? 'timeout' : 'fail',
            expected: { steps: 'import v1, split, re-heal with groups, replace with v2, mesh v2: all succeed' },
            actual: { steps: r.steps, reheal_counts: counts(r.reheal), replace_counts: counts(r.replace), errors: r.errors },
            metrics: { total_s: round((performance.now() - t0) / 1000), elements: (r.mesh as { num_elements?: number } | null)?.num_elements ?? null },
            notes: r.errors.join('\n'),
          }
        })
        if (mode === 'pwa') await withBrowserLock(work)
        else await work()
      }
      await runRow(results, { id: `${LANE}/remap-parity/${gid}/pwa`, feature: 'remap.report', geometry: gid, mode: 'pwa', command: rerun(name) }, async () => {
        const a = runs.server, b = runs.pwa
        if (!a || !b) return { status: 'skip', notes: 'a side did not run (see remap rows)' }
        const diffs: string[] = []
        for (const k of new Set([...Object.keys(a.steps), ...Object.keys(b.steps)])) if (a.steps[k] !== b.steps[k]) diffs.push(`step ${k}: server ${a.steps[k]} vs pwa ${b.steps[k]}`)
        const checks: unknown[] = []
        for (const [label, ma, mb] of [['reheal', a.reheal, b.reheal], ['replace', a.replace, b.replace]] as const) {
          if (ma == null && mb == null) continue
          const o = await runOracle('parity', { a: { mode: 'server', mapping: ma ?? {} }, b: { mode: 'pwa', mapping: mb ?? {} } })
          if (o.status === 'error') throw new Error(o.error)
          for (const ch of o.checks) { checks.push({ step: label, ...ch }); if (ch.status === 'fail') diffs.push(`${label} ${ch.name}: ${ch.detail || `${JSON.stringify(ch.expected)} vs ${JSON.stringify(ch.actual)}`}`.slice(0, 600)) }
        }
        if (a.topology && b.topology) {
          const o = await runOracle('parity', { a: { mode: 'server', topology: a.topology, mesh: a.mesh ?? undefined }, b: { mode: 'pwa', topology: b.topology, mesh: b.mesh ?? undefined } })
          if (o.status === 'error') throw new Error(o.error)
          for (const ch of o.checks) { checks.push({ step: 'after_replace', ...ch }); if (ch.status === 'fail') diffs.push(`after replace ${ch.name}: ${JSON.stringify(ch.expected)?.slice(0, 200)} vs ${JSON.stringify(ch.actual)?.slice(0, 200)}`) }
        }
        return {
          status: diffs.length ? 'fail' : 'pass',
          expected: { mapping: 'same status per owner and dim in both modes (reheal and replace)', topology_after_replace: 'exact', mesh_after_replace: 'elements ±10 %, verdict exact' },
          actual: { diffs, checks },
          metrics: { failed_checks: diffs.length },
          notes: diffs.slice(0, 12).join('\n'),
        }
      })
    })
  }
})

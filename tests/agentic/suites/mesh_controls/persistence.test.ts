/** 2B: control persistence across re-heal, replace and rescale (E01–E04), with the mapping report compared item by
 * item to the manifest (`truth.remap`, designed from `E/E0x.settings.json`).
 *
 * Setup per pair and mode (the settings file's `resolve` rule): import v1; resolve `operations[].body` on v1 without
 * operations; put the split and re-process; resolve every other reference on that topology (EntityRef + fingerprint,
 * as the app's store attaches them); put the full settings and re-process with the file's healing (body groups).
 *   reheal  — that last re-process: every reference must be found (kept or remapped) and still point at its locator.
 *   replace — upload v2: each manifest item's status (found = kept or remapped, unmatched, ambiguous), report counts,
 *             found references re-located on v2 by their locators, unmatched ones kept in `unresolved` with the
 *             control flagged `outdated` (nothing dropped), and the remapped settings still mesh.
 *   rescale — re-process v1 with scale_factor 2: everything found, and each reference at its locator × 2.
 * The report omits kept items, so "found" means: no item, or an item with status kept / remapped. */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { test } from 'node:test'
import { budgetFor, CORPUS, corpusFile, entry, locate, type Driver, type EntityRef, type GeometryTopology, type Locator, type MeshSettings, type Outcome } from '../../harness/index.ts'
import type { MappingItem, MappingReport, Project } from '../../../../apps/web/src/lib/types.ts'
import { driver, MODES, meshFiles, r4, refOf, row, type Geo } from './common.ts'

type Named = { name: string; locator: Locator }
interface SettingsFile {
  settings: {
    global_settings?: Record<string, unknown>
    healing?: { body_groups?: { id: string; name: string; bodies: Named[] }[] }
    sizing_controls?: (Record<string, unknown> & { id: string; entities: Named[] })[]
    inflation_controls?: (Record<string, unknown> & { id: string; entities: Named[] })[]
    named_selections?: (Record<string, unknown> & { id: string; entities: Named[] })[]
    virtual_topology?: (Record<string, unknown> & { id: string; entities: Named[] })[]
    bodies?: Named[]
    operations?: (Record<string, unknown> & { id: string; body: Named })[]
  }
  expect: { owner_kind: string; owner_id: string; ref: string; expect: 'found' | 'unmatched' | 'ambiguous'; why: string }[]
}

/** Where each named reference sits in MeshSettings, so its tag can be read back after a change. */
interface Slot { owner_kind: string; owner_id: string; ref: string; locator: Locator; read: (s: MeshSettings) => EntityRef | number | undefined; unresolved?: (s: MeshSettings) => boolean }

const ctlList = (s: MeshSettings, kind: string) => (kind === 'sizing' ? s.sizing_controls : kind === 'inflation' ? s.inflation_controls : s.named_selections) as { id: string; entities: EntityRef[]; outdated?: boolean; unresolved?: EntityRef[] }[]

function build(file: SettingsFile, base: MeshSettings, topoNoOps: GeometryTopology, tessNoOps: ArrayBuffer, topo: GeometryTopology, tess: ArrayBuffer) {
  const f = file.settings
  const at = (n: Named) => locate(topo, n.locator, tess).tag
  const r = (n: Named) => refOf(topo, n.locator.dim, at(n))
  const s: MeshSettings = structuredClone(base)
  s.global_settings = { ...s.global_settings, ...(f.global_settings ?? {}) }
  const scale = topo.scale_applied ?? 1
  s.healing = { ...s.healing, body_groups: (f.healing?.body_groups ?? []).map((g) => ({ id: g.id, name: g.name, bodies: g.bodies.map(r), scale })) }
  const ctl = (c: Record<string, unknown> & { entities: Named[] }) => ({ enabled: true, growth_rate: 1.2, ...c, entities: c.entities.map(r) })
  s.sizing_controls = (f.sizing_controls ?? []).map((c) => ({ influence_distance: null, num_divisions: null, ...ctl(c) })) as MeshSettings['sizing_controls']
  s.inflation_controls = (f.inflation_controls ?? []).map((c) => ({ method: 'prism_layers', ...ctl(c) })) as MeshSettings['inflation_controls']
  s.named_selections = (f.named_selections ?? []).map((c) => ({ color: null, ...c, entities: c.entities.map(r) })) as MeshSettings['named_selections']
  s.virtual_topology = (f.virtual_topology ?? []).map((v) => ({ id: v.id, name: String(v.name), dim: v.dim as 1 | 2, tags: v.entities.map(at) }))
  s.bodies = (f.bodies ?? []).map(at)
  s.operations = (f.operations ?? []).map((o) => ({
    id: o.id, name: String(o.name), kind: 'split' as const, enabled: true, point: o.point as number[], normal: o.normal as number[], keep: o.keep as 'both',
    body: refOf(topoNoOps, 3, locate(topoNoOps, o.body.locator, tessNoOps).tag), scale: topoNoOps.scale_applied ?? 1,
  }))

  const slots: Slot[] = []
  for (const kind of ['sizing', 'inflation', 'selection'] as const) {
    const key = kind === 'sizing' ? 'sizing_controls' : kind === 'inflation' ? 'inflation_controls' : 'named_selections'
    for (const c of f[key] ?? []) c.entities.forEach((n, i) => slots.push({
      owner_kind: kind, owner_id: c.id, ref: n.name, locator: n.locator,
      read: (x) => ctlList(x, kind).find((y) => y.id === c.id)?.entities[i],
      unresolved: (x) => { const y = ctlList(x, kind).find((z) => z.id === c.id); return !!y?.outdated && !!y.unresolved?.length },
    }))
  }
  for (const v of f.virtual_topology ?? []) v.entities.forEach((n, i) => slots.push({ owner_kind: 'virtual', owner_id: v.id, ref: n.name, locator: n.locator, read: (x) => x.virtual_topology.find((y) => y.id === v.id)?.tags[i], unresolved: (x) => !!x.virtual_topology.find((y) => y.id === v.id)?.outdated }))
  ;(f.bodies ?? []).forEach((n, i) => slots.push({ owner_kind: 'bodies', owner_id: 'bodies', ref: n.name, locator: n.locator, read: (x) => x.bodies[i] }))
  for (const o of f.operations ?? []) slots.push({ owner_kind: 'operation', owner_id: o.id, ref: o.body.name, locator: o.body.locator, read: (x) => x.operations?.find((y) => y.id === o.id)?.body, unresolved: (x) => !!x.operations?.find((y) => y.id === o.id)?.outdated })
  for (const g of f.healing?.body_groups ?? []) g.bodies.forEach((n, i) => slots.push({ owner_kind: 'body_group', owner_id: g.id, ref: n.name, locator: n.locator, read: (x) => x.healing.body_groups?.find((y) => y.id === g.id)?.bodies[i], unresolved: (x) => !!x.healing.body_groups?.find((y) => y.id === g.id)?.outdated }))
  return { settings: s, slots }
}

const tagOfSlot = (v: EntityRef | number | undefined) => (v == null ? null : typeof v === 'number' ? v : v.tag)
const scaled = (l: Locator, k: number): Locator => ({ ...l, point: l.point.map((c) => c * k) })

/** Compare a geometry change's mapping report and settings with the expectation, slot by slot. */
function grade(slots: Slot[], expectOf: (sl: Slot) => 'found' | 'unmatched' | 'ambiguous', before: MeshSettings, after: MeshSettings, report: MappingReport | null | undefined, topo: GeometryTopology, tess: ArrayBuffer, locScale: number, expectCounts: { unmatched: number; ambiguous: number }) {
  const items = report?.items ?? []
  const rows = slots.map((sl) => {
    const exp = expectOf(sl)
    const oldTag = tagOfSlot(sl.read(before))
    const dim = sl.locator.dim
    const item = items.find((it: MappingItem) => it.owner_kind === sl.owner_kind && (it.owner_id === sl.owner_id || sl.owner_kind === 'bodies') && it.dim === dim && it.old_tag === oldTag)
    const status = item?.status ?? 'kept (no item)'
    const found = !item || item.status === 'kept' || item.status === 'remapped'
    let ok = exp === 'found' ? found : item?.status === exp
    let detail = ''
    if (exp === 'found' && found) {
      // the operation's body keeps describing the body before the split; it is checked by status only
      if (sl.owner_kind !== 'operation') {
        const newTag = item?.new_tag ?? tagOfSlot(sl.read(after))
        try {
          const want = locate(topo, scaled(sl.locator, locScale), tess).tag
          if (want !== newTag) { ok = false; detail = `points at ${dim}:${newTag}, the locator resolves to ${dim}:${want}` }
        } catch (e) { detail = `locator not resolvable on the new geometry (${(e as Error).message.slice(0, 120)})` }
      }
    }
    if (exp !== 'found' && ok && sl.unresolved && !sl.unresolved(after)) { ok = false; detail = 'reported but the control is not flagged outdated / the reference is not kept in unresolved' }
    return { owner_kind: sl.owner_kind, owner_id: sl.owner_id, ref: sl.ref, expect: exp, status, old_tag: oldTag, new_tag: item?.new_tag ?? null, ok, ...(detail ? { detail } : {}) }
  })
  const counts = report?.counts ?? null
  const countsOk = !!counts && (counts.unmatched ?? 0) === expectCounts.unmatched && (counts.ambiguous ?? 0) === expectCounts.ambiguous
  const bad = rows.filter((r) => !r.ok)
  return { ok: bad.length === 0 && countsOk, rows, bad, counts, countsOk }
}

async function waitGeo(d: Driver, pid: string, jobPromise: Promise<{ id: string }>, budget: number) {
  const job = await jobPromise
  const done = await d.waitJob(job.id, budget)
  if (done.status !== 'succeeded') throw new Error(`geometry job ${done.status}: ${done.error ?? done.message}`)
  return { topo: await d.topology(pid), tess: await d.tessellation(pid), project: (await d.project(pid)) as Project }
}

interface Prepared { pid: string; file: SettingsFile; slots: Slot[]; before: MeshSettings; topo: GeometryTopology; tess: ArrayBuffer; reheal: Project }

/** v1 imported, split put and replayed, every control put, re-processed with the file's healing (the re-heal). */
async function prepare(d: Driver, id: string): Promise<Prepared> {
  const e = entry(id)
  const budget = budgetFor(d.mode, e)
  const file = JSON.parse(readFileSync(resolve(CORPUS, (e.files.settings as { path: string }).path), 'utf8')) as SettingsFile
  const p = await d.createProject(`mesh_controls persistence ${id}`)
  const imp = await d.importGeometry(p.id, corpusFile(e, 'step_v1'), budget)
  if (imp.status !== 'succeeded') throw new Error(`v1 import ${imp.status}: ${imp.error}`)
  const topo0 = await d.topology(p.id), tess0 = await d.tessellation(p.id)
  const base = await d.getSettings(p.id)
  // 1) the split alone, replayed by a re-process
  const withOps = build({ ...file, settings: { operations: file.settings.operations } }, base, topo0, tess0, topo0, tess0).settings
  await d.putSettings(p.id, withOps)
  const g1 = await waitGeo(d, p.id, d.reprocessGeometry(p.id, withOps.healing), budget)
  // 2) everything, resolved on the split topology, then re-processed with the file's healing (body groups)
  const { settings, slots } = build(file, withOps, topo0, tess0, g1.topo, g1.tess)
  await d.putSettings(p.id, settings)
  const before = await d.getSettings(p.id)
  const g2 = await waitGeo(d, p.id, d.reprocessGeometry(p.id, settings.healing), budget)
  return { pid: p.id, file, slots, before, topo: g2.topo, tess: g2.tess, reheal: g2.project }
}

const expectFromFile = (file: SettingsFile) => (sl: Slot) => file.expect.find((x) => x.owner_kind === sl.owner_kind && x.owner_id === sl.owner_id && x.ref === sl.ref)?.expect ?? 'found'

for (const id of ['E01', 'E02', 'E03', 'E04']) {
  test(`persistence/${id}`, { timeout: 30 * 60_000 }, async () => {
    for (const mode of MODES) {
      const d = await driver(mode)
      const e = entry(id)
      const truth = (e.truth as { remap: { counts: { unmatched: number; ambiguous: number }; items: unknown[] } }).remap
      let prep: Prepared | null = null
      let prepError: string | null = null
      try { prep = await prepare(d, id) } catch (err) { prepError = (err as Error).message }
      const blockedOutcome = (expected: unknown): Outcome => ({ status: 'fail', expected, actual: { blocked_by: prepError }, notes: `blocked_by: setup failed (${prepError})` })

      // re-heal: body groups added by a re-process of the same file
      await row('persistence', id, 'reheal', d, 'mesh.persistence.reheal', async (): Promise<Outcome> => {
        const expected = { every_reference: 'found and at its locator', counts: { unmatched: 0, ambiguous: 0 } }
        if (!prep) return blockedOutcome(expected)
        const after = await d.getSettings(prep.pid)
        const gr = grade(prep.slots, () => 'found', prep.before, after, prep.reheal.geometry?.mapping, prep.topo, prep.tess, 1, { unmatched: 0, ambiguous: 0 })
        return { status: gr.ok ? 'pass' : 'fail', expected, actual: { counts: gr.counts, reason: prep.reheal.geometry?.mapping?.reason ?? null, mismatches: gr.bad }, metrics: { references: gr.rows.length }, notes: gr.bad.map((b) => `${b.owner_kind}/${b.owner_id}/${b.ref}: ${b.status}${b.detail ? ' ' + b.detail : ''}`).join('\n') }
      })

      // replace v1 -> v2
      let replacedPid: string | null = null
      await row('persistence', id, 'replace', d, 'mesh.persistence.replace', async (): Promise<Outcome> => {
        const expected = { items: prep?.file.expect.filter((x) => x.expect !== 'found').map((x) => `${x.owner_kind}/${x.owner_id}/${x.ref}: ${x.expect}`) ?? truth.items, counts: truth.counts, others: 'found and at their locators on v2' }
        if (!prep) return blockedOutcome(expected)
        const before = await d.getSettings(prep.pid)
        const g = await waitGeo(d, prep.pid, d.uploadGeometry(prep.pid, corpusFile(e, 'step_v2')), budgetFor(d.mode, e))
        replacedPid = prep.pid
        const after = await d.getSettings(prep.pid)
        const report = g.project.geometry?.mapping
        const gr = grade(prep.slots, expectFromFile(prep.file), before, after, report, g.topo, g.tess, 1, truth.counts)
        const ops = (g.topo.operations ?? []).map((o) => ({ id: o.id, status: o.status, pieces: o.pieces.length }))
        return { status: gr.ok ? 'pass' : 'fail', expected, actual: { reason: report?.reason ?? null, counts: gr.counts, mismatches: gr.bad, operations: ops, items_reported: (report?.items ?? []).map((i) => `${i.owner_kind}/${i.owner_id} d${i.dim} ${i.old_tag}->${i.new_tag ?? '-'} ${i.status}`) }, metrics: { references: gr.rows.length }, notes: [gr.countsOk ? '' : `counts ${JSON.stringify(gr.counts)} vs truth ${JSON.stringify(truth.counts)}`, ...gr.bad.map((b) => `${b.owner_kind}/${b.owner_id}/${b.ref}: expected ${b.expect}, got ${b.status}${b.detail ? ' (' + b.detail + ')' : ''}`)].filter(Boolean).join('\n') }
      })

      // the remapped settings (with outdated controls) still mesh
      await row('persistence', id, 'mesh_after_replace', d, 'mesh.persistence.replace', async (): Promise<Outcome> => {
        const expected = { mesh: 'succeeds with the remapped settings (virtual topology left out)' }
        if (!prep || !replacedPid) return { status: 'fail', expected, actual: { blocked_by: prepError ?? 'replace did not complete' }, notes: 'blocked_by: replace' }
        // virtual topology is left out: compounds hang or crash the mesher on their own (virtual_topology rows)
        const s = { ...(await d.getSettings(replacedPid)), virtual_topology: [] }
        const g: Geo = { ok: true, error: null, pid: replacedPid, e, topo: null, tess: null, seconds: 0, settings0: s }
        const m = await meshFiles(d, g, 'after_replace', s, { msh: false, budgetMs: 2 * budgetFor(d.mode, e) })
        return { status: m.mesh ? 'pass' : m.job.status === 'timeout' ? 'timeout' : 'fail', expected, actual: { job: m.job.status, error: m.error, elements: m.mesh?.num_elements ?? null, warnings: m.mesh?.warnings ?? [] }, metrics: { seconds_mesh: r4(m.seconds) } }
      })

      // rescale v1 x2 (fresh project, same preparation)
      await row('persistence', id, 'rescale_x2', d, 'mesh.persistence.rescale', async (): Promise<Outcome> => {
        const expected = { every_reference: 'found and at its locator x 2', counts: { unmatched: 0, ambiguous: 0 } }
        let p2: Prepared
        try { p2 = await prepare(d, id) } catch (err) { return { status: 'fail', expected, actual: { blocked_by: (err as Error).message }, notes: `blocked_by: setup failed (${(err as Error).message})` } }
        const before = await d.getSettings(p2.pid)
        const healing = { ...before.healing, scale_factor: 2 }
        await d.putSettings(p2.pid, { ...before, healing })
        const g = await waitGeo(d, p2.pid, d.reprocessGeometry(p2.pid, healing), budgetFor(d.mode, e))
        const after = await d.getSettings(p2.pid)
        const gr = grade(p2.slots, () => 'found', before, after, g.project.geometry?.mapping, g.topo, g.tess, 2, { unmatched: 0, ambiguous: 0 })
        return { status: gr.ok ? 'pass' : 'fail', expected, actual: { scale_applied: g.topo.scale_applied ?? null, counts: gr.counts, mismatches: gr.bad }, metrics: { references: gr.rows.length }, notes: gr.bad.map((b) => `${b.owner_kind}/${b.owner_id}/${b.ref}: ${b.status}${b.detail ? ' ' + b.detail : ''}`).join('\n') }
      })
    }
  })
}


/** Lane 2C: shared topology per body group vs *TIE, and the CalculiX solver oracle, both modes.
 *  C04 no groups:      the two contacts are shared faces (conformal): no tied interfaces, no *TIE, no coincident nodes.
 *  C04 base | blocks:  two tied interfaces of 400 mm² each, two valid *TIE in the deck, the blocks do not share faces,
 *                      ccx: base clamped, +z traction on both block tops: reaction = -2000 N, tie continuity, bounded
 *                      displacements; and the gate verdict (F-1: duplicate_nodes counts tie nodes).
 *  E02 group {A, B}:   groups survive Replace v1 -> v2 (body_group mapping items found, none outdated) and the deck stays
 *                      valid with the same tie count.
 *  A06 cantilever:     ccx tip deflection vs PL³/3EI + Timoshenko shear for C3D10, C3D20R, the default linear hex (C3D8),
 *                      explicit C3D8I and full-integration C3D8 at default sizes. */
import { describe, test as it } from 'node:test'
import { budgetFor, corpusFile, entry, runOracle, sampleFile, type CorpusEntry, type MeshSettings, type Mode } from '../../harness/index.ts'
import { addRow, driver, failedChecks, importEntry, MODES, oracleStatus, resetDriver, scratch, tagOf, validateMesh, withGlobal, type Imported } from './common.ts'

type Outcome = { status: 'pass' | 'fail' | 'skip'; expected: unknown; actual: unknown; notes?: string; metrics?: Record<string, number | string | null> }
type Rows = Record<string, { feature: string; o: Outcome }>

const tieChecks = (r: { checks: { name: string; status: string; actual?: unknown }[] }) => r.checks.filter((c) => c.name === 'tie_count' || c.name.startsWith('tie[')).map((c) => ({ name: c.name, status: c.status, actual: c.actual }))
const tiesOk = (r: { checks: { name: string; status: string }[] }) => { const t = r.checks.filter((c) => c.name === 'tie_count' || c.name.startsWith('tie[')); return t.length > 1 && t.every((c) => c.status === 'pass') }
const check = (r: { checks: { name: string; status: string; expected?: unknown; actual?: unknown; detail?: string }[] }, n: string) => r.checks.find((c) => c.name === n)

async function setGroups(mode: Mode, im: Imported, groups: { id: string; name: string; bodies: { dim: 3; tag: number }[] }[], e: CorpusEntry): Promise<MeshSettings> {
  const d = await driver(mode)
  const s = await d.getSettings(im.pid)
  const healing = { ...s.healing, body_groups: groups.map((g) => ({ ...g, scale: 1, outdated: false, unresolved: [] })) }
  const j = await d.reprocessGeometry(im.pid, healing as MeshSettings['healing'])
  const done = await d.waitJob(j.id, budgetFor(mode, e))
  if (done.status !== 'succeeded') throw Object.assign(new Error(`reprocess with groups ${done.status}: ${done.error}`), { product: true })
  const cur = await d.getSettings(im.pid)
  return cur.healing.body_groups?.length ? cur : await d.putSettings(im.pid, { ...cur, healing })
}

async function c04(mode: Mode, test: string): Promise<Rows> {
  const d = await driver(mode)
  const e = entry('C04')
  const L = e.locators!
  const rows: Rows = {}
  const sc = (e.truth.scenarios ?? {}) as Record<string, { expect: Record<string, unknown> }>

  // -- no groups: shared topology everywhere
  const a = await importEntry(d, e)
  if (a.job.status !== 'succeeded') throw new Error(`C04 import ${a.job.status}: ${a.job.error}`)
  const contacts = a.topo!.interfaces.filter((i) => i.kind === 'contact')
  const ma = await d.meshAndWait(a.pid, 'no groups', withGlobal(await d.getSettings(a.pid), { fineness: 0.4 }), budgetFor(mode, e))
  if (!ma.mesh) throw new Error(`C04 mesh (no groups) ${ma.job.status}: ${ma.job.error}`)
  const va = await validateMesh(d, a.pid, ma.mesh, `${test}-nogroups`, { ties: 0, volume: e.truth.volume })
  const sharedOk = contacts.length === 2 && contacts.every((c) => !c.tied && c.face_tags.length > 0) && va.inp.status === 'pass'
  rows['no_groups/groups.share_topology'] = { feature: 'groups.share_topology', o: {
    status: sharedOk ? 'pass' : 'fail', expected: sc.no_groups?.expect ?? { tied_interfaces: 0, ties_in_deck: 0 },
    actual: { contacts: contacts.map((c) => ({ tied: !!c.tied, area: c.area, faces: c.face_tags.length })), deck: { ties: tieChecks(va.inp), coincident_nodes: check(va.inp, 'coincident_nodes')?.actual }, deck_failures: failedChecks(va.inp) },
    metrics: { elements: ma.mesh.num_elements },
  } }

  // -- groups {base} | {block1, block2}
  const b = await importEntry(d, e)
  const tag = (k: string) => tagOf(b, L[k])
  const s = await setGroups(mode, b, [
    { id: 'grp_base', name: 'Base', bodies: [{ dim: 3, tag: tag('base') }] },
    { id: 'grp_blocks', name: 'Blocks', bodies: [{ dim: 3, tag: tag('block1') }, { dim: 3, tag: tag('block2') }] },
  ], e)
  const topo = await d.topology(b.pid)
  const tied = topo.interfaces.filter((i) => i.tied)
  const want = sc.groups_base_vs_blocks?.expect ?? {}
  const areaOk = tied.every((i) => Math.abs(i.area - Number(want.tie_area_each ?? 400)) <= 1e-3 * 400)
  rows['groups/groups.tie'] = { feature: 'groups.tie', o: {
    status: tied.length === Number(want.tied_interfaces ?? 2) && areaOk && topo.interfaces.filter((i) => i.kind === 'contact' && !i.tied).length === 0 ? 'pass' : 'fail',
    expected: want, actual: { interfaces: topo.interfaces.map((i) => ({ kind: i.kind, tied: !!i.tied, area: i.area, bodies: [i.body_a, i.body_b] })) },
    notes: tied.length === 0 ? 'F-13: no tied interface between groups (occ.intersect of the coplanar faces returns nothing)' : '',
  } }
  const f13 = tied.length === 0 ? 'blocked_by: F-13 (no tied interfaces, so the deck has no *TIE)' : ''
  const mb = await d.meshAndWait(b.pid, 'groups', withGlobal(s, { fineness: 0.4 }), budgetFor(mode, e))
  if (!mb.mesh) {
    const o: Outcome = { status: 'fail', expected: 'tied assembly meshes', actual: { status: mb.job.status, error: mb.job.error }, notes: 'blocked_by: mesh' }
    rows['groups/export.tie'] = { feature: 'export.tie', o }
    rows['groups/solver.ccx'] = { feature: 'solver.ccx', o }
    return rows
  }
  const vb = await validateMesh(d, b.pid, mb.mesh, `${test}-groups`, { ties: 2, volume: e.truth.volume })
  const tieFails = failedChecks(vb.inp)
  const onlyF1 = tieFails.every((f) => f.name === 'coincident_nodes_vs_summary')
  rows['groups/export.tie'] = { feature: 'export.tie', o: {
    status: (tieFails.length === 0 || onlyF1) && tiesOk(vb.inp) ? 'pass' : 'fail',
    expected: { ties: 2, surfaces: 'non-empty, coincident, free faces' }, actual: { ties: tieChecks(vb.inp), deck_failures: tieFails, coincident_nodes_on_ties: (vb.inp.stats as Record<string, unknown>)?.coincident_nodes_on_ties },
    notes: [f13, onlyF1 && tieFails.length ? 'deck is valid; the only mismatch is the summary duplicate_nodes count (F-1)' : ''].filter(Boolean).join('\n'), metrics: { elements: mb.mesh.num_elements },
  } }
  rows['groups/quality.verdict'] = { feature: 'quality.verdict', o: {
    status: vb.verdict.reported === vb.verdict.recomputed ? 'pass' : 'fail', expected: { verdict: vb.verdict.recomputed, because: vb.verdict.reasons },
    actual: { verdict: vb.verdict.reported, rules: mb.mesh.gates?.rules.filter((r) => r.count > 0) }, notes: vb.verdict.reported === 'fail' ? 'F-1 confirmed: duplicate_nodes counts the separate tie-surface nodes' : f13 ? `F-1 not reachable here: ${f13}` : '',
  } }
  const solver = (e.truth.solver ?? {}) as { expect?: { reaction_z?: number; tolerance_rel?: number } }
  const cc = await runOracle('ccx_check', {
    inp: vb.files.inp, workdir: scratch(`${test}-ccx`),
    fixed: { locator: L.base_bottom },
    load: { on: { plane: { point: [0, 0, 30], normal: [0, 0, 1] } }, force: [0, 0, 2000] },
    expect: { balance_rel: solver.expect?.tolerance_rel ?? 0.01, max_displacement: 0.05, tie_continuity_rel: 0.05 },
  }, { timeoutMs: 600_000 })
  rows['groups/solver.ccx'] = { feature: 'solver.ccx', o: {
    status: oracleStatus(cc) as 'pass', expected: { reaction_z: solver.expect?.reaction_z ?? -2000, tie_continuity: 'slave moves with master', note: 'load reaches the base only through the two *TIE' },
    actual: { reaction: check(cc, 'reaction_balance')?.actual ?? null, max_displacement: cc.max_displacement ?? null, failed: failedChecks(cc), ties: cc.checks.filter((c) => c.name.startsWith('tie[')).map((c) => ({ name: c.name, status: c.status, actual: c.actual })) },
    notes: [f13 ? `${f13}; the blocks are unconnected and float (singular system)` : '', cc.error ?? ''].filter(Boolean).join('\n'), metrics: { solver_seconds: cc.seconds ?? null },
  } }
  return rows
}

/** The service sample the tie feature was built on (housing + lid in its own group): does it tie? Tells the roadmap
 * whether F-13 is geometry-specific. */
async function housing(mode: Mode, test: string): Promise<Rows> {
  const d = await driver(mode)
  const p = await d.createProject(`housing ${d.label}`)
  const job = await d.importGeometry(p.id, sampleFile('housing.step'), d.defaultBudgetMs)
  if (job.status !== 'succeeded') throw new Error(`housing import ${job.status}: ${job.error}`)
  const topo0 = await d.topology(p.id)
  const lid = [...topo0.bodies].filter((b) => b.volume > 10000).sort((a, b) => b.centroid[2] - a.centroid[2])[0].tag
  const im: Imported = { pid: p.id, job, topo: topo0, tess: null }
  const e = { id: 'housing', budget_s: { server: 60, browser: 120 } } as unknown as CorpusEntry
  const s = await setGroups(mode, im, [
    { id: 'grp_lid', name: 'Lid', bodies: [{ dim: 3, tag: lid }] },
    { id: 'grp_base', name: 'Base', bodies: topo0.bodies.filter((b) => b.tag !== lid).map((b) => ({ dim: 3 as const, tag: b.tag })) },
  ], e)
  const topo = await d.topology(p.id)
  const tied = topo.interfaces.filter((i) => i.tied)
  const rows: Rows = {}
  rows['groups/groups.tie'] = { feature: 'groups.tie', o: { status: tied.length > 0 ? 'pass' : 'fail', expected: { tied_interfaces: '>= 1 (lid on housing rim)' }, actual: { tied: tied.map((i) => ({ area: i.area, bodies: [i.body_a, i.body_b] })), interfaces: topo.interfaces.length }, notes: 'control for F-13 (service sample, not corpus)' } }
  const m = await d.meshAndWait(p.id, 'groups', s, budgetFor(mode, e))
  if (!m.mesh) {
    rows['groups/export.tie'] = { feature: 'export.tie', o: { status: 'fail', expected: 'tied housing meshes', actual: { status: m.job.status, error: m.job.error } } }
    return rows
  }
  const v = await validateMesh(d, p.id, m.mesh, `${test}-groups`, { ties: tied.length })
  const fails = failedChecks(v.inp).filter((f) => f.name !== 'coincident_nodes_vs_summary')
  rows['groups/export.tie'] = { feature: 'export.tie', o: { status: !fails.length && tiesOk(v.inp) && tied.length > 0 ? 'pass' : 'fail', expected: { ties: tied.length }, actual: { ties: tieChecks(v.inp), deck_failures: fails }, metrics: { elements: m.mesh.num_elements } } }
  rows['groups/quality.verdict'] = { feature: 'quality.verdict', o: { status: v.verdict.reported === v.verdict.recomputed ? 'pass' : 'fail', expected: { verdict: v.verdict.recomputed, because: v.verdict.reasons }, actual: { verdict: v.verdict.reported, rules: m.mesh.gates?.rules.filter((r) => r.count > 0) }, notes: v.verdict.reported === 'fail' && v.verdict.recomputed !== 'fail' ? 'F-1 confirmed: duplicate_nodes counts the separate tie-surface nodes' : '' } }
  const zmin = Math.min(...topo.bodies.map((b) => b.bbox[2])), zmax = Math.max(...topo.bodies.map((b) => b.bbox[5]))
  const cc = await runOracle('ccx_check', { inp: v.files.inp, workdir: scratch(`${test}-ccx`), fixed: { plane: { point: [0, 0, zmin], normal: [0, 0, 1] } }, load: { on: { plane: { point: [0, 0, zmax], normal: [0, 0, 1] } }, force: [0, 0, 500] }, expect: { balance_rel: 0.01, tie_continuity_rel: 0.05 } }, { timeoutMs: 600_000 })
  rows['groups/solver.ccx'] = { feature: 'solver.ccx', o: { status: oracleStatus(cc) as 'pass', expected: { reaction_z: -500, tie_continuity: 'slave moves with master' }, actual: { reaction: check(cc, 'reaction_balance')?.actual ?? null, failed: failedChecks(cc) }, metrics: { solver_seconds: cc.seconds ?? null }, notes: cc.error ?? '' } }
  return rows
}

async function e02(mode: Mode, test: string): Promise<Rows> {
  const d = await driver(mode)
  const e = entry('E02')
  const L = e.locators!
  const im = await importEntry(d, e, 'step_v1')
  if (im.job.status !== 'succeeded') throw new Error(`E02 v1 import ${im.job.status}: ${im.job.error}`)
  const s1 = await setGroups(mode, im, [{ id: 'grp_ab', name: 'A and B', bodies: [{ dim: 3, tag: tagOf(im, L.A) }, { dim: 3, tag: tagOf(im, L.B) }] }], e)
  const t1 = await d.topology(im.pid)
  const m1 = await d.meshAndWait(im.pid, 'v1', withGlobal(s1, { fineness: 0.4 }), budgetFor(mode, e))
  if (!m1.mesh) throw new Error(`E02 v1 mesh ${m1.job.status}: ${m1.job.error}`)
  const v1 = await validateMesh(d, im.pid, m1.mesh, `${test}-v1`, { volume: e.truth.volume })
  const rj = await d.importGeometry(im.pid, corpusFile(e, 'step_v2'), budgetFor(mode, e))
  if (rj.status !== 'succeeded') throw new Error(`E02 replace ${rj.status}: ${rj.error}`)
  const p2 = await d.project(im.pid)
  const s2 = await d.getSettings(im.pid)
  const t2 = await d.topology(im.pid)
  const grp = s2.healing.body_groups ?? []
  const items = (p2.geometry?.mapping?.items ?? []).filter((x) => x.owner_kind === 'body_group')
  const now: Imported = { pid: im.pid, job: rj, topo: t2, tess: await d.tessellation(im.pid) }
  const wantTags = [tagOf(now, L.A), tagOf(now, L.B)].sort((x, y) => x - y)
  const gotTags = (grp[0]?.bodies ?? []).map((b) => b.tag).sort((x, y) => x - y)
  const m2 = await d.meshAndWait(im.pid, 'v2', withGlobal(s2, { fineness: 0.4 }), budgetFor(mode, e))
  const v2 = m2.mesh ? await validateMesh(d, im.pid, m2.mesh, `${test}-v2`, { volume: e.truth.volume }) : null
  const tiesN = (t: typeof t1) => t.interfaces.filter((i) => i.tied).length
  const ok = grp.length === 1 && !grp[0].outdated && JSON.stringify(gotTags) === JSON.stringify(wantTags) && items.every((x) => x.status === 'kept' || x.status === 'remapped') && tiesN(t1) === tiesN(t2) && !!v2 && v2.inp.status === 'pass' && v1.inp.status === 'pass'
  return { 'replace/groups.share_topology': { feature: 'groups.share_topology', o: {
    status: ok ? 'pass' : 'fail', expected: { groups: 1, outdated: false, group_bodies: wantTags, mapping: 'body_group items kept or remapped', tied_interfaces_v1_eq_v2: true, decks_valid: true },
    actual: { groups: grp.length, outdated: grp[0]?.outdated ?? null, group_bodies: gotTags, mapping: items.map((x) => ({ old: x.old_tag, new: x.new_tag, status: x.status })), tied_interfaces: [tiesN(t1), tiesN(t2)], v1_deck: failedChecks(v1.inp), v2_deck: v2 ? failedChecks(v2.inp) : `mesh ${m2.job.status}: ${m2.job.error}` },
  } } }
}

// `graded`: 'ccx' = tip deflection within tolerance, 'locks' = solver accepted + reaction balance only (explicit full
// integration, recorded for comparison). `tol` overrides the manifest's per-type tolerance. C3D8I is asked for explicitly and stays an honest F-3 tracker until PR-23.
// Hex rows (Wave B, plan section 6): on the server they grade the swept mesher (hex_method auto): the bar must come out
// all hexahedra, `swept.type` is what the swept mesher writes for these settings (C3D8I is its linear default, decision
// D3) and `swept.tol` the stricter B-ORACLE number where the plan sets one (C3D20R: 1.5 %). The `_legacy` copies keep
// the old rows with hex_method subdivision (server only: the frozen in-browser engine only knows subdivision, so its
// rows keep their old meaning); F-3 stays visible on `C3D8I_legacy`.
type Cantilever = { key: string; type: string; global: Partial<MeshSettings['global_settings']>; graded: 'ccx' | 'locks'; tol?: number; swept?: { type?: string; tol?: number }; legacy?: boolean }
const HEX_CANTILEVER: Cantilever[] = [
  { key: 'C3D20R', type: 'C3D20R', global: { element_type: 'hexahedral', element_order: 2, hex_formulation: 'default' }, graded: 'ccx', swept: { tol: 0.015 } },
  { key: 'C3D8I', type: 'C3D8I', global: { element_type: 'hexahedral', element_order: 1, hex_formulation: 'incompatible' }, graded: 'ccx' },
  { key: 'C3D8', type: 'C3D8', global: { element_type: 'hexahedral', element_order: 1, hex_formulation: 'full' }, graded: 'locks' },
  { key: 'hex_o1_default', type: 'C3D8', global: { element_type: 'hexahedral', element_order: 1, hex_formulation: 'default' }, graded: 'ccx', tol: 0.05, swept: { type: 'C3D8I' } },
]
const CANTILEVER: Cantilever[] = [
  { key: 'C3D10', type: 'C3D10', global: { element_type: 'tetrahedral', element_order: 2 }, graded: 'ccx' },
  ...HEX_CANTILEVER,
  ...HEX_CANTILEVER.map((c) => ({ ...c, key: `${c.key}_legacy`, swept: undefined, legacy: true, global: { ...c.global, hex_method: 'subdivision' as const } })),
]

async function a06(mode: Mode, test: string, c: Cantilever): Promise<Rows> {
  if (c.legacy && mode !== 'server') return {}
  const swept = mode === 'server' && c.global.element_type === 'hexahedral' && !c.legacy
  const type = (swept ? c.swept?.type : undefined) ?? c.type
  const d = await driver(mode)
  const e = entry('A06')
  const L = e.locators!
  const sol = e.truth.solver as { load: number[]; tip_deflection: Record<string, number>; tolerance_rel: Record<string, number>; notes?: string }
  const im = await importEntry(d, e)
  if (im.job.status !== 'succeeded') throw new Error(`A06 import ${im.job.status}: ${im.job.error}`)
  const { job, mesh } = await d.meshAndWait(im.pid, c.key, withGlobal(await d.getSettings(im.pid), c.global), budgetFor(mode, e))
  if (!mesh) return { [`${c.key}/solver.ccx`]: { feature: 'solver.ccx', o: { status: 'fail', expected: `${c.key} mesh`, actual: { status: job.status, error: job.error }, notes: 'blocked_by: mesh' } } }
  const v = await validateMesh(d, im.pid, mesh, `${test}`, { volume: e.truth.volume })
  const types = Object.keys(mesh.element_counts)
  const tol = (swept ? c.swept?.tol : undefined) ?? c.tol ?? sol.tolerance_rel[type] ?? 0.05 // the default linear hex is graded at 5 %, not C3D8's 'locks' allowance
  const cc = await runOracle('ccx_check', {
    inp: v.files.inp, workdir: scratch(`${test}-ccx`),
    fixed: { locator: L.fixed_end }, load: { on: { locator: L.tip }, force: sol.load },
    analytic: { kind: 'cantilever', length: 200, width: 20, height: 20 }, expect: { tip_rel: tol },
  }, { timeoutMs: 600_000 })
  const cant = cc.cantilever as { fe?: number; total?: number; ratio?: number } | undefined
  // a swept row is all hexahedra of the swept mesher: one type, and the report says every body was swept
  const typeOk = types.length === 1 && types[0] === type && (!swept || (mesh.hex?.method === 'auto' && mesh.hex.hex_fraction === 1))
  const locks = c.graded === 'locks'
  return { [`${c.key}/solver.ccx`]: { feature: 'solver.ccx', o: {
    status: !typeOk ? 'fail' : locks ? (check(cc, 'solver_accepted')?.status === 'pass' && check(cc, 'reaction_balance')?.status === 'pass' ? 'pass' : 'fail') : (oracleStatus(cc) as 'pass'),
    expected: { element_type: type, ...(swept ? { hex_method: 'auto', hex_fraction: 1 } : {}), tip_deflection: sol.tip_deflection.timoshenko, tip_rel: tol, ...(locks ? { graded: 'solver accepted + reaction balance only (C3D8 locks in bending)' } : {}) },
    actual: { element_counts: mesh.element_counts, ...(mesh.hex ? { hex: mesh.hex } : {}), tip: cant?.fe ?? null, ratio: cant?.ratio ?? null, failed: failedChecks(cc) },
    metrics: { elements: mesh.num_elements, tip_ratio: cant?.ratio ?? null, solver_seconds: cc.seconds ?? null },
    notes: [locks ? `C3D8 ratio ${cant?.ratio?.toFixed(3)} recorded (shear locking expected)` : '', type === 'C3D8I' && !swept && cc.status === 'fail' ? 'compare F-3 (C3D8I cantilever too flexible on subdivision hexes)' : '', cc.error ?? ''].filter(Boolean).join('\n'),
  } } }
}

const CASES: [string, string, (m: Mode, t: string) => Promise<Rows>][] = [
  ['C04', 'C04', c04],
  ['E02', 'E02', e02],
  ['housing', 'housing', housing],
  ...CANTILEVER.map((c) => [`A06_${c.key}`, 'A06', (m: Mode, t: string) => a06(m, t, c)] as [string, string, (m: Mode, t: string) => Promise<Rows>]),
]

for (const mode of MODES) {
  describe(`quality_export tie_solver ${mode}`, () => {
    for (const [key, geo, fn] of CASES) {
      const test = `quality_export/tie_solver/${key}/${mode}`
      it(test, async () => {
        const errs: string[] = []
        for (let a = 1; a <= 2; a++) {
          const t0 = performance.now()
          try {
            const rows = await fn(mode, test)
            const secs = (performance.now() - t0) / 1000
            for (const [k, { feature, o }] of Object.entries(rows)) {
              addRow({ test, id: `quality_export/${geo}/${mode}/${k}`, feature, geometry: geo, mode }, { ...o, status: a === 2 && o.status === 'pass' ? 'flaky' : o.status, notes: [o.notes ?? '', a === 2 ? errs[0] : ''].filter(Boolean).join('\n') }, secs)
            }
            return
          } catch (e) {
            errs.push(`attempt ${a}: ${String((e as Error)?.stack ?? e).slice(0, 1500)}`)
            if ((e as { product?: boolean }).product) break
            await resetDriver(mode)
          }
        }
        addRow({ test, id: `quality_export/${geo}/${mode}/${key}/error`, feature: geo === 'A06' ? 'solver.ccx' : 'groups.share_topology', geometry: geo, mode }, { status: errs.some((x) => x.includes('reprocess with groups')) ? 'fail' : 'error', notes: errs.join('\n') })
      })
    }
  })
}

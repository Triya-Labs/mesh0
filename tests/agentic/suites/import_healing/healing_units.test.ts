/** Lane 2A: re-heal, conformal assemblies, units / scale and gap tolerance, in each mode.
 *
 * `healing.visible`: each healing toggle is re-applied through the API (reprocess), echoed in `healing_applied`, and
 * changes the report the way the manifest says (D04 open box, D01 IGES sewing) or leaves clean CAD untouched (B03, B04).
 * `conformal`: touching bodies share one face (C01, C04), not when conformal_assembly is off, and per body group
 * (C04 scenario: blocks vs base → tied, no shared face). `units.scale`: source_unit / scale_factor / target_unit
 * overrides (D02 overrides from the manifest, D03, A01) and the inch twin of E03. `interfaces`: gap_tolerance (C03).
 * Expectations are the manifest's or follow from it analytically (a scale s multiplies volume by s³). */
import { test } from 'node:test'
import { budgetFor, entry, runOracle, type CorpusEntry, type GeometryTopology, type HealingSettings, type Outcome } from '../../harness/index.ts'
import { blocked, decided, driver, fromChecks, geometryOracle, importFile, jobSummary, meta, MODES, refOf, reprocess, row, topoSummary, type Imported, type Mode } from './common.ts'

type Truth = Record<string, any>
const counts = (t: GeometryTopology) => ({ bodies: t.bodies.length, faces: t.faces.length, edges: t.edges.length, vertices: t.vertices.length })
const volume = (t: GeometryTopology) => t.bodies.reduce((s, b) => s + b.volume, 0)
const extent = (t: GeometryTopology) => t.bbox[3] - t.bbox[0]
const near = (a: number, b: number, rel = 1e-6) => Math.abs(a - b) <= rel * Math.max(Math.abs(a), Math.abs(b), 1e-300)

/** Keys of the requested healing that the report's healing_applied does not echo. */
function unechoed(want: Partial<HealingSettings>, t: GeometryTopology): string[] {
  const got = t.healing_applied as unknown as Record<string, unknown>
  return Object.entries(want).filter(([k, v]) => k !== 'body_groups' && JSON.stringify(got?.[k]) !== JSON.stringify(v)).map(([k, v]) => `${k}: asked ${JSON.stringify(v)}, applied ${JSON.stringify(got?.[k])}`)
}

interface Step { name: string; patch: Partial<HealingSettings>; grade: (t: GeometryTopology, base: GeometryTopology) => Promise<Outcome> | Outcome }

/** Import once, then each step as a reprocess from the defaults plus its patch (steps do not accumulate). */
async function scenario(mode: Mode, e: CorpusEntry, format: string, feature: string, steps: Step[], testName: string, gradeBase?: Step['grade']) {
  const d = await driver(mode)
  let imp: Imported | null = null
  await row(meta(feature, e.id, mode, testName, `${format}_default`), d, async () => {
    imp = await importFile(d, e, format, budgetFor(mode, e))
    if (imp.job.status !== 'succeeded') return { status: imp.job.status === 'timeout' ? 'timeout' : 'fail', expected: 'import succeeds', actual: jobSummary(imp.job) }
    if (!gradeBase) return { status: 'pass', expected: 'import succeeds', actual: topoSummary(imp.topo) }
    return gradeBase(imp.topo!, imp.topo!)
  })
  const base = (imp as Imported | null)?.topo
  if (!base) {
    for (const s of steps) blocked(meta(feature, e.id, mode, testName, s.name), `${e.id} ${format} import failed`, s.patch)
    return
  }
  const defaults = (await d.getSettings(imp!.pid)).healing
  for (const s of steps) {
    await row(meta(feature, e.id, mode, testName, s.name), d, async () => {
      const r = await reprocess(d, imp!.pid, { ...defaults, ...s.patch }, budgetFor(mode, e))
      if (r.job.status !== 'succeeded') return { status: r.job.status === 'timeout' ? 'timeout' : 'fail', expected: { patch: s.patch, job: 'succeeded' }, actual: jobSummary(r.job) }
      const o = await s.grade(r.topo!, base)
      const echo = unechoed(s.patch, r.topo!)
      if (echo.length) return { ...o, status: 'fail', notes: [o.notes, `healing_applied does not echo the request: ${echo.join('; ')}`].filter(Boolean).join('\n') }
      return o
    })
  }
}

/** Grade a topology against (part of) the manifest truth with the geometry oracle. */
async function vsTruth(t: GeometryTopology, e: CorpusEntry, truth: Truth, note = ''): Promise<Outcome> {
  const o = await geometryOracle(t, e, {}, truth)
  return { ...fromChecks(o.checks, () => true), actual: { report: topoSummary(t), checks: Object.fromEntries(o.checks.map((c) => [c.name, c.actual])) }, notes: note }
}

function expectCounts(want: Record<string, number>, t: GeometryTopology, note = '', extra: Record<string, unknown> = {}): Outcome {
  const got = counts(t) as Record<string, number>
  const bad = Object.entries(want).filter(([k, v]) => got[k] !== v)
  return { status: bad.length ? 'fail' : 'pass', expected: { ...want, ...extra }, actual: { ...got, warnings: t.warnings, small_features: t.small_features.map((f) => `${f.kind}:${f.value}`) }, notes: [bad.length ? `differs: ${bad.map(([k, v]) => `${k} ${v} → ${got[k]}`).join(', ')}` : '', note].filter(Boolean).join('\n') }
}

// ---- healing ---------------------------------------------------------------------------------------------------

function healingCases(mode: Mode) {
  const D04 = entry('D04'), D01 = entry('D01'), B03 = entry('B03'), B04 = entry('B04')
  const x = (D04.truth as Truth).expect_import

  test(`healing D04 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `healing D04 ${mode}`
    await scenario(mode, D04, 'step', 'healing.visible', [
      { name: 'reheal_off', patch: x.reheal_off.healing, grade: (t) => expectCounts(x.reheal_off.expect, t, 'healing off: the five faces as written (unshared edges and vertices)') },
      { name: 'sew_tol_1e-5', patch: { tolerance: 1e-5 }, grade: (t) => expectCounts({ faces: x.sewn_exactly.faces, edges: x.sewn_exactly.edges, vertices: x.sewn_exactly.vertices, bodies: 0 }, t, `tolerance 1e-5 ≥ the ${x.jitter_mm} mm corner offset: fully sewn open box (${x.sewn_exactly.free_edges} free edges)`) },
    ], name, (t) => {
      const warned = t.warnings.some((w) => w.includes(x.warning_contains))
      const o = expectCounts({ bodies: 0, faces: x.as_written.faces }, t, x.default_tolerance_note)
      return { ...o, status: o.status === 'pass' && warned ? 'pass' : 'fail', expected: { ...(o.expected as object), warning_contains: x.warning_contains, solid_formed: false }, notes: [o.notes, warned ? '' : `no warning containing "${x.warning_contains}"`].filter(Boolean).join('\n') }
    })
  })

  test(`healing D01 iges ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `healing D01 iges ${mode}`
    const f = (D01.truth as Truth).formats.iges
    await scenario(mode, D01, 'iges', 'healing.visible', [
      { name: 'iges_sew_tol_1e-4', patch: { tolerance: 1e-4 }, grade: (t) => vsTruth(t, D01, D01.truth as Truth, `corpus: ${f.sewing}`) },
    ], name)
  })

  // clean CAD: no toggle may change volume, area or topology, and the small features stay reported (detection is not
  // healing); the toggles are echoed in healing_applied
  for (const e of [B03, B04]) {
    test(`healing ${e.id} ${mode}`, { timeout: 10 * 60_000 }, async () => {
      const name = `healing ${e.id} ${mode}`
      const t0 = e.truth as Truth
      const truth = { bodies: t0.bodies, volume: t0.volume, area: t0.area, ...(t0.topology ?? {}), small_features: { min: t0.small_features.min, max: t0.small_features.max } }
      const steps: Step[] = [
        { name: 'healing_off', patch: { enabled: false }, grade: (t) => vsTruth(t, e, truth) },
        { name: 'no_small_edge_face_fix', patch: { fix_small_edges: false, fix_small_faces: false }, grade: (t) => vsTruth(t, e, truth) },
        { name: 'no_sew_no_solids', patch: { sew_faces: false, make_solids: false }, grade: (t) => vsTruth(t, e, truth) },
        { name: 'tolerance_1e-3', patch: { tolerance: 1e-3 }, grade: (t) => vsTruth(t, e, truth, 'a 1e-3 mm healing tolerance is below every feature of the part (smallest 0.02 mm), so nothing may change') },
      ]
      await scenario(mode, e, 'step', 'healing.visible', steps, name)
    })
  }
}

// ---- conformal --------------------------------------------------------------------------------------------------

function conformalCases(mode: Mode) {
  const C01 = entry('C01'), C04 = entry('C04')
  test(`conformal C01 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `conformal C01 ${mode}`
    const tr = C01.truth as Truth
    const shared = (t: GeometryTopology) => t.interfaces.filter((i) => i.kind === 'contact' && !i.tied).map((i) => i.face_tags.length)
    await scenario(mode, C01, 'step', 'conformal', [
      { name: 'conformal_off', patch: { conformal_assembly: false }, grade: (t) => {
        const o = expectCounts({ bodies: 2, faces: tr.faces + 1 }, t, 'conformal off: each cube keeps its own face (12 faces, nothing shared)')
        return { ...o, actual: { ...(o.actual as object), interfaces: t.interfaces.map((i) => ({ kind: i.kind, faces: i.face_tags, area: i.area })) }, metrics: { volume: volume(t) } }
      } },
      { name: 'conformal_off_no_dedupe', patch: { conformal_assembly: false, remove_duplicates: false }, grade: (t) => {
        const o = expectCounts({ bodies: 2, faces: tr.faces + 1 }, t, 'conformal off and duplicate removal off: the two coincident faces must stay separate')
        return { ...o, actual: { ...(o.actual as object), interfaces: t.interfaces.map((i) => ({ kind: i.kind, faces: i.face_tags, area: i.area })) }, metrics: { volume: volume(t) } }
      } },
    ], name, (t) => {
      const o = expectCounts({ bodies: tr.bodies, faces: tr.faces, edges: tr.edges, vertices: tr.vertices }, t, 'conformal on (default): the contact face is one shared face')
      const ok = o.status === 'pass' && shared(t).length === 1 && shared(t)[0] === 1
      return { ...o, status: ok ? 'pass' : 'fail', expected: { ...(o.expected as object), shared_contact_faces: [1] }, actual: { ...(o.actual as object), shared_contact_faces: shared(t) } }
    })
  })

  test(`conformal C04 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `conformal C04 ${mode}`
    const d = await driver(mode)
    const sc = (C04.truth as Truth).scenarios
    let imp: Imported | null = null
    const summary = (t: GeometryTopology) => {
      const contacts = t.interfaces.filter((i) => i.kind === 'contact')
      return { tied_interfaces: contacts.filter((i) => i.tied).length, shared_contact_faces: contacts.filter((i) => !i.tied).reduce((s, i) => s + i.face_tags.length, 0), tie_areas: contacts.filter((i) => i.tied).map((i) => i.area) }
    }
    await row(meta('conformal', 'C04', mode, name, 'no_groups'), d, async () => {
      imp = await importFile(d, C04, 'step', budgetFor(mode, C04))
      if (!imp.topo) return { status: imp.job.status === 'timeout' ? 'timeout' : 'fail', expected: sc.no_groups.expect, actual: jobSummary(imp.job) }
      const s = summary(imp.topo)
      const ok = s.tied_interfaces === sc.no_groups.expect.tied_interfaces && s.shared_contact_faces === sc.no_groups.expect.shared_contact_faces
      return { status: ok ? 'pass' : 'fail', expected: sc.no_groups.expect, actual: { ...s, report: topoSummary(imp.topo) } }
    })
    const i = imp as Imported | null
    if (!i?.topo) return void blocked(meta('conformal', 'C04', mode, name, 'groups_base_vs_blocks'), 'C04 import failed', sc.groups_base_vs_blocks.expect)
    await row(meta('conformal', 'C04', mode, name, 'groups_base_vs_blocks'), d, async () => {
      const L = C04.locators!
      const groups = sc.groups_base_vs_blocks.body_groups.map((g: any) => ({ id: g.id, name: g.name, bodies: g.bodies.map((b: string) => refOf(i.topo!, i.tess, L[b])), scale: i.topo!.scale_applied ?? 1 }))
      const r = await reprocess(d, i.pid, { body_groups: groups }, budgetFor(mode, C04))
      if (!r.topo) return { status: r.job.status === 'timeout' ? 'timeout' : 'fail', expected: sc.groups_base_vs_blocks.expect, actual: jobSummary(r.job) }
      const s = summary(r.topo)
      const e = sc.groups_base_vs_blocks.expect
      const ok = s.tied_interfaces === e.tied_interfaces && s.shared_contact_faces === e.shared_contact_faces && s.tie_areas.every((a) => near(a, e.tie_area_each, 1e-3))
      return { status: ok ? 'pass' : 'fail', expected: e, actual: { ...s, report: topoSummary(r.topo) }, notes: 'deck *TIE and solver load transfer are lane 2C' }
    })
  })
}

// ---- units and scale ---------------------------------------------------------------------------------------------

function unitCases(mode: Mode) {
  const D02 = entry('D02'), D03 = entry('D03'), A01 = entry('A01'), E03 = entry('E03')
  const scaleStep = (name: string, patch: Partial<HealingSettings>, want: { scale: number; edge: number; volume: number; source_units?: string; units?: string }, note = ''): Step => ({
    name, patch, grade: (t) => {
      const got = { scale_applied: t.scale_applied ?? null, edge: extent(t), volume: volume(t), source_units: t.source_units ?? null, units: t.units }
      const bad: string[] = []
      if (!near(got.scale_applied ?? NaN, want.scale, 1e-9)) bad.push('scale_applied')
      if (Math.abs(got.edge - want.edge) > 1e-6 * want.edge + 1e-6) bad.push('edge') // OCC boxes carry a 1e-7 slack per side
      if (!near(got.volume, want.volume, 1e-6)) bad.push('volume')
      if (want.source_units && got.source_units !== want.source_units) bad.push('source_units')
      if (want.units && got.units !== want.units) bad.push('units')
      return { status: bad.length ? 'fail' : 'pass', expected: want, actual: got, notes: [bad.length ? `differs: ${bad.join(', ')}` : '', note].filter(Boolean).join('\n') }
    },
  })

  test(`units D02 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `units D02 ${mode}`
    const u = (D02.truth as Truth).units
    const steps: Step[] = u.overrides.map((o: any, k: number) => scaleStep(`override_${k}_${Object.entries(o.healing).map(([a, b]) => `${a}=${b}`).join('_')}`, o.healing, { scale: o.expect.scale_applied, edge: o.expect.edge, volume: o.expect.volume }, 'manifest override'))
    steps.push(scaleStep('source_unit=in', { source_unit: 'in' }, { scale: 1, edge: 101.6, volume: (D02.truth as Truth).volume }, 'declaring the unit the file already declares (INCH) must change nothing (analytic: same as auto)'))
    await scenario(mode, D02, 'step', 'units.scale', steps, name)
  })

  test(`units D03 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `units D03 ${mode}`
    const V = (D03.truth as Truth).volume as number
    await scenario(mode, D03, 'step', 'units.scale', [
      scaleStep('source_unit=m', { source_unit: 'm' }, { scale: 1, edge: 100, volume: V }, 'declaring the unit the file already declares (METRE) must change nothing'),
      scaleStep('scale_factor=2', { scale_factor: 2 }, { scale: 2, edge: 200, volume: 8 * V }, 'analytic: scale 2 → edge ×2, volume ×8'),
      scaleStep('source_unit=mm', { source_unit: 'mm' }, { scale: 0.001, edge: 0.1, volume: V * 1e-9 }, 'numbers read as mm: the 0.1 (m) cube becomes a 0.1 mm cube, scale 1/1000 (same rule as the D02 manifest override)'),
    ], name)
  })

  test(`units A01 target ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `units A01 target ${mode}`
    const tr = A01.truth as Truth
    await scenario(mode, A01, 'step', 'units.scale', [
      { name: 'target_unit=m', patch: { target_unit: 'm' }, grade: async (t) => {
        const want = { units: 'm', edge: 0.1, volume: tr.volume * 1e-9, inertia_xx: tr.inertia_unit_density[0][0] * 1e-15 }
        const got = { units: t.units, edge: extent(t), volume: volume(t), inertia_xx: t.bodies[0]?.inertia?.[0] ?? null, scale_applied: t.scale_applied }
        const ok = got.units === 'm' && Math.abs(got.edge - want.edge) <= 1e-6 && near(got.volume, want.volume) && got.inertia_xx != null && near(got.inertia_xx, want.inertia_xx, 1e-6)
        return { status: ok ? 'pass' : 'fail', expected: want, actual: got, notes: 'analytic: model unit metre → lengths ×1e-3, volume ×1e-9, unit-density inertia ×1e-15' }
      } },
    ], name)
  })

  test(`units E03 v2 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `units E03 v2 ${mode}`
    const d = await driver(mode)
    await row(meta('units.scale', 'E03', mode, name, 'v2_inch_equals_v1'), d, async () => {
      const v1 = await importFile(d, E03, 'step_v1', budgetFor(mode, E03))
      const v2 = await importFile(d, E03, 'step_v2', budgetFor(mode, E03))
      if (!v1.topo || !v2.topo) return { status: 'fail', expected: 'both import', actual: { v1: jobSummary(v1.job), v2: jobSummary(v2.job) } }
      const a = v1.topo, b = v2.topo
      const same = counts(a).bodies === counts(b).bodies && counts(a).faces === counts(b).faces && near(volume(a), volume(b), 1e-6) && a.bbox.every((x, k) => Math.abs(x - b.bbox[k]) <= 1e-6 * a.diagonal)
      const unitOk = b.source_units === 'in' && (b.scale_applied ?? 1) === 1
      return {
        status: same && unitOk ? 'pass' : 'fail',
        expected: { v2: { same_geometry_as_v1: true, source_units: 'in', scale_applied: 1 } },
        actual: { v1: topoSummary(a), v2: topoSummary(b) },
        notes: [same ? '' : 'v2 (inch) does not import to the v1 millimetre geometry', unitOk ? '' : `v2 reports source_units ${b.source_units} (FINDINGS_LOG F-5: inch STEP reported as mm)`].filter(Boolean).join('\n'),
      }
    })
  })
}

// ---- gap tolerance -----------------------------------------------------------------------------------------------

function gapCases(mode: Mode) {
  const C03 = entry('C03')
  test(`gaps C03 ${mode}`, { timeout: 10 * 60_000 }, async () => {
    const name = `gaps C03 ${mode}`
    const tr = C03.truth as Truth
    const grade = (want: number[]) => async (t: GeometryTopology): Promise<Outcome> => {
      const o = await runOracle('geometry', { topology: t, truth: { gaps: want.map((distance) => ({ distance })) } }).then(decided)
      return { ...fromChecks(o.checks, (n) => n.startsWith('gaps')), actual: t.gaps.map((g) => g.distance) }
    }
    const all = [...tr.gaps, ...tr.gaps_not_reported].map((g: any) => g.distance as number).sort((a, b) => a - b)
    await scenario(mode, C03, 'step', 'interfaces', [
      { name: 'gap_tolerance=1', patch: { gap_tolerance: 1 }, grade: grade(all) },
      { name: 'gap_tolerance=0.01', patch: { gap_tolerance: 0.01 }, grade: grade([]) },
    ], name)
  })
}

for (const mode of MODES) {
  healingCases(mode)
  conformalCases(mode)
  unitCases(mode)
  gapCases(mode)
}

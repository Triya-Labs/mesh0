/** Lane 2A: import every corpus geometry in each mode and grade the topology report against the manifest.
 *
 * Per geometry, format and mode: the import itself (`import.<format>`, plus parity with the STEP file for D01 / A01),
 * the topology report (`topology`: counts, volume, area, centroid, bbox), unit-density inertia (`inertia`), mass from
 * the API volume (`mass`), source unit and scale (`units.scale`), small features (`small_features`, also item by item
 * against the manifest's `at` points), interfaces and gaps (`interfaces`), and the measure tool on every manifest
 * measurement (`measure`). Graded by oracles/geometry.py; a geometry that cannot import gets fail rows (blocked_by) for
 * the features it blocks. E-tier v1 files are graded here; v2, replace and re-heal live in split_replay / healing_units. */
import { test } from 'node:test'
import { budgetFor, entries, locate, type CorpusEntry, type GeometryTopology, type Outcome } from '../../harness/index.ts'
import {
  blocked, driver, fromChecks, geometryOracle, importFile, jobSummary, meta, MODES, pageErrors, row, topoSummary, type Imported, type Mode,
} from './common.ts'

type Truth = Record<string, any>

const FORMAT_FEATURE: Record<string, string> = { step: 'import.step', step_v1: 'import.step', iges: 'import.iges', brep: 'import.brep', stl: 'import.stl', stl_closed: 'import.stl' }
const isTopo = (n: string) => n.startsWith('topology.') || ['volume', 'area', 'centroid', 'bbox'].includes(n)

/** Formats this file imports for a geometry: every CAD/STL file except F05 (corrupt.test.ts) and D05 leaky. */
function formatsOf(e: CorpusEntry): string[] {
  if (e.id === 'F05') return []
  return Object.keys(e.files).filter((f) => f in FORMAT_FEATURE)
}

/** Truth as graded for a format: STL is graded on body count and volume (V within volume_rel_vs_truth), as the plan
 * says; IGES / BREP are graded on the full STEP truth (`same_as: step`). A damaged STL (I03: `truth.stl.defects`, holes
 * in the surface) is not closed, so its import has no body, as its manifest says ("not closed: a clean error on a solid
 * mesh"); its solid is the wrap's, graded by bench_wave_c.py wrap and test_wc4_wrap.py. */
function truthFor(e: CorpusEntry, format: string): { truth: Truth; tolerances?: Record<string, number> } {
  const t = e.truth as Truth
  if (format.startsWith('stl') && t.stl?.defects?.holes?.length) return { truth: { bodies: 0 } }
  if (format.startsWith('stl')) {
    const stl = t.stl?.closed ?? t.stl ?? {}
    const rel = Number(stl.volume_rel_vs_truth ?? t.formats?.stl?.volume_rel_vs_truth ?? 0.01)
    return { truth: { bodies: 1, volume: t.volume, area: t.area }, tolerances: { volume_rel: rel, area_rel: rel } }
  }
  return { truth: t }
}

async function gradeImport(mode: Mode, e: CorpusEntry, format: string, testName: string, stepRef: Map<string, GeometryTopology>) {
  const d = await driver(mode)
  d.watcher?.clear()
  const primary = format === Object.keys(e.files)[0]
  const variant = primary ? undefined : format
  const feature = FORMAT_FEATURE[format]
  let imp: Imported | null = null

  await row(meta(feature, e.id, mode, testName, variant), d, async () => {
    imp = await importFile(d, e, format, budgetFor(mode, e))
    const errs = pageErrors(d)
    const actual = { job: jobSummary(imp.job), topology: topoSummary(imp.topo), page_errors: errs }
    if (imp.job.status === 'timeout') return { status: 'timeout', expected: { job: 'succeeded' }, actual, metrics: { import_s: imp.seconds } }
    if (imp.job.status !== 'succeeded') return { status: 'fail', expected: { job: 'succeeded' }, actual, metrics: { import_s: imp.seconds }, notes: `import failed: ${imp.job.error}` }
    if (format === 'step' || format === 'step_v1' || primary) return { status: 'pass', expected: { job: 'succeeded' }, actual, metrics: { import_s: imp.seconds } }
    // another format of the same part: parity with the STEP import (counts exact, volume 1e-6) and with the truth
    const ref = stepRef.get(`${e.id}/${mode}`)
    const want = ref ? { bodies: ref.bodies.length, faces: ref.faces.length, edges: ref.edges.length, vertices: ref.vertices.length, volume: ref.bodies.reduce((s, b) => s + b.volume, 0) } : null
    const t = imp.topo!
    const got = { bodies: t.bodies.length, faces: t.faces.length, edges: t.edges.length, vertices: t.vertices.length, volume: t.bodies.reduce((s, b) => s + b.volume, 0) }
    const g = truthFor(e, format)
    const o = await geometryOracle(t, { ...e, tolerances: { ...(e.tolerances ?? {}), ...(g.tolerances ?? {}) } }, {}, g.truth)
    const truthOk = !o.checks.some((c) => c.status === 'fail')
    if (format.startsWith('stl')) {
      return { status: truthOk ? 'pass' : 'fail', expected: { vs_truth: g.truth, tolerances: g.tolerances }, actual: { ...actual, oracle: o.checks.filter((c) => c.status === 'fail') }, metrics: { import_s: imp.seconds }, notes: truthOk ? '' : `STL graded on body count and volume within ${g.tolerances?.volume_rel}: ${o.checks.filter((c) => c.status === 'fail').map((c) => `${c.name} expected ${JSON.stringify(c.expected)} got ${JSON.stringify(c.actual)}`).join('; ')}` }
    }
    const parity = want != null && want.bodies === got.bodies && want.faces === got.faces && want.edges === got.edges && want.vertices === got.vertices && Math.abs(want.volume - got.volume) <= 1e-6 * Math.max(want.volume, 1)
    return {
      status: parity && truthOk ? 'pass' : 'fail',
      expected: { same_as_step: want, truth: 'manifest truth (same_as step)' },
      actual: { ...actual, counts: got, oracle_failures: o.checks.filter((c) => c.status === 'fail') },
      metrics: { import_s: imp.seconds },
      notes: [want ? '' : 'no STEP reference in this run', parity ? '' : `differs from the STEP import: ${JSON.stringify(want)} vs ${JSON.stringify(got)}`, (e.truth as Truth).formats?.[format]?.imports_as ? `corpus note: ${(e.truth as Truth).formats[format].imports_as}; ${(e.truth as Truth).formats[format].sewing ?? ''}` : ''].filter(Boolean).join('\n'),
    }
  })

  const done = imp as Imported | null
  const t = done?.topo ?? null
  if (t && (format === 'step' || format === 'step_v1')) stepRef.set(`${e.id}/${mode}`, t)
  const truth = e.truth as Truth
  // features this geometry's topology grades (per format: topology; primary only: the rest)
  const wanted: string[] = ['topology']
  if (primary) {
    if (truth.inertia_unit_density) wanted.push('inertia')
    if (truth.mass_kg) wanted.push('mass')
    if (truth.units?.source_unit) wanted.push('units.scale')
    if ((truth.small_features?.items ?? []).length || truth.small_features?.min) wanted.push('small_features')
    if ((truth.interfaces ?? []).length || (truth.gaps ?? []).length || (truth.gaps_not_reported ?? []).length || truth.line_contacts || e.tier === 'C') wanted.push('interfaces')
    if ((truth.measurements ?? []).length) wanted.push('measure')
  }
  if (format.startsWith('stl')) wanted.splice(0, wanted.length, 'topology')
  if (!t) {
    const why = `${feature} ${format}: ${done?.job.status ?? 'error'} ${done?.job.error ?? ''}`.trim()
    for (const f of wanted) blocked(meta(f, e.id, mode, testName, variant), why, f === 'topology' ? { counts: truth.topology, volume: truth.volume } : `see manifest truth for ${e.id}`)
    return
  }

  // one oracle run grades everything the report says; rows take their checks by name
  let measured: { distance: number; angle_deg: number | null; error?: string }[] | undefined
  if (wanted.includes('measure')) {
    measured = []
    for (const m of truth.measurements) {
      try {
        const a = locate(t, e.locators![m.a], done!.tess), b = locate(t, e.locators![m.b], done!.tess)
        const r = await d.measure(done!.pid, { dim: a.dim, tag: a.tag }, { dim: b.dim, tag: b.tag })
        measured.push({ distance: r.distance, angle_deg: r.angle_deg })
      } catch (err) {
        measured.push({ distance: NaN, angle_deg: null, error: String((err as Error).message ?? err).slice(0, 300) })
      }
    }
  }
  const g = truthFor(e, format)
  const units = truth.units ?? {}
  const extra: Record<string, unknown> = {}
  if (measured) extra.measured = measured.map((m) => ({ distance: Number.isFinite(m.distance) ? m.distance : null, angle_deg: m.angle_deg }))
  if (units.source_unit) { extra.source_unit = units.source_unit; extra.scale_applied = units.scale_applied }
  let oracle: Awaited<ReturnType<typeof geometryOracle>> | null = null
  const getOracle = async () => (oracle ??= await geometryOracle(t, { ...e, tolerances: { ...(e.tolerances ?? {}), ...(g.tolerances ?? {}) } }, extra, g.truth))

  for (const f of wanted) {
    await row(meta(f, e.id, mode, testName, variant), d, async (): Promise<Outcome> => {
      const o = await getOracle()
      const metrics = { faces: t.faces.length, bodies: t.bodies.length }
      switch (f) {
        case 'topology': {
          const out = fromChecks(o.checks, isTopo, { metrics })
          if (e.id === 'A05' && out.status === 'fail' && o.checks.some((c) => c.name === 'bbox' && c.status === 'fail')) out.notes += '\nA05 bbox: see FINDINGS_LOG F-9 (OCC bbox not tight on the torus)'
          return { ...out, actual: { ...(out.actual as object), report: topoSummary(t) } }
        }
        case 'inertia': return fromChecks(o.checks, (n) => n === 'inertia' || n === 'centroid', { metrics })
        case 'mass': return fromChecks(o.checks, (n) => n.startsWith('mass['), { metrics, notes: 'API volume x density (the UI mass panel is lane 2D)' })
        case 'units.scale': return fromChecks(o.checks, (n) => n === 'source_units' || n === 'scale_applied' || n === 'volume' || n === 'bbox', { metrics, notes: units.note ?? '' })
        case 'small_features': return smallFeatures(t, truth, o.checks)
        case 'interfaces': return interfaces(t, truth, o.checks)
        case 'measure': {
          const out = fromChecks(o.checks, (n) => n.startsWith('measurement['))
          const errs = measured!.filter((m) => m.error)
          return { ...out, status: errs.length ? 'fail' : out.status, actual: { ...(out.actual as object), measured }, notes: [out.notes, errs.length ? `measure call failed: ${errs.map((m) => m.error).join('; ')}` : ''].filter(Boolean).join('\n') }
        }
      }
      throw new Error(`unknown feature ${f}`)
    })
  }
}

/** Kind counts from the oracle, plus every manifest item matched to a reported feature: same kind, value within
 * 1e-3 relative, its entity's bbox containing the item's `at` point; and the reported threshold. */
function smallFeatures(t: GeometryTopology, truth: Truth, checks: Parameters<typeof fromChecks>[0]): Outcome {
  const sf = truth.small_features ?? {}
  const items: any[] = sf.items ?? []
  const bboxOf = (dim: number, tag: number): number[] | undefined => (dim === 1 ? t.edges.find((x) => x.tag === tag)?.bbox : dim === 2 ? t.faces.find((x) => x.tag === tag)?.bbox : undefined)
  const inBox = (p: number[], bb?: number[], tol = 1e-4) => !!bb && p.every((v, i) => v >= bb[i] - tol && v <= bb[i + 3] + tol)
  const used = new Set<number>()
  const unmatched: string[] = []
  for (const it of items) {
    const i = t.small_features.findIndex((f, k) => !used.has(k) && f.kind === it.kind && Math.abs(f.value - it.value) <= 1e-3 * Math.abs(it.value) + 1e-9 && inBox(it.at.point, bboxOf(f.dim, f.tag)))
    if (i < 0) unmatched.push(`${it.kind} ${it.name} (${it.value})`)
    else used.add(i)
  }
  const extraReported = t.small_features.filter((_, k) => !used.has(k)).map((f) => `${f.kind} d${f.dim}#${f.tag} ${f.value}`)
  // the manifest threshold is a length: short edges use it, small faces its square (an area); sliver faces use a ratio
  const want = (k: string) => (k === 'short_edge' ? sf.threshold : k === 'small_face' ? sf.threshold ** 2 : null)
  const badThreshold = sf.threshold != null ? t.small_features.filter((f) => want(f.kind) != null && Math.abs(f.threshold - want(f.kind)) > 1e-6 * want(f.kind)) : []
  const out = fromChecks(checks, (n) => n.startsWith('small_features'))
  const ok = out.status !== 'fail' && !unmatched.length && !badThreshold.length && (!items.length || !extraReported.length)
  return {
    status: ok ? 'pass' : 'fail',
    expected: { counts: sf.counts ?? null, threshold: sf.threshold ?? null, items: items.map((i) => `${i.kind} ${i.name} ${i.value}`) },
    actual: { counts: out.actual, reported: t.small_features.map((f) => ({ kind: f.kind, dim: f.dim, tag: f.tag, value: f.value, threshold: f.threshold, hint: f.hint })) },
    notes: [out.notes, unmatched.length ? `not reported: ${unmatched.join('; ')}` : '', items.length && extraReported.length ? `reported but not in the manifest: ${extraReported.join('; ')}` : '', badThreshold.length ? `threshold differs from the manifest (${sf.threshold} for lengths, its square for areas): ${badThreshold.map((f) => `${f.kind} ${f.threshold}`).join(', ')}` : ''].filter(Boolean).join('\n'),
  }
}

/** Interfaces and gaps from the oracle, plus: gaps the manifest says must not be reported, conformal shared faces
 * (contact interfaces list the shared face, and the topology has one face less per shared face), line contacts. */
function interfaces(t: GeometryTopology, truth: Truth, checks: Parameters<typeof fromChecks>[0]): Outcome {
  const out = fromChecks(checks, (n) => n.startsWith('interfaces') || n.startsWith('gaps'))
  const notes: string[] = [out.notes ?? '']
  let bad = out.status === 'fail'
  for (const g of truth.gaps_not_reported ?? []) {
    if (t.gaps.some((x) => Math.abs(x.distance - g.distance) <= 1e-6 + 1e-6 * g.distance)) { bad = true; notes.push(`gap ${g.distance} reported but should not be (${g.why})`) }
  }
  for (const i of truth.interfaces ?? []) {
    if (i.kind === 'contact' && !i.tied && (i.shared_faces ?? []).length) {
      const got = t.interfaces.filter((x) => x.kind === 'contact' && !x.tied)
      if (!got.some((x) => x.face_tags.length === i.shared_faces.length)) { bad = true; notes.push(`contact ${i.a}/${i.b}: expected ${i.shared_faces.length} shared face(s), got ${JSON.stringify(got.map((x) => x.face_tags))}`) }
    }
  }
  if (truth.line_contacts) notes.push(`line contacts (manifest): ${truth.line_contacts.map((l: any) => `${l.a}/${l.b} along ${l.length} mm`).join('; ')}; reported interfaces: ${t.interfaces.length} (FINDINGS_LOG F-10: edge-only contact gives no interface; recorded, not graded)`)
  return {
    status: bad ? 'fail' : 'pass',
    expected: { interfaces: truth.interfaces ?? [], gaps: truth.gaps ?? [], gaps_not_reported: truth.gaps_not_reported ?? [] },
    actual: { interfaces: t.interfaces.map((i) => ({ kind: i.kind, a: i.body_a, b: i.body_b, area: i.area, volume: i.volume, tied: !!i.tied, faces: i.face_tags })), gaps: t.gaps.map((g) => g.distance), checks: out.actual },
    notes: notes.filter(Boolean).join('\n'),
  }
}

const all = entries().filter((e) => formatsOf(e).length)
for (const mode of MODES) {
  const stepRef = new Map<string, GeometryTopology>()
  for (const e of all) {
    const name = `import ${e.id} ${mode}`
    test(name, { timeout: 15 * 60_000 }, async () => {
      for (const f of formatsOf(e)) await gradeImport(mode, e, f, name, stepRef)
    })
  }
}

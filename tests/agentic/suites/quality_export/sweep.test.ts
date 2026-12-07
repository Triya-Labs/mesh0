/** Lane 2C sweep: every meshable corpus geometry at default settings, both modes. Per mesh:
 *  - export.inp        full inp_validate (syntax, ids, winding, mid-side nodes, sets, surfaces, ties, volumes vs truth)
 *  - quality.verdict   gate verdict recomputed from the deck's elements (oracle gate table) and node checks
 *  - quality.dof       dof = 3 x nodes of the deck's *NODE block
 *  - quality.stats     min / max / mean / std / p99.9 and histogram of every metric recomputed from the .msh
 * plus hex_formulation variants on A06 / A01 (export.hex_default) and QUALITY_FAIL / QUALITY_WARN on B03 / F04
 * (export.quality_sets). A geometry that does not import or mesh still gets its rows (status fail, blocked_by).
 * D05_stl_leaky's four rows expect a clean refusal instead (REFUSE, plan §5.3). */
import { describe, test as it } from 'node:test'
import { budgetFor, entries, type CorpusEntry, type DriverJob, type MeshSummary, type Mode } from '../../harness/index.ts'
import { addRow, driver, failedChecks, importEntry, MODES, oracleStatus, resetDriver, validateMesh, withGlobal, type Validation } from './common.ts'

const KNOWN: Record<string, string> = {
  A03: 'F-4: sphere fails import with default healing',
  D01_iges: 'F-7: IGES imports as faces only',
  D01_stl: 'F-8: STL volume reported as 0',
  D05_stl_closed: 'F-8: STL volume reported as 0',
}

/** Milestone 2 plan §5.3 (D05, decision D3): a leaky STL has no volume, so solid meshing must refuse cleanly. The four
 * rows of these cases expect the job to fail within budget, write no mesh (so no .inp), and say what is wrong and how
 * to fix it. */
const REFUSE: Record<string, { says: RegExp[]; why: string }> = {
  D05_stl_leaky: { says: [/not closed/i, /close the holes|mesh it as a surface/i], why: 'leaky STL: no closed volume, so no solid deck (plan D05 / D3)' },
}

async function refusalRows(mode: Mode, test: string, c: Case, base: string, features: string[]): Promise<void> {
  const r = REFUSE[c.key]
  const t0 = performance.now()
  const d = await driver(mode)
  const im = await importEntry(d, c.e, c.format)
  let actual: Record<string, unknown>
  let ok: boolean
  if (im.job.status !== 'succeeded') {
    actual = { import: im.job.status, error: im.job.error }
    ok = false
  } else {
    const { job, mesh } = await d.meshAndWait(im.pid, test, await d.getSettings(im.pid), budgetFor(mode, c.e))
    const error = String(job.error ?? '')
    const meshes = (await d.project(im.pid)).mesh_ids?.length ?? 0
    const said = r.says.map((re) => re.test(error))
    actual = { status: job.status, error: error.slice(0, 400), mesh_written: !!mesh || meshes > 0, message_checks: said }
    ok = job.status === 'failed' && !mesh && meshes === 0 && said.every(Boolean)
  }
  const seconds = (performance.now() - t0) / 1000
  for (const f of features) {
    addRow({ test, id: `${base}/${f}`, feature: f, geometry: c.key, mode }, {
      status: ok ? 'pass' : 'fail',
      expected: { status: 'failed within budget (not timeout, not succeeded)', inp: 'none written', message: r.says.map(String), why: r.why },
      actual, metrics: { seconds },
    }, seconds)
  }
}

interface Case { key: string; e: CorpusEntry; format?: string; settings?: Partial<MeshSummary['settings']['global_settings']>; volume: number | null; volumeRel?: number }

function cases(): Case[] {
  const out: Case[] = []
  for (const e of entries()) {
    const me = (e.mesh_expect ?? {}) as { should_mesh?: boolean; shell_meshable?: boolean }
    const tol = (e.tolerances?.mesh_volume_rel ?? {}) as { order1?: number; order2?: number }
    const vol = typeof e.truth.volume === 'number' ? (e.truth.volume as number) : null
    if (e.id === 'F05' || e.id === 'F01') continue // corrupt inputs (2A) and the self-intersecting solid (failure suite)
    if (e.id === 'D04') { out.push({ key: 'D04', e, settings: { element_type: 'surface_tri' }, volume: null }); continue }
    if (!me.should_mesh) continue
    const formats = Object.keys(e.files).filter((f) => !['settings', 'step_v2'].includes(f))
    for (const f of formats) {
      const key = formats.length > 1 ? `${e.id}_${f}` : e.id
      // STL bodies are faceted: their mesh volume is the faceted volume, graded at the order-1 tolerance
      out.push({ key, e, format: f, volume: vol, volumeRel: f.startsWith('stl') ? Math.max(tol.order1 ?? 0.03, 0.01) : tol.order2 })
    }
  }
  return out
}

// Hex rows (Wave B, plan section 6): on the server these rows grade the swept mesher (hex_method auto), which must
// make A06 and A01 all hexahedra; its linear default is C3D8I (decision D3), so the oracle is told `incompatible` for
// the default linear row. The `_legacy` copies keep the old rows with hex_method subdivision (server only: the frozen
// in-browser engine only knows subdivision, so its rows keep their old meaning).
type HexCase = { key: string; geo: string; order: 1 | 2; form: 'default' | 'incompatible' | 'full' | 'reduced'; legacy?: boolean }
const HEX_BASE: HexCase[] = [
  ...(['default', 'incompatible', 'full', 'reduced'] as const).flatMap((form) => ([1, 2] as const).map((order) => ({ key: `A06_hex_o${order}_${form}`, geo: 'A06', order, form }))),
  { key: 'A01_hex_o1_default', geo: 'A01', order: 1, form: 'default' },
  { key: 'A01_hex_o2_default', geo: 'A01', order: 2, form: 'default' },
]
const HEX: HexCase[] = [...HEX_BASE, ...HEX_BASE.map((h) => ({ ...h, key: `${h.key}_legacy`, legacy: true }))]

interface MeshRun { job: DriverJob | null; mesh: MeshSummary | null; v: Validation | null; blocked: string | null; seconds: number; notes: string }

async function meshAndValidate(mode: Mode, test: string, c: { e: CorpusEntry; format?: string }, global: Record<string, unknown>, expect: Record<string, unknown>): Promise<MeshRun> {
  const notes: string[] = []
  for (let attempt = 1; attempt <= 2; attempt++) {
    const t0 = performance.now()
    try {
      const d = await driver(mode)
      const im = await importEntry(d, c.e, c.format)
      if (im.job.status !== 'succeeded') return { job: im.job, mesh: null, v: null, blocked: `import ${im.job.status}: ${String(im.job.error ?? '').slice(0, 300)}`, seconds: (performance.now() - t0) / 1000, notes: notes.join('\n') }
      const s = withGlobal(await d.getSettings(im.pid), global)
      const { job, mesh } = await d.meshAndWait(im.pid, test, s, budgetFor(mode, c.e))
      if (!mesh) return { job, mesh: null, v: null, blocked: `mesh ${job.status}: ${String(job.error ?? '').slice(0, 300)}`, seconds: (performance.now() - t0) / 1000, notes: notes.join('\n') }
      const v = await validateMesh(d, im.pid, mesh, test, expect)
      return { job, mesh, v, blocked: null, seconds: (performance.now() - t0) / 1000, notes: [...notes, attempt === 2 ? 'flaky: passed on retry' : ''].filter(Boolean).join('\n') }
    } catch (e) {
      notes.push(`attempt ${attempt}: error: ${String((e as Error)?.stack ?? e).slice(0, 1500)}`)
      await resetDriver(mode)
      if (attempt === 2) throw Object.assign(new Error(notes.join('\n')), { notes })
    }
  }
  throw new Error('unreachable')
}

function errorRows(test: string, base: string, geometry: string, mode: Mode, features: string[], err: unknown) {
  const notes = String((err as Error)?.message ?? err)
  // the browser tab crashing on both attempts, each in a fresh context, is the product (the in-browser mesher), not infra
  const crashed = mode === 'pwa' && (notes.match(/Target crashed/g) ?? []).length >= 2
  for (const f of features) addRow({ test, id: `${base}/${f}`, feature: f, geometry, mode }, {
    status: crashed ? 'fail' : 'error', expected: crashed ? 'the default mesh completes' : null, actual: crashed ? 'the page crashed while meshing (both attempts, fresh browser context each time)' : null,
    notes: (crashed ? 'PWA tab crash, reproducible: ' : '') + notes.slice(0, 4000),
  })
}

function blockedRows(test: string, base: string, geometry: string, mode: Mode, features: string[], r: MeshRun, known?: string) {
  for (const f of features) {
    addRow({ test, id: `${base}/${f}`, feature: f, geometry, mode }, {
      status: 'fail', expected: 'a successful default mesh', actual: r.blocked, metrics: { elements: null },
      notes: [`blocked_by: ${r.blocked?.split(':')[0]}`, known ? `known: ${known}` : '', r.notes].filter(Boolean).join('\n'),
    }, r.seconds)
  }
}

for (const mode of MODES) {
  describe(`quality_export sweep ${mode}`, () => {
    for (const c of cases()) {
      const test = `quality_export/sweep/${c.key}/${mode}`
      it(test, async () => {
        const base = `quality_export/${c.key}/${mode}`
        const features = ['export.inp', 'quality.verdict', 'quality.dof', 'quality.stats']
        const expect: Record<string, unknown> = c.volume != null ? { volume: c.volume, ...(c.volumeRel ? { volume_rel: c.volumeRel } : {}) } : {}
        if (REFUSE[c.key]) {
          try { return await refusalRows(mode, test, c, base, features) } catch (e) { await resetDriver(mode); return errorRows(test, base, c.key, mode, features, e) }
        }
        let r: MeshRun
        try { r = await meshAndValidate(mode, test, c, c.settings ?? {}, expect) } catch (e) { return errorRows(test, base, c.key, mode, features, e) }
        const known = KNOWN[c.key] ?? KNOWN[c.e.id]
        if (!r.v) return blockedRows(test, base, c.key, mode, features, r, known)
        const { v, mesh } = r
        const info = (v.stats.info ?? {}) as { source?: string }
        const m = { elements: mesh!.num_elements, nodes: mesh!.num_nodes, mesh_seconds: mesh!.mesh_seconds ?? mesh!.wall_seconds }
        const ev = [] as string[]
        const fails = failedChecks(v.inp)
        addRow({ test, id: `${base}/export.inp`, feature: 'export.inp', geometry: c.key, mode }, {
          status: oracleStatus(v.inp) as 'pass', expected: expect, actual: fails.length ? fails : { types: (v.inp.stats as Record<string, unknown>)?.types, volume: (v.inp.stats as Record<string, unknown>)?.volume },
          metrics: m, evidence: ev, notes: [v.inp.error ?? '', known ? `known: ${known}` : '', r.notes, fails.some((f) => f.name === 'coincident_nodes_vs_summary') ? 'see F-1 (duplicate_nodes counts tie nodes)' : ''].filter(Boolean).join('\n'),
        }, r.seconds)
        const vd = v.verdict
        addRow({ test, id: `${base}/quality.verdict`, feature: 'quality.verdict', geometry: c.key, mode }, {
          status: vd.recomputed == null ? 'error' : vd.reported === vd.recomputed && vd.consistent_with_rules ? 'pass' : 'fail',
          expected: { verdict: vd.recomputed, because: vd.reasons }, actual: { verdict: vd.reported, gates: mesh!.gates ? { ...mesh!.gates, rules: mesh!.gates.rules.filter((x) => x.count > 0) } : null, consistent_with_own_rules: vd.consistent_with_rules },
          metrics: m, notes: vd.reported === 'fail' && vd.recomputed !== 'fail' && (mesh!.gates?.rules.find((x) => x.id === 'duplicate_nodes')?.count ?? 0) > 0 ? 'F-1: duplicate_nodes counts tie-surface nodes' : '',
        })
        addRow({ test, id: `${base}/quality.dof`, feature: 'quality.dof', geometry: c.key, mode }, {
          status: v.dof.reported === v.dof.expected && v.dof.summaryNodes === v.deckNodes ? 'pass' : 'fail',
          expected: { dof: v.dof.expected, nodes: v.deckNodes }, actual: { dof: v.dof.reported, num_nodes: v.dof.summaryNodes }, metrics: m,
        })
        const sf = failedChecks(v.stats)
        addRow({ test, id: `${base}/quality.stats`, feature: 'quality.stats', geometry: c.key, mode }, {
          status: oracleStatus(v.stats) as 'pass', expected: 'summary.quality equals the recomputation from the .msh (rel 1e-6; histogram within 0.1 %)',
          actual: sf.length ? sf : { metrics: v.stats.checks.filter((x) => x.name.endsWith('.stats')).length, source: info.source }, metrics: m, notes: v.stats.error ?? '',
        })
        if (c.key === 'A01_step') {
          // the .msh export must open in desktop gmsh (native 64-bit build): the oracle reads it back
          addRow({ test, id: `${base}/export.msh`, feature: 'export.msh', geometry: c.key, mode }, {
            status: info.source === 'msh' ? 'pass' : 'fail', expected: 'readable by native (64-bit) gmsh', actual: info.source ?? null,
            evidence: [], notes: info.source === 'msh' ? '' : 'binary MSH 4.1 written by gmsh-wasm (32-bit size_t) cannot be opened by 64-bit gmsh; stats were recomputed from the .inp instead',
          })
        }
        if (c.e.id === 'B03' || c.e.id === 'F04') {
          const q = ['quality_fail_set', 'quality_warn_set', 'quality_fail_size_vs_summary', 'quality_warn_size_vs_summary'].map((n) => v.inp.checks.find((x) => x.name === n))
          const ok = q.every((x) => x?.status === 'pass')
          const wantWarn = !!(c.e.mesh_expect as { aspect_ratio_warn_expected?: boolean })?.aspect_ratio_warn_expected
          const warned = mesh!.gates?.warned_elements ?? 0
          addRow({ test, id: `${base}/export.quality_sets`, feature: 'export.quality_sets', geometry: c.key, mode }, {
            status: ok && (!wantWarn || warned > 0) ? 'pass' : 'fail',
            expected: { sets_match_recomputation: true, ...(wantWarn ? { warned_elements: '> 0 (aspect ratio)' } : {}) },
            actual: { checks: q.map((x) => x && { name: x.name, status: x.status, expected: x.expected, actual: x.actual }), failed_elements: mesh!.gates?.failed_elements, warned_elements: warned, rules: mesh!.gates?.rules.filter((x) => x.count > 0) },
            metrics: m,
          })
        }
      })
    }

    for (const h of HEX) {
      if (h.legacy && mode !== 'server') continue
      const swept = mode === 'server' && !h.legacy
      const test = `quality_export/hex/${h.key}/${mode}`
      it(test, async () => {
        const id = `quality_export/${h.key}/${mode}/export.hex_default`
        const e = entries({ ids: [h.geo] })[0]
        const expect = { order: h.order, hex_formulation: swept && h.order === 1 && h.form === 'default' ? 'incompatible' : h.form, volume: e.truth.volume, volume_rel: h.order === 1 ? 0.03 : 0.005 }
        let r: MeshRun
        try { r = await meshAndValidate(mode, test, { e }, { element_type: 'hexahedral', element_order: h.order, hex_formulation: h.form, ...(mode === 'server' ? { hex_method: h.legacy ? 'subdivision' : 'auto' } : {}) }, expect) } catch (err) { return errorRows(test, `quality_export/${h.key}/${mode}`, h.geo, mode, ['export.hex_default'], err) }
        if (!r.v) return blockedRows(test, `quality_export/${h.key}/${mode}`, h.geo, mode, ['export.hex_default'], r)
        const types = Object.keys(r.mesh!.element_counts)
        const fails = failedChecks(r.v.inp)
        // a swept row is all hexahedra, and the report says every body was swept
        const allHex = !swept || (r.mesh!.hex?.method === 'auto' && r.mesh!.hex.hex_fraction === 1 && types.length === 1)
        addRow({ test, id, feature: 'export.hex_default', geometry: h.geo, mode }, {
          status: (allHex ? oracleStatus(r.v.inp) : 'fail') as 'pass', expected: swept ? { ...expect, hex_method: 'auto', hex_fraction: 1 } : expect, actual: { element_counts: r.mesh!.element_counts, ...(r.mesh!.hex ? { hex: r.mesh!.hex } : {}), hex_check: r.v.inp.checks.find((x) => x.name === 'hex_element_type'), failed: fails },
          metrics: { elements: r.mesh!.num_elements, hex_share: (r.mesh!.element_counts[types.find((t) => /^C3D(8|20)/.test(t)) ?? ''] ?? 0) / r.mesh!.num_elements },
          notes: [fails.some((f) => f.name === 'mesh_volume_vs_truth') && h.order === 2 && h.geo !== 'A06' ? 'see F-2 (subdivided hexes do not follow curved faces)' : '', r.notes].filter(Boolean).join('\n'),
        }, r.seconds)
      })
    }
  })
}

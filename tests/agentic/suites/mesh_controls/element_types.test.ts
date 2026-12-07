/** 2B: element type × order. Tet linear / quadratic on A01–A06 and B02, hex linear / quadratic on A01–A06, shell
 * tri / quad × linear / quadratic on A01 and B02, all at default sizing.
 * Oracles: inp_validate (CalculiX types, order, hex formulation, winding, mid-side nodes, isoparametric volume vs the
 * manifest within its mesh_volume_rel) and, for shells, the Gauss area of the surface mesh vs the manifest area.
 * Hex rows (Wave B, plan section 6): on the server `hex1` / `hex2` grade the swept mesher (hex_method auto). A part the
 * product sweeps must come out all hexahedra (C3D8I linear, C3D20R quadratic) inside the B-HEX scaled-Jacobian gate
 * (min >= 0.35, median >= 0.85); a part it does not sweep must get tetrahedra with the reason per body (decision D2).
 * `hex1_legacy` / `hex2_legacy` keep the old rows with hex_method subdivision (server only: the in-browser engine is
 * frozen and only knows subdivision, so its `hex1` / `hex2` rows keep their old meaning).
 * Known: F-2 (subdivided hexes do not follow curved faces), F-4 (A03 does not import). */
import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { test } from 'node:test'
import { budgetFor, type Driver } from '../../harness/index.ts'
import { blocked, defaults, eachMode, geometry, meshFiles, mshSizeT, probe, r4, rel, row, SCRATCH, validateDeck, type Geo } from './common.ts'

type Variant = { name: string; type: 'tetrahedral' | 'hexahedral' | 'surface_tri' | 'surface_quad'; order: 1 | 2; legacy?: boolean }
const TET: Variant[] = [{ name: 'tet1', type: 'tetrahedral', order: 1 }, { name: 'tet2', type: 'tetrahedral', order: 2 }]
const HEX: Variant[] = [{ name: 'hex1', type: 'hexahedral', order: 1 }, { name: 'hex2', type: 'hexahedral', order: 2 },
  { name: 'hex1_legacy', type: 'hexahedral', order: 1, legacy: true }, { name: 'hex2_legacy', type: 'hexahedral', order: 2, legacy: true }]
// sweep classes the swept mesher meshes with hexahedra: one-to-one (PR-B2), stacked and revolve (PR-B3), blocks (PR-B4)
const SWEPT_CLASSES = new Set(['one_to_one', 'stacked', 'revolve', 'blocks'])
const B_HEX_GATE = { min: 0.35, median: 0.85 }
const SWEPT_TYPES: Record<1 | 2, string> = { 1: 'C3D8I', 2: 'C3D20R' }
const TET_TYPES: Record<1 | 2, string> = { 1: 'C3D4', 2: 'C3D10' }
const SHELL: Variant[] = [
  { name: 'tri1', type: 'surface_tri', order: 1 }, { name: 'tri2', type: 'surface_tri', order: 2 },
  { name: 'quad1', type: 'surface_quad', order: 1 }, { name: 'quad2', type: 'surface_quad', order: 2 },
]
const PLAN: Record<string, Variant[]> = {
  A01: [...TET, ...HEX, ...SHELL], A02: [...TET, ...HEX], A03: [...TET, ...HEX], A04: [...TET, ...HEX],
  A05: [...TET, ...HEX], A06: [...TET, ...HEX], B02: [...TET, ...SHELL],
}
const EXPECTED_TYPES: Record<string, string[]> = {
  tet1: ['C3D4'], tet2: ['C3D10'], hex1: ['C3D8'], hex2: ['C3D20R'], hex1_legacy: ['C3D8'], hex2_legacy: ['C3D20R'], tri1: ['S3'], tri2: ['S6'], quad1: ['S4'], quad2: ['S8'],
}
const CURVED = new Set(['A02', 'A03', 'A04', 'A05'])
const VOLUME_CHECKS = ['syntax', 'node_count_per_type', 'ccx_element_types', 'element_order', 'hex_element_type', 'winding_positive_jacobian', 'midside_nodes_on_edges', 'mesh_volume_vs_truth']
const SHELL_CHECKS = ['syntax', 'node_count_per_type', 'ccx_element_types', 'element_order', 'midside_nodes_on_edges']

const feature = (v: Variant) => (v.type === 'tetrahedral' ? `mesh.tet.order${v.order}` : v.type === 'hexahedral' ? `mesh.hex.${v.legacy ? 'legacy.' : ''}order${v.order}` : `mesh.shell.${v.type === 'surface_tri' ? 'tri' : 'quad'}.order${v.order}`)

/** `hex1` / `hex2` on the server: the swept mesher. */
async function sweptVariant(d: Driver, g: Geo, v: Variant) {
  const truth = g.e.truth as { volume: number }
  const tol = (g.e.tolerances as { mesh_volume_rel?: { order1: number; order2: number } } | undefined)?.mesh_volume_rel ?? { order1: 0.03, order2: 0.005 }
  const volRel = v.order === 1 ? tol.order1 : tol.order2
  const classes = (g.e.mesh_expect as { sweep_class?: Record<string, string[]> } | undefined)?.sweep_class?.step ?? []
  const swept = classes.length === 1 && SWEPT_CLASSES.has(classes[0])
  const want = swept ? SWEPT_TYPES[v.order] : TET_TYPES[v.order]
  const expected = swept
    ? { deck_types: [want], hex_fraction: 1, scaled_jacobian: B_HEX_GATE, volume: truth.volume, volume_rel: volRel }
    : { deck_types: [want], method: 'tet', reason: 'per body, and a warning (decision D2)', sweep_class: classes, volume: truth.volume, volume_rel: volRel }
  return row('element_types', g.e.id, v.name, d, feature(v), async () => {
    if (!g.ok) return blocked(g, expected)
    const s = await defaults(d, g, { element_type: v.type, element_order: v.order, hex_method: 'auto' })
    const m = await meshFiles(d, g, `${v.name}`, s, { msh: false })
    if (!m.mesh) return { status: m.job.status === 'timeout' ? 'timeout' : 'fail', expected, actual: { job: m.job.status, error: m.error, diagnostics: (m.job.result as Record<string, unknown> | null)?.diagnostics ?? null }, metrics: { seconds_mesh: m.seconds }, notes: m.error ?? '' }
    const metrics = { elements: m.mesh.num_elements, nodes: m.mesh.num_nodes, seconds_mesh: r4(m.seconds) }
    // the oracle is told which CalculiX hex the swept mesher writes: C3D8I is its linear default (decision D3)
    const vd = await validateDeck(m.inp!, { order: v.order, hex_formulation: v.order === 1 ? 'incompatible' : 'default', volume: truth.volume, volume_rel: volRel }, swept ? VOLUME_CHECKS : VOLUME_CHECKS.filter((c) => c !== 'hex_element_type'))
    const deckTypes = Object.keys((vd.stats as { types?: Record<string, number> })?.types ?? m.mesh.element_counts)
    const typesOk = deckTypes.length === 1 && deckTypes[0] === want
    const bodies = m.mesh.per_body
    const hex = m.mesh.hex ?? null
    const notes: string[] = []
    if (vd.others.length) notes.push(`other inp_validate failures (graded by 2C): ${vd.others.join(', ')}`)
    if (vd.missing.length) notes.push(`checks not reported: ${vd.missing.join(', ')}`)
    const failed = vd.failed.map((c) => ({ check: c.name, expected: c.expected, actual: c.actual }))
    const volume = (vd.stats as { volume?: number })?.volume ?? null
    const actual = { deck_types: m.mesh.element_counts, hex, bodies: bodies.map((b) => ({ tag: b.tag, method: b.method, source_rung: b.source_rung, layers: b.layers, scaled_jacobian: b.scaled_jacobian, reason: b.reason })), volume, volume_rel_err: volume == null ? null : r4(rel(volume, truth.volume)), failed_checks: failed, warnings: m.mesh.warnings }
    let ok: boolean
    if (swept) {
      const gate = bodies.every((b) => b.method === 'sweep' && !!b.scaled_jacobian && b.scaled_jacobian.min >= B_HEX_GATE.min && b.scaled_jacobian.median >= B_HEX_GATE.median)
      ok = vd.ok && typesOk && hex?.method === 'auto' && hex.hex_fraction === 1 && gate && m.mesh.gates?.failed_elements === 0
    } else {
      const told = bodies.every((b) => b.method === 'tet' && !!b.reason?.text) && m.mesh.warnings.some((w) => w.includes('tetrahedra, not swept hexahedra'))
      ok = vd.ok && typesOk && hex?.method === 'auto' && hex.swept_bodies === 0 && told
      notes.push(`not swept (sweep class ${classes.join(', ') || 'unknown'}): ${bodies[0]?.reason?.text ?? 'no reason reported'}`)
    }
    return { status: ok ? 'pass' : 'fail', expected, actual, metrics, notes: notes.join('\n') }
  })
}

async function variant(d: Driver, g: Geo, v: Variant) {
  if (v.type === 'hexahedral' && !v.legacy && d.mode === 'server') return sweptVariant(d, g, v)
  if (v.legacy && d.mode !== 'server') return null
  const truth = g.e.truth as { volume: number; area: number }
  const tol = (g.e.tolerances as { mesh_volume_rel?: { order1: number; order2: number } } | undefined)?.mesh_volume_rel ?? { order1: 0.03, order2: 0.005 }
  const volRel = v.order === 1 ? tol.order1 : tol.order2
  const shell = v.type.startsWith('surface')
  const expected = shell
    ? { deck_types: EXPECTED_TYPES[v.name], area: truth.area, area_rel: 1e-3, quad_fraction: v.type === 'surface_quad' ? '>= 0.9' : undefined }
    : { deck_types: EXPECTED_TYPES[v.name], volume: truth.volume, volume_rel: volRel }
  return row('element_types', g.e.id, v.name, d, feature(v), async () => {
    if (!g.ok) return blocked(g, expected)
    const s = await defaults(d, g, { element_type: v.type, element_order: v.order, ...(v.legacy ? { hex_method: 'subdivision' as const } : {}) })
    const m = await meshFiles(d, g, `${v.name}`, s, { msh: shell })
    if (!m.mesh) return { status: m.job.status === 'timeout' ? 'timeout' : 'fail', expected, actual: { job: m.job.status, error: m.error, diagnostics: (m.job.result as Record<string, unknown> | null)?.diagnostics ?? null }, metrics: { seconds_mesh: m.seconds }, notes: m.error ?? '' }
    const metrics = { elements: m.mesh.num_elements, nodes: m.mesh.num_nodes, seconds_mesh: r4(m.seconds) }
    const types = m.mesh.element_counts
    const vd = await validateDeck(m.inp!, shell ? { order: v.order, mesh_only: true } : { order: v.order, hex_formulation: 'default', volume: truth.volume, volume_rel: volRel }, shell ? SHELL_CHECKS : VOLUME_CHECKS)
    const deckTypes = Object.keys((vd.stats as { types?: Record<string, number> })?.types ?? types)
    const typesOk = deckTypes.length > 0 && deckTypes.every((t) => EXPECTED_TYPES[v.name].includes(t))
    const notes: string[] = []
    if (vd.others.length) notes.push(`other inp_validate failures (graded by 2C): ${vd.others.join(', ')}`)
    if (vd.missing.length) notes.push(`checks not reported: ${vd.missing.join(', ')}`)
    const failed = vd.failed.map((c) => ({ check: c.name, expected: c.expected, actual: c.actual }))
    if (shell) {
      const [sa] = await probe(m.msh!, [{ kind: 'surface_area' }])
      const quads = Object.entries(types).filter(([t]) => /^S(4|8)/.test(t)).reduce((a, [, n]) => a + n, 0)
      const total = Object.values(types).reduce((a, n) => a + n, 0)
      const quadFraction = total ? quads / total : 0
      const areaOk = rel(sa.area, truth.area) <= 1e-3
      const quadOk = v.type !== 'surface_quad' || quadFraction >= 0.9
      const typeOk = v.type === 'surface_quad' ? deckTypes.some((t) => EXPECTED_TYPES[v.name].includes(t)) : typesOk
      const ok = vd.ok && areaOk && quadOk && typeOk
      if (!quadOk) notes.push(`surface_quad left ${total - quads} of ${total} elements as triangles`)
      return { status: ok ? 'pass' : 'fail', expected, actual: { deck_types: types, area: r4(sa.area), area_rel_err: r4(rel(sa.area, truth.area)), quad_fraction: r4(quadFraction), failed_checks: failed }, metrics, notes: notes.join('\n') }
    }
    const volume = (vd.stats as { volume?: number })?.volume ?? null
    const ok = vd.ok && typesOk
    if (!ok && v.type === 'hexahedral' && CURVED.has(g.e.id) && vd.failed.some((c) => c.name === 'mesh_volume_vs_truth')) notes.push('confirms F-2: subdivided hexes do not follow curved faces')
    return { status: ok ? 'pass' : 'fail', expected, actual: { deck_types: types, volume: volume, volume_rel_err: volume == null ? null : r4(rel(volume, truth.volume)), failed_checks: failed, warnings: m.mesh.warnings }, metrics, notes: notes.join('\n') }
  })
}

for (const [id, variants] of Object.entries(PLAN)) {
  test(`element_types/${id}`, { timeout: 60 * 60_000 }, async () => {
    await eachMode(async (d) => {
      const g = await geometry(d, id)
      for (const v of variants) await variant(d, g, v)
    })
  })
}


// the binary .msh export opened by native (64-bit) gmsh, as a user of the exported file would: found while measuring
// PWA meshes, whose .msh declares sizeof(size_t) = 4
test('msh_export/A06', { timeout: 10 * 60_000 }, async () => {
  await eachMode(async (d) => {
    const g = await geometry(d, 'A06')
    const expected = { native_gmsh_opens_msh: true, size_t_declared: 8 }
    await row('msh_export', 'A06', 'native_gmsh_reads', d, 'export.msh', async () => {
      if (!g.ok) return blocked(g, expected)
      const { job, mesh } = await d.meshAndWait(g.pid, 'msh_export', await defaults(d, g), budgetFor(d.mode, g.e))
      if (!mesh) return { status: job.status === 'timeout' ? 'timeout' : 'fail', expected, actual: { error: job.error } }
      const bytes = await d.exportBytes(g.pid, mesh.id, 'msh')
      const dir = resolve(SCRATCH, d.label, 'A06')
      mkdirSync(dir, { recursive: true })
      const path = resolve(dir, 'raw_export.msh')
      writeFileSync(path, bytes)
      let opened = true
      let error: string | null = null
      let types: unknown = null
      try { types = (await probe(path, [{ kind: 'types' }]))[0].types } catch (e) { opened = false; error = (e as Error).message }
      return { status: opened ? 'pass' : 'fail', expected, actual: { size_t_declared: mshSizeT(bytes), opened, error, types, bytes: bytes.length }, notes: opened ? '' : 'the exported .msh cannot be opened by 64-bit gmsh (the desktop app, the Python API): gmsh-wasm writes binary MSH 4.1 with 4-byte size_t' }
    })
  })
})

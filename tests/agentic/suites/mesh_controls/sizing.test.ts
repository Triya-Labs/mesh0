/** 2B: local sizing (body, face, edge incl. divisions, vertex) on A06 and B05, named selections in the deck (B05),
 * virtual topology (B05) and saved-selection-scoped sizing (B05).
 *
 * Oracle for sizing: the corner-node edge lengths of the mesh elements classified on the targeted CAD entity
 * (probe.py entity_h). A control of size h passes when the median edge is within [0.6 h, 1.4 h] and the 90th percentile
 * within 2 h; the same entity at default settings is reported alongside so the effect is visible. Every control is
 * meshed on its own (one control per mesh). */
import { test } from 'node:test'
import { resolveScopedControls } from '../../../../apps/web/src/lib/scopedControls.ts'
import type { Driver, MeshSettings, Outcome } from '../../harness/index.ts'
import { blocked, brief, deckProbe, defaults, eachMode, geometry, meshFiles, probe, r4, ref, row, sizing, tagOf, type Geo, type Stats } from './common.ts'

const BAND = { lo: 0.6, hi: 1.4, p90: 2.0 }
function inBand(s: Stats | null | undefined, h: number): boolean {
  return !!s && s.median >= BAND.lo * h && s.median <= BAND.hi * h && s.p90 <= BAND.p90 * h
}

/** default-settings edge lengths per (mode, geometry, entity), for the "before" column */
const baselines = new Map<string, Promise<{ msh: string | null; error: string | null }>>()
function baseline(d: Driver, g: Geo) {
  const key = `${d.label}/${g.e.id}`
  if (!baselines.has(key)) baselines.set(key, (async () => {
    const m = await meshFiles(d, g, 'baseline', await defaults(d, g))
    return { msh: m.msh, error: m.error }
  })())
  return baselines.get(key)!
}

async function sizingRow(d: Driver, g: Geo, variant: string, feature: string, target: { dim: 0 | 1 | 2 | 3; loc: string | { dim: 0 | 1 | 2 | 3; point: number[] } }, h: number, extra: Record<string, unknown> = {}) {
  const expected = { median_edge: [BAND.lo * h, BAND.hi * h], p90_edge_max: BAND.p90 * h, size: h, ...extra }
  return row('sizing', g.e.id, variant, d, feature, async (): Promise<Outcome> => {
    if (!g.ok) return blocked(g, expected)
    const r = ref(g, target.loc)
    const kind = ({ 3: 'body', 2: 'face', 1: 'edge', 0: 'vertex' } as const)[r.dim]
    const s = await defaults(d, g)
    s.sizing_controls = [sizing(kind, [r], h, extra as Partial<MeshSettings['sizing_controls'][number]>)]
    const m = await meshFiles(d, g, variant, s)
    if (!m.mesh) return { status: m.job.status === 'timeout' ? 'timeout' : 'fail', expected, actual: { error: m.error } }
    const [after] = await probe(m.msh!, [{ kind: 'entity_h', dim: r.dim, tag: r.tag }])
    const base = await baseline(d, g)
    const before = base.msh ? (await probe(base.msh, [{ kind: 'entity_h', dim: r.dim, tag: r.tag }]))[0] : null
    const ok = inBand(after.edge_length, h)
    const actual: Record<string, unknown> = { tag: r.tag, after: brief(after.edge_length), before_default: brief(before?.edge_length), elements_on_entity: after.elements ?? null }
    let divisionsOk = true
    if (extra.num_divisions) {
      actual.segments_on_edge = after.elements
      divisionsOk = after.elements === extra.num_divisions
    }
    const notes = !ok ? `median edge on the entity ${r4(after.edge_length?.median)} vs requested ${h}` : ''
    return { status: ok && divisionsOk ? 'pass' : 'fail', expected, actual, metrics: { elements: m.mesh.num_elements, seconds_mesh: r4(m.seconds) }, notes: [notes, divisionsOk ? '' : `edge has ${after.elements} segments, expected ${extra.num_divisions}`].filter(Boolean).join('\n') }
  })
}

test('sizing/A06', { timeout: 30 * 60_000 }, async () => {
  await eachMode(async (d) => {
    const g = await geometry(d, 'A06')
    await sizingRow(d, g, 'face_tip_h1', 'mesh.sizing.face', { dim: 2, loc: 'tip' }, 1.0)
    await sizingRow(d, g, 'edge_top_front_h1', 'mesh.sizing.edge', { dim: 1, loc: 'edge_top_front' }, 1.0)
    // 200 mm edge in 40 divisions = 5 mm segments: the size field (h = 5) and the division count agree
    await sizingRow(d, g, 'edge_divisions_40', 'mesh.sizing.edge', { dim: 1, loc: 'edge_top_front' }, 5.0, { num_divisions: 40 })
    await sizingRow(d, g, 'vertex_tip_corner_h0.5', 'mesh.sizing.vertex', { dim: 0, loc: { dim: 0, point: [200, 0, 0] } }, 0.5)
    await sizingRow(d, g, 'body_h3', 'mesh.sizing.body', { dim: 3, loc: 'body' }, 3.0)
  })
})

const HOLES10 = ['hole10_0', 'hole10_1', 'hole10_2', 'hole10_3']

test('sizing/B05', { timeout: 30 * 60_000 }, async () => {
  await eachMode(async (d) => {
    const g = await geometry(d, 'B05')
    await sizingRow(d, g, 'face_hole10_h0.8', 'mesh.sizing.face', { dim: 2, loc: 'hole10_0' }, 0.8)
    await sizingRow(d, g, 'body_h4', 'mesh.sizing.body', { dim: 3, loc: 'body' }, 4.0)

    // saved selection bound to a face sizing control, resolved the way the app sends jobs (lib/scopedControls.ts),
    // then the set is edited (one more hole) and the control must follow without being touched
    const h = 0.8
    const scopedExpected = { median_edge_on_every_set_face: [BAND.lo * h, BAND.hi * h], follows_set_edit: true }
    await row('sizing', 'B05', 'scoped_by_selection', d, 'mesh.sizing.scoped_selection', async (): Promise<Outcome> => {
      if (!g.ok) return blocked(g, scopedExpected)
      const s = await defaults(d, g)
      const set = { id: 'ns_holes', name: 'HOLES10', entities: HOLES10.map((n) => ref(g, n)), color: null }
      s.named_selections = [set]
      s.sizing_controls = [sizing('face', [], h, { named_selection: set.id })]
      const m1 = await meshFiles(d, g, 'scoped_v1', resolveScopedControls(s))
      if (!m1.mesh) return { status: 'fail', expected: scopedExpected, actual: { error: m1.error } }
      s.named_selections = [{ ...set, entities: [...set.entities, ref(g, 'hole6_0')] }]
      const m2 = await meshFiles(d, g, 'scoped_v2', resolveScopedControls(s))
      if (!m2.mesh) return { status: 'fail', expected: scopedExpected, actual: { error: m2.error } }
      const faces = [...HOLES10, 'hole6_0'].map((n) => ({ n, tag: tagOf(g, n) }))
      const q = faces.map((f) => ({ kind: 'entity_h', dim: 2, tag: f.tag }))
      const [r1, r2] = [await probe(m1.msh!, q), await probe(m2.msh!, q)]
      const per = faces.map((f, i) => ({ face: f.n, v1: r4(r1[i].edge_length?.median), v2: r4(r2[i].edge_length?.median) }))
      const v1ok = HOLES10.every((_, i) => inBand(r1[i].edge_length, h)) && !inBand(r1[4].edge_length, h)
      const v2ok = faces.every((_, i) => inBand(r2[i].edge_length, h))
      return { status: v1ok && v2ok ? 'pass' : 'fail', expected: scopedExpected, actual: { median_edge: per, set_v1_ok: v1ok, set_v2_ok: v2ok }, notes: v1ok && v2ok ? '' : 'a face of the saved selection is not at the control size (or hole6_0 was refined before it joined the set)' }
    })

    // the same scoped settings sent straight to the backend (no client-side resolution): does the backend resolve
    // named_selection itself, or does it mesh the control's stale entities?
    const directExpected = { every_set_face_refined: true }
    await row('sizing', 'B05', 'scoped_by_selection_api_direct', d, 'mesh.sizing.scoped_selection', async (): Promise<Outcome> => {
      if (!g.ok) return blocked(g, directExpected)
      const s = await defaults(d, g)
      const set = { id: 'ns_holes', name: 'HOLES10', entities: HOLES10.map((n) => ref(g, n)), color: null }
      s.named_selections = [set]
      s.sizing_controls = [sizing('face', [ref(g, 'hole10_0')], h, { named_selection: set.id })] // stale: one face
      const m = await meshFiles(d, g, 'scoped_direct', s)
      if (!m.mesh) return { status: 'fail', expected: directExpected, actual: { error: m.error } }
      const r = await probe(m.msh!, HOLES10.map((n) => ({ kind: 'entity_h', dim: 2, tag: tagOf(g, n) })))
      const refined = HOLES10.map((n, i) => ({ face: n, median: r4(r[i].edge_length?.median), refined: inBand(r[i].edge_length, h) }))
      const ok = refined.every((x) => x.refined)
      return { status: ok ? 'pass' : 'fail', expected: directExpected, actual: { per_face: refined }, notes: ok ? '' : 'the backend (server and in-browser engine alike) ignores SizingControl.named_selection: scoping only works when the client resolves it (lib/scopedControls.ts) before sending; any other client of the API meshes the stale entity list' }
    })

    // named selections of every dimension written to the deck
    const nsExpected = { PADS: 'NSET on z = 25 and SURFACE with one face per surface element of the 3 pads', FIXTURE: 'ELSET with every element', EDGE_SEL: 'NSET within the edge bbox' }
    await row('named_selections', 'B05', 'deck', d, 'mesh.named_selections', async (): Promise<Outcome> => {
      if (!g.ok) return blocked(g, nsExpected)
      const pads = ['pad_top_0', 'pad_top_1', 'pad_top_2'].map((n) => ref(g, n))
      const body = ref(g, 'body')
      const padFace = g.topo!.faces.find((f) => f.tag === pads[0].tag)!
      const edgeTag = padFace.edge_tags[0]
      const edge = g.topo!.edges.find((e) => e.tag === edgeTag)!
      const s = await defaults(d, g)
      s.named_selections = [
        { id: 'ns_pads', name: 'PADS', entities: pads, color: null },
        { id: 'ns_body', name: 'FIXTURE', entities: [body], color: null },
        { id: 'ns_edge', name: 'EDGE_SEL', entities: [{ dim: 1, tag: edgeTag }], color: null },
      ]
      const m = await meshFiles(d, g, 'named_selections', s)
      if (!m.mesh) return { status: 'fail', expected: nsExpected, actual: { error: m.error } }
      const [sets] = await deckProbe(m.inp!, [{ kind: 'deck_sets' }])
      const onPads = await probe(m.msh!, pads.map((p) => ({ kind: 'entity_h', dim: 2, tag: p.tag })))
      const padElements = onPads.reduce((a, r) => a + (r.elements ?? 0), 0)
      const problems: string[] = []
      const ns = sets.nsets.PADS
      if (!ns) problems.push('no NSET PADS')
      else if (!(Math.abs(ns.bbox[2] - 25) < 1e-6 && Math.abs(ns.bbox[5] - 25) < 1e-6)) problems.push(`NSET PADS spans z ${ns.bbox[2]}..${ns.bbox[5]}, expected 25`)
      if (sets.surfaces.PADS !== padElements) problems.push(`SURFACE PADS has ${sets.surfaces.PADS ?? 0} faces, the pads carry ${padElements} surface elements`)
      if (sets.elsets.FIXTURE !== m.mesh.num_elements) problems.push(`ELSET FIXTURE has ${sets.elsets.FIXTURE ?? 0} elements of ${m.mesh.num_elements}`)
      const es = sets.nsets.EDGE_SEL
      const bb = edge.bbox ?? []
      const inside = es && bb.length === 6 && [0, 1, 2].every((k) => es.bbox[k] >= bb[k] - 1e-3 && es.bbox[k + 3] <= bb[k + 3] + 1e-3)
      if (!es) problems.push('no NSET EDGE_SEL')
      else if (!inside) problems.push(`NSET EDGE_SEL bbox ${JSON.stringify(es.bbox)} leaves the edge bbox ${JSON.stringify(bb)}`)
      return { status: problems.length ? 'fail' : 'pass', expected: nsExpected, actual: { elsets: sets.elsets, nsets: Object.fromEntries(Object.entries(sets.nsets as Record<string, { nodes: number }>).map(([k, v]) => [k, v.nodes])), surfaces: sets.surfaces, pad_surface_elements: padElements, problems }, notes: problems.join('\n') }
    })

    // virtual topology: two tangent faces (side_ymin + fillet_x0) meshed as one compound; the CAD edge between them
    // must stop constraining the mesh (no mesh nodes along it) while the default mesh has a row of nodes on it.
    // Quadratic (the default) and linear are both run, so a high-order optimisation problem shows up separately.
    for (const order of [2, 1] as const) {
      const variant = order === 2 ? 'tangent_pair' : 'tangent_pair_linear'
      const vtExpected = { nodes_on_internal_edge_with_vt: 0, nodes_on_internal_edge_default: '> 0', mesh_succeeds: true, element_order: order }
      await row('virtual_topology', 'B05', variant, d, 'mesh.virtual_topology', async (): Promise<Outcome> => {
        if (!g.ok) return blocked(g, vtExpected)
        const a = tagOf(g, 'side_ymin'), b = tagOf(g, 'fillet_x0')
        const fa = g.topo!.faces.find((f) => f.tag === a)!, fb = g.topo!.faces.find((f) => f.tag === b)!
        const shared = fa.edge_tags.filter((t) => fb.edge_tags.includes(t))
        if (shared.length !== 1) return { status: 'fail', expected: vtExpected, actual: { shared_edges: shared }, notes: 'side_ymin and fillet_x0 should share exactly one edge' }
        const edge = g.topo!.edges.find((e) => e.tag === shared[0])!
        const [p, q] = edge.vertex_tags.map((t) => g.topo!.vertices.find((v) => v.tag === t)!.xyz)
        const s = await defaults(d, g, { element_order: order })
        s.virtual_topology = [{ id: 'vt_1', name: 'side + fillet', dim: 2, tags: [a, b] }]
        const m = await meshFiles(d, g, variant, s)
        const seg = { kind: 'nodes_on_segment', a: p, b: q, tol: 1e-4, end_margin: 0.5 }
        const base = await meshFiles(d, g, `${variant}_without_vt`, await defaults(d, g, { element_order: order }))
        const without = base.msh ? (await probe(base.msh, [seg]))[0].nodes : null
        if (!m.mesh) {
          const log = (m.job.log ?? []).slice(-3).map((l) => l.text)
          return { status: m.job.status === 'timeout' ? 'timeout' : 'fail', expected: vtExpected, actual: { job: m.job.status, error: m.error, log_tail: log, default_mesh_seconds: r4(base.seconds) }, metrics: { seconds_mesh: r4(m.seconds) }, notes: `virtual topology mesh ${m.job.status}; the same settings without it mesh in ${r4(base.seconds)} s` }
        }
        const [withVt, lines] = await probe(m.msh!, [seg, { kind: 'entity_h', dim: 1, tag: edge.tag }])
        const ok = withVt.nodes === 0 && (without ?? 0) > 0
        return { status: ok ? 'pass' : 'fail', expected: vtExpected, actual: { edge_tag: edge.tag, edge_type: edge.type, edge_length: r4(edge.length), nodes_on_edge_with_vt: withVt.nodes, nodes_on_edge_default: without, line_elements_on_edge_with_vt: lines.elements, warnings: m.mesh.warnings }, metrics: { seconds_mesh: r4(m.seconds) }, notes: ok ? '' : `the compound did not free the internal edge: it is still discretised (${lines.elements} line elements, ${withVt.nodes} interior nodes on it, as without virtual topology)` }
      })
    }

    // virtual topology on two faces at 90° (side_ymin + bottom): a compound the mesher may refuse, but the job must
    // end cleanly (succeeded, or failed with a message), never crash the worker
    const vtBadExpected = { job: 'succeeded, or failed with a diagnostic message', worker_crash: false }
    await row('virtual_topology', 'B05', 'perpendicular_pair', d, 'mesh.virtual_topology', async (): Promise<Outcome> => {
      if (!g.ok) return blocked(g, vtBadExpected)
      const s = await defaults(d, g)
      s.virtual_topology = [{ id: 'vt_2', name: 'side + bottom', dim: 2, tags: [tagOf(g, 'side_ymin'), tagOf(g, 'bottom')] }]
      const m = await meshFiles(d, g, 'vt_perpendicular', s, { msh: false })
      const crash = /exited with code -?\d+|segfault|signal/i.test(m.job.error ?? '')
      const ok = !crash && m.job.status !== 'timeout'
      return { status: m.job.status === 'timeout' ? 'timeout' : ok ? 'pass' : 'fail', expected: vtBadExpected, actual: { job: m.job.status, error: m.job.error ?? null, log_tail: (m.job.log ?? []).slice(-3).map((l) => l.text) }, metrics: { seconds_mesh: r4(m.seconds) }, notes: crash ? `worker crashed: ${m.job.error}` : '' }
    })
  })
})

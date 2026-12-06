/** 2B: proximity capture on vs off (B01, B02, A04) and the defeaturing size floor on vs off vs an explicit min size
 * (B03, B04).
 *
 * Proximity oracle: cells across each thin gap = gap / median edge of the elements on its two walls; with
 * capture_proximity on it must reach 0.75 × proximity_cells_across, off it must be lower than on. B01 also runs
 * proximity on with the size floor off, because the default floor caps the refinement. proximity_cells_across is 3
 * (the default) on B02 and A04 and 2 on B01: the 1 mm plate at 3 cells across is one body of 1.19 M tetrahedra, above
 * the per-part cap's 1,000,000 ceiling, so no service can mesh it. The pass rule (0.75 × the requested cells) is the same. The manifest's
 * proximity_rays go through mesh_metrics and are reported (cells crossed), not graded: see proximityRows.
 * Size-floor oracle: the mesh near a curved small feature (B03 r 0.2 fillet, B04 Ø0.3 pin hole) is limited by the floor
 * (= small_feature_fraction × diagonal, manifest `size_floor.floor`) when on: median edge there ≥ 0.6 × floor; off, the
 * curvature refinement goes below it (median < floor) and the mesh has more elements. With size_mode manual and a
 * min_size below the floor, the documented rule min = max(min_size, floor) must hold the same way. */
import { test } from 'node:test'
import { budgetScale, runOracle, type Driver, type Outcome } from '../../harness/index.ts'
import { blocked, brief, defaults, eachMode, geometry, meshFiles, probe, r4, row, tagOf, type Geo, type Stats } from './common.ts'

type Ray = { name: string; origin: number[]; direction: number[]; length: number }
type Gap = { name: string; faces: [string, string]; gap: number }

/** Cells across a gap, estimated as gap / median edge length of the elements on its two walls. The mesh_metrics ray
 * (cells crossed along a segment through the wall) is reported too, but not graded: a straight segment through a
 * tetrahedral layer crosses two or three tets even when the wall is one element thick. */
/** D1 (Milestone 2 plan §5.2): proximity overrides the size floor, so B01/B02 with proximity on mesh ~1.2 M quadratic
 * tets at 3 cells across. That is the cost of the request, not a hang: those variants get 120 s (server) / 300 s (PWA)
 * instead of the corpus budget. */
const PROXIMITY_BUDGET_S: Record<string, { server: number; browser: number }> = { B01: { server: 120, browser: 300 }, B02: { server: 120, browser: 300 } }

async function proximityRows(d: Driver, g: Geo, gaps: Gap[], rays: Ray[], variants: { v: string; on: boolean; floor?: boolean }[] = [{ v: 'on', on: true }, { v: 'off', on: false }], cells = 3) {
  const own = PROXIMITY_BUDGET_S[g.e.id]
  const est: Record<string, Record<string, number | null>> = {}
  for (const { v, on, floor } of variants) {
    const expected = { cells_across: Object.fromEntries(gaps.map((x) => [x.name, on ? `>= ${0.75 * cells} (gap ${x.gap} / median wall edge)` : 'fewer than with proximity on'])), proximity_cells_across: cells, ...(floor === false ? { size_floor_from_defeature: false } : {}) }
    await row('proximity', g.e.id, v, d, 'mesh.proximity', async (): Promise<Outcome> => {
      if (!g.ok) return blocked(g, expected)
      const s = await defaults(d, g, { capture_proximity: on, proximity_cells_across: cells, ...(floor === false ? { size_floor_from_defeature: false } : {}) })
      const budgetMs = on && own ? Math.round(own[d.mode === 'server' ? 'server' : 'browser'] * 1000 * budgetScale()) : undefined
      const m = await meshFiles(d, g, `proximity_${v}`, s, { budgetMs })
      if (!m.mesh) return { status: m.job.status === 'timeout' ? 'timeout' : 'fail', expected, actual: { error: m.error }, metrics: { seconds_mesh: r4(m.seconds), ...(budgetMs ? { budget_s: budgetMs / 1000 } : {}) } }
      const walls = await probe(m.msh!, gaps.flatMap((x) => x.faces.map((f) => ({ kind: 'entity_h', dim: 2, tag: tagOf(g, f) }))))
      const per = gaps.map((x, i) => {
        const meds = [walls[2 * i], walls[2 * i + 1]].map((w) => (w.edge_length as Stats | null)?.median ?? null)
        const med = meds.every((q) => q != null) ? Math.max(...(meds as number[])) : null
        return { gap: x.name, width: x.gap, wall_median_edge: meds.map(r4), cells_across: med ? r4(x.gap / med) : null }
      })
      est[v] = Object.fromEntries(per.map((p) => [p.gap, p.cells_across]))
      let mm: unknown = null
      if (rays.length) {
        const r = await runOracle('mesh_metrics', { msh: m.msh, rays: rays.map((x) => ({ ...x, samples: 2000 })) })
        mm = ((r as { metrics?: { rays?: { name: string; cells: number }[] } }).metrics?.rays ?? []).map((x) => ({ ray: x.name, cells_crossed: x.cells }))
      }
      let ok: boolean
      const notes: string[] = []
      if (on) ok = per.every((p) => p.cells_across != null && p.cells_across >= 0.75 * cells)
      else {
        const ref = est.on
        if (!ref) return { status: 'skip', expected, actual: { gaps: per, rays_crossed: mm }, metrics: { elements: m.mesh.num_elements, seconds_mesh: r4(m.seconds) }, notes: 'skipped: the proximity-on mesh of this geometry did not finish, nothing to compare with' }
        ok = per.every((p) => p.cells_across != null && ref[p.gap] != null && p.cells_across < (ref[p.gap] as number))
      }
      if (on && !ok && floor !== false) notes.push(`size floor on (default): min size = max(hmin, ${g.topo ? r4(0.004 * g.topo.diagonal) : '?'} floor) caps proximity refinement`)
      return { status: ok ? 'pass' : 'fail', expected, actual: { gaps: per, rays_crossed: mm }, metrics: { elements: m.mesh.num_elements, seconds_mesh: r4(m.seconds), ...(budgetMs ? { budget_s: budgetMs / 1000 } : {}) }, notes: notes.join('\n') }
    })
  }
}

const rays = (g: Geo): Ray[] => ((g.e.mesh_expect as { proximity_rays?: Ray[] })?.proximity_rays ?? [])
const WITH_FLOOR_OFF = [{ v: 'on', on: true }, { v: 'off', on: false }, { v: 'on_floor_off', on: true, floor: false }]

test('proximity/B01', { timeout: 40 * 60_000 }, async () => {
  await eachMode(async (d) => {
    const g = await geometry(d, 'B01')
    await proximityRows(d, g, [{ name: 'thickness', faces: ['top', 'bottom'], gap: 1.0 }, { name: 'slot', faces: ['slot_left', 'slot_right'], gap: 0.6 }], rays(g).filter((r) => r.name === 'thickness'), WITH_FLOOR_OFF, 2)
  })
})
test('proximity/B02', { timeout: 40 * 60_000 }, async () => {
  await eachMode(async (d) => { const g = await geometry(d, 'B02'); await proximityRows(d, g, [{ name: 'wall_ymin', faces: ['outer_ymin', 'inner_ymin'], gap: 1.5 }], rays(g)) })
})
test('proximity/A04', { timeout: 40 * 60_000 }, async () => {
  await eachMode(async (d) => { const g = await geometry(d, 'A04'); await proximityRows(d, g, [{ name: 'wall', faces: ['outer', 'inner'], gap: 5.0 }], rays(g)) })
})

// ---- size floor -------------------------------------------------------------------------------------------

const FEATURE: Record<string, { name: string; point: number[] }> = {
  B03: { name: 'fillet r0.2', point: [49.9414213562, 25.0, 0.0585786437627] },
  B04: { name: 'pin hole d0.3', point: [60.15, 20.0, 2.5] },
}

async function floorRows(d: Driver, g: Geo) {
  const floor = (g.e.mesh_expect as { size_floor: { floor: number } }).size_floor.floor
  const f = FEATURE[g.e.id]
  const out: Record<string, { median: number | null; elements: number | null }> = {}
  const variants = [
    { v: 'on', global: { size_floor_from_defeature: true } },
    { v: 'off', global: { size_floor_from_defeature: false } },
    { v: 'on_min_size_below_floor', global: { size_floor_from_defeature: true, size_mode: 'manual' as const, max_size: g.topo ? Number(g.topo.suggested.max_size) : null, min_size: 0.05 } },
  ]
  for (const { v, global } of variants) {
    const expectOn = v !== 'off'
    const expected = { floor: r4(floor), near_feature: f.name, near_feature_median_edge: expectOn ? `>= ${r4(0.6 * floor)}` : `< ${r4(floor)}`, ...(v === 'off' ? { more_elements_than_on: true } : {}) }
    await row('size_floor', g.e.id, v, d, 'mesh.size_floor', async (): Promise<Outcome> => {
      if (!g.ok) return blocked(g, expected)
      const s = await defaults(d, g, global)
      const m = await meshFiles(d, g, `floor_${v}`, s)
      if (!m.mesh) return { status: m.job.status === 'timeout' ? 'timeout' : 'fail', expected, actual: { error: m.error }, metrics: { seconds_mesh: r4(m.seconds) } }
      const [near, all] = await probe(m.msh!, [{ kind: 'near_h', point: f.point, radius: 1.0 }, { kind: 'elem_min_edge', below: floor }])
      const med = (near.edge_length as Stats | null)?.median ?? null
      out[v] = { median: med, elements: m.mesh.num_elements }
      let ok = med != null && (expectOn ? med >= 0.6 * floor : med < floor)
      const notes: string[] = []
      if (v === 'off' && out.on?.elements != null) {
        if (!(m.mesh.num_elements > out.on.elements)) { ok = false; notes.push(`floor off gave ${m.mesh.num_elements} elements, on gave ${out.on.elements}`) }
      }
      return { status: ok ? 'pass' : 'fail', expected, actual: { near_feature_edge: brief(near.edge_length as Stats), near_feature_elements: near.elements, global_min_edge_per_element: brief(all.min_edge as Stats), elements_with_min_edge_below_floor: all.below, warnings: m.mesh.warnings }, metrics: { elements: m.mesh.num_elements, seconds_mesh: r4(m.seconds) }, notes: notes.join('\n') }
    })
  }
}

test('size_floor/B03', { timeout: 30 * 60_000 }, async () => {
  await eachMode(async (d) => floorRows(d, await geometry(d, 'B03')))
})
test('size_floor/B04', { timeout: 30 * 60_000 }, async () => {
  await eachMode(async (d) => floorRows(d, await geometry(d, 'B04')))
})

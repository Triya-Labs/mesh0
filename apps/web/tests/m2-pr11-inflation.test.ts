/** PR-11 (F-20, F-21, C-5) in the TypeScript engine, twin of services/mesher/tests/test_m2_pr11_inflation.py: prism
 * inflation decided before the surface pre-mesh, the local thickness cap and the single deterministic retry without
 * layers. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { convexRadius, InflationError, layerLimit, planInflation, runMesh, VolumeMeshError, wallGaps, withGraded, withoutLayers, type MeshOutput } from '../src/engine/mesh.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import { writeSource } from '../src/engine/geometry.ts'
import { initGmsh, loadGeometry } from '../src/engine/geometryIo.ts'
import { boundary, uniqueAbsTags, type Gmsh } from '../src/engine/gmsh.ts'
import { applyGlobal, findProximity, smallestLocalSize } from '../src/engine/sizing.ts'
import { parseM0B, type MeshMeta } from '../src/lib/m0b.ts'
import { DEFAULT_HEALING } from '../src/lib/types.ts'
import { ROOT, newGmsh, quiet } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const corpus = (p: string) => new Uint8Array(readFileSync(join(ROOT, 'tests/corpus', p)))
const A06 = 'A/A06_cantilever_200x20x20.step' // 200 x 20 x 20 bar; face 2 = tip (x = 200)
const B01 = 'B/B01_thin_plate_1mm_slot.step' // 1 mm plate with a 0.6 mm slot
const B02 = 'B/B02_shelled_box_1p5.step' // open box, 1.5 mm walls
const D01 = 'D/D01_bar_format_parity.step' // bar with a cross hole: body layers fold at the hole's rim

const bodyLayers = (first = 0.2, growth = 1.2, layers = 5) => ({ id: 'inf_1', name: 'layers', scope: 'body' as const, entities: [{ dim: 3 as const, tag: 1 }], first_layer_thickness: first, growth_rate: growth, num_layers: layers, method: 'prism_layers' as const })
const faceLayers = (face: number, first = 0.5, method: 'prism_layers' | 'graded_refinement' = 'prism_layers') => ({ id: 'inf_1', name: 'face', scope: 'faces' as const, entities: [{ dim: 2 as const, tag: face }], first_layer_thickness: first, growth_rate: 1.2, num_layers: 3, method })
const stack = [0, 1, 2, 3, 4].reduce((a, i) => a + 0.2 * 1.2 ** i, 0)

async function mesh(file: string, settings: MeshSettingsInput): Promise<Mesh> {
  const { gmsh } = await newGmsh()
  const r = runMesh(gmsh, { filename: file.split('/').pop()!, source: corpus(file), settings: withDefaults(settings), mode: 'mesh', bodyNames: { 1: 'Main' }, meshName: 't' }, quiet)
  assert.equal(r.mode, 'mesh')
  return r as Mesh
}
const prisms = (r: Mesh) => Object.entries(r.summary.element_counts).filter(([t]) => t === 'C3D6' || t === 'C3D15').reduce((a, [, n]) => a + n, 0)

function faceEdge(r: Mesh, face: number): number {
  const b = parseM0B<MeshMeta>(r.buffer).buffers
  const e: number[] = []
  for (let t = 0; t < b.skinFace.length; t++) {
    if (b.skinFace[t] !== face) continue
    const i = b.skinTris[t * 3] * 3, j = b.skinTris[t * 3 + 1] * 3
    e.push(Math.hypot(b.nodes[i] - b.nodes[j], b.nodes[i + 1] - b.nodes[j + 1], b.nodes[i + 2] - b.nodes[j + 2]))
  }
  e.sort((x, y) => x - y)
  return e[Math.floor(e.length / 2)]
}

async function loaded(file?: string): Promise<Gmsh> {
  const { gmsh } = await newGmsh()
  initGmsh(gmsh)
  gmsh.model.add('t')
  if (file) loadGeometry(gmsh, writeSource(gmsh, file.split('/').pop()!, corpus(file)), DEFAULT_HEALING, quiet)
  return gmsh
}
const faces = (gmsh: Gmsh, v = 1) => uniqueAbsTags(boundary(gmsh, [[3, v]], false, false, false))

// ---- the local thickness cap (D7) ----------------------------------------------------------------------------------

test('convex radius counts only faces the layers converge on', async () => {
  const gmsh = await loaded()
  const occ = gmsh.model.occ
  occ.cut([3, occ.addCylinder(0, 0, 0, 0, 0, 20, 5)], [3, occ.addCylinder(0, 0, -1, 0, 0, 22, 4)]) // a tube
  occ.synchronize()
  assert.ok(Math.abs(convexRadius(gmsh, 1, faces(gmsh))! - 5) < 1e-6)
  gmsh.clear()
  occ.cut([3, occ.addBox(0, 0, 0, 10, 10, 10)], [3, occ.addCylinder(5, 5, -1, 0, 0, 12, 2)]) // a through hole
  occ.synchronize()
  assert.equal(convexRadius(gmsh, 1, faces(gmsh)), null)
  gmsh.clear()
  const box = occ.addBox(0, 0, 0, 10, 10, 10)
  occ.fillet([box], [1], [0.5]) // one rounded outer edge
  occ.synchronize()
  const v = gmsh.model.getEntities(3).dimTags[1]
  assert.ok(Math.abs(convexRadius(gmsh, v, faces(gmsh, v))! - 0.5) < 1e-6)
  gmsh.finalize()
})

test('wall gaps count material walls, not slots', async () => {
  const gmsh = await loaded(B01)
  const prox = findProximity(gmsh, 3.0, 134.0)
  assert.deepEqual([...new Set(prox.map((p) => Math.round(p[2] * 1e6) / 1e6))].sort(), [0.6, 1])
  assert.deepEqual(wallGaps(gmsh, 1, faces(gmsh), prox).map((g) => Math.round(g * 1e6) / 1e6), [1])
  const lim = layerLimit(gmsh, 1, faces(gmsh), prox)!
  assert.ok(Math.abs(lim[0] - 0.5) < 1e-6)
  assert.equal(lim[1], 'half the thinnest wall between its faces (1)')
  gmsh.finalize()
})

test('plan caps a stack thicker than half the wall and converts before sizing', async () => {
  const gmsh = await loaded(B02)
  const s = withDefaults({ inflation_controls: [bodyLayers()] })
  const warnings: string[] = []
  const { plan, fallbacks } = planInflation(gmsh, s, 108, 0.3, warnings)
  assert.equal(plan.size, 0)
  assert.ok(Math.abs(fallbacks.get('inf_1')! - stack) < 1e-9)
  assert.ok(warnings.some((w) => w.includes('exceeds half the thinnest wall between its faces (1.5)') && w.includes('graded near-wall refinement was used instead')), warnings.join('\n'))
  const g = withGraded(s, fallbacks).inflation_controls[0]
  assert.deepEqual([g.method, Math.round(g.first_layer_thickness * 1e9) / 1e9, g.num_layers], ['graded_refinement', Math.round(stack * 1e9) / 1e9, 1])
  assert.equal(planInflation(gmsh, s, 108, 2.0, []).fallbacks.get('inf_1'), 2.0) // never below the global minimum
  gmsh.finalize()
})

test('a face-scoped fallback is counted by the global minimum', async () => {
  const gmsh = await loaded()
  gmsh.model.occ.addBox(0, 0, 0, 200, 20, 20)
  gmsh.model.occ.synchronize()
  const s = withDefaults({ inflation_controls: [faceLayers(2, 0.05)] })
  const warnings: string[] = []
  const { plan, fallbacks } = planInflation(gmsh, s, 203, 0.5, warnings)
  assert.equal(plan.size, 0)
  assert.deepEqual([...fallbacks], [['inf_1', null]])
  assert.ok(warnings.some((w) => w.includes('subset of faces')))
  assert.equal(smallestLocalSize(s), null)
  const conv = withGraded(s, fallbacks)
  assert.equal(smallestLocalSize(conv), 0.05)
  assert.ok(Math.abs(applyGlobal(gmsh, conv.global_settings, 203, true, conv).effective_min - 0.05) < 1e-12)
  assert.equal(withoutLayers(withDefaults({ inflation_controls: [bodyLayers()] })).inflation_controls[0].enabled, false)
  gmsh.finalize()
})

// ---- full jobs ----------------------------------------------------------------------------------------------------

test('a face-scoped prism control refines like graded refinement', async () => {
  const base = { global_settings: { element_order: 1 as const } }
  const none = await mesh(A06, base)
  const fb = await mesh(A06, { ...base, inflation_controls: [faceLayers(2)] })
  const graded = await mesh(A06, { ...base, inflation_controls: [faceLayers(2, 0.5, 'graded_refinement')] })
  assert.ok(fb.summary.warnings.some((w) => w.includes('subset of faces uses graded near-wall refinement')))
  assert.ok(fb.summary.num_elements > 3 * none.summary.num_elements, `${fb.summary.num_elements} vs ${none.summary.num_elements}`)
  assert.ok(Math.abs(fb.summary.num_elements - graded.summary.num_elements) <= 0.05 * graded.summary.num_elements)
  assert.ok(Math.abs(faceEdge(fb, 2) / faceEdge(graded, 2) - 1) <= 0.1)
})

test('body layers and face sizing mesh together', async () => {
  const s = { global_settings: { element_order: 1 as const }, inflation_controls: [bodyLayers(0.2, 1.2, 3)], sizing_controls: [{ kind: 'face' as const, entities: [{ dim: 2 as const, tag: 2 }], element_size: 2.0 }] }
  const r = await mesh(A06, s)
  assert.ok(prisms(r) > 0 && prisms(r) % 3 === 0)
  assert.deepEqual(r.summary.retries, [])
  const e = faceEdge(r, 2)
  assert.ok(e >= 1.2 && e <= 2.8, String(e))
  // 1 mm under a 0.728 mm stack folds at the tip's edges in gmsh's extrusion: the job meshes, keeping the sizing
  const r1 = await mesh(A06, { ...s, sizing_controls: [{ ...s.sizing_controls[0], element_size: 1.0 }] })
  assert.ok(r1.summary.retries.length === 0 || r1.summary.retries[0].startsWith('inflation_layers_removed: body 1'))
  const e1 = faceEdge(r1, 2)
  assert.ok(e1 >= 0.6 && e1 <= 1.4, String(e1))
})

test('a thin-walled body meshes with the graded fallback', async () => {
  const r = await mesh(B02, { global_settings: { element_order: 1 }, inflation_controls: [bodyLayers()] })
  assert.equal(prisms(r), 0)
  assert.deepEqual(r.summary.retries, [])
  assert.ok(r.summary.warnings.some((w) => w.includes('half the thinnest wall')), r.summary.warnings.join('\n'))
})

for (const deterministic of [false, true]) {
  test(`folded layers are retried once without layers (deterministic ${deterministic})`, async () => {
    const r = await mesh(D01, { global_settings: { element_order: 1, deterministic }, inflation_controls: [bodyLayers()] })
    assert.equal(prisms(r), 0)
    assert.equal(r.summary.retries.length, 1)
    assert.match(r.summary.retries[0], /^inflation_layers_removed: body 1: \d+ inflation layer elements? (are|is) inverted/)
    assert.ok(r.summary.warnings.some((w) => w.startsWith('Inflation layers removed: they intersect on body 1')))
    assert.equal(r.summary.algorithm_3d_used, 'delaunay')
    assert.ok(!r.summary.warnings.some((w) => w.includes('inverted element')))
  })
}

test('VolumeMeshError carries the layered bodies', () => {
  assert.deepEqual(new VolumeMeshError('x').layered, [])
  const e = new InflationError('boom', [3])
  assert.ok(e instanceof VolumeMeshError)
  assert.deepEqual(e.layered, [3])
  assert.equal(e.message, 'boom')
})

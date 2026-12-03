/** Named selections as control scopes, set totals and the bodies behind a selection (lib/scopedControls.ts). */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { bodiesOf, resolveScopedControls, selectionTotals } from '../src/lib/scopedControls.ts'
import type { InflationControl, MeshSettings, SizingControl } from '../src/lib/types.ts'
import { newGmsh, quiet, sample } from './helpers.ts'

const sizing = (p: Partial<SizingControl>): SizingControl => ({ id: 's1', name: 'Sizing 1', enabled: true, kind: 'face', entities: [], element_size: 1, growth_rate: 1.2, influence_distance: null, num_divisions: null, ...p })
const inflation = (p: Partial<InflationControl>): InflationControl => ({ id: 'i1', name: 'Inflation 1', enabled: true, scope: 'faces', entities: [], first_layer_thickness: 0.1, growth_rate: 1.2, num_layers: 3, method: 'prism_layers', ...p })

test('controls scoped by a named selection follow the set', () => {
  const base = withDefaults() as MeshSettings
  const set = { id: 'sel1', name: 'Holes', color: null, entities: [{ dim: 2 as const, tag: 4 }, { dim: 2 as const, tag: 7 }, { dim: 1 as const, tag: 3 }, { dim: 3 as const, tag: 1 }] }
  const s: MeshSettings = {
    ...base, named_selections: [set],
    sizing_controls: [sizing({ named_selection: 'sel1', entities: [{ dim: 2, tag: 99 }] }), sizing({ id: 's2', kind: 'edge', named_selection: 'sel1' }), sizing({ id: 's3', entities: [{ dim: 2, tag: 5 }] })],
    inflation_controls: [inflation({ named_selection: 'sel1' }), inflation({ id: 'i2', scope: 'body', named_selection: 'sel1' })],
  }
  const r = resolveScopedControls(s)
  assert.deepEqual(r.sizing_controls[0].entities, [{ dim: 2, tag: 4 }, { dim: 2, tag: 7 }])
  assert.deepEqual(r.sizing_controls[1].entities, [{ dim: 1, tag: 3 }])
  assert.deepEqual(r.sizing_controls[2].entities, [{ dim: 2, tag: 5 }], 'unscoped controls are untouched')
  assert.deepEqual(r.inflation_controls[0].entities, [{ dim: 2, tag: 4 }, { dim: 2, tag: 7 }])
  assert.deepEqual(r.inflation_controls[1].entities, [{ dim: 3, tag: 1 }])
  // a later edit to the set applies
  const edited = resolveScopedControls({ ...r, named_selections: [{ ...set, entities: [{ dim: 2, tag: 8 }] }] })
  assert.deepEqual(edited.sizing_controls[0].entities, [{ dim: 2, tag: 8 }])
  // deleting the set keeps the last entities and unlinks the control
  const gone = resolveScopedControls({ ...edited, named_selections: [] })
  assert.deepEqual(gone.sizing_controls[0].entities, [{ dim: 2, tag: 8 }])
  assert.equal(gone.sizing_controls[0].named_selection, null)
  // nothing scoped: the same object comes back
  assert.equal(resolveScopedControls(base as MeshSettings), base)
})

test('set totals and the bodies behind a selection (housing)', async () => {
  const { gmsh } = await newGmsh()
  const topo = runGeometry(gmsh, { filename: 'housing.step', source: sample('housing.step'), healing: withDefaults().healing }, quiet).topology
  const [f1, f2] = topo.faces
  const e1 = topo.edges[0]
  const b = topo.bodies[0]
  const t = selectionTotals(topo, [{ dim: 2, tag: f1.tag }, { dim: 2, tag: f2.tag }, { dim: 1, tag: e1.tag }, { dim: 3, tag: b.tag }, { dim: 0, tag: topo.vertices[0].tag }])
  assert.ok(Math.abs(t.area - (f1.area + f2.area)) < 1e-9)
  assert.ok(Math.abs(t.length - e1.length) < 1e-12)
  assert.ok(Math.abs(t.volume - b.volume) < 1e-9)
  assert.deepEqual([t.faces, t.edges, t.bodies, t.vertices], [2, 1, 1, 1])
  assert.deepEqual(bodiesOf(topo, [{ dim: 2, tag: f1.tag }]), [...f1.body_tags].sort((a, c) => a - c))
  const allFromEdges = bodiesOf(topo, topo.edges.map((e) => ({ dim: 1 as const, tag: e.tag })))
  assert.deepEqual(allFromEdges, topo.bodies.map((x) => x.tag).sort((a, c) => a - c))
})

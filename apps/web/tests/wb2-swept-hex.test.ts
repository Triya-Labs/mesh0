/** Wave B PR-B2: swept hexahedra in the app (server). What the settings, the generate card and the statistics say
 * about the `hex_method` setting and the `hex` block of a mesh summary, and that settings and summaries without them
 * (saved before PR-B2, or the in-browser engine) keep their old meaning. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { SWEPT_FORMULATION_OPTIONS, bodyHexLine, bodyHexWhy, estimateHexLine, hexMethodOf, isSwept, meshHexLine, rungLabel, sweptSolverType } from '../src/lib/hexMesh.ts'
import type { MeshBodyRow, MeshHex } from '../src/lib/types.ts'

const swept: MeshBodyRow = { tag: 1, name: 'Body 1', elements: 288, method: 'sweep', hex_fraction: 1, source_rung: 'mapped', source_quads: 9, layers: 32,
  scaled_jacobian: { min: 1, median: 1 }, source_scaled_jacobian: { min: 1, median: 1 }, straightened: 0, size_limits: [], controls_not_applied: [] }
const tet: MeshBodyRow = { tag: 2, name: 'Body 2', elements: 4100, method: 'tet', hex_fraction: 0,
  reason: { code: 'class_none', text: 'The body is not sweepable: a round face runs across the sweep direction.' } }
const hex = (over: Partial<MeshHex>): MeshHex => ({ method: 'auto', bodies: 1, swept_bodies: 1, tet_bodies: 0, hex_fraction: 1, ...over })

test('hex means swept on the server unless the legacy method is chosen', () => {
  assert.equal(hexMethodOf({}), 'auto')
  assert.equal(hexMethodOf({ hex_method: 'auto' }), 'auto')
  assert.equal(hexMethodOf({ hex_method: 'subdivision' }), 'subdivision')
  assert.equal(isSwept({ element_type: 'hexahedral' }, false), true)
  assert.equal(isSwept({ element_type: 'hexahedral', hex_method: 'subdivision' }, false), false)
  assert.equal(isSwept({ element_type: 'hexahedral' }, true), false, 'the in-browser engine only subdivides')
  assert.equal(isSwept({ element_type: 'tetrahedral' }, false), false)
})

test('swept hexahedra default to C3D8I and C3D20R', () => {
  assert.equal(sweptSolverType(1, undefined), 'C3D8I')
  assert.equal(sweptSolverType(1, 'default'), 'C3D8I')
  assert.equal(sweptSolverType(1, 'incompatible'), 'C3D8I')
  assert.equal(sweptSolverType(1, 'reduced'), 'C3D8R')
  assert.equal(sweptSolverType(1, 'full'), 'C3D8')
  assert.equal(sweptSolverType(2, 'default'), 'C3D20R')
  assert.equal(sweptSolverType(2, 'full'), 'C3D20')
  for (const order of [1, 2] as const) {
    assert.match(SWEPT_FORMULATION_OPTIONS[order][0].label, /recommended/)
    for (const o of SWEPT_FORMULATION_OPTIONS[order]) assert.ok(o.label.includes(sweptSolverType(order, o.value)), o.label)
  }
})

test('the mesh panel says how many bodies were swept and the share of hexahedra', () => {
  assert.deepEqual(meshHexLine({ hex: hex({}) }), { value: '1 of 1 body swept', sub: '100% hexahedra' })
  assert.deepEqual(meshHexLine({ hex: hex({ bodies: 4, swept_bodies: 3, tet_bodies: 1, hex_fraction: 0.7589 }) }),
    { value: '3 of 4 bodies swept', sub: '75.8% hexahedra · 1 with tetrahedra' })
  assert.deepEqual(meshHexLine({ hex: hex({ swept_bodies: 0, tet_bodies: 1, hex_fraction: 0 }) }), { value: '0 of 1 body swept', sub: '0% hexahedra · 1 with tetrahedra' })
  // a share is never rounded up to 100 %
  assert.equal(meshHexLine({ hex: hex({ bodies: 2, swept_bodies: 1, tet_bodies: 1, hex_fraction: 0.99996 }) })!.sub, '99.9% hexahedra · 1 with tetrahedra')
  assert.equal(meshHexLine({ hex: hex({ bodies: 1200, swept_bodies: 1200 }) }, (n) => n.toLocaleString('en-US'))!.value, '1,200 of 1,200 bodies swept')
})

test('meshes that were not swept show nothing', () => {
  assert.equal(meshHexLine({}), null)
  assert.equal(meshHexLine({ hex: null }), null)
  assert.equal(meshHexLine({ hex: { method: 'subdivision' } }), null)
  assert.equal(bodyHexLine({ tag: 1, name: 'Body 1', elements: 10 }), null)
  assert.equal(estimateHexLine(null), null)
  assert.equal(estimateHexLine({}), null)
  assert.equal(estimateHexLine({ hex: { method: 'subdivision' } }), null)
})

test('each body says how it was meshed, and a body with tetrahedra says why', () => {
  assert.equal(bodyHexLine(swept), 'swept · mapped · 32 layers · scaled Jacobian min 1.00, median 1.00')
  assert.equal(bodyHexLine({ ...swept, source_rung: 'polar', layers: 1, scaled_jacobian: { min: 0.3599, median: 0.9914 } }),
    'swept · polar rings · 1 layer · scaled Jacobian min 0.35, median 0.99', 'a value is never rounded up across the gate')
  assert.equal(bodyHexLine(tet), 'tetrahedra')
  assert.equal(bodyHexWhy(tet), tet.reason!.text)
  assert.equal(bodyHexWhy(swept), '')
  assert.equal(bodyHexWhy({ ...swept, straightened: 3, controls_not_applied: ['Inflation is not applied to a swept body.'] }),
    'Inflation is not applied to a swept body. 3 quadratic hexahedra use straight edges')
  assert.equal(rungLabel('quasi_structured'), 'quasi-structured quads')
  assert.equal(rungLabel('something_new'), 'something_new')
  assert.equal(rungLabel(null), '')
})

test('the estimate says when its count is exact', () => {
  assert.equal(estimateHexLine({ hex: hex({ bodies: 3, swept_bodies: 3 }) }), '3 of 3 bodies swept · exact count')
  assert.equal(estimateHexLine({ hex: hex({ bodies: 3, swept_bodies: 2, tet_bodies: 1 }) }), '2 of 3 bodies swept')
  assert.equal(estimateHexLine({ hex: hex({ swept_bodies: 0, tet_bodies: 1 }) }), 'no body can be swept: tetrahedra')
})

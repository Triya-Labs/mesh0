/** Wave B PR-B3: stacked and revolved sweeps in the app (server). The statistics name how each body was swept and the
 * source rule added with them; a row from before PR-B3 (no class) reads as it did. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bodyHexLine, bodyHexWhy, rungLabel, sweepWord } from '../src/lib/hexMesh.ts'
import type { MeshBodyRow } from '../src/lib/types.ts'

const row = (over: Partial<MeshBodyRow>): MeshBodyRow => ({ tag: 1, name: 'Body 1', elements: 3936, method: 'sweep', hex_fraction: 1, source_rung: 'rings',
  source_quads: 629, layers: 14, scaled_jacobian: { min: 0.667, median: 0.999 }, straightened: 0, size_limits: [], controls_not_applied: [], ...over })

test('a body says whether it was swept as a prism, as a stack or by a turn', () => {
  assert.equal(sweepWord({}), 'swept')
  assert.equal(sweepWord({ class: 'one_to_one' }), 'swept')
  assert.equal(sweepWord({ class: 'stacked' }), 'stacked sweep')
  assert.equal(sweepWord({ class: 'revolve' }), 'revolved')
  assert.equal(bodyHexLine(row({ class: 'stacked', layers_per_interval: [4, 10] })), 'stacked sweep · concentric rings · 14 layers · scaled Jacobian min 0.66, median 0.99')
  assert.equal(bodyHexLine(row({ class: 'revolve', source_rung: 'disc', layers: 66, scaled_jacobian: { min: 0.818, median: 0.939 } })),
    'revolved · disc with a block core · 66 layers · scaled Jacobian min 0.81, median 0.93')
  assert.equal(bodyHexLine(row({ class: undefined, source_rung: 'mapped' })), 'swept · mapped · 14 layers · scaled Jacobian min 0.66, median 0.99')
})

test('the rings rule has its name, and a thin layer is explained on the body', () => {
  assert.equal(rungLabel('rings'), 'concentric rings')
  assert.equal(bodyHexWhy(row({ class: 'stacked', size_limits: ['source size limited to keep the element aspect ratio under 8'] })),
    'source size limited to keep the element aspect ratio under 8')
  const tet = row({ class: 'stacked', method: 'tet', hex_fraction: 0, reason: { code: 'section_curve', text: 'Its plane section has an edge that is neither straight nor circular.' } })
  assert.equal(bodyHexLine(tet), 'tetrahedra')
  assert.equal(bodyHexWhy(tet), tet.reason!.text)
})

/** Wave B PR-B1: sweep classes in the app (server). What the outline tag and the inspector say about a body's
 * `sweep` entry, and that reports without one (made before PR-B1, or by the in-browser engine) show nothing. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { sweepLine, sweepOf, sweepSummaryLine, sweepTag, sweepTitle, sweepTone, sweepWhy } from '../src/lib/sweep.ts'
import type { BodyInfo, SweepInfo, SweepSummary } from '../src/lib/types.ts'

const base: SweepInfo = { class: 'one_to_one', analysed: true, summary: 'one-to-one along Z', axis: [0, 0, 1], axis_label: 'Z', length: 10,
  source_faces: [5], target_faces: [3], side_faces: [1, 2, 4, 6], linking_edges: [1, 2, 3, 4], cap_levels: [], reason: null }
const stacked: SweepInfo = { ...base, class: 'stacked', summary: 'stacked along X, 4 cap levels', axis: [1, 0, 0], axis_label: 'X' }
const revolve: SweepInfo = { ...base, class: 'revolve', summary: 'revolve about Z', angle: 360, length: null }
const skew: SweepInfo = { ...base, summary: 'one-to-one along (0.866, 0.5, 0)', axis: [0.866, 0.5, 0], axis_label: null }
const none: SweepInfo = { ...base, class: 'none', summary: 'not sweepable', axis: null, axis_label: null, source_faces: [], target_faces: [], side_faces: [], linking_edges: [],
  reason: { code: 'round_imprint_on_wall', text: 'A round face (a hole or a boss) runs across the sweep direction: a round imprint on a wall (face 9, Cylinder, and 1 more; best sweep direction tried: Z).', axis: [0, 0, 1], face: 9, faces: [9, 11], count: 2, face_type: 'Cylinder' } }
const unknown: SweepInfo = { ...none, analysed: false, summary: 'not analysed', reason: { code: 'mesh_source', text: 'This body comes from a mesh file, which has no CAD faces: sweep classes need STEP, IGES or BREP geometry.', faces: [], count: 0 } }

test('the inspector line names the class and the direction', () => {
  assert.equal(sweepLine(base), 'Sweepable: one-to-one along Z')
  assert.equal(sweepLine(stacked), 'Sweepable: stacked along X, 4 cap levels')
  assert.equal(sweepLine(revolve), 'Sweepable: revolve about Z')
  assert.equal(sweepLine(skew), 'Sweepable: one-to-one along (0.866, 0.5, 0)')
  assert.equal(sweepLine(none), 'Not sweepable')
  assert.equal(sweepLine(unknown), 'Not analysed')
})

test('a body that is not sweepable shows the reason the server gives, word for word', () => {
  assert.equal(sweepWhy(none), none.reason!.text)
  assert.match(sweepTitle(none), /^Not sweepable\. A round face .* round imprint on a wall \(face 9, Cylinder, and 1 more/)
  assert.equal(sweepWhy(unknown), unknown.reason!.text)
  assert.match(sweepWhy(base), /prism/)
  assert.match(sweepWhy(stacked), /many-to-one/)
  assert.match(sweepWhy(revolve), /revolution/)
  assert.equal(sweepTitle(base), 'Sweepable: one-to-one along Z')
})

test('the outline tag is short and says nothing for a body that was not analysed', () => {
  assert.equal(sweepTag(base), '1:1 Z')
  assert.equal(sweepTag(stacked), 'stack X')
  assert.equal(sweepTag(revolve), 'rev Z')
  assert.equal(sweepTag(skew), '1:1')
  assert.equal(sweepTag(none), 'no sweep')
  assert.equal(sweepTag(unknown), null)
  assert.deepEqual([base, none, unknown].map(sweepTone), ['ok', 'none', 'unknown'])
})

test('reports without sweep entries (before PR-B1, in-browser engine) show nothing', () => {
  const body: BodyInfo = { tag: 1, name: 'Body 1', volume: 1, area: 6, bbox: [0, 0, 0, 1, 1, 1], centroid: [0.5, 0.5, 0.5], face_tags: [], edge_tags: [] }
  assert.equal(sweepOf(body), null)
  assert.equal(sweepOf({ ...body, sweep: null }), null)
  assert.equal(sweepOf(undefined), null)
  assert.equal(sweepOf({ ...body, sweep: base }), base)
  assert.equal(sweepSummaryLine({}), null)
  assert.equal(sweepSummaryLine({ sweep: null }), null)
})

test('the geometry panel counts the classes', () => {
  const s: SweepSummary = { status: 'done', classes: { one_to_one: 9, stacked: 2, revolve: 1, none: 3 }, analysed: 15, not_analysed: 0, sweepable: 12 }
  assert.equal(sweepSummaryLine({ sweep: s }), '12 of 15 bodies sweepable (9 one-to-one, 2 stacked, 1 revolve)')
  assert.equal(sweepSummaryLine({ sweep: { ...s, classes: { one_to_one: 0, stacked: 0, revolve: 0, none: 1 }, analysed: 1, sweepable: 0 } }), '0 of 1 body sweepable')
  assert.equal(sweepSummaryLine({ sweep: { ...s, status: 'not_analysed', analysed: 0, not_analysed: 2, sweepable: 0 } }), 'not analysed')
})

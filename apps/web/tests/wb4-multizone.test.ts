/** Wave B PR-B4: bodies cut into sweepable blocks, in the app (server). What the outline tag, the inspector and the
 * statistics say about a body of class "blocks", how its cuts are recorded in the settings ("keep these cuts", the
 * Prep Recipe step "partition"), that recorded cuts count for the mesh's out-of-date mark, and that reports and
 * settings from before PR-B4 show and change nothing. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bodyHexLine, bodyHexWhy, conformalWord, rungLabel, sweepWord } from '../src/lib/hexMesh.ts'
import { meshStaleness } from '../src/lib/meshStatus.ts'
import { blockColor, blocksLine, blockWord, cutsState, partitionOf, partitionVolumeChange, recordedCuts, recordedCutsKey, sweepLine, sweepSummaryLine, sweepTag, sweepTitle, sweepTone, sweepWhy, withRecordedCuts } from '../src/lib/sweep.ts'
import { DEFAULT_SETTINGS } from '../src/lib/types.ts'
import type { BodyInfo, EntityRef, MeshBodyRow, MeshSettings, MeshSummary, SweepInfo, SweepPartition, SweepSummary } from '../src/lib/types.ts'

// the L-bracket H03 as the server reports it: one cut at the inside corner, two prisms
const partition: SweepPartition = {
  cuts: [{ point: [8, 30, 8], normal: [1, 0, 0], edges: [22], area: 480 }],
  blocks: [
    { class: 'one_to_one', axis: [1, 0, 0], axis_label: 'X', length: 8, volume: 32695.2, centroid: [4, 30, 34.7], bbox: [0, 0, 0, 8, 60, 70] },
    { class: 'one_to_one', axis: [0, 0, 1], axis_label: 'Z', length: 8, volume: 33303.4, centroid: [43.8, 30, 4], bbox: [8, 0, 0, 80, 60, 8] },
  ],
  interfaces: [{ blocks: [0, 1], area: 480, centroid: [8, 30, 4], loop: [[8, 0, 8], [8, 60, 8], [8, 60, 0], [8, 0, 0]] }],
  volume_before: 65998.58425432979, volume_after: 65998.58425433002,
}
const round = { code: 'round_imprint_on_wall', text: 'A round face (a hole or a boss) runs across the sweep direction: a round imprint on a wall (face 6, Cylinder; best sweep direction tried: Z).', faces: [6], count: 1 }
const blocks: SweepInfo = { class: 'blocks', analysed: true, summary: '2 blocks, 1 cut', axis: null, axis_label: null, source_faces: [], target_faces: [], side_faces: [], linking_edges: [], cap_levels: [],
  reason: null, partition, single_sweep: round }
const none: SweepInfo = { ...blocks, class: 'none', summary: 'not sweepable', partition: null, single_sweep: null, reason: round,
  no_partition: { code: 'no_cut', text: 'It has no straight concave edge between flat faces to cut at.' } }
const prism: SweepInfo = { ...blocks, class: 'one_to_one', summary: 'one-to-one along Z', axis: [0, 0, 1], axis_label: 'Z', partition: null, single_sweep: null }
const body = (sweep: SweepInfo | null): BodyInfo => ({ tag: 1, name: 'bracket', sweep } as unknown as BodyInfo)
const ref = (dim: 1 | 3, tag: number): EntityRef => ({ dim, tag, fingerprint: { type: dim === 3 ? 'Volume' : 'Line', centroid: [0, 0, 0], size: dim === 3 ? 65998.58 : 60, bbox: [0, 0, 0, 1, 1, 1] } })
const settings = (partitions?: MeshSettings['partitions']): MeshSettings => ({ ...structuredClone(DEFAULT_SETTINGS), ...(partitions ? { partitions } : {}) })

test('a body cut into blocks is sweepable, and says how', () => {
  assert.equal(sweepLine(blocks), 'Sweepable: 2 blocks, 1 cut')
  assert.equal(sweepTone(blocks), 'ok')
  assert.equal(sweepTag(blocks), '2 blocks')
  assert.equal(sweepTitle(blocks), 'Sweepable: 2 blocks, 1 cut')
  assert.match(sweepWhy(blocks), /plane cuts at its inside corners/)
  assert.match(sweepWhy(blocks), /the body itself is not divided/)
  // the other classes read as before
  assert.equal(sweepLine(prism), 'Sweepable: one-to-one along Z')
  assert.equal(sweepTag(prism), '1:1 Z')
})

test('a body with no sweep and no cut says both reasons', () => {
  assert.equal(sweepLine(none), 'Not sweepable')
  assert.equal(sweepTag(none), 'no sweep')
  const why = sweepWhy(none)
  assert.ok(why.startsWith(round.text) && why.endsWith('No cut into sweepable blocks either: it has no straight concave edge between flat faces to cut at.'), why)
  // a report from before PR-B4 has no cut search result: the sweep reason alone
  assert.equal(sweepWhy({ ...none, no_partition: undefined }), round.text)
})

test('the geometry panel counts the bodies in blocks as sweepable', () => {
  const s: SweepSummary = { status: 'done', classes: { one_to_one: 3, stacked: 1, revolve: 0, blocks: 2, none: 1 }, analysed: 7, not_analysed: 0, sweepable: 6 }
  assert.equal(sweepSummaryLine({ sweep: s }), '6 of 7 bodies sweepable (3 one-to-one, 1 stacked, 2 in blocks)')
  // reports from before PR-B4 have no such count
  assert.equal(sweepSummaryLine({ sweep: { ...s, classes: { one_to_one: 3, stacked: 1, revolve: 0, none: 3 }, sweepable: 4 } }), '4 of 7 bodies sweepable (3 one-to-one, 1 stacked)')
})

test('the partition of a body: only class "blocks" has one', () => {
  assert.equal(partitionOf(body(blocks)), partition)
  assert.equal(partitionOf(body(prism)), null)
  assert.equal(partitionOf(body(none)), null)
  assert.equal(partitionOf(body(null)), null)
  assert.equal(partitionOf(undefined), null)
  assert.equal(partitionOf(body({ ...blocks, analysed: false })), null)
  assert.equal(blocksLine(partition), '2 blocks: one-to-one along X, one-to-one along Z')
  assert.deepEqual(partition.blocks.map(blockWord), ['one-to-one along X', 'one-to-one along Z'])
  assert.notEqual(blockColor(0), blockColor(1))
  assert.equal(blockColor(6), blockColor(0))
  assert.equal(blocksLine({ ...partition, blocks: [{ ...partition.blocks[0], class: 'stacked', axis_label: null }, partition.blocks[1]] }), '2 blocks: stacked, one-to-one along Z')
  assert.ok(Math.abs(partitionVolumeChange(partition)) < 1e-12)
  assert.equal(partitionVolumeChange({ volume_before: 100, volume_after: 99 }), -0.01)
  assert.equal(partitionVolumeChange({ volume_before: 0, volume_after: 0 }), 0)
})

test('keeping the cuts records one entry per cut, with the body and its edges by reference', () => {
  const s0 = settings()
  assert.equal(cutsState(s0, 1), 'searched')
  assert.deepEqual(recordedCuts(s0, 1), [])
  const kept = withRecordedCuts(s0, 1, partition, ref)
  assert.equal(kept.length, 1)
  assert.deepEqual({ ...kept[0] }, { id: 'cut_1_1', name: 'Cut 1 of body 1', enabled: true, body: ref(3, 1), point: [8, 30, 8], normal: [1, 0, 0], edges: [ref(1, 22)] })
  assert.notEqual(kept[0].point, partition.cuts[0].point)   // a copy: the report is not edited through the settings
  const s1 = settings(kept)
  assert.equal(cutsState(s1, 1), 'recorded')
  assert.equal(cutsState(s1, 2), 'searched')
  // keeping again replaces the body's entries; another body's entries stay
  const other = { ...kept[0], id: 'cut_7_1', body: ref(3, 7) }
  const again = withRecordedCuts(settings([other, ...kept]), 1, { ...partition, cuts: [...partition.cuts, { point: [0, 0, 8], normal: [0, 0, 1], edges: [] }] }, ref)
  assert.deepEqual(again.map((c) => [c.id, c.body.tag, c.edges.length]), [['cut_7_1', 7, 0 + other.edges.length], ['cut_1_1', 1, 1], ['cut_1_2', 1, 0]])
  // releasing removes them
  assert.deepEqual(withRecordedCuts(s1, 1, null, ref), [])
  assert.deepEqual(withRecordedCuts(settings([other, ...kept]), 1, null, ref).map((c) => c.id), ['cut_7_1'])
})

test('cuts that lost their body or are switched off are not applied', () => {
  const kept = withRecordedCuts(settings(), 1, partition, ref)
  assert.equal(cutsState(settings([{ ...kept[0], outdated: true }]), 1), 'outdated')
  assert.equal(cutsState(settings([{ ...kept[0], enabled: false }]), 1), 'outdated')
  assert.deepEqual(recordedCutsKey(settings([{ ...kept[0], outdated: true }])), [])
  assert.deepEqual(recordedCutsKey(settings(kept)), [[1, [8, 30, 8], [1, 0, 0]]])
  assert.deepEqual(recordedCutsKey(settings()), [])
})

test('recorded cuts count for the out-of-date mark of a mesh, and old settings change nothing', () => {
  const kept = withRecordedCuts(settings(), 1, partition, ref)
  const mesh = (s: MeshSettings) => ({ settings: s, geometry_hash: 'g' } as unknown as MeshSummary)
  const current = (s: MeshSettings) => meshStaleness(mesh(settings()), 'g', s)
  assert.equal(current(settings()).outOfDate, false)
  // settings saved before PR-B4 have no list: the same as an empty one
  assert.equal(meshStaleness(mesh({ ...settings(), partitions: undefined }), 'g', settings([])).outOfDate, false)
  const changed = current(settings(kept))
  assert.equal(changed.outOfDate, true)
  assert.deepEqual(changed.reasons, ['The recorded cuts into blocks changed'])
  // an outdated entry is not applied by a job, so it does not make a mesh out of date
  assert.equal(current(settings([{ ...kept[0], outdated: true }])).outOfDate, false)
})

test('the statistics say a body was swept in blocks, and what the partition did', () => {
  const row: MeshBodyRow = { tag: 1, name: 'bracket', elements: 1336, method: 'sweep', class: 'blocks', hex_fraction: 1, source_rung: 'grid',
    blocks: [{ block: 1, class: 'one_to_one', axis: [1, 0, 0], length: 8, source_rule: 'grid', source_quads: 300, layers: 2, elements: 600 },
      { block: 2, class: 'one_to_one', axis: [0, 0, 1], length: 8, source_rule: 'grid', source_quads: 368, layers: 2, elements: 736 }],
    partition: { cuts: partition.cuts, blocks: 2, interfaces: 1, recorded: true, volume_before: partition.volume_before, volume_after: partition.volume_after, volume_change: 3.5e-15 },
    conformal: { interior_faces: 3146, faces_between_blocks: 32, free_faces_inside: 0, joined_nodes: 133 }, scaled_jacobian: { min: 0.7071, median: 1 } }
  assert.equal(sweepWord(row), 'swept in 2 blocks')
  assert.equal(bodyHexLine(row), 'swept in 2 blocks · grid · scaled Jacobian min 0.70, median 1.00')
  assert.match(bodyHexWhy(row), /^1 cut \(recorded\), 2 blocks, no free element face on a cut; the blocks add up to the body's volume within 3\.5e-15\./)
  assert.match(bodyHexWhy({ ...row, partition: { ...row.partition!, recorded: false, cuts: [...partition.cuts, ...partition.cuts], blocks: 3 } }), /^2 cuts, 3 blocks/)
  assert.equal(rungLabel('triangle'), 'three-block triangle')
  // rows from before PR-B4 read as before
  assert.equal(sweepWord({ class: 'stacked' }), 'stacked sweep')
  assert.equal(bodyHexWhy({ tag: 1, name: 'a', elements: 1, method: 'sweep', class: 'one_to_one' }), '')
})

test('touching bodies meshed as one conformal mesh say whom they share nodes with', () => {
  assert.equal(conformalWord({ conformal_with: [3] }), 'one mesh with body 3')
  assert.equal(conformalWord({ conformal_with: [2, 3] }), 'one mesh with bodies 2, 3')
  assert.equal(conformalWord({}), '')
  const row: MeshBodyRow = { tag: 1, name: 'base', elements: 1215, method: 'sweep', class: 'one_to_one', source_rung: 'grid', layers: 3, conformal_with: [3], scaled_jacobian: { min: 1, median: 1 } }
  assert.equal(bodyHexLine(row), 'swept · grid · 3 layers · one mesh with body 3 · scaled Jacobian min 1.00, median 1.00')
})

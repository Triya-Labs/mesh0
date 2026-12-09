/** Wave D PR-D5: the read-only Connections panel (server). What the panel says about a topology report's `fasteners`
 * entry: the headline, the rows (groups of one kind whose bolts share a name), the candidates listed without a group
 * with their reason, and what the buttons select. Reports without an entry (made before PR-D5, or by the in-browser
 * engine) and single bodies show nothing. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { baseName, bearingEntities, candidateEvidence, fastenerFamilies, fastenerHeadline, fastenerSummaryLine, fastenersOf, groupEntities, groupParts, otherCandidates } from '../src/lib/fasteners.ts'
import type { FastenerCandidate, FastenerGroup, FastenerReport, GeometryTopology } from '../src/lib/types.ts'

const names = ['Flange_A', 'Flange_B', 'Hex_bolt_M10x40', 'Hex_bolt_M10x40 (2)', 'Washer_M10', 'Washer_M10 (2)', 'Hex_nut_M10', 'Stud_M10x33', 'Hex_nut_M10 (2)', 'M3_8mm', 'insert_M3', 'vicon_marker_10mm']
const topo = { bodies: names.map((name, k) => ({ tag: k + 1, name })) } as unknown as GeometryTopology

const group = (over: Partial<FastenerGroup>): FastenerGroup => ({
  id: 1, kind: 'bolt_nut', joint: true, label: 'Hex_bolt_M10x40: Flange_A + Flange_B', bolt: 3, washers: [5, 6], washers_head: [5], nut: 7, insert: null,
  clamped: [1, 2], threaded: null, loose: [], bodies: [3, 5, 6, 7], axis: { point: [56, 0, -14], direction: [0, 0, 1] }, shank_radius: 5, shank_length: 40,
  head_radius: 9.2376, grip_length: 24, gap: 0, countersunk: false, drive: true, preselected: true,
  bearing: [{ side: 'head', kind: 'ring', body: 1, faces: [3], centre: [56, 0, -12], normal: [0, 0, -1], inner_radius: 5.5, outer_radius: 10, length: 0 },
    { side: 'nut', kind: 'ring', body: 2, faces: [28], centre: [56, 0, 12], normal: [0, 0, 1], inner_radius: 5.5, outer_radius: 10, length: 0 }],
  evidence: { name: 'named "Hex_bolt_M10x40" (bolt)', shape: 'shank diameter 10, length 40, head diameter 18.48, with a drive', context: 'The head (over a washer) bears on Flange_A; the shank passes through Flange_A, Flange_B and ends in the nut Hex_nut_M10.' },
  ...over,
})
const cand = (over: Partial<FastenerCandidate>): FastenerCandidate => ({
  body: 3, name: 'Hex_bolt_M10x40', class: 'bolt', name_class: 'bolt', shape_class: 'bolt', by_name: true, by_shape: true, context: 'passed', reason: null,
  group: 1, preselected: true, axis: null, shank_radius: 5, length: 46.4, ...over,
})
const g1 = group({})
const g2 = group({ id: 2, bolt: 4, bodies: [4, 5, 6, 7] })
const stud = group({ id: 3, kind: 'stud_nut', bolt: 8, washers: [], washers_head: [], nut: 9, clamped: [2], threaded: 1, bodies: [8, 9], grip_length: 12 })
const screw = group({ id: 4, kind: 'screw', bolt: 10, washers: [], nut: null, insert: 11, clamped: [1], threaded: 11, bodies: [10], grip_length: 3 })
const seated = group({ id: 5, kind: 'seated_screw', joint: false, bolt: 10, washers: [], nut: null, clamped: [], threaded: 2, bodies: [10], grip_length: 0 })
const summary = { bodies: 12, prototypes: 8, candidates: 9, groups: 4, joints: 4, seated: 0, preselected_bodies: 9, named: 9, not_preselected: 1, by_class: { bolt: 5 }, by_kind: { bolt_nut: 2, screw: 1, stud_nut: 1 } }
const report: FastenerReport = {
  status: 'done', summary, groups: [g1, g2, stud, screw],
  candidates: [cand({}), cand({ body: 4, name: 'Hex_bolt_M10x40 (2)', group: 2 }), cand({ body: 5, name: 'Washer_M10', class: 'washer', context: 'member' }),
    cand({ body: 11, name: 'insert_M3', class: 'insert', context: 'member', preselected: false, reason: { code: 'stays', text: 'Part of a joint (clamped by it, or the thread it ends in): it stays in the model.' } }),
    cand({ body: 12, name: 'vicon_marker_10mm', class: 'bolt', name_class: null, by_name: false, context: 'failed', preselected: false, group: null, reason: { code: 'no_hole', text: 'No hole of another body sits around its shank.' } })],
}

test('reports without an entry, and single bodies, show nothing', () => {
  assert.equal(fastenersOf(null), null)
  assert.equal(fastenersOf({ bodies: [] } as unknown as GeometryTopology), null)
  assert.equal(fastenersOf({ fasteners: null } as unknown as GeometryTopology), null)
  assert.equal(fastenersOf({ fasteners: { status: 'not_analysed', code: 'single_body', reason: 'The model has one body', summary: null, groups: [], candidates: [] } } as unknown as GeometryTopology), null)
  const failed = { status: 'not_analysed', code: 'error', reason: 'The fastener analysis failed (ValueError: x).', summary: null, groups: [], candidates: [] } as FastenerReport
  assert.equal(fastenersOf({ fasteners: failed } as unknown as GeometryTopology), failed)
  assert.equal(fastenerHeadline(failed), 'Fasteners not analysed')
  assert.equal(fastenerSummaryLine(failed), '')
})

test('the headline counts joints and screws that hold nothing apart', () => {
  assert.equal(fastenerHeadline(report), '4 bolted joints')
  assert.equal(fastenerHeadline({ ...report, summary: { ...summary, joints: 1, seated: 0 } }), '1 bolted joint')
  assert.equal(fastenerHeadline({ ...report, summary: { ...summary, joints: 91, seated: 52 } }), '91 bolted joints · 52 screws that hold nothing')
  assert.equal(fastenerHeadline({ ...report, summary: { ...summary, joints: 0, seated: 1 } }), '1 screw that holds nothing')
  assert.equal(fastenerHeadline({ ...report, summary: { ...summary, joints: 0, seated: 0 } }), 'No bolted joint found')
  assert.equal(fastenerHeadline({ ...report, summary: { ...summary, joints: 0, seated: 0, candidates: 0 } }), 'No fasteners found')
  assert.equal(fastenerHeadline({ status: 'checking', summary: null, groups: [], candidates: [] }), 'Looking for fasteners…')
  assert.equal(fastenerSummaryLine(report), '9 fastener bodies in 4 pre-selected groups; 1 candidate listed without a group')
  assert.equal(fastenerSummaryLine({ ...report, summary: { ...summary, preselected_bodies: 1, groups: 1, not_preselected: 0 } }), '1 fastener body in 1 pre-selected group')
  assert.match(fastenerSummaryLine({ ...report, summary: { ...summary, budget_s: 20 } }), /time budget ran out/)
})

test('groups of one kind whose bolts share a name are one row', () => {
  const fams = fastenerFamilies(topo, report)
  assert.deepEqual(fams.map((f) => [f.kind, f.name, f.groups.map((g) => g.id)]), [['bolt_nut', 'Hex_bolt_M10x40', [1, 2]], ['stud_nut', 'Stud_M10x33', [3]], ['screw', 'M3_8mm', [4]]])
  // the same screw as a joint and as a screw that holds nothing: two rows
  assert.deepEqual(fastenerFamilies(topo, { ...report, groups: [screw, seated] }).map((f) => f.kind), ['screw', 'seated_screw'])
  assert.equal(baseName('Hex_bolt_M10x40 (12)'), 'Hex_bolt_M10x40')
  assert.equal(baseName('Body001 (Mirror #1)'), 'Body001 (Mirror #1)')
})

test('a row selects the fastener bodies of its groups, each once, and a group its bearing faces', () => {
  assert.deepEqual(groupEntities([g1, g2]), [3, 5, 6, 7, 4].map((tag) => ({ dim: 3, tag })))
  assert.deepEqual(groupEntities([stud]), [{ dim: 3, tag: 8 }, { dim: 3, tag: 9 }])
  assert.deepEqual(bearingEntities(g1), [{ dim: 2, tag: 3 }, { dim: 2, tag: 28 }])
})

test('the parts of a group in words', () => {
  assert.equal(groupParts(topo, g1), '2 washers, nut Hex_nut_M10; clamps Flange_A, Flange_B')
  assert.equal(groupParts(topo, stud), 'nut Hex_nut_M10 (2); clamps Flange_B; thread in Flange_A')
  assert.equal(groupParts(topo, screw), 'insert insert_M3; clamps Flange_A')
  assert.equal(groupParts(topo, seated), 'seated in Flange_B')
})

test('candidates in no group are listed with what says so and why; members of a group are not', () => {
  const rows = otherCandidates(report)
  assert.equal(rows.length, 1)
  assert.deepEqual({ ...rows[0], key: '' }, { key: '', name: 'vicon_marker_10mm', cls: 'bolt', evidence: 'by shape', reason: 'No hole of another body sits around its shank.', bodies: [12] })
  const twelve = Array.from({ length: 12 }, (_, k) => cand({ body: 20 + k, name: k ? `M5_bolt (${k + 1})` : 'M5_bolt', context: 'failed', preselected: false, group: null,
    reason: { code: 'head_gap', text: 'Its head does not bear: the first hole around the shank starts away from the head (gap 1).' } }))
  const one = otherCandidates({ ...report, candidates: twelve })
  assert.equal(one.length, 1)
  assert.equal(one[0].bodies.length, 12)
  assert.equal(one[0].evidence, 'by name and shape')
  assert.equal(candidateEvidence(cand({ by_shape: false })), 'by name')
})

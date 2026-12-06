/** Wave A PR-A2: how the outline groups the copies of one shape (instanced import, server) and what the inspector
 * says about one body. Reports without `instancing` (plain import, in-browser engine) must show every body as before. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { groupLabel, instanceGroups, instanceOf, outlineItems } from '../src/lib/instances.ts'
import type { BodyInfo, InstancingSummary } from '../src/lib/types.ts'

const body = (tag: number, name: string, prototype?: number, instance?: BodyInfo['instance']): BodyInfo =>
  ({ tag, name, volume: 1, area: 6, bbox: [tag, 0, 0, tag + 1, 1, 1], centroid: [tag + 0.5, 0.5, 0.5], face_tags: [], edge_tags: [], prototype, instance })

const summary = (families: InstancingSummary['families']): InstancingSummary =>
  ({ enabled: true, bodies: 7, prototypes: 4, repeated_prototypes: families!.length, instanced_bodies: families!.reduce((n, f) => n + f.count, 0), families })

// file order: plate, bolt, block, bolt copy, lone bracket, block copy, bolt copy
const bodies = [
  body(1, 'Plate', 1, 'prototype'), body(2, 'M5_bolt', 2, 'prototype'), body(3, 'Block', 3, 'prototype'), body(4, 'M5_bolt (2)', 2, 'file'),
  body(5, 'Bracket_L', 5, 'prototype'), body(6, 'Block (2)', 3, 'geometric'), body(7, 'M5_bolt (3)', 2, 'file'),
]
const instancing = summary([{ prototype: 2, name: 'M5_bolt', count: 3 }, { prototype: 3, name: 'Block', count: 2 }])

test('copies of one shape are gathered under a group row that stands where the first of them stood', () => {
  const items = outlineItems({ bodies, instancing })
  assert.deepEqual(items.map((i) => (i.kind === 'body' ? `body ${i.body.tag}` : `group ${i.group.prototype}: ${i.group.bodies.map((b) => b.tag).join(' ')}`)),
    ['body 1', 'group 2: 2 4 7', 'group 3: 3 6', 'body 5'])
  const groups = items.filter((i) => i.kind === 'group').map((i) => groupLabel(i.group))
  assert.deepEqual(groups, ['M5_bolt × 3', 'Block × 2'])
  // every body is in exactly one row or group
  const seen = items.flatMap((i) => (i.kind === 'body' ? [i.body.tag] : i.group.bodies.map((b) => b.tag))).sort((a, b) => a - b)
  assert.deepEqual(seen, [1, 2, 3, 4, 5, 6, 7])
})

test('a report without instancing shows one row per body, in order', () => {
  for (const inst of [undefined, null, { ...instancing, enabled: false }, summary([])]) {
    const items = outlineItems({ bodies, instancing: inst })
    assert.deepEqual(items.map((i) => i.kind), bodies.map(() => 'body'))
    assert.deepEqual(items.map((i) => (i.kind === 'body' ? i.body.tag : -1)), [1, 2, 3, 4, 5, 6, 7])
    assert.equal(instanceOf({ bodies, instancing: inst }, 4), null)
  }
  // bodies of the plain import path carry no prototype at all
  const plain = bodies.map((b) => body(b.tag, b.name))
  assert.deepEqual(outlineItems({ bodies: plain, instancing }).map((i) => i.kind), plain.map(() => 'body'))
})

test('a family with one body left is not a group', () => {
  const left = bodies.filter((b) => b.tag !== 6)
  const groups = instanceGroups({ bodies: left, instancing })
  assert.deepEqual([...groups.keys()], [2])
  assert.deepEqual(outlineItems({ bodies: left, instancing }).map((i) => i.kind), ['body', 'group', 'body', 'body'])
})

test('the inspector names the shape, the position among its copies and the body it is a copy of', () => {
  const copy = instanceOf({ bodies, instancing }, 7)!
  assert.equal(groupLabel(copy.group), 'M5_bolt × 3')
  assert.equal(copy.index, 2)
  assert.equal(copy.group.prototype, 2)
  assert.equal(copy.prototypeName, 'M5_bolt')
  assert.match(copy.found, /file places the same part again/)
  const proto = instanceOf({ bodies, instancing }, 3)!
  assert.equal(proto.index, 0)
  assert.match(proto.found, /first body with this shape/)
  assert.match(instanceOf({ bodies, instancing }, 6)!.found, /proven to be the same shape/)
  assert.equal(instanceOf({ bodies, instancing }, 5), null, 'the only body of its shape')
  assert.equal(instanceOf({ bodies, instancing }, 99), null)
})

/** Mesh node picking helpers. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { nearestNode, pickedDistance, togglePicked } from '../src/lib/nodes.ts'
import { matchShortcut } from '../src/lib/shortcuts.ts'

const nodes = Float32Array.from([0, 0, 0, 10, 0, 0, 0, 10, 0, 0, 0, 10, 4, 4, 4])

test('nearest node, ids from 1 like the .inp deck', () => {
  assert.deepEqual(nearestNode(nodes, [9, 1, 0]), { id: 2, xyz: [10, 0, 0] })
  assert.deepEqual(nearestNode(nodes, [3.9, 4.2, 4]), { id: 5, xyz: [4, 4, 4] })
  // restricted to the corners of the hit triangle: the interior node 5 is not a candidate
  assert.equal(nearestNode(nodes, [3.9, 4.2, 4], [1, 2])!.id, 3)
  assert.equal(nearestNode(new Float32Array(0), [0, 0, 0]), null)
})

test('picking toggles and adds', () => {
  const a = { id: 1, xyz: [0, 0, 0] as [number, number, number] }
  const b = { id: 2, xyz: [3, 4, 0] as [number, number, number] }
  assert.deepEqual(togglePicked([], a, false), [a])
  assert.deepEqual(togglePicked([a], b, false), [b])
  assert.deepEqual(togglePicked([a], a, false), [])
  assert.deepEqual(togglePicked([a], b, true), [a, b])
  assert.deepEqual(togglePicked([a, b], a, true), [b])
  assert.equal(pickedDistance([a, b]), 5)
  assert.equal(pickedDistance([a]), null)
})

test('5 on the digit row is node mode, numpad 5 is the projection', () => {
  const ev = (code: string) => ({ key: '5', code, ctrlKey: false, metaKey: false, shiftKey: false, altKey: false })
  assert.equal(matchShortcut(ev('Digit5')), 'mode-node')
  assert.equal(matchShortcut(ev('Numpad5')), 'toggle-projection')
})

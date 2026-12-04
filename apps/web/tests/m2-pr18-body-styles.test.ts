/** PR-18 (F-36): body colour and opacity are saved with the project by body fingerprint and restored onto the body's
 * current tag, so a style follows its body through a re-heal, a replaced file or a unit change. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { cleanStyle, matchBody, restoreBodyStyles, saveBodyStyles } from '../src/lib/bodyStyles.ts'
import type { GeometryTopology, ProjectDisplay } from '../src/lib/types.ts'

type Topo = Pick<GeometryTopology, 'bodies' | 'diagonal' | 'scale_applied'>
const body = (tag: number, x: number, size = 20) => ({ tag, centroid: [x + size / 2, size / 2, size / 2], volume: size ** 3, bbox: [x, 0, 0, x + size, size, size] }) as unknown as GeometryTopology['bodies'][number]
const topo = (bodies: GeometryTopology['bodies'], scale = 1): Topo => ({ bodies, diagonal: 100, scale_applied: scale })

const A = topo([body(1, 0), body(2, 40), body(3, 80, 10)])

test('default look is not saved; colours are normalised and opacity clamped', () => {
  assert.equal(cleanStyle({ color: null, opacity: 1 }), null)
  assert.equal(cleanStyle({ color: 'red', opacity: 1 }), null)
  assert.deepEqual(cleanStyle({ color: '#FF0000', opacity: 1 }), { color: '#ff0000', opacity: 1 })
  assert.deepEqual(cleanStyle({ color: null, opacity: -2 }), { color: null, opacity: 0 })
})

test('save then restore on the same geometry gives the same styles', () => {
  const styles = { 1: { color: '#ff0000', opacity: 0.5 }, 3: { color: null, opacity: 0.25 } }
  const d = saveBodyStyles(styles, A, null)
  assert.equal(d.body_styles.length, 2)
  assert.ok(d.body_styles.every((e) => e.entity.dim === 3 && e.entity.fingerprint && e.scale === 1))
  assert.deepEqual(restoreBodyStyles(d, A), styles)
})

test('a style follows its body when the tags change (re-heal / replace)', () => {
  const d = saveBodyStyles({ 1: { color: '#ff0000', opacity: 0.5 } }, A, null)
  // same bodies, numbered in another order
  const B = topo([body(2, 0), body(1, 40), body(3, 80, 10)])
  assert.deepEqual(restoreBodyStyles(d, B), { 2: { color: '#ff0000', opacity: 0.5 } })
})

test('a style follows a unit change (fingerprints scale with scale_applied)', () => {
  const d = saveBodyStyles({ 2: { color: '#00ff00', opacity: 1 } }, A, null)
  const k = 25.4
  const scaled = (tag: number, x: number, size = 20) => body(tag, x * k, size * k)
  const C = { bodies: [scaled(1, 0), scaled(2, 40), scaled(3, 80, 10)], diagonal: 100 * k, scale_applied: k } as Topo
  assert.deepEqual(restoreBodyStyles(d, C), { 2: { color: '#00ff00', opacity: 1 } })
})

test('a body that is gone is not restored, and its saved style is kept for later', () => {
  const d = saveBodyStyles({ 1: { color: '#ff0000', opacity: 1 }, 2: { color: '#0000ff', opacity: 1 } }, A, null)
  const D = topo([body(5, 40), body(6, 80, 10)]) // body at x=0 removed; body at x=40 is now tag 5
  assert.deepEqual(restoreBodyStyles(d, D), { 5: { color: '#0000ff', opacity: 1 } })
  assert.equal(matchBody(d.body_styles[0], D), null)
  // an unrelated change on D keeps the unmatched entry; resetting body 5 drops its entry
  const next = saveBodyStyles({}, D, d)
  assert.equal(next.body_styles.length, 1)
  assert.equal(next.body_styles[0].color, '#ff0000')
  // and it comes back when the body does
  assert.deepEqual(restoreBodyStyles(next, A), { 1: { color: '#ff0000', opacity: 1 } })
})

test('ambiguous matches (two identical bodies moved) are not guessed', () => {
  const d: ProjectDisplay = saveBodyStyles({ 1: { color: '#ff0000', opacity: 1 } }, topo([body(1, 0)]), null)
  const twins = topo([body(7, 0), body(8, 0)])
  assert.deepEqual(restoreBodyStyles(d, twins), {})
})

test('projects without display and references without fingerprints', () => {
  assert.deepEqual(restoreBodyStyles(undefined, A), {})
  assert.deepEqual(restoreBodyStyles({ body_styles: [] }, null), {})
  const legacy: ProjectDisplay = { body_styles: [{ entity: { dim: 3, tag: 2 }, color: '#123456', opacity: 1 }] }
  assert.deepEqual(restoreBodyStyles(legacy, A), { 2: { color: '#123456', opacity: 1 } })
})

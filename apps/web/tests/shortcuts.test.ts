/** Keyboard map and standard views (pure functions, no browser). */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { SHORTCUTS, conflicts, keyLabel, matchShortcut, type KeyEventLike } from '../src/lib/shortcuts.ts'
import { distanceForZoom, entitiesBox, nextRenderMode, orthoZoomFor, renderModeOf, renderModePatch, screenAxes, viewDirection } from '../src/lib/views.ts'

const ev = (key: string, p: Partial<KeyEventLike> = {}): KeyEventLike => ({
  key, code: p.code ?? (/^[a-z]$/i.test(key) ? `Key${key.toUpperCase()}` : /^\d$/.test(key) ? `Digit${key}` : key),
  ctrlKey: false, metaKey: false, shiftKey: false, altKey: false, ...p,
})

test('no two shortcuts fire on the same key', () => {
  assert.deepEqual(conflicts(), [])
})

test('letters, case and Shift', () => {
  assert.equal(matchShortcut(ev('f')), 'fit')
  assert.equal(matchShortcut(ev('a')), 'fit-all')
  assert.equal(matchShortcut(ev('A', { shiftKey: true })), 'show-all-bodies')
  assert.equal(matchShortcut(ev('h')), 'hide-bodies')
  assert.equal(matchShortcut(ev('i')), 'isolate-bodies')
  assert.equal(matchShortcut(ev('g')), null) // a bare G must not start a mesh job
  assert.equal(matchShortcut(ev('G', { shiftKey: true })), 'generate')
  assert.equal(matchShortcut(ev('?', { code: 'Slash', shiftKey: true })), 'help')
  assert.equal(matchShortcut(ev('F6')), 'cycle-render-mode')
  assert.equal(matchShortcut(ev('w')), 'cycle-render-mode')
  assert.equal(matchShortcut(ev('Escape')), 'clear-selection')
})

test('browser chords are left alone', () => {
  for (const k of ['f', 'v', 'e', 'b', 'a', 'w', '1', '3', '7']) {
    assert.equal(matchShortcut(ev(k, { ctrlKey: true })), null, `Ctrl+${k}`)
    assert.equal(matchShortcut(ev(k, { metaKey: true })), null, `Cmd+${k}`)
  }
})

test('numpad views apart from the digit row, with NumLock on or off', () => {
  assert.equal(matchShortcut(ev('1')), 'mode-body')
  assert.equal(matchShortcut(ev('1', { code: 'Numpad1' })), 'view-front')
  assert.equal(matchShortcut(ev('End', { code: 'Numpad1' })), 'view-front')
  assert.equal(matchShortcut(ev('1', { code: 'Numpad1', ctrlKey: true })), 'view-back')
  assert.equal(matchShortcut(ev('3', { code: 'Numpad3' })), 'view-right')
  assert.equal(matchShortcut(ev('3', { code: 'Numpad3', metaKey: true })), 'view-left')
  assert.equal(matchShortcut(ev('7', { code: 'Numpad7' })), 'view-top')
  assert.equal(matchShortcut(ev('7', { code: 'Numpad7', ctrlKey: true })), 'view-bottom')
  assert.equal(matchShortcut(ev('5', { code: 'Numpad5' })), 'toggle-projection')
  assert.equal(matchShortcut(ev('Home')), 'view-home')
  assert.equal(matchShortcut(ev('3')), 'mode-edge')
})

test('labels', () => {
  assert.equal(keyLabel({ code: 'Numpad1', ctrl: true }), 'Ctrl+Num 1')
  assert.equal(keyLabel({ key: 'G', shift: true }), 'Shift+G')
  assert.equal(keyLabel({ key: 'Escape' }), 'Esc')
  assert.ok(SHORTCUTS.every((s) => s.label && s.keys.length))
})

test('standard views look along the axes with Z up', () => {
  const close = (a: number[], b: number[]) => a.every((x, i) => Math.abs(x - b[i]) < 1e-3)
  assert.ok(close(viewDirection('front'), [0, -1, 0]))
  assert.ok(close(screenAxes('front').right, [1, 0, 0]) && close(screenAxes('front').up, [0, 0, 1]))
  assert.ok(close(screenAxes('right').right, [0, 1, 0]) && close(screenAxes('right').up, [0, 0, 1]))
  assert.ok(close(screenAxes('back').right, [-1, 0, 0]))
  assert.ok(close(screenAxes('left').right, [0, -1, 0]))
  assert.ok(close(viewDirection('top'), [0, 0, 1]))
  assert.ok(close(screenAxes('top').right, [1, 0, 0]) && close(screenAxes('top').up, [0, 1, 0]))
  assert.ok(close(screenAxes('bottom').right, [1, 0, 0]) && close(screenAxes('bottom').up, [0, -1, 0]))
  for (const v of ['home', 'front', 'back', 'right', 'left', 'top', 'bottom'] as const) assert.ok(Math.abs(Math.hypot(...viewDirection(v)) - 1) < 1e-12)
})

test('render modes cycle and round-trip', () => {
  assert.equal(nextRenderMode('shaded_edges'), 'shaded')
  assert.equal(nextRenderMode('shaded'), 'wireframe')
  assert.equal(nextRenderMode('wireframe'), 'shaded_edges')
  for (const m of ['shaded_edges', 'shaded', 'wireframe'] as const) assert.equal(renderModeOf(renderModePatch(m)), m)
})

test('orthographic zoom keeps the visible size', () => {
  const z = orthoZoomFor(35, 200, 800)
  assert.ok(Math.abs(distanceForZoom(35, z, 800) - 200) < 1e-9)
})

test('entity boxes for fitting', () => {
  const topo = {
    diagonal: 100,
    bodies: [{ tag: 1, bbox: [0, 0, 0, 10, 10, 10] }],
    faces: [{ tag: 5, bbox: [0, 0, 0, 10, 10, 0] }],
    edges: [{ tag: 7, vertex_tags: [1, 2] }],
    vertices: [{ tag: 1, xyz: [0, 0, 0] }, { tag: 2, xyz: [20, 0, 0] }],
  }
  assert.deepEqual(entitiesBox(topo, [{ dim: 3, tag: 1 }]), [0, 0, 0, 10, 10, 10])
  // a flat face is padded to 5% of the model diagonal in its thin direction
  assert.deepEqual(entitiesBox(topo, [{ dim: 2, tag: 5 }]), [0, 0, -2.5, 10, 10, 2.5])
  assert.deepEqual(entitiesBox(topo, [{ dim: 1, tag: 7 }]), [0, -2.5, -2.5, 20, 2.5, 2.5])
  assert.deepEqual(entitiesBox(topo, [{ dim: 0, tag: 2 }]), [17.5, -2.5, -2.5, 22.5, 2.5, 2.5])
  assert.equal(entitiesBox(topo, [{ dim: 3, tag: 99 }]), null)
})

/** Wave C PR-C4: what the app says about "Wrap and mesh". The offer is the server's (on the failure diagnostics), it
 * is never shown by the frozen browser engine or while the wrap is already on, and a wrapped mesh always states its
 * volume delta and its largest distance from the source. A mesh without a wrap report says nothing. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { wrapBanner, wrapDelta, wrapOffer } from '../src/lib/wrap.ts'
import type { JobDiagnostics, WrapReport } from '../src/lib/types.ts'

const failed: JobDiagnostics = { message: 'Volume meshing failed', category: 'intersection', entities: [{ dim: 2, tag: 4 }], point: null, hint: '',
  wrap: { offered: true, reason: 'volume_mesh_failed', text: 'Wrap and mesh: mesh a watertight wrap of this geometry instead of the geometry itself.' } }

const report: WrapReport = { banner: 'WRAPPED GEOMETRY: ...', size: 0.508, units: 'mm', volume: 240.24, reference_volume: 233.33, reference: 'volume of the CAD bodies',
  reference_exact: true, volume_delta_percent: 2.9614, distance: { max: 0.37412, mean: 0.012077 }, tetrahedra: 16639 }

test('the offer is the server\'s, and only on the server backend while the wrap is off', () => {
  assert.equal(wrapOffer(failed, {}, false)?.reason, 'volume_mesh_failed')
  assert.equal(wrapOffer(failed, { wrap: false }, false)?.offered, true)
  assert.equal(wrapOffer(failed, { wrap: true }, false), null)                       // already asked for: nothing more to offer
  assert.equal(wrapOffer(failed, {}, true), null)                                    // the frozen browser engine has no wrap
  assert.equal(wrapOffer({ ...failed, wrap: undefined }, {}, false), null)           // a failure the server does not offer it for
  assert.equal(wrapOffer({ wrap: { ...failed.wrap!, offered: false } }, {}, false), null)
  assert.equal(wrapOffer(null, {}, false), null)
})

test('a wrapped mesh states its volume delta and its largest distance', () => {
  const b = wrapBanner({ wrap: report })!
  assert.ok(b.title.startsWith('Wrapped geometry'))
  assert.equal(b.volume, 'Volume +2.96 % against the volume of the CAD bodies')
  assert.equal(b.distance, 'Largest distance from the source 0.374 mm (mean 0.0121)')
  assert.deepEqual(b.notes, [])
})

test('a source that does not close, thin walls, lost faces and settings set aside are said', () => {
  const b = wrapBanner({ wrap: { ...report, reference: 'volume enclosed by the source triangles', reference_exact: false, volume_delta_percent: -0.18,
    thin_walls: [{ label: 8, thickness: 0.4, share: 0.9 }, { label: 9, thickness: 0.25, share: 0.5 }], faces: { source: 9, on_wrap: 7, not_on_wrap: [4, 5] },
    not_applied: ['sizing controls (2)', 'inflation (1)'] } })!
  assert.equal(b.volume, 'Volume -0.18 % against the volume enclosed by the source triangles (approximate: the source does not close)')
  assert.deepEqual(b.notes, [
    '2 faces are on walls thinner than two elements (thinnest 0.25 mm): the wrap fills or drops such walls.',
    '2 source faces are not on the wrap (inside it, or smaller than an element).',
    'Not applied to the wrap: sizing controls (2), inflation (1).',
  ])
  const none = wrapBanner({ wrap: { ...report, volume_delta_percent: null } })!
  assert.equal(none.volume, 'Volume delta not available (the source encloses no volume)')
})

test('the delta is signed and never "-0.00"', () => {
  assert.equal(wrapDelta({ volume_delta_percent: 0.004 }), '0.00 %')
  assert.equal(wrapDelta({ volume_delta_percent: -0.004 }), '0.00 %')
  assert.equal(wrapDelta({ volume_delta_percent: -1.113 }), '-1.11 %')
  assert.equal(wrapDelta({ volume_delta_percent: null }), 'not available')
})

test('a mesh that was not wrapped has no banner', () => {
  assert.equal(wrapBanner({}), null)
  assert.equal(wrapBanner({ wrap: null }), null)
  assert.equal(wrapBanner(null), null)
})

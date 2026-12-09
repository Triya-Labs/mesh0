/** Wave D PR-D7 (findings C8-6, C8-7 of the Wave C gate run): a wrapped mesh states its largest distance from the
 * source in element sizes too, and when its volume is outside 1 % the page shows the finer element size the server
 * proposes. A mesh made before this PR (no such fields) reads as it did. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { wrapBanner, wrapProposal } from '../src/lib/wrap.ts'
import type { WrapReport } from '../src/lib/types.ts'

const report: WrapReport = { banner: 'WRAPPED GEOMETRY: ...', size: 15, units: 'mm', volume: 233057.3, reference_volume: 250000, reference: 'volume of the CAD bodies',
  reference_exact: true, volume_delta_percent: -6.777, distance: { max: 5.3275, mean: 0.6075, max_in_element_sizes: 0.35517 }, tetrahedra: 1379, element_size: 15,
  kept_volume: 0.9322, proposal: { element_size: 4.07, now: 15, because: 'volume', estimated_elements: 68813, over_cap: false } }

test('the largest distance is also given in element sizes', () => {
  assert.equal(wrapBanner({ wrap: report })!.distance, 'Largest distance from the source 5.33 mm (0.36 element sizes; mean 0.608)')
})

test('a mesh made before the field existed reads as before', () => {
  const old: WrapReport = { ...report, distance: { max: 0.37412, mean: 0.012077 }, proposal: undefined, element_size: undefined, kept_volume: undefined }
  const b = wrapBanner({ wrap: old })!
  assert.equal(b.distance, 'Largest distance from the source 0.374 mm (mean 0.0121)')
  assert.equal(b.proposal, null)
})

test('outside 1 % the proposed size is shown with the element count it means', () => {
  assert.equal(wrapBanner({ wrap: report })!.proposal,
    'Volume outside 1 %: try an element size of about 4.07 mm (now 15; the volume a wrap is off by goes with the square of the element size), about 68,813 elements.')
  const thin = wrapProposal({ units: 'mm', proposal: { element_size: 0.3, now: 1.2, because: 'thin_walls', estimated_elements: 5218496, over_cap: true } })
  assert.equal(thin, 'Volume outside 1 %: try an element size of about 0.3 mm (now 1.2; two elements across the thinnest wall), about 5,218,496 elements, which is over the limit per part.')
})

test('inside 1 % nothing is proposed', () => {
  assert.equal(wrapBanner({ wrap: { ...report, volume_delta_percent: -0.51, proposal: null } })!.proposal, null)
  assert.equal(wrapProposal({ units: 'mm' }), null)
})

test('a source whose bodies overlap says why its volume is approximate', () => {
  const b = wrapBanner({ wrap: { ...report, reference_exact: false, reference_note: 'bodies of the source overlap or its faces cross, so its volume counts some space more than once or as negative',
    volume_delta_percent: -1.09, proposal: null } })!
  assert.equal(b.volume, 'Volume -1.09 % against the volume of the CAD bodies (approximate: bodies of the source overlap or its faces cross, so its volume counts some space more than once or as negative)')
  assert.equal(b.proposal, null)
})

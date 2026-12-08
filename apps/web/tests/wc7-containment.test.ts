/** Wave C PR-C7: what the app says when the meshing engine crashed during a mesh job. A mesh that came from an
 * automatic retry names the attempt and its path, a body of a large assembly left without a mesh is named with its
 * reason and the copies of its shape, the verdict's sentence says the deck does not hold the whole assembly, and
 * summaries without `containment` say nothing. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { containmentLine, pathLabel, remeshedLines, unmeshedCount, unmeshedLines, unmeshedVerdictText } from '../src/lib/containment.ts'
import { verdictText } from '../src/lib/gates.ts'
import type { MeshContainment, MeshGates } from '../src/lib/types.ts'

const retried: MeshContainment = { attempts: 2, fallbacks: [{ stage: 'mesh_3d', fallback: 'deterministic', reason: 'signal 11' }],
  path: 'deterministic', isolated: null, unmeshed: [], unmeshed_bodies: 0 }

const leftOut: MeshContainment = { attempts: 3,
  fallbacks: [{ stage: 'mesh_3d', fallback: 'deterministic', reason: 'signal 11' }, { stage: 'mesh_3d', fallback: 'isolate', reason: 'signal 11' }],
  path: 'isolated', isolated: { forks: 5, crashes: 2, seconds: 3.1, bodies: 7 },
  unmeshed: [
    { tag: 2, name: 'M5_bolt', reason: 'the meshing engine crashed on it (signal 11)', bodies: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13] },
    { tag: 14, name: 'block', reason: 'its mesh has 1 flat (zero-volume) tetrahedron that the repair pass could not remove', bodies: [14] },
  ], unmeshed_bodies: 13 }

const gates = (rules: MeshGates['rules'], failed = 0): MeshGates => ({ verdict: 'fail', failed_elements: failed, warned_elements: 0, rules })

test('a mesh from an automatic retry names the attempt and the path that produced it', () => {
  assert.deepEqual(containmentLine({ containment: retried }), { value: '2nd attempt', sub: 'meshed on one thread with the Delaunay algorithm' })
  assert.equal(pathLabel({ path: 'no_optimisation' }), 'meshed without optimisation of the volume mesh')
  assert.equal(pathLabel({ path: 'other_surface_algorithm' }), 'meshed with the MeshAdapt surface algorithm')
  assert.equal(pathLabel({ path: 'without_layers' }), 'meshed without inflation layers')
  // a path this build does not know is shown as written
  assert.equal(pathLabel({ path: 'some_new_path' }), 'some new path')
  assert.deepEqual(unmeshedLines({ containment: retried }), [])
  assert.equal(unmeshedCount({ containment: retried }), 0)
})

test('bodies left without a mesh are counted, named with their copies and given their reason', () => {
  assert.deepEqual(containmentLine({ containment: leftOut }), { value: '13 bodies without a mesh',
    sub: 'M5_bolt × 12, block · 3rd attempt: every body meshed on its own in a child process' })
  assert.deepEqual(unmeshedLines({ containment: leftOut }), [
    'M5_bolt (volume 2) and the 11 other bodies of its shape: the meshing engine crashed on it (signal 11)',
    'block (volume 14): its mesh has 1 flat (zero-volume) tetrahedron that the repair pass could not remove',
  ])
  assert.equal(unmeshedCount({ containment: leftOut }), 13)
  // one body left out by the repair pass of the first attempt: no attempt is named
  const one: MeshContainment = { attempts: 1, fallbacks: [], path: 'as_asked', unmeshed: [leftOut.unmeshed[1]], unmeshed_bodies: 1 }
  assert.deepEqual(containmentLine({ containment: one }), { value: '1 body without a mesh', sub: 'block · meshed as asked' })
  // more than three shapes: the rest is counted
  const many: MeshContainment = { ...leftOut, unmeshed: [1, 2, 3, 4, 5].map((tag) => ({ tag, name: `part ${tag}`, reason: 'r', bodies: [tag] })), unmeshed_bodies: 5 }
  assert.equal(containmentLine({ containment: many })?.sub, 'part 1, part 2, part 3 and 2 more · 3rd attempt: every body meshed on its own in a child process')
})

test('a body meshed again on its own is named, and nothing is counted as left out', () => {
  const again: MeshContainment = { attempts: 1, fallbacks: [], path: 'as_asked', isolated: null, unmeshed: [], unmeshed_bodies: 0,
    remeshed: [{ tag: 1404, name: 'DRV8323', reason: 'its mesh has 4 flat (zero-volume) tetrahedra that the repair pass could not remove' }] }
  assert.deepEqual(containmentLine({ containment: again }), { value: '1 body meshed again', sub: 'DRV8323 meshed again on its own' })
  assert.deepEqual(remeshedLines({ containment: again }), ['DRV8323 (volume 1404) meshed again on its own: its mesh has 4 flat (zero-volume) tetrahedra that the repair pass could not remove'])
  assert.equal(unmeshedCount({ containment: again }), 0)
  // after a retry the tile names the attempt first
  assert.deepEqual(containmentLine({ containment: { ...again, attempts: 2, path: 'deterministic' } }),
    { value: '2nd attempt', sub: 'meshed on one thread with the Delaunay algorithm · DRV8323 meshed again on its own' })
  assert.deepEqual(remeshedLines({ containment: retried }), [])
  assert.deepEqual(remeshedLines({}), [])
})

test('the verdict says the deck does not hold the whole assembly', () => {
  const row = { id: 'unmeshed_bodies', label: 'Body left without a mesh (the meshing engine failed on it)', level: 'fail' as const, count: 13, unit: 'bodies' as const }
  assert.equal(verdictText(gates([row])), '13 bodies were left without a mesh (the meshing engine failed on them): the deck does not hold the whole assembly')
  assert.equal(verdictText(gates([{ ...row, count: 1 }], 929)),
    `1 body was left without a mesh (the meshing engine failed on it) and ${(929).toLocaleString()} elements fail a gate: fix before solving`)
  // a verdict that fails on elements alone keeps its sentence
  assert.equal(unmeshedVerdictText(gates([], 4)), null)
  assert.equal(verdictText(gates([], 4)), '4 elements fail a gate: fix before solving')
  assert.equal(verdictText(gates([{ ...row, count: 0 }], 1)), '1 element fail a gate: fix before solving')
})

test('summaries without containment say nothing', () => {
  assert.equal(containmentLine({}), null)
  assert.equal(containmentLine({ containment: null }), null)
  assert.deepEqual(unmeshedLines({}), [])
  assert.equal(unmeshedCount({}), 0)
  // a first attempt that made the whole mesh is not reported even if the summary carries the object
  assert.equal(containmentLine({ containment: { attempts: 1, fallbacks: [], path: 'as_asked', unmeshed: [], unmeshed_bodies: 0 } }), null)
})

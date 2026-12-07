/** Wave B PR-B5: hex meshing in assemblies in the app (server). The mesh method of single bodies (settings.hex_methods),
 * what the statistics say about swept copies, ties and tetrahedra by choice, and that settings and summaries without
 * these entries (saved before PR-B5, or the in-browser engine) keep their old meaning. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { bodyHexLine, bodyMethodHint, bodyMethodOf, bodyMethods, meshHexLine, tetByChoice, withBodyMethod } from '../src/lib/hexMesh.ts'
import { meshStaleness } from '../src/lib/meshStatus.ts'
import { DEFAULT_SETTINGS, type EntityRef, type HexMethodChoice, type MeshBodyRow, type MeshHex, type MeshSettings } from '../src/lib/types.ts'

const WEB = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const ref = (tag: number): EntityRef => ({ dim: 3, tag })
const choice = (method: 'auto' | 'tet', tags: number[], over: Partial<HexMethodChoice> = {}): HexMethodChoice =>
  ({ id: `hxm_${method}`, name: '', enabled: true, method, bodies: tags.map(ref), ...over })
const hex = (over: Partial<MeshHex>): MeshHex => ({ method: 'auto', bodies: 3, swept_bodies: 2, tet_bodies: 1, hex_fraction: 0.5, ...over })

test('a body follows the mesh settings until a method is chosen for it; the later entry wins', () => {
  assert.equal(bodyMethodOf({}, 2), 'default', 'settings saved before PR-B5')
  assert.equal(bodyMethodOf({ hex_methods: [] }, 2), 'default')
  const s = { hex_methods: [choice('tet', [2, 3]), choice('auto', [3]), choice('tet', [4], { enabled: false })] }
  assert.equal(bodyMethodOf(s, 2), 'tet')
  assert.equal(bodyMethodOf(s, 3), 'auto')
  assert.equal(bodyMethodOf(s, 4), 'default', 'a disabled entry does not act')
  assert.deepEqual(bodyMethods(s), [[2, 'tet'], [3, 'auto']])
  assert.deepEqual(bodyMethods({}), [])
})

test('choosing a method keeps one entry per method and drops empty ones', () => {
  let list = withBodyMethod({}, 5, 'tet', ref(5))
  assert.deepEqual(list.map((h) => [h.id, h.method, h.bodies.map((e) => e.tag)]), [['hxm_tet', 'tet', [5]]])
  list = withBodyMethod({ hex_methods: list }, 2, 'tet', ref(2))
  assert.deepEqual(list.map((h) => h.bodies.map((e) => e.tag)), [[2, 5]], 'bodies in tag order, one entry')
  list = withBodyMethod({ hex_methods: list }, 5, 'auto', ref(5))
  assert.deepEqual(list.map((h) => [h.method, h.bodies.map((e) => e.tag)]), [['tet', [2]], ['auto', [5]]], 'a body has one method')
  list = withBodyMethod({ hex_methods: list }, 2, 'default', null)
  assert.deepEqual(list.map((h) => [h.method, h.bodies.map((e) => e.tag)]), [['auto', [5]]], 'back to the mesh settings: the empty entry is gone')
  assert.deepEqual(withBodyMethod({ hex_methods: list }, 5, 'default', null), [])
  // an entry that still names a body the last rebuild lost is kept (the mapping dialog shows it)
  const lost = [choice('tet', [7], { unresolved: [ref(9)], outdated: true })]
  assert.equal(withBodyMethod({ hex_methods: lost }, 7, 'default', null).length, 1)
})

test('the hint says what the choice does with the element shape of the job', () => {
  const tetJob = { element_type: 'tetrahedral' as const }, hexJob = { element_type: 'hexahedral' as const }
  assert.match(bodyMethodHint('default', tetJob), /Follows the mesh settings: tetrahedra/)
  assert.match(bodyMethodHint('default', hexJob), /swept hexahedra where the body can be swept/)
  assert.match(bodyMethodHint('tet', hexJob), /keeps tetrahedra while the other bodies are swept/)
  assert.match(bodyMethodHint('auto', tetJob), /joined by a tie/)
  assert.match(bodyMethodHint('tet', { element_type: 'hexahedral', hex_method: 'subdivision' }), /subdivision method/)
})

test('a changed method of a body makes the mesh out of date', () => {
  const base: MeshSettings = structuredClone(DEFAULT_SETTINGS)
  const mesh = { settings: base, geometry_hash: 'h' }
  assert.equal(meshStaleness(mesh, 'h', { ...base, hex_methods: [] }).outOfDate, false, 'no entry and an empty list are the same')
  const st = meshStaleness(mesh, 'h', { ...base, hex_methods: [choice('tet', [2])] })
  assert.equal(st.outOfDate, true)
  assert.ok(st.reasons.some((r) => r === 'The mesh method of single bodies changed'), st.reasons.join('; '))
  assert.equal(meshStaleness(mesh, 'h', { ...base, hex_methods: [choice('tet', [2], { enabled: false })] }).outOfDate, false, 'a disabled entry changes nothing')
})

test('the statistics count ties and tell chosen tetrahedra from a fallback', () => {
  assert.deepEqual(meshHexLine({ hex: hex({ ties: 2 }) }), { value: '2 of 3 bodies swept', sub: '50% hexahedra · 1 with tetrahedra · 2 ties to neighbours' })
  assert.deepEqual(meshHexLine({ hex: hex({ ties: 1, chosen_tet_bodies: 1 }) }), { value: '2 of 3 bodies swept', sub: '50% hexahedra · 1 with tetrahedra as chosen · 1 tie to neighbours' })
  assert.equal(meshHexLine({ hex: hex({}) })!.sub, '50% hexahedra · 1 with tetrahedra', 'summaries made before PR-B5')
  const copy: MeshBodyRow = { tag: 15, name: 'Block (2)', elements: 5, method: 'sweep', mesh_of: 14, source_rung: 'mapped', layers: 5, scaled_jacobian: { min: 1, median: 1 } }
  assert.equal(bodyHexLine(copy), 'swept (copy) · mapped · 5 layers · scaled Jacobian min 1.00, median 1.00')
  const chosen: MeshBodyRow = { tag: 2, name: 'Pin', elements: 90, method: 'tet', reason: { code: 'chosen', text: 'Tetrahedra were chosen for this body.' }, method_chosen: 'tet' }
  assert.equal(bodyHexLine(chosen), 'tetrahedra (chosen for this body)')
  assert.equal(tetByChoice(chosen), true)
  assert.equal(tetByChoice({ method: 'tet', reason: { code: 'not_asked', text: '' } }), true)
  assert.equal(tetByChoice({ method: 'tet', reason: { code: 'wall_imprint', text: '' } }), false, 'a fallback keeps its warning colour')
  assert.equal(tetByChoice(copy), false)
})

test('the body panel offers the method on the server only, and the frozen engine does not know it', () => {
  const inspector = readFileSync(resolve(WEB, 'src/components/workspace/Inspector.tsx'), 'utf8')
  assert.match(inspector, /\{!isLocal && <BodyMeshMethod tag=\{tag\} \/>\}/)
  assert.match(inspector, /data-testid="body-mesh-method"/)
  for (const file of ['src/engine/mesh.ts', 'src/local/browserMesh.ts', 'src/local/localApi.ts']) {
    assert.ok(!readFileSync(resolve(WEB, file), 'utf8').includes('hex_methods'), `${file} is frozen`)
  }
})

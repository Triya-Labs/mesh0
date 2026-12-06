/** Wave A PR-A3: instanced meshing in the app (server). What the inspector says about the mesh of a repeated part,
 * "make unique", the line of a finished mesh, and when a mesh is out of date because of it. Settings and meshes saved
 * before PR-A3 (no `instancing`) must read as the default and never as a change. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { instanceGroups, instancingOf, isUnique, meshInstancingLine, meshSharing, withUnique } from '../src/lib/instances.ts'
import { meshStaleness } from '../src/lib/meshStatus.ts'
import { DEFAULT_SETTINGS, type BodyInfo, type MeshSettings } from '../src/lib/types.ts'

const body = (tag: number, name: string, prototype: number): BodyInfo =>
  ({ tag, name, volume: 1, area: 6, bbox: [tag, 0, 0, tag + 1, 1, 1], centroid: [tag + 0.5, 0.5, 0.5], face_tags: [], edge_tags: [], prototype, instance: tag === prototype ? 'prototype' : 'file' })
const bodies = [body(1, 'Plate', 1), body(2, 'M5_bolt', 2), body(3, 'M5_bolt (2)', 2), body(4, 'M5_bolt (3)', 2)]
const topology = { bodies, instancing: { enabled: true, bodies: 4, prototypes: 2, repeated_prototypes: 1, instanced_bodies: 3, families: [{ prototype: 2, name: 'M5_bolt', count: 3 }] } }
const bolts = instanceGroups(topology).get(2)!
const settings = (): MeshSettings => structuredClone(DEFAULT_SETTINGS)

test('settings without instancing are the default: shared, nothing unique', () => {
  const s = settings()
  assert.equal(s.instancing, undefined)
  assert.deepEqual(instancingOf(s), { mode: 'auto', unique: [] })
  assert.equal(isUnique(s, 3), false)
  const m = meshSharing(s, bolts, 3)
  assert.equal(m.shared, true)
  assert.equal(m.text, 'shared by 3 bodies')
  assert.match(m.hint, /applies to all/)
})

test('make unique takes one body out of the sharing and back', () => {
  const s = settings()
  s.instancing = withUnique(s, 3, { dim: 3, tag: 3 })
  assert.deepEqual(s.instancing, { mode: 'auto', unique: [{ dim: 3, tag: 3 }] })
  assert.equal(isUnique(s, 3), true)
  assert.deepEqual([meshSharing(s, bolts, 3).shared, meshSharing(s, bolts, 3).text], [false, 'own mesh (made unique)'])
  assert.equal(meshSharing(s, bolts, 2).text, 'shared by 2 bodies')
  // made unique twice is still once; the last two left: nothing is shared any more
  s.instancing = withUnique(s, 3, { dim: 3, tag: 3 })
  assert.equal(s.instancing.unique.length, 1)
  s.instancing = withUnique(s, 4, { dim: 3, tag: 4 })
  assert.deepEqual(s.instancing.unique.map((e) => e.tag), [3, 4])
  assert.deepEqual([meshSharing(s, bolts, 2).shared, meshSharing(s, bolts, 2).text], [false, 'own mesh (the others are unique)'])
  s.instancing = withUnique(withUniqueSettings(s, 4), 3, null)
  assert.deepEqual(s.instancing.unique, [])
  assert.equal(meshSharing(s, bolts, 3).shared, true)
})
const withUniqueSettings = (s: MeshSettings, tag: number): MeshSettings => ({ ...s, instancing: withUnique(s, tag, null) })

test('switched off: every body has its own mesh', () => {
  const s = settings()
  s.instancing = { mode: 'off', unique: [] }
  assert.deepEqual([meshSharing(s, bolts, 2).shared, meshSharing(s, bolts, 2).text], [false, 'own mesh (instanced meshing is off)'])
})

test('the line of a finished mesh counts meshed bodies, copies and bodies meshed on their own', () => {
  const fmt = (n: number) => n.toLocaleString('en-US')
  assert.equal(meshInstancingLine({}), null)
  assert.equal(meshInstancingLine({ instancing: null }), null)
  assert.equal(meshInstancingLine({ instancing: { enabled: false, reason: 'instanced meshing is off in the settings' } }), null)
  assert.deepEqual(meshInstancingLine({ instancing: { enabled: true, bodies: 1607, meshed_bodies: 313, copied_bodies: 1294, detached: [] } }, fmt),
    { value: '313 of 1,607 bodies meshed', sub: '1,294 carry a copy' })
  assert.deepEqual(meshInstancingLine({ instancing: { enabled: true, bodies: 19, meshed_bodies: 6, copied_bodies: 13, detached: [{ body: 3, reason: 'made unique' }] } }, fmt),
    { value: '6 of 19 bodies meshed', sub: '13 carry a copy · 1 on their own' })
})

test('a mesh is out of date when a body is made unique or instancing is switched; old meshes are not', () => {
  const s = settings()
  const made = { settings: structuredClone(s), geometry_hash: 'h1' }      // a mesh made before PR-A3: no instancing entry
  assert.equal(meshStaleness(made, 'h1', s).outOfDate, false)
  // the server now returns the default entry with the settings: still no change
  const now = { ...s, instancing: { mode: 'auto' as const, unique: [], outdated: false, unresolved: [] } }
  assert.equal(meshStaleness(made, 'h1', now).outOfDate, false)
  const unique = { ...s, instancing: withUnique(s, 3, { dim: 3, tag: 3, fingerprint: null }) }
  const r = meshStaleness(made, 'h1', unique)
  assert.equal(r.outOfDate, true)
  assert.deepEqual(r.reasons, ['Instanced meshing changed (bodies made unique, or switched on / off)'])
  assert.equal(meshStaleness({ settings: structuredClone(unique), geometry_hash: 'h1' }, 'h1', unique).outOfDate, false)
  assert.equal(meshStaleness(made, 'h1', { ...s, instancing: { mode: 'off', unique: [] } }).settingsChanged, true)
})

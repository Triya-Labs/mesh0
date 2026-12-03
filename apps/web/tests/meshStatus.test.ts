/** The "mesh out of date" rule: geometry hash change, settings change, display-only edits ignored. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { lastFailedMeshJob, meshStaleness } from '../src/lib/meshStatus.ts'
import { DEFAULT_SETTINGS, type Job, type MeshSettings } from '../src/lib/types.ts'

function settings(): MeshSettings {
  const s = structuredClone(DEFAULT_SETTINGS)
  s.sizing_controls = [{ id: 'siz_1', name: 'Face sizing 1', enabled: true, kind: 'face', entities: [{ dim: 2, tag: 4 }], element_size: 2, growth_rate: 1.2, influence_distance: null, num_divisions: null }]
  s.named_selections = [{ id: 'sel_1', name: 'FIXED', entities: [{ dim: 2, tag: 7 }], color: null }]
  return s
}
const mesh = (s: MeshSettings, hash: string | null = 'h1') => ({ settings: structuredClone(s), geometry_hash: hash })

test('unchanged geometry and settings: up to date', () => {
  const s = settings()
  const r = meshStaleness(mesh(s), 'h1', s)
  assert.equal(r.outOfDate, false)
  assert.deepEqual(r.reasons, [])
})

test('geometry hash change marks the mesh out of date', () => {
  const s = settings()
  const r = meshStaleness(mesh(s), 'h2', s)
  assert.equal(r.outOfDate, true)
  assert.equal(r.geometryChanged, true)
  assert.equal(r.settingsChanged, false)
  assert.match(r.reasons[0], /Geometry changed/)
})

test('settings changes mark the mesh out of date, with the area named', () => {
  const s = settings()
  const m = mesh(s)
  const g = structuredClone(s); g.global_settings.element_order = 1
  assert.deepEqual(meshStaleness(m, 'h1', g).reasons, ['Global mesh settings changed'])
  const z = structuredClone(s); z.sizing_controls[0].element_size = 1
  assert.deepEqual(meshStaleness(m, 'h1', z).reasons, ['Sizing controls changed'])
  const e = structuredClone(s); e.sizing_controls[0].entities.push({ dim: 2, tag: 5 })
  assert.deepEqual(meshStaleness(m, 'h1', e).reasons, ['Sizing controls changed'])
  const n = structuredClone(s); n.named_selections[0].name = 'SUPPORT'
  assert.deepEqual(meshStaleness(m, 'h1', n).reasons, ['Named selections changed'])
  const both = structuredClone(g); both.sizing_controls = []
  const r = meshStaleness(m, 'h2', both)
  assert.equal(r.geometryChanged && r.settingsChanged, true)
  assert.equal(r.reasons.length, 3)
})

test('display-only edits do not mark the mesh out of date', () => {
  const s = settings()
  const m = mesh(s)
  const d = structuredClone(s)
  d.sizing_controls[0].name = 'Renamed control'
  d.sizing_controls[0].id = 'siz_other'
  d.sizing_controls[0].entities[0].fingerprint = { type: 'Plane', centroid: [0, 0, 0], size: 1, bbox: [0, 0, 0, 1, 1, 1] }
  d.named_selections[0].color = '#ff0000'
  d.global_settings.threads = 16
  // a disabled control takes no part in meshing
  d.sizing_controls.push({ ...d.sizing_controls[0], id: 'siz_2', enabled: false, element_size: 0.1 })
  // same content saved in a different key order
  d.global_settings = Object.fromEntries(Object.entries(d.global_settings).reverse()) as MeshSettings['global_settings']
  // healing is covered by the geometry hash
  d.healing = { ...d.healing, tolerance: 1e-6 }
  assert.deepEqual(meshStaleness(m, 'h1', d).reasons, [])
})

test('a mesh without a geometry hash compares healing in the settings instead', () => {
  const s = settings()
  const d = structuredClone(s); d.healing = { ...d.healing, tolerance: 1e-6 }
  assert.deepEqual(meshStaleness(mesh(s, null), 'h1', d).reasons, ['Healing or geometry operations changed'])
  assert.equal(meshStaleness(mesh(s, null), 'h1', s).outOfDate, false)
})

test('a global field added after the mesh was made is not a change', () => {
  const s = settings()
  const m = mesh(s)
  const newer = structuredClone(s) as MeshSettings & { global_settings: Record<string, unknown> }
  newer.global_settings.some_future_option = 'x'
  assert.equal(meshStaleness(m, 'h1', newer).outOfDate, false)
})

test('the last mesh job is reported only when it failed', () => {
  const job = (id: string, status: Job['status'], at: string, kind: Job['kind'] = 'mesh') => ({ id, kind, status, created_at: at }) as Job
  assert.equal(lastFailedMeshJob({}), null)
  assert.equal(lastFailedMeshJob({ a: job('a', 'failed', '2026-01-01'), b: job('b', 'succeeded', '2026-01-02') }), null)
  assert.equal(lastFailedMeshJob({ a: job('a', 'succeeded', '2026-01-01'), b: job('b', 'failed', '2026-01-02'), c: job('c', 'failed', '2026-01-03', 'estimate') })?.id, 'b')
})

/** PR-07 (F-30): the browser never runs HXT, whose wasm trap kills the tab; it meshes with Delaunay on one thread. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { BROWSER_DELAUNAY_WARNING, browserMeshSettings } from '../src/local/browserMesh.ts'
import { DEFAULT_SETTINGS } from '../src/lib/types.ts'
import type { MeshSettings } from '../src/lib/types.ts'

function withGlobal(g: Partial<MeshSettings['global_settings']>): MeshSettings {
  return { ...DEFAULT_SETTINGS, global_settings: { ...DEFAULT_SETTINGS.global_settings, ...g } }
}

test('HXT (the default) becomes Delaunay on one thread, with a warning', () => {
  assert.equal(DEFAULT_SETTINGS.global_settings.algorithm_3d, 'hxt')
  for (const element_type of ['tetrahedral', 'hexahedral', 'surface_tri'] as const) {
    const input = withGlobal({ algorithm_3d: 'hxt', threads: 8, element_type })
    const { settings, warnings } = browserMeshSettings(input)
    assert.equal(settings.global_settings.algorithm_3d, 'delaunay')
    assert.equal(settings.global_settings.threads, 1)
    assert.equal(settings.global_settings.element_type, element_type)
    assert.deepEqual(warnings, [BROWSER_DELAUNAY_WARNING])
    assert.equal(input.global_settings.algorithm_3d, 'hxt', 'the user\'s saved settings are not mutated')
    assert.equal(input.global_settings.threads, 8)
  }
})

test('Delaunay and Frontal pass through unchanged, without a warning', () => {
  for (const algorithm_3d of ['delaunay', 'frontal'] as const) {
    const { settings, warnings } = browserMeshSettings(withGlobal({ algorithm_3d, threads: 4 }))
    assert.equal(settings.global_settings.algorithm_3d, algorithm_3d)
    assert.equal(settings.global_settings.threads, 1)
    assert.deepEqual(warnings, [])
  }
})

test('everything else in the settings is kept', () => {
  const input = withGlobal({ algorithm_3d: 'hxt', element_order: 2 })
  const { settings } = browserMeshSettings(input)
  assert.deepEqual({ ...settings.global_settings, algorithm_3d: 'hxt', threads: input.global_settings.threads }, input.global_settings)
  const { global_settings: _a, ...rest } = settings
  const { global_settings: _b, ...restIn } = input
  assert.deepEqual(rest, restIn)
})

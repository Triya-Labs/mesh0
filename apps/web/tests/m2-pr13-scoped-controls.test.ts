/** PR-13 (F-23): the engine resolves sizing and inflation controls scoped by a named selection, so an API client that
 * sends a stale `entities` list gets the set's current entities (twin: services/mesher/tests/test_m2_pr13_scoped_controls.py). */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { resolveScopedControls } from '../src/engine/scopedControls.ts'
import { resolveScopedControls as fromLib } from '../src/lib/scopedControls.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import type { MeshSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, newGmsh, python, quiet, sample } from './helpers.ts'

const SET = { id: 'sel1', name: 'Holes', color: null, entities: [{ dim: 2, tag: 4 }, { dim: 2, tag: 7 }, { dim: 1, tag: 3 }, { dim: 3, tag: 1 }] }

/** Cases in the shape both engines read; each is resolved by TS and by Python. */
const CASES: MeshSettingsInput[] = [
  {
    named_selections: [SET],
    sizing_controls: [
      { id: 's1', kind: 'face', entities: [{ dim: 2, tag: 99 }], named_selection: 'sel1' },
      { id: 's2', kind: 'edge', named_selection: 'sel1' },
      { id: 's3', kind: 'body', named_selection: 'sel1' },
      { id: 's4', kind: 'vertex', entities: [{ dim: 0, tag: 5 }], named_selection: 'sel1' },
      { id: 's5', kind: 'face', entities: [{ dim: 2, tag: 5 }] },
    ],
    inflation_controls: [{ id: 'i1', named_selection: 'sel1' }, { id: 'i2', scope: 'body', named_selection: 'sel1' }],
  },
  { sizing_controls: [{ id: 's1', kind: 'face', entities: [{ dim: 2, tag: 8 }], named_selection: 'gone' }], inflation_controls: [{ id: 'i1', entities: [{ dim: 2, tag: 2 }], named_selection: 'gone' }] },
  { named_selections: [SET], sizing_controls: [{ id: 's1', kind: 'face', entities: [{ dim: 2, tag: 8 }] }] },
] as MeshSettingsInput[]

const summary = (s: MeshSettings) => ({
  sizing: s.sizing_controls.map((c) => ({ id: c.id, entities: c.entities.map((e) => [e.dim, e.tag]), named_selection: c.named_selection ?? null })),
  inflation: s.inflation_controls.map((c) => ({ id: c.id, entities: c.entities.map((e) => [e.dim, e.tag]), named_selection: c.named_selection ?? null })),
})

test('lib/ re-exports the engine resolver', () => {
  assert.equal(fromLib, resolveScopedControls)
})

test('Python and TypeScript resolve scoped controls identically', { skip: PYTHON_SKIP }, () => {
  const ours = CASES.map((c) => summary(resolveScopedControls(withDefaults(c) as MeshSettings)))
  const theirs = python(`
import json, sys
from mesh0_mesher.models import MeshSettings
from mesh0_mesher.worker.scoped_controls import resolve_scoped_controls
out = []
for c in json.load(sys.stdin):
    r = resolve_scoped_controls(MeshSettings.model_validate(c))
    f = lambda cs: [{"id": x.id, "entities": [[e.dim, e.tag] for e in x.entities], "named_selection": x.named_selection} for x in cs]
    out.append({"sizing": f(r.sizing_controls), "inflation": f(r.inflation_controls)})
print(json.dumps(out))`, CASES)
  assert.deepEqual(ours, theirs)
  assert.deepEqual(ours[0].sizing.map((c) => c.entities), [[[2, 4], [2, 7]], [[1, 3]], [[3, 1]], [], [[2, 5]]])
  assert.deepEqual(ours[1].sizing[0], { id: 's1', entities: [[2, 8]], named_selection: null })
})

const settings = (control: Record<string, unknown>): MeshSettings => {
  const s = withDefaults({
    global_settings: { fineness: 0.3, algorithm_3d: 'delaunay' },
    named_selections: [{ id: 'ns_holes', name: 'HOLES', entities: [{ dim: 2, tag: 3 }] }],
    sizing_controls: [{ kind: 'face', element_size: 0.5, ...control }],
  } as MeshSettingsInput) as MeshSettings
  s.global_settings.threads = 1
  return s
}

async function job(mode: 'mesh' | 'estimate', s: MeshSettings): Promise<MeshOutput> {
  const { gmsh } = await newGmsh()
  return runMesh(gmsh, { filename: 'bracket.step', source: sample('bracket.step'), settings: s, mode, bodyNames: { 1: 'Main' }, meshName: 't' }, quiet)
}

test('a mesh job resolves a stale scoped control without the UI', async () => {
  const direct = await job('mesh', settings({ entities: [{ dim: 2, tag: 2 }], named_selection: 'ns_holes' }))
  const resolved = await job('mesh', settings({ entities: [{ dim: 2, tag: 3 }] }))
  const stale = await job('mesh', settings({ entities: [{ dim: 2, tag: 2 }] }))
  assert.ok(direct.mode === 'mesh' && resolved.mode === 'mesh' && stale.mode === 'mesh')
  assert.equal(direct.summary.num_elements, resolved.summary.num_elements)
  assert.equal(direct.summary.num_nodes, resolved.summary.num_nodes)
  assert.notEqual(stale.summary.num_elements, resolved.summary.num_elements, 'faces 2 and 3 must refine differently')
})

test('an estimate job resolves a stale scoped control', async () => {
  const direct = await job('estimate', settings({ entities: [{ dim: 2, tag: 2 }], named_selection: 'ns_holes' }))
  const resolved = await job('estimate', settings({ entities: [{ dim: 2, tag: 3 }] }))
  assert.ok(direct.mode === 'estimate' && resolved.mode === 'estimate')
  assert.deepEqual(direct.estimate, resolved.estimate)
})

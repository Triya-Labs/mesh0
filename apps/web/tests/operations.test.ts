/** Geometry operations (split by plane) in the TypeScript engine, against worker/operations.py. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { runMesh } from '../src/engine/mesh.ts'
import { fingerprintOf, geometryHash, remapSettings, withFingerprints } from '../src/engine/remap.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { GeometryTopology, SplitOperation } from '../src/lib/types.ts'
import { PYTHON_SKIP, SAMPLES, diff, newGmsh, python, quiet, runPythonWorker, sample } from './helpers.ts'

async function topology(name: string, operations: SplitOperation[] = []): Promise<GeometryTopology> {
  const { gmsh } = await newGmsh()
  return runGeometry(gmsh, { filename: `${name}.step`, source: sample(`${name}.step`), healing: withDefaults().healing, operations }, quiet).topology
}

function splitOp(topo: GeometryTopology, point: number[], normal: number[], keep: SplitOperation['keep'] = 'both'): SplitOperation {
  const b = topo.bodies[0]
  return { id: 'op_split1', name: 'Split', kind: 'split', enabled: true, body: { dim: 3, tag: b.tag, fingerprint: fingerprintOf(topo, 3, b.tag) }, point, normal, keep }
}

const mid = (bb: number[]) => [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]

test('split the bracket at its mid-plane: the halves add up to the original volume', async () => {
  const before = await topology('bracket')
  const v0 = before.stats.volume as number
  const after = await topology('bracket', [splitOp(before, mid(before.bbox), [1, 0, 0])])
  assert.equal(after.stats.bodies, 2)
  assert.ok(Math.abs(after.bodies.reduce((a, b) => a + b.volume, 0) - v0) <= 1e-6 * v0)
  assert.equal(after.operations![0].status, 'applied')
  assert.ok(after.faces.some((f) => f.body_tags.length === 2), 'the halves share the cut face')
  assert.ok(after.faces.every((f) => f.body_tags.length > 0), 'no stray plane faces')
  const neg = await topology('bracket', [splitOp(before, mid(before.bbox), [1, 1, 0.3], 'negative')])
  const pos = await topology('bracket', [splitOp(before, mid(before.bbox), [1, 1, 0.3], 'positive')])
  assert.equal(neg.stats.bodies, 1)
  assert.ok(Math.abs((neg.stats.volume as number) + (pos.stats.volume as number) - v0) <= 1e-6 * v0)
})

test('a plane that misses and a body that is gone are reported', async () => {
  const before = await topology('bracket')
  const miss = await topology('bracket', [splitOp(before, [500, 0, 0], [1, 0, 0])])
  assert.equal(miss.operations![0].status, 'missed')
  const op = splitOp(before, [60, 35, 5], [1, 0, 0])
  op.body.fingerprint!.size *= 2
  const lost = await topology('bracket', [op])
  assert.equal(lost.operations![0].status, 'unmatched')
  assert.equal(lost.stats.bodies, 1)
})

test('split topology identical to the Python worker', { skip: PYTHON_SKIP }, async () => {
  const before = await topology('bracket')
  for (const op of [splitOp(before, mid(before.bbox), [1, 0, 0]), splitOp(before, mid(before.bbox), [1, 1, 0.3], 'positive')]) {
    const ours = await topology('bracket', [op])
    const py = runPythonWorker('geometry_worker', { source_path: join(SAMPLES, 'bracket.step'), filename: 'bracket.step', healing: {}, operations: [op] })
    const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
    assert.equal(diff(ours, theirs, 1e-7), null)
  }
})

test('the mesh job replays the split and the remap reports the controls it touched', async () => {
  const before = await topology('bracket')
  const op = splitOp(before, [60, 35, 5], [1, 0, 0])
  const after = await topology('bracket', [op])
  const hole = before.faces.find((f) => f.type === 'Cylinder' && Math.abs(f.centroid![0] - 105) < 0.5 && Math.abs(f.centroid![1] - 55) < 0.5)!.tag
  const s = withFingerprints(withDefaults({
    named_selections: [{ id: 'sel_hole', name: 'Hole', entities: [{ dim: 2, tag: hole }] }, { id: 'sel_body', name: 'Body', entities: [{ dim: 3, tag: before.bodies[0].tag }] }],
    operations: [op],
  }), before)
  const { settings, report } = remapSettings(s, before, after)
  assert.ok(!settings.named_selections[0].outdated, 'the hole is away from the cut and re-attaches')
  assert.ok(settings.named_selections[1].outdated, 'the split body no longer exists as it was')
  assert.ok(!settings.operations![0].outdated)
  assert.equal(report.items.filter((i) => i.owner_kind === 'operation').length, 0) // applied with the same tag: kept
  if (!PYTHON_SKIP) {
    const theirs = python(`
import json, sys
from mesh0_mesher.remap import remap_settings
d = json.load(sys.stdin)
s, r = remap_settings(d["settings"], d["old"], d["new"])
print(json.dumps({"settings": s, "report": r}))`, { settings: s, old: before, new: after })
    assert.equal(diff({ settings, report }, theirs, 1e-12), null)
  }
  const { gmsh } = await newGmsh()
  const r = runMesh(gmsh, { filename: 'bracket.step', source: sample('bracket.step'), settings: withDefaults({ global_settings: { fineness: 0.1, element_order: 1 }, operations: [op] }),
    mode: 'mesh', bodyNames: {}, meshName: 't' }, quiet)
  assert.ok(r.mode === 'mesh')
  assert.equal(r.summary.per_body.length, 2)
})

test('geometry hash with operations matches the service', { skip: PYTHON_SKIP }, async () => {
  const before = await topology('bracket')
  const ops = [splitOp(before, [60, 35, 5], [1, 0, 0.5], 'negative')]
  const healing = withDefaults().healing
  const theirs = python(`
import json, sys
from mesh0_mesher.remap import geometry_hash
from tests.test_pipeline import SAMPLES
d = json.load(sys.stdin)
print(json.dumps(geometry_hash((SAMPLES / "bracket.step").read_bytes(), d["healing"], d["ops"])))`, { healing, ops })
  assert.equal(await geometryHash(sample('bracket.step'), healing, ops), theirs)
  assert.notEqual(await geometryHash(sample('bracket.step'), healing, ops), await geometryHash(sample('bracket.step'), healing))
})

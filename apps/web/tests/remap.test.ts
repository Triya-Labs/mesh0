/** Mesh controls stay attached when the geometry is re-healed or replaced: the TypeScript matcher against remap.py. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { fingerprintOf, geometryHash, remapSettings, withFingerprints } from '../src/engine/remap.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { GeometryTopology, HealingSettings, MeshSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, diff, newGmsh, python, quiet, sample } from './helpers.ts'

async function topology(name: string, healing: Partial<HealingSettings> = {}): Promise<GeometryTopology> {
  const { gmsh } = await newGmsh()
  return runGeometry(gmsh, { filename: `${name}.step`, source: sample(`${name}.step`), healing: { ...withDefaults().healing, ...healing } }, quiet).topology
}

/** A control on every face, edge, vertex and body of the part, plus a body rename. */
function allRefs(topo: GeometryTopology): MeshSettings {
  const s = withDefaults({
    sizing_controls: [
      { id: 'siz_faces', name: 'Faces', kind: 'face', entities: topo.faces.map((f) => ({ dim: 2 as const, tag: f.tag })), element_size: 2 },
      { id: 'siz_edges', name: 'Edges', kind: 'edge', entities: topo.edges.map((e) => ({ dim: 1 as const, tag: e.tag })), element_size: 2 },
      { id: 'siz_body', name: 'Body', kind: 'body', entities: topo.bodies.map((b) => ({ dim: 3 as const, tag: b.tag })), element_size: 4 },
    ],
    named_selections: [{ id: 'sel_vertices', name: 'Vertices', entities: topo.vertices.map((v) => ({ dim: 0 as const, tag: v.tag })) }],
    virtual_topology: [{ id: 'vt_1', name: 'Virtual face', dim: 2, tags: topo.faces.slice(0, 2).map((f) => f.tag) }],
    bodies: topo.bodies.map((b) => b.tag),
  })
  s.body_names = [{ entity: { dim: 3, tag: topo.bodies[0].tag }, name: 'Renamed' }]
  return withFingerprints(s, topo)
}

const PY_REMAP = `
import json, sys
from mesh0_mesher.remap import remap_settings
d = json.load(sys.stdin)
s, r = remap_settings(d["settings"], d["old"], d["new"])
print(json.dumps({"settings": s, "report": r}))
`

const cylinderNear = (t: GeometryTopology, x: number, y: number) =>
  t.faces.filter((f) => f.type === 'Cylinder' && Math.abs(f.centroid![0] - x) < 0.5 && Math.abs(f.centroid![1] - y) < 0.5).map((f) => f.tag)

test('re-healing the flange with other settings keeps every control', async () => {
  const before = await topology('flange')
  const after = await topology('flange', { fix_small_edges: false, fix_small_faces: false, remove_duplicates: false, tolerance: 1e-6 })
  const s = allRefs(before)
  const { settings, report } = remapSettings(s, before, after)
  assert.equal(report.counts.unmatched + report.counts.ambiguous, 0, JSON.stringify(report.items.slice(0, 5)))
  for (const c of [...settings.sizing_controls, ...settings.named_selections]) assert.ok(!c.outdated && !c.unresolved?.length)
  const count = (x: MeshSettings) => [...x.sizing_controls, ...x.named_selections].reduce((a, c) => a + c.entities.length, 0)
  assert.equal(count(settings), count(s))
  for (const c of settings.sizing_controls) for (const r of c.entities) assert.deepEqual(r.fingerprint, fingerprintOf(after, r.dim, r.tag))
})

test('replacing the bracket with a moved-hole variant reports the hole as unmatched', async () => {
  const before = await topology('bracket')
  const after = await topology('bracket_moved_hole')
  const [moved] = cylinderNear(before, 15, 15)
  const [still] = cylinderNear(before, 105, 55)
  const s = withFingerprints(withDefaults({ named_selections: [
    { id: 'sel_moved', name: 'Moved bolt hole', entities: [{ dim: 2, tag: moved }] },
    { id: 'sel_still', name: 'Fixed bolt hole', entities: [{ dim: 2, tag: still }] },
  ] }), before)
  const { settings, report } = remapSettings(s, before, after)
  const [m, k] = settings.named_selections
  assert.ok(m.outdated && m.entities.length === 0 && m.unresolved![0].tag === moved)
  assert.ok(!k.outdated && k.entities[0].tag === cylinderNear(after, 105, 55)[0])
  assert.deepEqual(report.items.filter((i) => i.status === 'unmatched').map((i) => i.owner_id), ['sel_moved'])
  // and back: the lost reference is found again
  const back = remapSettings(settings, after, before)
  assert.ok(!back.settings.named_selections[0].outdated && back.settings.named_selections[0].entities[0].tag === moved)
})

for (const [label, a, b, ha, hb] of [
  ['bracket -> moved-hole bracket', 'bracket', 'bracket_moved_hole', {}, {}],
  ['housing conformal -> not conformal', 'housing', 'housing', {}, { conformal_assembly: false }],
  ['flange mm -> m', 'flange', 'flange', {}, { target_unit: 'm' }],
] as const) {
  test(`${label}: identical to remap.py`, { skip: PYTHON_SKIP }, async () => {
    const before = await topology(a, ha)
    const after = await topology(b, hb)
    const s = allRefs(before)
    const ours = remapSettings(s, before, after)
    const theirs = python(PY_REMAP, { settings: s, old: before, new: after }) as typeof ours
    assert.equal(diff(ours, theirs, 1e-12), null)
    assert.ok(ours.report.counts.kept > 0)
    if (ha !== hb && 'target_unit' in hb) assert.equal(ours.report.counts.unmatched + ours.report.counts.remapped, 0)
  })
}

test('ambiguous, remapped and legacy references', () => {
  const topo = { diagonal: 100, bodies: [], edges: [], vertices: [], faces: [
    { tag: 1, type: 'Plane', area: 10, body_tags: [], edge_tags: [], bbox: [0, 0, 0, 1, 1, 0], centroid: [0.5, 0.5, 0] },
    { tag: 2, type: 'Plane', area: 10, body_tags: [], edge_tags: [], bbox: [0, 0, 0, 1, 1, 0], centroid: [0.5, 0.5, 0.01] },
    { tag: 3, type: 'Cylinder', area: 5, body_tags: [], edge_tags: [], bbox: [9, 9, 0, 11, 11, 4], centroid: [10, 10, 2] },
  ] }
  const s = withDefaults({ named_selections: [{ id: 'sel_a', name: 'A', entities: [
    { dim: 2, tag: 7, fingerprint: { type: 'Plane', centroid: [0.5, 0.5, 0.005], size: 10, bbox: [0, 0, 0, 1, 1, 0] } },
    { dim: 2, tag: 2 }, { dim: 2, tag: 9 },
    { dim: 2, tag: 1, fingerprint: { type: 'Cylinder', centroid: [10.05, 10, 2], size: 5.04, bbox: [9, 9, 0, 11, 11, 4] } },
  ] }] })
  const { settings, report } = remapSettings(s, null, topo)
  const sel = settings.named_selections[0]
  assert.deepEqual(sel.entities.map((r) => r.tag), [2, 3])
  assert.deepEqual(sel.unresolved!.map((r) => r.tag).sort(), [7, 9])
  assert.deepEqual(report.counts, { kept: 1, remapped: 1, unmatched: 1, ambiguous: 1 })
  assert.deepEqual(report.items.find((i) => i.status === 'ambiguous')!.candidates, [1, 2])
  if (!PYTHON_SKIP) assert.equal(diff({ settings, report }, python(PY_REMAP, { settings: s, old: null, new: topo }), 1e-12), null)
})

test('geometry hash matches the service', { skip: PYTHON_SKIP }, async () => {
  const src = sample('bracket.step')
  for (const healing of [withDefaults().healing, { ...withDefaults().healing, tolerance: 1e-6, fix_small_edges: false }]) {
    const theirs = python(`
import json, sys
from mesh0_mesher.remap import geometry_hash
from tests.test_pipeline import SAMPLES
d = json.load(sys.stdin)
print(json.dumps(geometry_hash((SAMPLES / "bracket.step").read_bytes(), d)))`, healing)
    assert.equal(await geometryHash(src, healing), theirs)
  }
  assert.notEqual(await geometryHash(src, withDefaults().healing), await geometryHash(src, { ...withDefaults().healing, tolerance: 1e-7 }))
})

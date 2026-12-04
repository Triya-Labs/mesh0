/** PR-02 (F-13, F-14 area, F-10) in the TypeScript engine, against worker/groups.py and geometry_worker.py: ties
 * between coplanar faces (C04), contact area of unfragmented contacts (C01 conformal off), line contacts (F02). */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { fingerprintOf } from '../src/engine/remap.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { BodyGroup, GeometryTopology, HealingSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, ROOT, diff, newGmsh, quiet, runPythonWorker } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const CORPUS = join(ROOT, 'tests/corpus')
const C04 = join(CORPUS, 'C/C04_groups_tie_3body.step')
const C01 = join(CORPUS, 'C/C01_stack_touching.step')
const F02 = join(CORPUS, 'F/F02_edge_contact_nonmanifold.step')
const bytes = (p: string) => new Uint8Array(readFileSync(p))
const nameOf = (p: string) => p.split('/').pop()!

async function topology(path: string, healing: Partial<HealingSettings> = {}): Promise<GeometryTopology> {
  const { gmsh } = await newGmsh()
  return runGeometry(gmsh, { filename: nameOf(path), source: bytes(path), healing: withDefaults({ healing }).healing }, quiet).topology
}

/** C04: the base (largest body) in one group, both blocks in another. */
function baseVsBlocks(topo: GeometryTopology): BodyGroup[] {
  const base = [...topo.bodies].sort((a, b) => b.volume - a.volume)[0].tag
  const ref = (t: number) => ({ dim: 3 as const, tag: t, fingerprint: fingerprintOf(topo, 3, t) })
  return [
    { id: 'grp_base', name: 'Base', bodies: [ref(base)], scale: topo.scale_applied ?? 1, outdated: false, unresolved: [] },
    { id: 'grp_blocks', name: 'Blocks', bodies: topo.bodies.filter((b) => b.tag !== base).map((b) => ref(b.tag)), scale: topo.scale_applied ?? 1, outdated: false, unresolved: [] },
  ]
}

const lineWarnings = (t: GeometryTopology) => t.warnings.filter((w) => w.startsWith('Line contact (non-manifold edge)'))

test('C04: blocks resting inside a coplanar face are tied (2 ties, 400 mm² each)', async () => {
  const topo = await topology(C04, { body_groups: baseVsBlocks(await topology(C04)) })
  const tied = topo.interfaces.filter((i) => i.tied)
  assert.equal(tied.length, 2)
  assert.ok(tied.every((t) => Math.abs(t.area - 400) < 1e-6 && t.faces_a!.length === 1 && t.faces_b!.length === 1))
  assert.equal(topo.stats.bodies, 3)
})

test('C04: the deck has two *TIE with non-empty surfaces', async () => {
  const s = withDefaults({ healing: { body_groups: baseVsBlocks(await topology(C04)) }, global_settings: { threads: 1 } })
  const { gmsh } = await newGmsh()
  const r = runMesh(gmsh, { filename: nameOf(C04), source: bytes(C04), settings: s, mode: 'mesh', bodyNames: {}, meshName: 'c04' }, quiet) as Mesh
  const deck = r.inp.join('')
  assert.equal(deck.split('*TIE,').length - 1, 2)
  for (const k of [1, 2]) {
    for (const side of ['SLAVE', 'MASTER']) {
      const rows = deck.split(`*SURFACE, NAME=TIE${k}_${side}, TYPE=ELEMENT\n`)[1].split('*')[0].trim()
      assert.ok(rows.length > 0, `TIE${k}_${side} is empty`)
    }
  }
})

test('C01: conformal off reports the 2500 mm² contact area; conformal on keeps one shared face', async () => {
  const off = (await topology(C01, { conformal_assembly: false })).interfaces.filter((i) => i.kind === 'contact')
  assert.equal(off.length, 1)
  assert.ok(Math.abs(off[0].area - 2500) < 1e-6)
  const on = await topology(C01)
  const c = on.interfaces.filter((i) => i.kind === 'contact')
  assert.equal(c.length, 1)
  assert.equal(c[0].face_tags.length, 1)
  assert.equal(lineWarnings(on).length, 0)
})

test('F02: an edge-only contact is one line-contact warning and no interface', async () => {
  for (const healing of [{}, { conformal_assembly: false }]) {
    const t = await topology(F02, healing)
    assert.deepEqual(t.interfaces, [])
    const w = lineWarnings(t)
    assert.equal(w.length, 1, JSON.stringify(t.warnings))
    assert.ok(w[0].includes('(50 long)'))
  }
})

test('C04 grouped, C01 conformal off and F02 topologies identical to the Python worker', { skip: PYTHON_SKIP }, async () => {
  const groups = baseVsBlocks(await topology(C04))
  const cases: [string, Partial<HealingSettings>][] = [[C04, { body_groups: groups }], [C01, { conformal_assembly: false }], [F02, {}]]
  for (const [path, healing] of cases) {
    const ours = await topology(path, healing)
    const py = runPythonWorker('geometry_worker', { source_path: path, filename: nameOf(path), healing })
    const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
    assert.equal(diff(ours, theirs, 1e-7), null, nameOf(path))
  }
})

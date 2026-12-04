/** PR-14 (F-14, F-15) in the TypeScript engine, against worker/geometry_io.py: duplicate removal
 * (occ.removeAllDuplicates, which fragments every body against every other) runs only with healing and conformal
 * assembly on. C01: two stacked cubes touching on one face; D04: open box written as five unshared faces. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { GeometryTopology, HealingSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, ROOT, diff, newGmsh, quiet, runPythonWorker } from './helpers.ts'

const CORPUS = join(ROOT, 'tests/corpus')
const C01 = join(CORPUS, 'C/C01_stack_touching.step')
const D04 = join(CORPUS, 'D/D04_open_shell_box.step')
const nameOf = (p: string) => p.split('/').pop()!

async function topology(path: string, healing: Partial<HealingSettings> = {}): Promise<GeometryTopology> {
  const { gmsh } = await newGmsh()
  return runGeometry(gmsh, { filename: nameOf(path), source: new Uint8Array(readFileSync(path)), healing: withDefaults({ healing }).healing }, quiet).topology
}

/** faces that bound more than one body */
function shared(t: GeometryTopology): number {
  const seen = new Map<number, number>()
  for (const b of t.bodies) for (const f of b.face_tags) seen.set(f, (seen.get(f) ?? 0) + 1)
  return [...seen.values()].filter((n) => n > 1).length
}
const counts = (t: GeometryTopology): number[] => [t.stats.bodies, t.stats.faces, t.stats.edges, t.stats.vertices].map(Number)

test('C01 conformal off: 2 bodies, 12 faces, nothing shared, not fragmented', async () => {
  const t = await topology(C01, { conformal_assembly: false })
  assert.deepEqual(counts(t).slice(0, 2), [2, 12])
  assert.equal(shared(t), 0)
  assert.equal(t.stats.fragmented, false)
  assert.deepEqual(counts(await topology(C01, { conformal_assembly: false, remove_duplicates: false })), counts(t))
})

test('C01 default (healing and conformal on): the contact face is one shared face', async () => {
  const t = await topology(C01)
  assert.deepEqual(counts(t).slice(0, 2), [2, 11])
  assert.equal(shared(t), 1)
})

test('D04 healing off: the five faces as written (5/20/20); healing on still merges', async () => {
  assert.deepEqual(counts(await topology(D04, { enabled: false })), [0, 5, 20, 20])
  const on = await topology(D04)
  assert.equal(on.stats.faces, 5)
  const [, , edges, vertices] = counts(on)
  assert.ok(edges < 20 && vertices < 20)
})

test('C01 conformal off and D04 healing off topologies identical to the Python worker', { skip: PYTHON_SKIP }, async () => {
  const cases: [string, Partial<HealingSettings>][] = [[C01, { conformal_assembly: false }], [D04, { enabled: false }]]
  for (const [path, healing] of cases) {
    const ours = await topology(path, healing)
    const py = runPythonWorker('geometry_worker', { source_path: path, filename: nameOf(path), healing })
    const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
    assert.equal(diff(ours, theirs, 1e-7), null, nameOf(path))
  }
})

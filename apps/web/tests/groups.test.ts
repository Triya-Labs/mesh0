/** Share topology per body group in the TypeScript engine (groups.ts), against worker/groups.py. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { fingerprintOf, geometryHash, remapSettings } from '../src/engine/remap.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { BodyGroup, GeometryTopology, HealingSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, SAMPLES, diff, newGmsh, python, quiet, runPythonWorker, sample } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>

async function topology(healing: Partial<HealingSettings> = {}): Promise<GeometryTopology> {
  const { gmsh } = await newGmsh()
  return runGeometry(gmsh, { filename: 'housing.step', source: sample('housing.step'), healing: withDefaults({ healing }).healing }, quiet).topology
}

/** Housing: the lid (top body) in one group, the base and the pin pieces in the other. */
function lidAndBase(topo: GeometryTopology): BodyGroup[] {
  const lid = topo.bodies.filter((b) => b.volume > 10000).sort((a, b) => b.centroid[2] - a.centroid[2])[0].tag
  const ref = (t: number) => ({ dim: 3 as const, tag: t, fingerprint: fingerprintOf(topo, 3, t) })
  return [
    { id: 'grp_lid', name: 'Lid', bodies: [ref(lid)], scale: topo.scale_applied ?? 1, outdated: false, unresolved: [] },
    { id: 'grp_base', name: 'Base', bodies: topo.bodies.filter((b) => b.tag !== lid).map((b) => ref(b.tag)), scale: topo.scale_applied ?? 1, outdated: false, unresolved: [] },
  ]
}

const shared = (t: GeometryTopology) => t.faces.filter((f) => f.body_tags.length === 2).length

test('groups keep bodies apart and report one tied interface', async () => {
  const all = await topology()
  const topo = await topology({ body_groups: lidAndBase(all) })
  assert.equal(topo.stats.bodies, 4)
  const tied = topo.interfaces.filter((i) => i.tied)
  assert.equal(tied.length, 1)
  assert.ok(Math.abs(tied[0].area - 2200) < 1e-6)
  assert.equal(tied[0].faces_a!.length, 1)
  assert.equal(tied[0].faces_b!.length, 1)
  const face = new Map(topo.faces.map((f) => [f.tag, f]))
  assert.ok([...tied[0].faces_a!, ...tied[0].faces_b!].every((f) => face.get(f)!.body_tags.length === 1))
  assert.equal(shared(all), 3)
  assert.equal(shared(topo), 2, 'the base and the pin pieces still share faces')
  assert.equal(topo.interfaces.filter((i) => i.kind === 'contact' && !i.tied).length, 2)
})

test('no groups (or empty ones) keep today’s all-bodies-share behaviour', async () => {
  const plain = await topology()
  const empty = await topology({ body_groups: [{ id: 'grp_x', name: 'Empty', bodies: [] }] })
  assert.deepEqual(empty.faces.map((f) => f.body_tags), plain.faces.map((f) => f.body_tags))
  assert.ok(!empty.interfaces.some((i) => i.tied))
  const h = withDefaults().healing
  assert.equal(await geometryHash(sample('housing.step'), h), await geometryHash(sample('housing.step'), { ...h, body_groups: undefined }))
})

test('the mesh has separate nodes on the tied face and one *TIE', async () => {
  const all = await topology()
  const { gmsh } = await newGmsh()
  const s = withDefaults({ healing: { body_groups: lidAndBase(all) }, global_settings: { threads: 1 } })
  const r = runMesh(gmsh, { filename: 'housing.step', source: sample('housing.step'), settings: s, mode: 'mesh', bodyNames: Object.fromEntries(all.bodies.map((b) => [b.tag, b.name])), meshName: 't' }, quiet) as Mesh
  assert.equal(r.mode, 'mesh')
  const deck = r.inp.join('')
  assert.equal(deck.split('*TIE,').length - 1, 1)
  assert.ok(deck.includes('*TIE, NAME=TIE1\nTIE1_SLAVE, TIE1_MASTER\n'))
  const coords = new Map<number, number[]>()
  for (const line of deck.split('*NODE, NSET=NALL\n')[1].split('*')[0].trim().split('\n')) {
    const [i, ...xyz] = line.split(',').map(Number)
    coords.set(i, xyz)
  }
  const nodesOf = (name: string) => {
    const elems = new Set(deck.split(`*SURFACE, NAME=${name}, TYPE=ELEMENT\n`)[1].split('*')[0].trim().split('\n').map((l) => Number(l.split(',')[0])))
    const out = new Set<number>()
    for (const block of deck.split('*ELEMENT, TYPE=').slice(1)) {
      for (const line of block.split('\n*')[0].split('\n').slice(1)) {
        const ids = line.split(',').map((v) => Number(v.trim())).filter((v) => v > 0)
        if (ids.length && elems.has(ids[0])) ids.slice(1).forEach((n) => out.add(n))
      }
    }
    return new Set([...out].filter((n) => Math.abs(coords.get(n)![2] - 12) < 1e-9))
  }
  const slave = nodesOf('TIE1_SLAVE'), master = nodesOf('TIE1_MASTER')
  assert.ok(slave.size > 0 && master.size > 0)
  assert.ok([...slave].every((n) => !master.has(n)), 'no node belongs to both sides of the tie')
})

test('sanitised body and selection names are reported once', async () => {
  const { gmsh } = await newGmsh()
  const s = withDefaults({
    global_settings: { threads: 1, element_order: 1 },
    named_selections: [{ name: 'Bolt Ø8 / top', entities: [{ dim: 2, tag: 1 }] }, { name: 'Fixed face', entities: [{ dim: 2, tag: 2 }] }],
  })
  const r = runMesh(gmsh, { filename: 'bracket.step', source: sample('bracket.step'), settings: s, mode: 'mesh', bodyNames: { 1: 'Bracket #2' }, meshName: 't' }, quiet) as Mesh
  const w = r.summary.warnings.filter((x) => x.startsWith('Names changed for CalculiX'))
  assert.equal(w.length, 1)
  assert.ok(w[0].includes("'Bracket #2' -> BODY_BRACKET_2") && w[0].includes("'Bolt Ø8 / top' -> BOLT_8_TOP"))
  assert.ok(!w[0].includes('Fixed face'))
})

test('grouped topology, deck ties and remap identical to the Python worker', { skip: PYTHON_SKIP }, async () => {
  const all = await topology()
  const groups = lidAndBase(all)
  const ours = await topology({ body_groups: groups })
  const py = runPythonWorker('geometry_worker', { source_path: join(SAMPLES, 'housing.step'), filename: 'housing.step', healing: { body_groups: groups } })
  const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
  assert.equal(diff(ours, theirs, 1e-7), null)

  const settings = withDefaults({ healing: { body_groups: groups } })
  const mine = remapSettings(settings, all, ours)
  const ref = python(`
import json, sys
from mesh0_mesher.remap import remap_settings
d = json.load(sys.stdin)
s, r = remap_settings(d["settings"], d["old"], d["new"])
print(json.dumps({"settings": s, "report": r}))`, { settings, old: all, new: ours })
  assert.equal(diff(mine, ref, 1e-12), null)
  assert.ok(mine.settings.healing.body_groups!.every((g) => !g.outdated))

  const hash = python(`
import json, sys
from mesh0_mesher.remap import geometry_hash
from tests.test_pipeline import SAMPLES
d = json.load(sys.stdin)
print(json.dumps(geometry_hash((SAMPLES / "housing.step").read_bytes(), d)))`, settings.healing)
  assert.equal(await geometryHash(sample('housing.step'), settings.healing), hash)

  const pm = runPythonWorker('mesh_worker', { source_path: join(SAMPLES, 'housing.step'), filename: 'housing.step', settings: { ...settings, global_settings: { threads: 1 } }, mode: 'mesh', body_names: {}, mesh_name: 't' })
  const pdeck = readFileSync(join(pm.out, 'mesh.inp'), 'utf8')
  const { gmsh } = await newGmsh()
  const r = runMesh(gmsh, { filename: 'housing.step', source: sample('housing.step'), settings: { ...settings, global_settings: { ...settings.global_settings, threads: 1 } }, mode: 'mesh', bodyNames: {}, meshName: 't' }, quiet) as Mesh
  // (QUALITY_* sets depend on element quality, which differs between the native and the WASM mesher)
  const keywords = (d: string) => d.split('\n').filter((l) => l.startsWith('*') && !l.startsWith('*ELEMENT') && !l.startsWith('*HEADING') && !l.startsWith('*ELSET, ELSET=QUALITY_') || l.startsWith('TIE'))
  assert.deepEqual(keywords(r.inp.join('')), keywords(pdeck))
})

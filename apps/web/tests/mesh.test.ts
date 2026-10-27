/** Mesh job: services/mesher/tests/test_pipeline.py ported to the TypeScript engine, plus parity checks against the
 * Python worker and the WASM-specific HXT safeguards. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runMesh, SLIVER_GAMMA, type MeshOutput } from '../src/engine/mesh.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import { parseM0B, type MeshMeta } from '../src/lib/m0b.ts'
import { PYTHON_SKIP, SAMPLES, maxOf, newGmsh, quiet, runPythonWorker, sample } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>

async function mesh(name: string, settings: MeshSettingsInput, bodyNames: Record<number, string> = { 1: 'Main' }): Promise<Mesh> {
  const { gmsh } = await newGmsh()
  const s = withDefaults(settings)
  s.global_settings.threads = 1
  const r = runMesh(gmsh, { filename: `${name}.step`, source: sample(`${name}.step`), settings: s, mode: 'mesh', bodyNames, meshName: 't' }, quiet)
  assert.equal(r.mode, 'mesh')
  return r as Mesh
}

function buffers(r: Mesh) {
  return parseM0B<MeshMeta>(r.buffer)
}

function elementVolumeSum(r: Mesh): number {
  const { buffers: b, meta } = buffers(r)
  const n = b.nodes
  const tet = (i: number, j: number, k: number, l: number) => {
    const ax = n[j * 3] - n[i * 3], ay = n[j * 3 + 1] - n[i * 3 + 1], az = n[j * 3 + 2] - n[i * 3 + 2]
    const bx = n[k * 3] - n[i * 3], by = n[k * 3 + 1] - n[i * 3 + 1], bz = n[k * 3 + 2] - n[i * 3 + 2]
    const cx = n[l * 3] - n[i * 3], cy = n[l * 3 + 1] - n[i * 3 + 1], cz = n[l * 3 + 2] - n[i * 3 + 2]
    return Math.abs(ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)) / 6
  }
  let total = 0
  for (const t of meta.types) {
    const c = b[t.buffer]
    for (let e = 0; e < t.count; e++) {
      const p = (k: number) => c[e * t.corners + k]
      if (t.corners === 4) total += tet(p(0), p(1), p(2), p(3))
      else if (t.corners === 6) for (const [a, bb, cc, d] of [[0, 1, 2, 3], [1, 2, 3, 4], [2, 3, 4, 5]]) total += tet(p(a), p(bb), p(cc), p(d)) // wedge: 3 tets
    }
  }
  return total
}

const inp = (r: Mesh) => r.inp.join('')

test('quadratic tets with face sizing and named selections', async () => {
  const r = await mesh('bracket', {
    global_settings: { element_order: 2, fineness: 0.3 },
    sizing_controls: [{ kind: 'face', entities: [{ dim: 2, tag: 2 }], element_size: 1.0 }],
    named_selections: [{ name: 'Fixed', entities: [{ dim: 2, tag: 3 }] }, { name: 'Body sel', entities: [{ dim: 3, tag: 1 }] }],
  })
  const s = r.summary
  assert.deepEqual(Object.keys(s.element_counts), ['C3D10'])
  assert.ok(s.num_elements > 1000)
  const names = new Set(s.quality.map((q) => q.name))
  for (const k of ['sicn', 'aspect', 'skewness', 'jacobian']) assert.ok(names.has(k), k)
  const deck = inp(r)
  for (const k of ['*ELEMENT, TYPE=C3D10', '*NSET, NSET=FIXED', '*SURFACE, NAME=FIXED, TYPE=ELEMENT', '*ELSET, ELSET=BODY_SEL']) assert.ok(deck.includes(k), k)
  // every surface face reference must point at an existing element with a face id 1..4
  const refs = deck.split('*SURFACE, NAME=FIXED, TYPE=ELEMENT\n')[1].split('\n').filter((l) => l && !l.startsWith('*'))
  assert.ok(refs.length && refs.every((l) => ['S1', 'S2', 'S3', 'S4'].includes(l.split(',')[1].trim())))
  const { buffers: b, meta, shapes } = buffers(r)
  assert.equal(b.q_sicn.length, meta.num_elements)
  assert.equal(shapes.skinTris[1], 3)
  assert.ok(maxOf(b.skinElem) < meta.num_elements)
  assert.ok(maxOf(b.skinTris) < meta.num_nodes)
  assert.ok((r.msh?.length ?? 0) > 1000) // vtk/unv/bdf are derived on demand
})

test('hexahedra by subdivision and quad shells', async () => {
  const h = await mesh('bracket', { global_settings: { element_type: 'hexahedral', element_order: 1, fineness: 0.2 } })
  assert.deepEqual(Object.keys(h.summary.element_counts), ['C3D8'])
  const s = await mesh('bracket', { global_settings: { element_type: 'surface_quad', element_order: 1, fineness: 0.2 } })
  assert.ok('S4' in s.summary.element_counts)
})

test('prism layers grow inside the part', async () => {
  const r = await mesh('bracket', {
    global_settings: { element_order: 1, fineness: 0.3 },
    inflation_controls: [{ scope: 'body', entities: [{ dim: 3, tag: 1 }], first_layer_thickness: 0.4, growth_rate: 1.3, num_layers: 3 }],
  })
  assert.ok('C3D6' in r.summary.element_counts && 'C3D4' in r.summary.element_counts)
  assert.ok(inp(r).includes('*ELEMENT, TYPE=C3D6'))
  // layers must lie INSIDE the part: node bbox within the CAD bbox and summed volume ~ CAD volume
  const { buffers: b, meta } = buffers(r)
  const bb = meta.bbox, eps = 1e-3
  for (let i = 0; i < b.nodes.length; i++) {
    const c = i % 3
    assert.ok(b.nodes[i] >= bb[c] - eps && b.nodes[i] <= bb[c + 3] + eps)
  }
  const vol = elementVolumeSum(r)
  assert.ok(Math.abs(vol - 94675.5) / 94675.5 < 0.03, String(vol))
})

test('quadratic prism layers finish and a too-thick stack falls back', async () => {
  const q = await mesh('bracket', {
    global_settings: { element_order: 2, fineness: 0.3 },
    inflation_controls: [{ scope: 'body', entities: [{ dim: 3, tag: 1 }], first_layer_thickness: 0.3, growth_rate: 1.2, num_layers: 2 }],
  })
  assert.ok('C3D15' in q.summary.element_counts)
  const t = await mesh('bracket', {
    global_settings: { element_order: 1, fineness: 0.3 },
    inflation_controls: [{ scope: 'body', entities: [{ dim: 3, tag: 1 }], first_layer_thickness: 2.0, growth_rate: 1.3, num_layers: 5 }],
  })
  assert.ok(!('C3D6' in t.summary.element_counts))
  assert.ok(t.summary.warnings.some((w) => w.includes('graded')))
})

test('local sizing below the global minimum is honoured', async () => {
  const r = await mesh('bracket', {
    global_settings: { element_order: 1, fineness: 0.3 },
    sizing_controls: [{ kind: 'face', entities: [{ dim: 2, tag: 1 }], element_size: 0.3 }],
  })
  const { buffers: b } = buffers(r)
  let sum = 0, n = 0
  for (let t = 0; t < b.skinFace.length; t++) {
    if (b.skinFace[t] !== 1) continue
    const i = b.skinTris[t * 3] * 3, j = b.skinTris[t * 3 + 1] * 3
    sum += Math.hypot(b.nodes[i] - b.nodes[j], b.nodes[i + 1] - b.nodes[j + 1], b.nodes[i + 2] - b.nodes[j + 2])
    n++
  }
  assert.ok(sum / n < 0.45, String(sum / n))
})

test('C3D20 element lines fit CalculiX', async () => {
  const r = await mesh('bracket', { global_settings: { element_type: 'hexahedral', element_order: 2, fineness: 0.15 } })
  assert.ok('C3D20' in r.summary.element_counts)
  for (const line of inp(r).split('\n')) {
    if (line && !line.startsWith('*')) assert.ok(line.split(',').filter((x) => x.trim()).length <= 16, line)
  }
})

test('multi-body assembly meshes conformally', async () => {
  const r = await mesh('housing', {
    global_settings: { element_order: 1, fineness: 0.3 },
    inflation_controls: [{ scope: 'body', entities: [{ dim: 3, tag: 2 }], first_layer_thickness: 0.2, growth_rate: 1.2, num_layers: 2 }],
  }, { 1: 'Body 1', 2: 'Body 2', 3: 'Body 3', 4: 'Body 4' })
  assert.equal(r.summary.per_body.length, 4)
  assert.ok(r.summary.per_body.every((b) => b.elements > 0))
  assert.ok(r.summary.warnings.some((w) => w.includes('interface'))) // shared faces excluded from the layers
  // conformal: no duplicate node coordinates
  const n = buffers(r).buffers.nodes
  const seen = new Set<string>()
  for (let i = 0; i < n.length; i += 3) seen.add(`${n[i].toFixed(6)},${n[i + 1].toFixed(6)},${n[i + 2].toFixed(6)}`)
  assert.equal(seen.size, n.length / 3)
})

test('estimate mode', async () => {
  const { gmsh } = await newGmsh()
  const s = withDefaults({ global_settings: { element_order: 2, threads: 1 } })
  const r = runMesh(gmsh, { filename: 'bracket.step', source: sample('bracket.step'), settings: s, mode: 'estimate', bodyNames: {}, meshName: '' }, quiet)
  assert.equal(r.mode, 'estimate')
  if (r.mode !== 'estimate') return
  const e = r.estimate
  assert.ok(e.elements > e.surface_elements && e.surface_elements > 0 && e.nodes > e.elements)
})

test('a failed HXT volume mesh is retried with Delaunay', async () => {
  // compounding the fillet (face 2) with the boss cylinder (face 11) makes HXT fail boundary recovery
  const r = await mesh('bracket', { global_settings: { element_order: 1, fineness: 0.3 }, virtual_topology: [{ dim: 2, tags: [2, 11] }] })
  assert.deepEqual(Object.keys(r.summary.element_counts), ['C3D4'])
  assert.ok(r.summary.num_elements > 1000)
  assert.ok(r.summary.warnings.some((w) => w.includes('retrying with the Delaunay algorithm')), r.summary.warnings.join('\n'))
})

test('HXT slivers (WASM build) are re-meshed with Delaunay', async () => {
  // graded refinement on faces 1+2: the case where gmsh-wasm's HXT leaves near-zero-volume tets (spikes/gmsh-wasm)
  const r = await mesh('bracket', {
    global_settings: { element_order: 1, fineness: 0.3 },
    inflation_controls: [{ scope: 'faces', entities: [{ dim: 2, tag: 1 }, { dim: 2, tag: 2 }], first_layer_thickness: 0.2, growth_rate: 1.2, num_layers: 5 }],
  })
  const gamma = r.summary.quality.find((q) => q.name === 'gamma')!
  assert.ok(gamma.min >= SLIVER_GAMMA, `min gamma ${gamma.min}`)
  assert.ok(r.summary.warnings.some((w) => w.includes('near-degenerate')), r.summary.warnings.join('\n'))
})

test('default bracket mesh agrees with the Python worker', { skip: PYTHON_SKIP }, async () => {
  const settings: MeshSettingsInput = { global_settings: { threads: 1 }, named_selections: [{ name: 'Fixed', entities: [{ dim: 2, tag: 3 }] }] }
  const ours = (await mesh('bracket', settings)).summary
  const py = runPythonWorker('mesh_worker', {
    source_path: join(SAMPLES, 'bracket.step'), filename: 'bracket.step', settings, mode: 'mesh', body_names: { 1: 'Main' }, mesh_name: 't',
  })
  const theirs = JSON.parse(readFileSync(join(py.out, 'summary.json'), 'utf8').replace(/\bNaN\b/g, 'null'))
  // the meshes come from different gmsh builds (4.15 native vs 5.0 WASM), so they agree statistically, not exactly
  const rel = (a: number, b: number) => Math.abs(a - b) / Math.max(Math.abs(b), 1e-12)
  assert.deepEqual(Object.keys(ours.element_counts), Object.keys(theirs.element_counts))
  assert.ok(rel(ours.num_elements, theirs.num_elements) < 0.03, `${ours.num_elements} vs ${theirs.num_elements}`)
  assert.ok(rel(ours.num_nodes, theirs.num_nodes) < 0.03)
  assert.deepEqual(ours.per_body.map((b) => [b.tag, b.name]), theirs.per_body.map((b: { tag: number; name: string }) => [b.tag, b.name]))
  assert.deepEqual(ours.exports, theirs.exports)
  assert.deepEqual(ours.selections, theirs.selections)
  assert.deepEqual(ours.warnings, theirs.warnings)
  assert.deepEqual(ours.sizes, theirs.sizes)
  assert.equal(ours.dim, theirs.dim)
  for (const q of theirs.quality as { name: string; mean: number; counts: number[] }[]) {
    const o = ours.quality.find((x) => x.name === q.name)!
    assert.ok(o, q.name)
    assert.ok(rel(o.mean, q.mean) < 0.03, `${q.name} mean ${o.mean} vs ${q.mean}`)
  }
  assert.ok(rel(ours.skin_triangles, theirs.skin_triangles) < 0.03)
})

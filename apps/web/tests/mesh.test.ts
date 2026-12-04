/** Mesh job: services/mesher/tests/test_pipeline.py ported to the TypeScript engine, plus parity checks against the
 * Python worker and the WASM-specific HXT safeguards. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runMesh, SLIVER_GAMMA, type MeshOutput } from '../src/engine/mesh.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import { parseM0B, type MeshMeta } from '../src/lib/m0b.ts'
import { writeSource } from '../src/engine/geometry.ts'
import { initGmsh, loadGeometry, modelBbox } from '../src/engine/geometryIo.ts'
import { tagsOf } from '../src/engine/gmsh.ts'
import { findProximity, proximityGroups, proximityLimit, resolveSizes, type ProximityPair } from '../src/engine/sizing.ts'
import { DEFAULT_GLOBAL, DEFAULT_HEALING } from '../src/lib/types.ts'
import { PYTHON_SKIP, SAMPLES, maxOf, newGmsh, python, quiet, runPythonWorker, sample } from './helpers.ts'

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
  assert.deepEqual(Object.keys(h.summary.element_counts), ['C3D8']) // full integration by default for subdivision hexes (F-3)
  assert.ok(inp(h).includes('*ELEMENT, TYPE=C3D8') && !inp(h).includes('TYPE=C3D8I'))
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
  assert.deepEqual(Object.keys(r.summary.element_counts), ['C3D20R']) // reduced integration by default for quadratic hexes
  assert.ok(inp(r).includes('*ELEMENT, TYPE=C3D20R'))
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
  // gmsh-wasm's HXT occasionally leaves near-zero-volume tets (spikes/gmsh-wasm). The recipe that used to show it (a
  // face-scoped prism control on faces 1+2, whose graded fallback only reached the volume) no longer does since PR-11
  // builds that fallback before the surface mesh, so the first HXT attempt's gamma is forced below the threshold here.
  const { gmsh } = await newGmsh()
  const mesh = gmsh.model.mesh
  const real = mesh.getElementQualities.bind(mesh)
  let forced = 0
  mesh.getElementQualities = ((tags: number[], name?: string, ...rest: number[]) => {
    const r = real(tags, name, ...rest)
    if (name !== 'gamma' || forced || !tags.length) return r
    forced++
    const q = Float64Array.from(r.elementsQuality)
    q[0] = SLIVER_GAMMA / 10
    return { ...r, elementsQuality: Array.from(q) }
  }) as typeof mesh.getElementQualities
  const s = withDefaults({ global_settings: { element_order: 1, fineness: 0.3, threads: 1 } })
  const r = runMesh(gmsh, { filename: 'bracket.step', source: sample('bracket.step'), settings: s, mode: 'mesh', bodyNames: { 1: 'Main' }, meshName: 't' }, quiet) as Mesh
  assert.equal(forced, 1)
  const gamma = r.summary.quality.find((q) => q.name === 'gamma')!
  assert.ok(gamma.min >= SLIVER_GAMMA, `min gamma ${gamma.min}`)
  assert.ok(r.summary.warnings.some((w) => w.includes('near-degenerate')), r.summary.warnings.join('\n'))
  assert.equal(r.summary.algorithm_3d_used, 'delaunay')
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

/** thickness / median z-extent of the tets: about 1 when tets span a sheet, n when there are n elements through it. */
function elementsThroughThickness(r: Mesh, thickness: number): number {
  const { buffers: b, meta } = buffers(r)
  const t = meta.types.find((x) => x.corners === 4)!
  const c = b[t.buffer]
  const ext: number[] = []
  for (let e = 0; e < t.count; e++) {
    let lo = Infinity, hi = -Infinity
    for (let k = 0; k < 4; k++) {
      const z = b.nodes[c[e * t.corners + k] * 3 + 2]
      lo = Math.min(lo, z)
      hi = Math.max(hi, z)
    }
    ext.push(hi - lo)
  }
  ext.sort((x, y) => x - y)
  const n = ext.length
  const median = n % 2 ? ext[(n - 1) / 2] : (ext[n / 2 - 1] + ext[n / 2]) / 2
  return thickness / median
}

test('proximity capture refines through a thin plate', async () => {
  const off = await mesh('thin_plate', { global_settings: { element_order: 1 } })
  const on = await mesh('thin_plate', { global_settings: { element_order: 1, capture_proximity: true } })
  // size field gap / 3 across the 2 mm sheet; unstructured tets come out ~1.2x the field size, so ~2.5 through it
  assert.ok(elementsThroughThickness(off, 2) < 1.2)
  assert.ok(elementsThroughThickness(on, 2) > 2.2, String(elementsThroughThickness(on, 2)))
})

test('proximity pairs agree with the Python worker', { skip: PYTHON_SKIP }, async () => {
  const names = ['bracket', 'flange', 'housing', 'tiny_features', 'thin_plate']
  const theirs = python(`
import json, sys, gmsh
from mesh0_mesher.models import GlobalMeshSettings, HealingSettings
from mesh0_mesher.worker.geometry_io import load_geometry, model_bbox
from mesh0_mesher.worker.sizing import find_proximity, proximity_groups, proximity_limit, resolve_sizes
gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
out = {}
for n in json.load(sys.stdin):
    gmsh.model.add(n)
    load_geometry(f"samples/{n}.step", HealingSettings(), log=lambda *a, **k: None)
    _, diag = model_bbox()
    gs = GlobalMeshSettings()
    hmax, hmin = resolve_sizes(gs, diag)
    pairs = find_proximity(proximity_limit(gs, hmax), diag)
    faces = {t for _, t in gmsh.model.getEntities(2)}
    out[n] = {"pairs": pairs, "groups": proximity_groups(pairs, faces, hmax, hmin, gs.proximity_cells_across)}
    gmsh.model.remove()
print(json.dumps(out))`, names) as Record<string, { pairs: ProximityPair[]; groups: [number[], number, number][] }>
  for (const name of names) {
    const { gmsh } = await newGmsh()
    initGmsh(gmsh, 1)
    gmsh.model.add(name)
    loadGeometry(gmsh, writeSource(gmsh, `${name}.step`, sample(`${name}.step`)), DEFAULT_HEALING, quiet)
    const { diag } = modelBbox(gmsh)
    const [hmax, hmin] = resolveSizes(DEFAULT_GLOBAL, diag)
    const ours = findProximity(gmsh, proximityLimit(DEFAULT_GLOBAL, hmax), diag)
    const py = theirs[name]
    assert.deepEqual(ours.map(([a, b]) => [a, b]), py.pairs.map(([a, b]) => [a, b]), name)
    ours.forEach(([, , g], i) => assert.ok(Math.abs(g - py.pairs[i][2]) < 1e-6, `${name} gap ${g}`))
    const groups = proximityGroups(ours, new Set(tagsOf(gmsh, 2)), hmax, hmin, DEFAULT_GLOBAL.proximity_cells_across)
    assert.deepEqual(groups.map(([f]) => f), py.groups.map(([f]) => f), name)
    groups.forEach(([, size, gap], i) => assert.ok(Math.abs(size - py.groups[i][1]) < 1e-9 && Math.abs(gap - py.groups[i][2]) < 1e-6, name))
  }
})

function skinEdges(r: Mesh): number[] {
  const { buffers: b } = buffers(r)
  const out: number[] = []
  for (let t = 0; t < b.skinTris.length; t += 3) {
    for (let k = 0; k < 3; k++) {
      const i = b.skinTris[t + k] * 3, j = b.skinTris[t + ((k + 1) % 3)] * 3
      out.push(Math.hypot(b.nodes[i] - b.nodes[j], b.nodes[i + 1] - b.nodes[j + 1], b.nodes[i + 2] - b.nodes[j + 2]))
    }
  }
  return out
}

test('small-feature size floor coarsens tiny features (and matches the Python worker)', { skip: PYTHON_SKIP }, async () => {
  const off = await mesh('tiny_features', { global_settings: { element_order: 1, fineness: 0.3, size_floor_from_defeature: false } })
  const settings: MeshSettingsInput = { global_settings: { element_order: 1, fineness: 0.3, threads: 1 } }
  const on = await mesh('tiny_features', settings)
  const so = off.summary.sizes, sn = on.summary.sizes
  assert.equal(so.floor, null)
  const bb = on.summary.bbox
  const diag = Math.hypot(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2])
  assert.ok(Math.abs(sn.floor! - 0.004 * diag) < 1e-6 * diag)
  assert.equal(sn.hmin, Math.max(so.hmin, sn.floor!))
  assert.ok(sn.hmin > so.hmin)
  assert.ok(on.summary.num_elements < 0.95 * off.summary.num_elements, `${on.summary.num_elements} vs ${off.summary.num_elements}`)
  const eo = skinEdges(off), en = skinEdges(on), lim = 0.7 * sn.floor!
  assert.ok(en.filter((e) => e < lim).length / en.length < eo.filter((e) => e < lim).length / eo.length)
  assert.ok(Math.min(...en) >= 0.15 * 0.99) // only the 0.15 mm step forces edges below the floor
  const py = runPythonWorker('mesh_worker', {
    source_path: join(SAMPLES, 'tiny_features.step'), filename: 'tiny_features.step', settings, mode: 'mesh', body_names: { 1: 'Main' }, mesh_name: 't',
  })
  const theirs = JSON.parse(readFileSync(join(py.out, 'summary.json'), 'utf8').replace(/\bNaN\b/g, 'null'))
  assert.deepEqual(sn, theirs.sizes)
  assert.ok(Math.abs(on.summary.num_elements - theirs.num_elements) / theirs.num_elements < 0.05, `${on.summary.num_elements} vs ${theirs.num_elements}`)
})

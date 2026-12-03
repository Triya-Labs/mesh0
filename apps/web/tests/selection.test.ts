/** Selection tools (lib/selectionTools.ts) on real topology reports and tessellations from the TS engine. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { parseM0B, type Tessellation } from '../src/lib/m0b.ts'
import { expandSelection, faceRadius, invertSelection, isTangentEdge, sameRadius, sameSize, selectOther, tangentChain } from '../src/lib/selectionTools.ts'
import type { GeometryTopology } from '../src/lib/types.ts'
import { newGmsh, quiet, sample } from './helpers.ts'

const loaded = new Map<string, Promise<{ topo: GeometryTopology; tess: Tessellation }>>()
function load(name: string) {
  if (!loaded.has(name)) {
    loaded.set(name, (async () => {
      const { gmsh } = await newGmsh()
      const r = runGeometry(gmsh, { filename: `${name}.step`, source: sample(`${name}.step`), healing: withDefaults().healing }, quiet)
      return { topo: r.topology, tess: parseM0B(r.tessellation) as Tessellation }
    })())
  }
  return loaded.get(name)!
}

/** The cylinder of the given radius whose axis passes through (x, y), from its bbox. */
function cylinderAt(topo: GeometryTopology, x: number, y: number, r: number): number {
  const f = topo.faces.find((f) => f.type === 'Cylinder' && Math.abs((f.bbox[0] + f.bbox[3]) / 2 - x) < 1e-3 && Math.abs((f.bbox[1] + f.bbox[4]) / 2 - y) < 1e-3 && Math.abs((f.bbox[3] - f.bbox[0]) / 2 - r) < 1e-3)
  assert.ok(f, `cylinder r=${r} at (${x}, ${y})`)
  return f.tag
}

test('bracket: radius estimates match the modelled radii', async () => {
  const { topo, tess } = await load('bracket')
  for (const [x, y, r] of [[15, 15, 5.5], [60, 35, 18], [60, 35, 9]]) {
    const sig = faceRadius(topo, tess, cylinderAt(topo, x, y, r))!
    assert.ok(Math.abs(sig[0] - r) / r < 1e-4 && Math.abs(sig[1] - r) / r < 1e-4, `r=${r}: ${sig}`)
  }
  const torus = topo.faces.find((f) => f.type === 'Torus')!
  const sig = faceRadius(topo, tess, torus.tag)!
  // the fillet on the boss: tube radius 3
  assert.ok(Math.abs(sig[0] - 3) / 3 < 1e-4 && sig[0] === sig[1], `torus tube ${sig}`)
  assert.equal(faceRadius(topo, tess, topo.faces.find((f) => f.type === 'Plane')!.tag), null)
})

test('bracket: same radius from one bolt hole finds the four holes', async () => {
  const { topo, tess } = await load('bracket')
  const hole = cylinderAt(topo, 15, 15, 5.5)
  const got = sameRadius(topo, tess, [hole])
  assert.equal(got.length, 4)
  assert.ok(got.every((t) => topo.faces.find((f) => f.tag === t)!.type === 'Cylinder'))
  // the boss and the bore stay out
  assert.equal(sameRadius(topo, tess, [cylinderAt(topo, 60, 35, 18)]).length, 1)
})

test('flange: same radius from one bolt hole finds the eight holes', async () => {
  const { topo, tess } = await load('flange')
  const bolt = cylinderAt(topo, 47, 0, 4)
  assert.equal(sameRadius(topo, tess, [bolt]).length, 8)
})

test('bracket: tangent chain runs from the boss over the fillet onto the plate top', async () => {
  const { topo, tess } = await load('bracket')
  const boss = cylinderAt(topo, 60, 35, 18)
  const chain = tangentChain(topo, tess, [boss])
  const types = chain.map((t) => topo.faces.find((f) => f.tag === t)!.type).sort()
  assert.deepEqual(types, ['Cylinder', 'Plane', 'Torus'])
  const top = topo.faces.find((f) => chain.includes(f.tag) && f.type === 'Plane')!
  assert.ok(Math.abs(top.bbox[2] - 10) < 1e-6 && Math.abs(top.bbox[5] - 10) < 1e-6, 'plate top at z=10')
  // a sharp edge (bolt hole rim) is not tangent; a hole stays a chain of one
  assert.deepEqual(tangentChain(topo, tess, [cylinderAt(topo, 15, 15, 5.5)]), [cylinderAt(topo, 15, 15, 5.5)])
  const rim = topo.faces.find((f) => f.tag === cylinderAt(topo, 15, 15, 5.5))!.edge_tags.find((e) => topo.edges.find((x) => x.tag === e)!.face_tags.length === 2)!
  assert.equal(isTangentEdge(topo, tess, rim), false)
})

test('housing: no tangent faces on a box-like part; same area pairs opposite walls', async () => {
  const { topo, tess } = await load('housing')
  const planes = topo.faces.filter((f) => f.type === 'Plane')
  for (const f of planes) assert.deepEqual(tangentChain(topo, tess, [f.tag]), [f.tag])
  const pin = topo.faces.find((f) => f.type === 'Cylinder')!
  const sameR = sameRadius(topo, tess, [pin.tag])
  assert.ok(sameR.includes(pin.tag))
  // same area: every hit is within 0.5 % of the seed
  const seed = planes[0]
  for (const t of sameSize(topo, 2, [seed.tag])) assert.ok(Math.abs(topo.faces.find((f) => f.tag === t)!.area - seed.area) <= 0.005 * seed.area)
  // same length on edges
  const e = topo.edges[0]
  for (const t of sameSize(topo, 1, [e.tag])) assert.ok(Math.abs(topo.edges.find((x) => x.tag === t)!.length - e.length) <= 0.005 * e.length)
})

test('expand keeps the current selection and adds in tag order; hidden bodies are left out', async () => {
  const { topo, tess } = await load('housing')
  const body = topo.bodies.find((b) => b.face_tags.length > 1)!
  const seed = { dim: 2 as const, tag: body.face_tags[0] }
  const other = { dim: 3 as const, tag: body.tag }
  const all = expandSelection(topo, tess, [other, seed], 'size')
  assert.deepEqual(all.slice(0, 2), [other, seed])
  const hiddenOthers = topo.bodies.filter((b) => b.tag !== body.tag).map((b) => b.tag)
  const vis = expandSelection(topo, tess, [seed], 'size', hiddenOthers)
  for (const e of vis) assert.ok(topo.faces.find((f) => f.tag === e.tag)!.body_tags.includes(body.tag))
})

test('invert within a mode', async () => {
  const { topo } = await load('housing')
  const faces = invertSelection(topo, 'face', [{ dim: 2, tag: topo.faces[0].tag }, { dim: 3, tag: topo.bodies[0].tag }])
  assert.equal(faces.length, topo.faces.length - 1)
  assert.ok(faces.every((e) => e.dim === 2 && e.tag !== topo.faces[0].tag))
  assert.equal(invertSelection(topo, 'body', []).length, topo.bodies.length)
  assert.equal(invertSelection(topo, 'body', [], [topo.bodies[0].tag]).length, topo.bodies.length - 1)
  assert.equal(invertSelection(topo, 'edge', []).length, topo.edges.length)
  assert.equal(invertSelection(topo, 'vertex', topo.vertices.map((v) => ({ dim: 0 as const, tag: v.tag }))).length, 0)
})

test('select other cycles through the stack under the cursor', () => {
  const stack = [{ dim: 2 as const, tag: 5 }, { dim: 2 as const, tag: 9 }, { dim: 2 as const, tag: 3 }]
  assert.equal(selectOther(stack.slice(0, 1), []), null)
  let r = selectOther(stack, [{ dim: 2, tag: 1 }])!
  assert.deepEqual(r.selected, [{ dim: 2, tag: 1 }, { dim: 2, tag: 9 }])
  r = selectOther(stack, r.selected)!
  assert.deepEqual(r.selected, [{ dim: 2, tag: 1 }, { dim: 2, tag: 3 }])
  r = selectOther(stack, r.selected)!
  assert.deepEqual(r.picked, { dim: 2, tag: 5 })
  assert.deepEqual(r.selected, [{ dim: 2, tag: 1 }, { dim: 2, tag: 5 }])
})

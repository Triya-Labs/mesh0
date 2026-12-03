/** Box selection (lib/boxSelect.ts) on the bracket, seen from the top with a plain orthographic projection. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { boxSelect, isCrossing, segmentHitsRect, triangleHitsRect, type Rect } from '../src/lib/boxSelect.ts'
import { parseM0B, type Tessellation } from '../src/lib/m0b.ts'
import type { GeometryTopology } from '../src/lib/types.ts'
import { newGmsh, quiet, sample } from './helpers.ts'

let cached: Promise<{ topo: GeometryTopology; tess: Tessellation }> | null = null
const bracket = () => (cached ??= (async () => {
  const { gmsh } = await newGmsh()
  const r = runGeometry(gmsh, { filename: 'bracket.step', source: sample('bracket.step'), healing: withDefaults().healing }, quiet)
  return { topo: r.topology, tess: parseM0B(r.tessellation) as Tessellation }
})())

const top = (x: number, y: number) => [x, y] as [number, number]
// the bolt hole at (15, 15), radius 5.5, through the 10 mm plate
const HOLE: Rect = { x0: 8, y0: 8, x1: 22, y1: 22 }
const ALL: Rect = { x0: -1, y0: -1, x1: 121, y1: 71 }

test('2D primitives', () => {
  const r = { x0: 0, y0: 0, x1: 10, y1: 10 }
  assert.ok(segmentHitsRect(r, [-5, 5], [15, 5]))
  assert.ok(!segmentHitsRect(r, [-5, -1], [15, -1]))
  assert.ok(segmentHitsRect(r, [-5, 6], [6, -5]))
  assert.ok(!segmentHitsRect(r, [-5, 4], [4, -5]))
  assert.ok(triangleHitsRect(r, [-100, -100], [100, -100], [0, 100]), 'rectangle inside a big triangle')
  assert.ok(!triangleHitsRect(r, [20, 20], [30, 20], [25, 30]))
  assert.equal(isCrossing(100, 20), true)
  assert.equal(isCrossing(20, 100), false)
})

test('window selects faces entirely inside; crossing adds the faces it cuts', async () => {
  const { topo, tess } = await bracket()
  const win = boxSelect({ topology: topo, tessellation: tess, mode: 'face', rect: HOLE, crossing: false, project: top })
  assert.equal(win.length, 1)
  assert.equal(topo.faces.find((f) => f.tag === win[0].tag)!.type, 'Cylinder')
  const cross = boxSelect({ topology: topo, tessellation: tess, mode: 'face', rect: HOLE, crossing: true, project: top })
  const types = cross.map((e) => topo.faces.find((f) => f.tag === e.tag)!.type).sort()
  // the hole plus the plate's top and bottom faces
  assert.deepEqual(types, ['Cylinder', 'Plane', 'Plane'])
  const every = boxSelect({ topology: topo, tessellation: tess, mode: 'face', rect: ALL, crossing: false, project: top })
  assert.equal(every.length, topo.faces.length)
})

test('crossing a big face with no tessellation vertex inside still selects it', async () => {
  const { topo, tess } = await bracket()
  // a tiny box in the middle of the plate between the boss and a hole
  const r = { x0: 30, y0: 30, x1: 30.01, y1: 30.01 }
  const cross = boxSelect({ topology: topo, tessellation: tess, mode: 'face', rect: r, crossing: true, project: top })
  assert.equal(cross.length, 2, 'plate top and bottom')
})

test('edges, vertices and bodies', async () => {
  const { topo, tess } = await bracket()
  const edges = boxSelect({ topology: topo, tessellation: tess, mode: 'edge', rect: HOLE, crossing: false, project: top })
  assert.ok(edges.length >= 2 && edges.every((e) => e.dim === 1))
  assert.ok(edges.every((e) => topo.edges.find((x) => x.tag === e.tag)!.bbox!.every((v, i) => i % 3 === 2 || (v >= 8 && v <= 22))))
  const verts = boxSelect({ topology: topo, tessellation: tess, mode: 'vertex', rect: HOLE, crossing: false, project: top })
  assert.ok(verts.every((e) => { const p = topo.vertices.find((v) => v.tag === e.tag)!.xyz; return p[0] >= 8 && p[0] <= 22 && p[1] >= 8 && p[1] <= 22 }))
  assert.deepEqual(boxSelect({ topology: topo, tessellation: tess, mode: 'body', rect: HOLE, crossing: false, project: top }), [])
  assert.deepEqual(boxSelect({ topology: topo, tessellation: tess, mode: 'body', rect: HOLE, crossing: true, project: top }), [{ dim: 3, tag: topo.bodies[0].tag }])
  assert.deepEqual(boxSelect({ topology: topo, tessellation: tess, mode: 'body', rect: ALL, crossing: false, project: top }), [{ dim: 3, tag: topo.bodies[0].tag }])
  assert.deepEqual(boxSelect({ topology: topo, tessellation: tess, mode: 'body', rect: ALL, crossing: false, project: top, hiddenBodies: [topo.bodies[0].tag] }), [])
})

test('section cut and points behind the camera are left out', async () => {
  const { topo, tess } = await bracket()
  // cut away everything with x > 60: no face on the right half can be inside a window round the whole part
  const win = boxSelect({ topology: topo, tessellation: tess, mode: 'face', rect: ALL, crossing: false, project: top, clipped: (x) => x > 60 })
  for (const e of win) assert.ok(topo.faces.find((f) => f.tag === e.tag)!.bbox[3] <= 60 + 1e-6)
  const behind = boxSelect({ topology: topo, tessellation: tess, mode: 'face', rect: ALL, crossing: true, project: () => null })
  assert.deepEqual(behind, [])
})

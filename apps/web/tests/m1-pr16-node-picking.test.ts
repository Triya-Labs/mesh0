// PR-16 (F-33): node mode must pick the node under the cursor after three-mesh-bvh re-sorts the soup's index.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import * as THREE from 'three'
import { acceleratedRaycast, computeBoundsTree } from 'three-mesh-bvh'
import { hitCorners, hitSkinNodes } from '../src/lib/meshPick.ts'
import { nearestNode } from '../src/lib/nodes.ts'

/** Skin of a structured n x n x n grid cube [0, L]^3 as (nodes, skin triangles), like the .m0b skin buffers. */
function cubeSkin(n: number, L: number) {
  const nodes: number[] = []
  const id = new Map<string, number>()
  const node = (x: number, y: number, z: number) => {
    const k = `${x},${y},${z}`
    let i = id.get(k)
    if (i == null) { i = nodes.length / 3; id.set(k, i); nodes.push((x * L) / n, (y * L) / n, (z * L) / n) }
    return i
  }
  const tris: number[] = []
  const P = (axis: number, side: number, u: number, v: number) => {
    const p = [0, 0, 0]; p[axis] = side; p[(axis + 1) % 3] = u; p[(axis + 2) % 3] = v
    return node(p[0], p[1], p[2])
  }
  for (let axis = 0; axis < 3; axis++) for (const side of [0, n]) for (let u = 0; u < n; u++) for (let v = 0; v < n; v++) {
    const a = P(axis, side, u, v), b = P(axis, side, u + 1, v), c = P(axis, side, u + 1, v + 1), d = P(axis, side, u, v + 1)
    tris.push(a, b, c, a, c, d)
  }
  return { nodes: Float32Array.from(nodes), tris: Uint32Array.from(tris) }
}

/** Non-indexed soup in skin triangle order, as MeshSkin's skinSoup builds it. */
function soup(nodes: Float32Array, tris: Uint32Array) {
  const pos = new Float32Array(tris.length * 3)
  for (let v = 0; v < tris.length; v++) for (let c = 0; c < 3; c++) pos[v * 3 + c] = nodes[tris[v] * 3 + c]
  const g = new THREE.BufferGeometry()
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3))
  return g
}

const L = 100, N = 10, h = L / N
const { nodes, tris } = cubeSkin(N, L)
const geometry = soup(nodes, tris)
;(geometry as unknown as { computeBoundsTree: typeof computeBoundsTree }).computeBoundsTree = computeBoundsTree
;(geometry as unknown as { computeBoundsTree: () => void }).computeBoundsTree()
const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ side: THREE.DoubleSide }))
mesh.raycast = acceleratedRaycast as unknown as typeof mesh.raycast

/** Rays from six views (both projections' directions) at off-grid points on each face. */
const views: { name: string; origin: [number, number, number]; dir: [number, number, number] }[] = []
const offs = [[13, 27], [51, 49], [88, 6], [33, 71]]
for (let axis = 0; axis < 3; axis++) for (const side of [0, 1]) for (const [u, v] of offs) {
  const o = [0, 0, 0]; o[axis] = side ? L + 50 : -50; o[(axis + 1) % 3] = u; o[(axis + 2) % 3] = v
  const d = [0, 0, 0]; d[axis] = side ? -1 : 1
  views.push({ name: `axis${axis}${side ? '+' : '-'} @${u},${v}`, origin: o as [number, number, number], dir: d as [number, number, number] })
}
// an oblique (isometric-like) view
views.push({ name: 'iso', origin: [150, 140, 160], dir: [-1, -1, -1] })

test('bvh re-sorts the soup index, so faceIndex no longer addresses the soup (the F-33 cause)', () => {
  const index = geometry.getIndex()
  assert.ok(index, 'computeBoundsTree adds an index')
  let moved = 0
  for (let t = 0; t < index.count / 3; t++) if (index.getX(t * 3) !== t * 3) moved++
  assert.ok(moved > 0, 'index is re-sorted')
})

test('picked node is within one element size of the hit point from every view', () => {
  const pos = geometry.getAttribute('position').array
  let wrongWithFaceIndex = 0
  for (const view of views) {
    const ray = new THREE.Raycaster(new THREE.Vector3(...view.origin), new THREE.Vector3(...view.dir).normalize())
    const hits = ray.intersectObject(mesh, false)
    assert.ok(hits.length > 0, view.name)
    const hit = hits[0]
    const p = [hit.point.x, hit.point.y, hit.point.z]
    // hover marker: nearest corner of the hit triangle
    const corner = nearestNode(pos, p, hitCorners(hit.face!))!
    const dm = Math.hypot(corner.xyz[0] - p[0], corner.xyz[1] - p[1], corner.xyz[2] - p[2])
    assert.ok(dm <= h, `${view.name}: marker ${dm.toFixed(1)} mm from the click`)
    // picked node id through the skin triangle: same node as the marker
    const picked = nearestNode(nodes, corner.xyz, hitSkinNodes(hit.face!, tris))!
    assert.deepEqual(picked.xyz, corner.xyz, view.name)
    const dp = Math.hypot(picked.xyz[0] - p[0], picked.xyz[1] - p[1], picked.xyz[2] - p[2])
    assert.ok(dp <= h, `${view.name}: node ${picked.id} ${dp.toFixed(1)} mm from the click`)
    // the old faceIndex lookup
    const fi = hit.faceIndex!
    const old = nearestNode(pos, p, [fi * 3, fi * 3 + 1, fi * 3 + 2])!
    if (Math.hypot(old.xyz[0] - p[0], old.xyz[1] - p[1], old.xyz[2] - p[2]) > h) wrongWithFaceIndex++
  }
  assert.ok(wrongWithFaceIndex > 0, 'the old faceIndex lookup reproduces F-33 on this cube')
})

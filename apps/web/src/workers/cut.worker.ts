
/**
 * Section-cut worker: given the volume mesh connectivity, compute the visible boundary of the set of
 * elements kept on one side of a plane. Faces shared by two kept elements are interior and dropped;
 * everything else (outer skin + the jagged cut surface) is emitted as a flat-shaded triangle soup.
 */

import { inRange } from '../lib/gates.ts'

interface Block { corners: Uint32Array; nc: number; offset: number }
interface InitMsg { type: 'init'; nodes: Float32Array; blocks: Block[]; qualities: Record<string, Float32Array> }
interface CutMsg { type: 'cut'; plane: [number, number, number, number] | null; metric: string | null; id: number; isolate?: { metric: string; lo: number; hi: number } | null }

const FACES: Record<number, number[][]> = {
  4: [[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]],
  8: [[0, 1, 2, 3], [4, 7, 6, 5], [0, 4, 5, 1], [1, 5, 6, 2], [2, 6, 7, 3], [3, 7, 4, 0]],
  6: [[0, 1, 2], [3, 4, 5], [0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]],
  5: [[0, 1, 2, 3], [0, 4, 1], [1, 4, 2], [2, 4, 3], [3, 4, 0]],
}

let nodes: Float32Array
let faceNodes: Uint32Array // F x 4 (original order, 0xFFFFFFFF padding)
let faceKey: Uint32Array // F x 4 sorted
let faceElem: Uint32Array
let numFaces = 0
let numElems = 0
let elemCentroid: Float32Array
let qualities: Record<string, Float32Array> = {}

function init(m: InitMsg) {
  nodes = m.nodes
  qualities = m.qualities
  numElems = m.blocks.reduce((a, b) => a + b.corners.length / b.nc, 0)
  let F = 0
  for (const b of m.blocks) F += (b.corners.length / b.nc) * FACES[b.nc].length
  numFaces = F
  faceNodes = new Uint32Array(F * 4)
  faceKey = new Uint32Array(F * 4)
  faceElem = new Uint32Array(F)
  elemCentroid = new Float32Array(numElems * 3)
  let f = 0
  const tmp = [0, 0, 0, 0]
  for (const b of m.blocks) {
    const E = b.corners.length / b.nc
    const faces = FACES[b.nc]
    for (let e = 0; e < E; e++) {
      const base = e * b.nc
      let cx = 0, cy = 0, cz = 0
      for (let k = 0; k < b.nc; k++) {
        const n = b.corners[base + k]
        cx += nodes[n * 3]; cy += nodes[n * 3 + 1]; cz += nodes[n * 3 + 2]
      }
      const gi = b.offset + e
      elemCentroid[gi * 3] = cx / b.nc; elemCentroid[gi * 3 + 1] = cy / b.nc; elemCentroid[gi * 3 + 2] = cz / b.nc
      for (const fc of faces) {
        for (let k = 0; k < 4; k++) tmp[k] = k < fc.length ? b.corners[base + fc[k]] : 0xffffffff
        faceNodes[f * 4] = tmp[0]; faceNodes[f * 4 + 1] = tmp[1]; faceNodes[f * 4 + 2] = tmp[2]; faceNodes[f * 4 + 3] = tmp[3]
        // sorted key (padding 0xffffffff sorts last)
        const s = tmp.slice().sort((a, b2) => a - b2)
        faceKey[f * 4] = s[0]; faceKey[f * 4 + 1] = s[1]; faceKey[f * 4 + 2] = s[2]; faceKey[f * 4 + 3] = s[3]
        faceElem[f] = gi
        f++
      }
    }
  }
}

function hash4(a: number, b: number, c: number, d: number): number {
  let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b)
  h = Math.imul(h ^ (h >>> 13) ^ b, 0xc2b2ae35)
  h = Math.imul(h ^ (h >>> 16) ^ c, 0x27d4eb2f)
  h = Math.imul(h ^ (h >>> 15) ^ d, 0x165667b1)
  return (h ^ (h >>> 16)) >>> 0
}

function cut(m: CutMsg) {
  const kept = new Uint8Array(numElems)
  if (m.plane) {
    const [nx, ny, nz, d] = m.plane
    for (let e = 0; e < numElems; e++) {
      const v = nx * elemCentroid[e * 3] + ny * elemCentroid[e * 3 + 1] + nz * elemCentroid[e * 3 + 2] + d
      kept[e] = v <= 0 ? 1 : 0
    }
  } else kept.fill(1)
  const iso = m.isolate ? qualities[`q_${m.isolate.metric}`] : null
  if (m.isolate && iso) {
    const { lo, hi } = m.isolate
    for (let e = 0; e < numElems; e++) if (kept[e] && !inRange(iso[e], lo, hi)) kept[e] = 0
  }

  // open addressing hash of kept faces
  let cap = 1
  while (cap < numFaces * 2) cap <<= 1
  const mask = cap - 1
  const slotFace = new Int32Array(cap).fill(-1)
  const slotCount = new Uint8Array(cap)
  let candidates = 0
  for (let f = 0; f < numFaces; f++) {
    if (!kept[faceElem[f]]) continue
    const k0 = faceKey[f * 4], k1 = faceKey[f * 4 + 1], k2 = faceKey[f * 4 + 2], k3 = faceKey[f * 4 + 3]
    let s = hash4(k0, k1, k2, k3) & mask
    for (;;) {
      const g = slotFace[s]
      if (g < 0) { slotFace[s] = f; slotCount[s] = 1; candidates++; break }
      if (faceKey[g * 4] === k0 && faceKey[g * 4 + 1] === k1 && faceKey[g * 4 + 2] === k2 && faceKey[g * 4 + 3] === k3) { slotCount[s]++; break }
      s = (s + 1) & mask
    }
  }
  // emit boundary faces (count == 1)
  const q = m.metric ? qualities[`q_${m.metric}`] : null
  const pos: number[] = []
  const bary: number[] = []
  const qual: number[] = []
  const elem: number[] = []
  const pushTri = (a: number, b: number, c: number, hide: 0 | 1 | 2 | -1, e: number) => {
    for (const n of [a, b, c]) { pos.push(nodes[n * 3], nodes[n * 3 + 1], nodes[n * 3 + 2]) }
    // barycentric with optional hidden edge (component forced to 1 across the triangle)
    const B = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    for (let k = 0; k < 3; k++) { const v = B[k].slice(); if (hide >= 0) v[hide] = 1; bary.push(v[0], v[1], v[2]) }
    const qv = q ? q[e] : 0
    qual.push(qv, qv, qv)
    elem.push(e, e, e)
  }
  for (let s = 0; s < cap; s++) {
    if (slotFace[s] < 0 || slotCount[s] !== 1) continue
    const f = slotFace[s]
    const e = faceElem[f]
    const n0 = faceNodes[f * 4], n1 = faceNodes[f * 4 + 1], n2 = faceNodes[f * 4 + 2], n3 = faceNodes[f * 4 + 3]
    if (n3 === 0xffffffff) pushTri(n0, n1, n2, -1, e)
    else { pushTri(n0, n1, n2, 1, e); pushTri(n0, n2, n3, 2, e) }
  }
  const out = { type: 'cut', id: m.id, positions: new Float32Array(pos), bary: new Float32Array(bary), quality: new Float32Array(qual), elem: new Uint32Array(elem), kept: kept.reduce((a, b) => a + b, 0), candidates }
  ;(self as unknown as Worker).postMessage(out, [out.positions.buffer, out.bary.buffer, out.quality.buffer, out.elem.buffer])
}

self.onmessage = (ev: MessageEvent<InitMsg | CutMsg>) => {
  const m = ev.data
  if (m.type === 'init') { init(m); (self as unknown as Worker).postMessage({ type: 'ready', faces: numFaces, elements: numElems }) }
  else if (m.type === 'cut') cut(m)
}

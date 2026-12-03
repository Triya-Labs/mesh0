/** Box selection on the display tessellation (pure, no React or three.js, so it runs in Node tests).
 *
 * Ansys semantics: a box dragged left to right is a window and selects entities that lie entirely inside it; a box
 * dragged right to left is a crossing box and selects anything inside it or crossing its border. Entities are tested
 * by their projected tessellation: face triangles, edge polylines, vertex points, and for bodies all of their faces. */
import type { Tessellation } from './m0b.ts'
import type { EntityRef, GeometryTopology } from './types.ts'
import { MODE_DIM, visibleEntities, type PickMode } from './selectionTools.ts'

export interface Rect { x0: number; y0: number; x1: number; y1: number }
/** World point to screen pixels, or null when it is behind the camera. */
export type Projector = (x: number, y: number, z: number) => [number, number] | null
/** True for world points removed by the section cut. */
export type Clipper = (x: number, y: number, z: number) => boolean

export interface BoxSelectInput {
  topology: GeometryTopology
  tessellation: Tessellation
  mode: PickMode
  rect: Rect
  /** true: crossing (right to left); false: window (left to right) */
  crossing: boolean
  project: Projector
  clipped?: Clipper
  hiddenBodies?: number[]
}

/** Window when dragged left to right, crossing when right to left. */
export const isCrossing = (startX: number, endX: number) => endX < startX

function norm(r: Rect): Rect {
  return { x0: Math.min(r.x0, r.x1), y0: Math.min(r.y0, r.y1), x1: Math.max(r.x0, r.x1), y1: Math.max(r.y0, r.y1) }
}

const inside = (r: Rect, p: number[]) => p[0] >= r.x0 && p[0] <= r.x1 && p[1] >= r.y0 && p[1] <= r.y1

/** Segment a-b meets the rectangle (Liang-Barsky clip). */
export function segmentHitsRect(r: Rect, a: number[], b: number[]): boolean {
  if (inside(r, a) || inside(r, b)) return true
  let t0 = 0, t1 = 1
  const dx = b[0] - a[0], dy = b[1] - a[1]
  const tests: [number, number][] = [[-dx, a[0] - r.x0], [dx, r.x1 - a[0]], [-dy, a[1] - r.y0], [dy, r.y1 - a[1]]]
  for (const [p, q] of tests) {
    if (p === 0) { if (q < 0) return false; continue }
    const t = q / p
    if (p < 0) { if (t > t1) return false; if (t > t0) t0 = t } else { if (t < t0) return false; if (t < t1) t1 = t }
  }
  return t0 <= t1
}

/** Triangle a-b-c meets the rectangle: a corner inside, an edge crossing, or the rectangle inside the triangle. */
export function triangleHitsRect(r: Rect, a: number[], b: number[], c: number[]): boolean {
  if (segmentHitsRect(r, a, b) || segmentHitsRect(r, b, c) || segmentHitsRect(r, c, a)) return true
  // rectangle fully inside the triangle: test one rectangle corner
  const p = [r.x0, r.y0]
  const s = (u: number[], v: number[], w: number[]) => (v[0] - u[0]) * (w[1] - u[1]) - (v[1] - u[1]) * (w[0] - u[0])
  const d1 = s(a, b, p), d2 = s(b, c, p), d3 = s(c, a, p)
  return !((d1 < 0 || d2 < 0 || d3 < 0) && (d1 > 0 || d2 > 0 || d3 > 0))
}

type Verdict = { any: boolean; all: boolean; seen: boolean }

/** Entities selected by the box, in tag order. */
export function boxSelect(inp: BoxSelectInput): EntityRef[] {
  const { topology, tessellation: tess, mode, crossing, project, clipped } = inp
  const r = norm(inp.rect)
  const vis = visibleEntities(topology, inp.hiddenBodies ?? [])
  const b = tess.buffers
  const cache = new Map<string, number[] | null>()
  const proj = (P: Float32Array, i: number): number[] | null => {
    const k = `${P === b.positions ? 'f' : P === b.edgePositions ? 'e' : 'v'}${i}`
    if (cache.has(k)) return cache.get(k)!
    const x = P[i * 3], y = P[i * 3 + 1], z = P[i * 3 + 2]
    const s = clipped?.(x, y, z) ? null : project(x, y, z)
    cache.set(k, s)
    return s
  }
  const verdicts = new Map<number, Verdict>()
  const mark = (tag: number, hit: boolean, contained: boolean) => {
    let v = verdicts.get(tag)
    if (!v) verdicts.set(tag, (v = { any: false, all: true, seen: false }))
    v.seen = true
    if (hit) v.any = true
    if (!contained) v.all = false
  }

  const dim = MODE_DIM[mode]
  if (dim >= 2) {
    // faces: test every triangle (window: all three corners inside; crossing: triangle meets the rectangle)
    const P = b.positions as Float32Array
    const I = b.indices as Uint32Array
    const F = b.faceId as Uint32Array
    for (let t = 0; t < I.length; t += 3) {
      const f = F[I[t]]
      if (!vis.faces.has(f)) continue
      const a = proj(P, I[t]), bb = proj(P, I[t + 1]), c = proj(P, I[t + 2])
      if (!a || !bb || !c) { if (a || bb || c) mark(f, false, false); continue }
      const contained = inside(r, a) && inside(r, bb) && inside(r, c)
      mark(f, contained || (crossing && triangleHitsRect(r, a, bb, c)), contained)
    }
  } else if (dim === 1) {
    const P = b.edgePositions as Float32Array
    const E = b.edgeId as Uint32Array
    for (let v = 0; v + 1 < E.length; v += 2) {
      const e = E[v]
      if (!vis.edges.has(e)) continue
      const a = proj(P, v), c = proj(P, v + 1)
      if (!a || !c) { if (a || c) mark(e, false, false); continue }
      const contained = inside(r, a) && inside(r, c)
      mark(e, contained || (crossing && segmentHitsRect(r, a, c)), contained)
    }
  } else {
    const P = b.vertexPositions as Float32Array
    const T = b.vertexTag as Uint32Array
    for (let v = 0; v < T.length; v++) {
      if (!vis.vertices.has(T[v])) continue
      const a = proj(P, v)
      const hit = !!a && inside(r, a)
      mark(T[v], hit, hit)
    }
  }

  const pickTag = (v: Verdict | undefined) => !!v && v.seen && (crossing ? v.any : v.all && v.any)
  if (dim === 3) {
    const out: EntityRef[] = []
    for (const body of topology.bodies) {
      if (!vis.bodies.has(body.tag)) continue
      const vs = body.face_tags.map((f) => verdicts.get(f)).filter((v): v is Verdict => !!v && v.seen)
      if (!vs.length) continue
      const ok = crossing ? vs.some((v) => v.any) : vs.every((v) => v.all) && vs.some((v) => v.any)
      if (ok) out.push({ dim: 3, tag: body.tag })
    }
    return out
  }
  return [...verdicts.entries()].filter(([, v]) => pickTag(v)).map(([tag]) => tag).sort((a, c) => a - c).map((tag) => ({ dim, tag }))
}

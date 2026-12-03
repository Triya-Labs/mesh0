/** Measure job: minimum distance and angle between two entities (twin of worker/measure_worker.py). Re-imports the
 * geometry with the same deterministic sequence as the geometry job, so the tags are the topology's. */
import type { EntityRef, HealingSettings, Measurement, SplitOperation } from '../lib/types.ts'
import { entities, silentEmitter, type Gmsh } from './gmsh.ts'
import { initGmsh, loadGeometry } from './geometryIo.ts'
import { writeSource } from './geometry.ts'

/** Unit normal (faces) or tangent (edges) at the point of the entity closest to xyz; null for points and bodies. */
function direction(gmsh: Gmsh, dim: number, tag: number, xyz: number[]): number[] | null {
  if (dim !== 1 && dim !== 2) return null
  let v: number[]
  try {
    const uv = [...gmsh.model.getParametrization(dim, tag, xyz).parametricCoord]
    v = dim === 2 ? [...gmsh.model.getNormal(tag, uv).normals] : [...gmsh.model.getDerivative(1, tag, uv).derivatives].slice(0, 3)
  } catch {
    return null
  }
  const n = Math.hypot(v[0], v[1], v[2])
  return n > 1e-300 ? v.map((c) => c / n) : null
}

/** Minimum distance between two entities, and the angle between them where both have a direction: between two faces
 * their normals, two edges their tangents (both at the closest points), an edge and a face the edge's angle to the
 * face. Directions are undirected, so the angle is reported in [0, 90] degrees. */
export function measure(gmsh: Gmsh, a: EntityRef, b: EntityRef): Measurement {
  for (const e of [a, b]) {
    if (!entities(gmsh, e.dim).some(([, t]) => t === e.tag)) throw new Error(`No entity of dimension ${e.dim} with tag ${e.tag}`)
  }
  const d = gmsh.model.occ.getDistance(a.dim, a.tag, b.dim, b.tag)
  const pa = [d.x1, d.y1, d.z1], pb = [d.x2, d.y2, d.z2]
  const da = direction(gmsh, a.dim, a.tag, pa), db = direction(gmsh, b.dim, b.tag, pb)
  let angle: number | null = null
  if (da && db) {
    const c = Math.min(1, Math.abs(da[0] * db[0] + da[1] * db[1] + da[2] * db[2]))
    angle = (Math.acos(c) * 180) / Math.PI
    if ((a.dim === 1) !== (b.dim === 1)) angle = 90 - angle // an edge against a face: its angle to the plane
  }
  return { a, b, distance: d.distance, point_a: pa, point_b: pb, angle_deg: angle }
}

export interface MeasureInput { filename: string; source: Uint8Array; healing: HealingSettings; a: EntityRef; b: EntityRef; operations?: SplitOperation[] }

export function runMeasure(gmsh: Gmsh, input: MeasureInput): Measurement {
  initGmsh(gmsh, 1)
  try {
    gmsh.model.add('measure')
    loadGeometry(gmsh, writeSource(gmsh, input.filename, input.source), input.healing, silentEmitter, false, input.operations ?? [])
    return measure(gmsh, input.a, input.b)
  } finally {
    try { gmsh.finalize() } catch { /* already finalised */ }
  }
}

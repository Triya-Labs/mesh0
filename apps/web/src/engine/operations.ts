/** Geometry operations replayed after every import (twin of services/mesher/mesh0_mesher/worker/operations.py).
 *
 * The operations are an ordered list in the mesh settings. Geometry, estimate and mesh jobs all import the source again,
 * so each replays the list right after healing and the entity tags stay identical in every job. An operation names its
 * body by tag and fingerprint and finds it again with the matcher of remap.ts. Split fragments the body with a planar
 * face through `point` with normal `normal`; both halves are kept and share the cut face, or only one side. */
import type { EntityRef, Fingerprint, OperationStatus, SplitOperation } from '../lib/types.ts'
import { bbox, entities, flatten, mass, pairs, type Gmsh } from './gmsh.ts'
import { sameEntity, scaleFingerprint } from './remap.ts'

function center(gmsh: Gmsh, dim: number, tag: number): number[] {
  try {
    const c = gmsh.model.occ.getCenterOfMass(dim, tag)
    return [c.x, c.y, c.z]
  } catch {
    const b = bbox(gmsh, dim, tag)
    return [(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2]
  }
}

function bodyFingerprint(gmsh: Gmsh, tag: number): Fingerprint {
  return { type: 'Volume', centroid: center(gmsh, 3, tag), size: mass(gmsh, 3, tag), bbox: bbox(gmsh, 3, tag) }
}

function modelDiag(gmsh: Gmsh): number {
  try {
    const b = bbox(gmsh, -1, -1)
    return Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) || 1.0
  } catch {
    return 1.0
  }
}

/** Find the body an operation refers to in the current model (same rules as remap.matchRef). */
export function resolveBody(gmsh: Gmsh, ref: Partial<EntityRef>, ratio = 1.0): [string, number | null, number[]] {
  const tag = Number(ref.tag ?? -1)
  const fp = scaleFingerprint(ref.fingerprint ?? null, 3, ratio)
  const vols = entities(gmsh, 3).map(([, t]) => t)
  if (!fp) return vols.includes(tag) ? ['kept', tag, []] : ['unmatched', null, []]
  const diag = modelDiag(gmsh)
  if (vols.includes(tag) && sameEntity(fp, bodyFingerprint(gmsh, tag), diag)) return ['kept', tag, []]
  const cands = vols.filter((t) => sameEntity(fp, bodyFingerprint(gmsh, t), diag))
  if (cands.length === 1) return ['remapped', cands[0], []]
  if (cands.length > 1) return ['ambiguous', null, cands.sort((a, b) => a - b)]
  return ['unmatched', null, []]
}

function unit(v: number[]): number[] | null {
  const n = v.length === 3 ? Math.hypot(v[0], v[1], v[2]) : 0
  return n > 1e-12 ? v.map((c) => c / n) : null
}

/** A square face of side 2*half in the plane (point, normal), centred on the projection of `c`. */
function planeFace(gmsh: Gmsh, point: number[], normal: number[], c0: number[], half: number): number {
  const occ = gmsh.model.occ
  const d = (c0[0] - point[0]) * normal[0] + (c0[1] - point[1]) * normal[1] + (c0[2] - point[2]) * normal[2]
  const c = c0.map((v, i) => v - d * normal[i])
  const face = occ.addRectangle(-half, -half, 0, 2 * half, 2 * half)
  const ax = [-normal[1], normal[0], 0] // z x n
  const s = Math.hypot(ax[0], ax[1])
  if (s > 1e-12) occ.rotate([2, face], 0, 0, 0, ax[0], ax[1], ax[2], Math.atan2(s, normal[2]))
  else if (normal[2] < 0) occ.rotate([2, face], 0, 0, 0, 1, 0, 0, Math.PI)
  occ.translate([2, face], c[0], c[1], c[2])
  return face
}

const status = (id: string, s: string, message = ''): OperationStatus => ({ id, status: s, body_tag: null, candidates: [], pieces: [], message })

export function splitBody(gmsh: Gmsh, op: SplitOperation, scale = 1.0): OperationStatus {
  const occ = gmsh.model.occ
  const ratio = scale / (op.scale || 1.0)
  const [st, tag, cands] = resolveBody(gmsh, op.body ?? {}, ratio)
  const res: OperationStatus = { id: op.id ?? '', status: st, body_tag: tag, candidates: cands, pieces: [], message: '' }
  if (tag === null) {
    res.message = st === 'unmatched' ? 'The body to split was not found in this geometry.' : 'More than one body looks like the one to split.'
    return res
  }
  const n = unit((op.normal ?? []).map(Number))
  const p = (op.point ?? []).map((v) => Number(v) * ratio)
  if (!n || p.length !== 3) return { ...res, status: 'invalid', message: 'The split plane needs a point and a non-zero normal.' }
  const bb = bbox(gmsh, 3, tag)
  const half = Math.hypot(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]) || 1.0
  const face = planeFace(gmsh, p, n, [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2], half)
  const { outDimTagsMap } = occ.fragment([3, tag], [2, face])
  occ.synchronize()
  let pieces = pairs(outDimTagsMap[0] ?? []).filter(([d]) => d === 3).map(([, t]) => t)
  // the parts of the plane outside the body are not geometry
  const leftovers = pairs(outDimTagsMap[1] ?? []).filter(([d, t]) => d === 2 && gmsh.model.getAdjacencies(2, t).upward.length === 0)
  if (leftovers.length) {
    occ.remove(flatten(leftovers), true)
    occ.synchronize()
  }
  if (pieces.length < 2) return { ...res, status: 'missed', pieces, body_tag: pieces.length ? pieces[0] : tag, message: 'The plane does not cut the body.' }
  if (op.keep === 'positive' || op.keep === 'negative') {
    const side = (t: number) => { const c = center(gmsh, 3, t); return (c[0] - p[0]) * n[0] + (c[1] - p[1]) * n[1] + (c[2] - p[2]) * n[2] }
    const drop = pieces.filter((t) => (side(t) > 0) !== (op.keep === 'positive'))
    if (drop.length && drop.length < pieces.length) {
      occ.remove(flatten(drop.map((t) => [3, t])), true)
      occ.synchronize()
      pieces = pieces.filter((t) => !drop.includes(t))
    }
  }
  return { ...res, status: st === 'kept' ? 'applied' : st, pieces: pieces.sort((a, b) => a - b) }
}

/** Replay the operations on the current (OpenCASCADE) model; one status per operation. */
export function applyOperations(gmsh: Gmsh, ops: SplitOperation[], log: (text: string, level?: 'info' | 'warning') => void = () => {}, scale = 1.0): OperationStatus[] {
  const out: OperationStatus[] = []
  for (const op of ops) {
    if (op.enabled === false) { out.push(status(op.id ?? '', 'disabled')); continue }
    let r: OperationStatus
    try {
      r = (op.kind ?? 'split') === 'split' ? splitBody(gmsh, op, scale) : status(op.id ?? '', 'invalid', `Unknown operation ${op.kind}`)
    } catch (e) {
      r = status(op.id ?? '', 'failed', `${e instanceof Error ? e.constructor.name : 'Error'}: ${e instanceof Error ? e.message : String(e)}`)
    }
    if (!['applied', 'remapped', 'disabled'].includes(r.status)) log(`Operation '${op.name ?? 'Split'}': ${r.message || r.status}`, 'warning')
    out.push(r)
  }
  return out
}

/** gmsh-wasm handle and the small adapters the engine needs on top of its flat C-API binding. */
import type { Gmsh as GmshApi, GmshFS } from '@loumalouomega/gmsh-wasm'

/** The loaded module: the gmsh API plus Emscripten's in-memory filesystem. */
export type Gmsh = GmshApi & { FS: GmshFS & { mkdirTree(path: string): void } }
export type DimTag = [number, number]

/** gmsh-wasm returns (dim, tag) vectors flattened; this pairs them up like the Python API does. */
export function pairs(flat: ArrayLike<number>): DimTag[] {
  const out: DimTag[] = []
  for (let i = 0; i + 1 < flat.length; i += 2) out.push([flat[i], flat[i + 1]])
  return out
}

export function flatten(dimTags: DimTag[]): number[] {
  const out: number[] = []
  for (const [d, t] of dimTags) out.push(d, t)
  return out
}

export function entities(gmsh: Gmsh, dim = -1): DimTag[] {
  return pairs(gmsh.model.getEntities(dim).dimTags)
}

export function tagsOf(gmsh: Gmsh, dim: number): number[] {
  return entities(gmsh, dim).map(([, t]) => t)
}

export function boundary(gmsh: Gmsh, dimTags: DimTag[], combined = true, oriented = true, recursive = false): DimTag[] {
  return pairs(gmsh.model.getBoundary(flatten(dimTags), combined, oriented, recursive).outDimTags)
}

export function bbox(gmsh: Gmsh, dim: number, tag: number): number[] {
  const b = gmsh.model.getBoundingBox(dim, tag)
  return [b.xmin, b.ymin, b.zmin, b.xmax, b.ymax, b.zmax]
}

export function mass(gmsh: Gmsh, dim: number, tag: number): number {
  try {
    return gmsh.model.occ.getMass(dim, tag).mass
  } catch {
    return 0
  }
}

/** Sorted unique absolute tags of (dim, tag) pairs. */
export function uniqueAbsTags(dimTags: DimTag[]): number[] {
  return [...new Set(dimTags.map(([, t]) => Math.abs(t)))].sort((a, b) => a - b)
}

/** Messages and progress sent from the engine to whoever runs it (worker, test). */
export interface Emitter {
  progress(value: number, phase: string, message?: string): void
  log(text: string, level?: 'info' | 'warning' | 'error' | 'debug'): void
}

export const silentEmitter: Emitter = { progress() {}, log() {} }

export class JobError extends Error {}

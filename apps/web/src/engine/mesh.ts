/** Mesh job: geometry -> settings -> gmsh -> quality/statistics -> viewer buffers -> solver exports
 * (twin of worker/mesh_worker.py). */
import type { EntityRef, MeshGates, MeshSettings, QualityMetric, WorstElement } from '../lib/types.ts'
import { pack, type PackBuffer } from './binary.ts'
import { CCX_SUPPORTED, FACES, FAMILY, FaceTable, GMSH_TYPES, PYRAMID_TYPES, WEDGE_QUADS, bilinearCentreEquation, diagonalRotation, faceCentreEquation, hexFormulationWarning, solverType, sortedKey, splitPyramidsCentre, splitPyramidsQuadratic, toAbaqus, unsupportedTypes } from './elements.ts'
import { bbox, boundary, entities, flatten, mass, tagsOf, uniqueAbsTags, type DimTag, type Emitter, type Gmsh } from './gmsh.ts'
import { errorText, initGmsh, loadGeometry, modelBbox, type ImportNotes } from './geometryIo.ts'
import { writeSource } from './geometry.ts'
import { renamed, writeInp, type InpBlock } from './inpWriter.ts'
import type { Tie } from './groups.ts'
import { computeMetrics, evaluateGates, gateMasks, gateSummary, nodeChecks, summarize, worstElements, type MetricArrays } from './quality.ts'
import { reportIntersections } from './intersect.ts'
import { resolveScopedControls } from './scopedControls.ts'
import { algorithm3dFor, applyGlobal, buildFields, runsDeterministic, threadsFor, findProximity, layerHeights, proximityFloorNotes, proximityLimit, resolveSizes, sizeFloor, type ProximityPair, type Sizes } from './sizing.ts'

export const EXPORTS = { inp: 'mesh.inp', msh: 'mesh.msh', vtk: 'mesh.vtk', unv: 'mesh.unv', bdf: 'mesh.bdf' } as const
export type ExportFormat = keyof typeof EXPORTS

const MAX_LAYER_FRACTION = 0.08 // total layer thickness vs. the body's smallest extent; beyond this the offset surface self-intersects
const NO_PARENT = 0xffffffff
/** HXT in the WASM build occasionally leaves near-degenerate tets that native gmsh does not (see spikes/gmsh-wasm);
 * a tetrahedral mesh whose worst tet is below this gamma is re-meshed with Delaunay. */
export const SLIVER_GAMMA = 0.01

/** The 3D mesher failed (or left slivers); gmsh's internal state must be rebuilt before another attempt.
 * layered: the bodies that carried extruded inflation layers in the failed attempt (runMesh then retries without). */
export class VolumeMeshError extends Error {
  readonly layered: number[]
  constructor(message: string, layered: number[] = []) {
    super(message)
    this.layered = [...layered]
  }
}

/** Extruding the prism layers of a body failed. */
export class InflationError extends VolumeMeshError {}

/** The collected mesh has nodes with NaN/inf coordinates (M1-N1): nothing may be written from it. */
export class NonFiniteNodesError extends Error {
  readonly count: number
  constructor(count: number) {
    super(`${count.toLocaleString('en-US')} node${count !== 1 ? 's' : ''} ${count !== 1 ? 'have' : 'has'} non-finite coordinates; no deck was written`)
    this.count = count
  }
}

/** A solid mesh was asked of a mesh-source (STL/OBJ/OFF/PLY) import that has no closed volume (D05, D3). */
export class NoVolumeError extends Error {}

/** The refusal for a mesh source with no volume: what is wrong (open or non-manifold edges) and how to fix it
 * (twin of no_volume_message). */
export function noVolumeMessage(notes: Pick<ImportNotes, 'format' | 'mesh_shell'>): string {
  const st = notes.mesh_shell?.stats
  const fmt = (notes.format || '.stl').replace(/^\./, '').toUpperCase()
  const free = st?.free_edges ?? 0, nonman = st?.nonmanifold_edges ?? 0
  const why = free ? ` (${free.toLocaleString('en-US')} open edge${free !== 1 ? 's' : ''})`
    : nonman ? ` (${nonman.toLocaleString('en-US')} non-manifold edge${nonman !== 1 ? 's' : ''})` : ''
  return `The ${fmt} surface is not closed${why}, so it has no volume to fill with solid elements. Close the holes in the source, or mesh it as a surface.`
}

/** The volumes and every face, curve and point on their boundaries, as "dim:tag" keys. */
function ownedEntities(gmsh: Gmsh, volumes: DimTag[]): Set<string> {
  const out = new Set(volumes.map(([d, t]) => `${d}:${t}`))
  let level = volumes
  while (level.length && level[0][0] > 0) {
    const next = new Map<string, DimTag>()
    for (const [d, t] of boundary(gmsh, level, false, false)) next.set(`${d}:${Math.abs(t)}`, [d, Math.abs(t)])
    level = [...next.values()]
    for (const k of next.keys()) out.add(k)
  }
  return out
}

/** Take the entities of suppressed bodies (left out by settings.bodies) out of the sizing and inflation controls and the
 * named selections, with an "applies to a suppressed body" warning, so the stale-reference check and the field builder
 * do not report them as entities that no longer exist (C-8). A control left with no entity is switched off; a named
 * selection left empty is not written. Twin of drop_suppressed. */
export function dropSuppressed(settings: MeshSettings, suppressed: Set<string>, warnings: string[]): MeshSettings {
  if (!suppressed.size) return settings
  const split = (ents: EntityRef[]) => {
    const kept = ents.filter((e) => !suppressed.has(`${e.dim}:${e.tag}`))
    return { kept, gone: ents.length - kept.length }
  }
  const note = (kind: string, name: string, gone: number, left: number) => warnings.push(left
    ? `${kind} '${name}' partly applies to a suppressed body: ${gone} entit${gone === 1 ? 'y' : 'ies'} skipped.`
    : `${kind} '${name}' applies to a suppressed body; it is skipped.`)
  const sizing = settings.sizing_controls.map((c) => {
    const { kept, gone } = split(c.entities)
    if (!c.enabled || !gone) return c
    note('Sizing', c.name, gone, kept.length)
    return { ...c, entities: kept, enabled: kept.length > 0 }
  })
  const inflation = settings.inflation_controls.map((c) => {
    const { kept, gone } = split(c.entities)
    if (!c.enabled || !gone) return c
    note('Inflation', c.name, gone, kept.length)
    return { ...c, entities: kept, enabled: kept.length > 0 }
  })
  const selections: MeshSettings['named_selections'] = []
  for (const sel of settings.named_selections) {
    const { kept, gone } = split(sel.entities)
    if (gone) {
      note('Named selection', sel.name, gone, kept.length)
      if (!kept.length) continue
      selections.push({ ...sel, entities: kept })
    } else selections.push(sel)
  }
  return { ...settings, sizing_controls: sizing, inflation_controls: inflation, named_selections: selections }
}

/** Number of nodes (xyz triples) with a NaN or infinite coordinate. */
export function nonFiniteNodes(coords: ArrayLike<number>): number {
  let bad = 0
  for (let i = 0; i + 2 < coords.length; i += 3) if (!(Number.isFinite(coords[i]) && Number.isFinite(coords[i + 1]) && Number.isFinite(coords[i + 2]))) bad++
  return bad
}

// ----------------------------------------------------------------------------------------------
// virtual topology (compounds), twin of the block in worker/mesh_worker.py
// ----------------------------------------------------------------------------------------------

export const VT_MAX_ANGLE = 30 // degrees between neighbouring compound members (face normals, curve tangents) across their joint
const VT_SAMPLES = 5 // points sampled along each shared curve

function boundaryTags(gmsh: Gmsh, dim: number, tag: number): Set<number> {
  return new Set(boundary(gmsh, [[dim, tag]], false, false, false).map(([, t]) => Math.abs(t)))
}

/** Unit normal (face) or tangent (curve) of the entity at the point closest to xyz. */
function direction(gmsh: Gmsh, dim: number, tag: number, xyz: number[]): number[] | null {
  let v: number[]
  try {
    const par = [...gmsh.model.getParametrization(dim, tag, xyz).parametricCoord]
    v = (dim === 2 ? [...gmsh.model.getNormal(tag, par).normals] : [...gmsh.model.getDerivative(1, tag, par).derivatives]).slice(0, 3)
  } catch {
    return null
  }
  const n = Math.hypot(v[0], v[1], v[2])
  return n > 1e-300 ? v.map((x) => x / n) : null
}

/** Largest angle (degrees) between neighbouring members of a compound across the curves (faces) or points (curves)
 * they share, and whether the members form one connected patch. Directions are compared without sign (the natural
 * orientation of a CAD face is not its outward one), so the result is in [0, 90]: tangent members give ~0, a
 * 90-degree edge gives 90. */
export function compoundCrease(gmsh: Gmsh, dim: number, tags: number[]): { angle: number; connected: boolean } {
  const parent = new Map(tags.map((t) => [t, t]))
  const find = (t: number): number => { while (parent.get(t) !== t) t = parent.get(t)!; return t }
  const bnd = new Map(tags.map((t) => [t, boundaryTags(gmsh, dim, t)]))
  let worst = 0
  tags.forEach((a, i) => {
    for (const b of tags.slice(i + 1)) {
      const shared = [...bnd.get(a)!].filter((s) => bnd.get(b)!.has(s)).sort((x, y) => x - y)
      if (!shared.length) continue
      parent.set(find(a), find(b))
      for (const s of shared) {
        const pts: number[][] = []
        if (dim === 2) {
          const { min, max } = gmsh.model.getParametrizationBounds(1, s)
          const us = Array.from({ length: VT_SAMPLES }, (_, k) => min[0] + ((max[0] - min[0]) * (k + 0.5)) / VT_SAMPLES)
          const c = gmsh.model.getValue(1, s, us).coord
          for (let k = 0; k + 2 < c.length; k += 3) pts.push([c[k], c[k + 1], c[k + 2]])
        } else {
          const c = gmsh.model.getValue(0, s, []).coord
          pts.push([c[0], c[1], c[2]])
        }
        for (const p of pts) {
          const na = direction(gmsh, dim, a, p), nb = direction(gmsh, dim, b, p)
          if (!na || !nb) continue
          const dot = Math.min(1, Math.abs(na[0] * nb[0] + na[1] * nb[1] + na[2] * nb[2]))
          worst = Math.max(worst, (Math.acos(dot) * 180) / Math.PI)
        }
      }
    }
  })
  return { angle: worst, connected: new Set(tags.map(find)).size === 1 }
}

/** setCompound for every usable virtual-topology entry; returns the applied [dim, tags]. Entries whose members do not
 * touch, or meet at more than VT_MAX_ANGLE, are skipped with a warning: a virtual face across a sharp edge is not a
 * useful simplification and crashes or stalls the mesher (F-18, F-42). */
function applyVirtualTopology(gmsh: Gmsh, settings: MeshSettings, warnings: string[], emit: Emitter): [number, number[]][] {
  const applied: [number, number[]][] = []
  for (const vt of settings.virtual_topology) {
    const existing = new Set(tagsOf(gmsh, vt.dim))
    const tags = [...new Set(vt.tags.filter((t) => existing.has(t)))].sort((a, b) => a - b)
    const kind = vt.dim === 2 ? 'faces' : 'edges'
    if (tags.length < 2) {
      warnings.push(`Virtual topology '${vt.name}' ignored: it needs at least two existing ${kind}.`)
      continue
    }
    let crease = { angle: 0, connected: true }
    try {
      crease = compoundCrease(gmsh, vt.dim, tags)
    } catch (e) {
      emit.log(`Virtual topology '${vt.name}': angle check skipped (${errorText(e)})`)
    }
    if (!crease.connected) {
      warnings.push(`Virtual topology '${vt.name}' ignored: its ${kind} do not form one connected patch.`)
      continue
    }
    if (crease.angle > VT_MAX_ANGLE) {
      warnings.push(`Virtual topology '${vt.name}' ignored: its ${kind} meet at ${crease.angle.toFixed(0)}°, more than the ${VT_MAX_ANGLE.toFixed(0)}° limit. ` +
        `A virtual ${kind.slice(0, -1)} across a sharp edge distorts the mesh; it is meshed with the edge kept.`)
      continue
    }
    try {
      gmsh.model.mesh.setCompound(vt.dim, tags)
    } catch (e) {
      warnings.push(`Virtual topology '${vt.name}' ignored: ${errorText(e)}`)
      continue
    }
    applied.push([vt.dim, tags])
  }
  return applied
}

/** Curves (and points) inside the compounds: every face (curve) they bound is a member of one compound. */
export function dissolvedEntities(gmsh: Gmsh, compounds: [number, number[]][]): DimTag[] {
  const out: DimTag[] = []
  for (const [dim, tags] of compounds) {
    const members = new Set(tags)
    const below = [...new Set(tags.flatMap((m) => [...boundaryTags(gmsh, dim, m)]))].sort((a, b) => a - b)
    const inner = below.filter((t) => [...gmsh.model.getAdjacencies(dim - 1, t).upward].every((u) => members.has(u)))
    out.push(...inner.map((t): DimTag => [dim - 1, t]))
    if (dim === 2) {
      const innerSet = new Set(inner)
      const pts = [...new Set(inner.flatMap((c) => [...boundaryTags(gmsh, 1, c)]))].sort((a, b) => a - b)
      out.push(...pts.filter((p) => [...gmsh.model.getAdjacencies(0, p).upward].every((u) => innerSet.has(u))).map((p): DimTag => [0, p]))
    }
  }
  return out
}

/** gmsh (CompoundClassify=1) remeshes a compound as one patch and classifies the new elements back onto the original
 * faces, but leaves the mesh of the curves inside the compound in place: line elements on an edge that no longer exists
 * and nodes no element uses (N-2). Remove those meshes; the nodes go with purgeUnusedGmshNodes. */
function dissolveInternalEdges(gmsh: Gmsh, compounds: [number, number[]][]): number {
  const inner = dissolvedEntities(gmsh, compounds)
  for (const [d, t] of inner) gmsh.model.mesh.removeElements(d, t)
  return inner.length
}

/** Rebuild the gmsh mesh without the nodes no element (of any dimension) uses, so the .msh (and the vtk/unv/bdf derived
 * from it) carries no orphans either. Tags of the kept nodes and of every element are unchanged, so tags held elsewhere
 * (pyramid *EQUATION nodes, element-to-body maps) stay valid. Returns the number of nodes dropped. */
export function purgeUnusedGmshNodes(gmsh: Gmsh): number {
  const used = new Set<number>()
  for (const nd of gmsh.model.mesh.getElements(-1, -1).nodeTags) for (const n of nd) used.add(n)
  const all = gmsh.model.mesh.getNodes(-1, -1, false, false).nodeTags
  let unused = 0
  for (const n of all) if (!used.has(n)) unused++
  if (!unused) return 0
  const nodes: { d: number; t: number; tags: number[]; xyz: number[]; par: number[] }[] = []
  const elements: { t: number; els: ReturnType<Gmsh['model']['mesh']['getElements']> }[] = []
  for (const [d, t] of entities(gmsh)) {
    const got = gmsh.model.mesh.getNodes(d, t, false, true)
    const nt = [...got.nodeTags]
    const hasPar = (d === 1 || d === 2) && nt.length > 0 && got.parametricCoord.length === nt.length * d
    const tags: number[] = [], xyz: number[] = [], par: number[] = []
    nt.forEach((n, i) => {
      if (!used.has(n)) return
      tags.push(n)
      xyz.push(got.coord[i * 3], got.coord[i * 3 + 1], got.coord[i * 3 + 2])
      if (hasPar) for (let k = 0; k < d; k++) par.push(got.parametricCoord[i * d + k])
    })
    nodes.push({ d, t, tags, xyz, par })
    elements.push({ t, els: gmsh.model.mesh.getElements(d, t) })
  }
  gmsh.model.mesh.clear()
  for (const n of nodes) if (n.tags.length) gmsh.model.mesh.addNodes(n.d, n.t, n.tags, n.xyz, n.par)
  for (const { t, els } of elements) {
    els.elementTypes.forEach((et, k) => {
      if (els.elementTags[k].length) gmsh.model.mesh.addElementsByType(t, et, [...els.elementTags[k]], [...els.nodeTags[k]])
    })
  }
  return unused
}

/** Drop the nodes no connectivity uses; renumber the connectivities in place (keeping the order of the kept nodes) and
 * return the kept coordinates and the lookup table composed with the renumbering (-1 = dropped). Twin of
 * mesh_worker.compact_nodes. */
export function compactNodes(coords: Float64Array, lut: Int32Array, conns: Int32Array[]): { coords: Float64Array; lut: Int32Array } {
  const n = coords.length / 3
  const used = new Uint8Array(n)
  for (const c of conns) for (const v of c) used[v] = 1
  let kept = 0
  const newId = new Int32Array(n).fill(-1)
  for (let i = 0; i < n; i++) if (used[i]) newId[i] = kept++
  if (kept === n) return { coords, lut }
  for (const c of conns) for (let i = 0; i < c.length; i++) c[i] = newId[c[i]]
  const out = new Float64Array(kept * 3)
  for (let i = 0; i < n; i++) {
    const j = newId[i]
    if (j >= 0) { out[j * 3] = coords[i * 3]; out[j * 3 + 1] = coords[i * 3 + 1]; out[j * 3 + 2] = coords[i * 3 + 2] }
  }
  const lut2 = new Int32Array(lut.length)
  for (let i = 0; i < lut.length; i++) lut2[i] = lut[i] >= 0 ? newId[lut[i]] : -1
  return { coords: out, lut: lut2 }
}

/** Compact id (0-based) of a gmsh node tag; -1 when the node is not in the compact numbering. */
function nodeId(lut: Int32Array, tag: number): number {
  return tag >= 0 && tag < lut.length ? lut[tag] : -1
}

/** Volumes that carry no 3D elements after a volume mesh (open shell, failed boundary recovery, Frontal giving up). */
export function emptyVolumes(gmsh: Gmsh): number[] {
  return tagsOf(gmsh, 3).filter((v) => gmsh.model.mesh.getElements(3, v).elementTypes.length === 0)
}

/** Replace every pyramid in the gmsh mesh by tets (twin of mesh_worker._split_pyramids_in_model). CalculiX has no
 * pyramid; a deck without them has holes. Works on the model itself so that quality, viewer buffers, per-body sets and
 * the .msh all see the same elements. Linear: 4 tets around a new node on the base centre; quadratic: 2 tet10s cut along
 * one diagonal, with a mid-node on it (new, or the PYR14 base centre). New nodes are shared by the pyramids on the same
 * base. Where the base is a prism's quad face, the new node is tied to that face by an *EQUATION (bilinear / serendipity
 * centre value), so the deck stays conforming and passes the patch test. Returns the count and the equations (gmsh tags). */
export function splitPyramidsInModel(gmsh: Gmsh, order: number, warnings: string[], emit: Emitter): { count: number; equations: [number, number][][] } {
  const all = gmsh.model.mesh.getElements(3, -1)
  let count = 0
  all.elementTypes.forEach((et, k) => { if (PYRAMID_TYPES.has(et)) count += all.elementTags[k].length })
  const equations: [number, number][][] = []
  if (!count) return { count, equations }
  const key = (ids: ArrayLike<number>) => Array.from(ids).sort((x, y) => x - y).join(',')
  const prismQuads = new Set<string>()
  for (const [wt, nn] of [[6, 6], [18, 15], [13, 18]]) {
    const w = gmsh.model.mesh.getElementsByType(wt, -1).nodeTags
    for (let e = 0; e * nn < w.length; e++) for (const q of WEDGE_QUADS) prismQuads.add(key(q.map((k) => w[e * nn + k])))
  }
  const { nodeTags, coord } = gmsh.model.mesh.getNodes(-1, -1, false, false)
  const pos = new Map<number, number>()
  nodeTags.forEach((t, i) => pos.set(t, i * 3))
  const at = (n: number, d: number) => coord[pos.get(n)! + d]
  let next = gmsh.model.mesh.getMaxElementTag().maxTag + 1
  let nextNode = gmsh.model.mesh.getMaxNodeTag().maxTag + 1
  const newNodes = new Map<string, number>() // sorted base corners -> node added on that base
  const tied = new Set<number>()
  for (const v of tagsOf(gmsh, 3)) {
    const els = gmsh.model.mesh.getElements(3, v)
    els.elementTypes.forEach((et, k) => {
      if (!PYRAMID_TYPES.has(et)) return
      const nn = GMSH_TYPES[et][2]
      const conn = els.nodeTags[k]
      const E = conn.length / nn
      const extra: number[] = new Array(E)
      const addTags: number[] = []
      const addXyz: number[] = []
      for (let e = 0; e < E; e++) {
        const s = e * nn
        if (et === 14) { extra[e] = conn[s + 13]; continue } // PYR14: the base centre is the diagonal mid-node
        const kb = key([conn[s], conn[s + 1], conn[s + 2], conn[s + 3]])
        if (!newNodes.has(kb)) {
          newNodes.set(kb, nextNode)
          addTags.push(nextNode++)
          if (et === 7) for (let d = 0; d < 3; d++) addXyz.push((at(conn[s], d) + at(conn[s + 1], d) + at(conn[s + 2], d) + at(conn[s + 3], d)) / 4)
          else {
            const r = diagonalRotation(conn, s)
            for (let d = 0; d < 3; d++) addXyz.push((at(conn[s + r], d) + at(conn[s + r + 2], d)) / 2)
          }
        }
        extra[e] = newNodes.get(kb)!
      }
      if (addTags.length) gmsh.model.mesh.addNodes(3, v, addTags, addXyz)
      let tets: number[]
      let tetType = 4
      if (et === 7) {
        tets = splitPyramidsCentre(conn, extra)
        for (let e = 0; e < E; e++) {
          const b = Array.from(conn.slice(e * 5, e * 5 + 4))
          if (prismQuads.has(key(b)) && !tied.has(extra[e])) { tied.add(extra[e]); equations.push(bilinearCentreEquation(extra[e], b)) }
        }
      } else {
        tetType = 11
        const sp = splitPyramidsQuadratic(conn, nn, extra)
        tets = sp.tets
        sp.base.forEach((b, e) => {
          if (prismQuads.has(key(b)) && !tied.has(extra[e])) { tied.add(extra[e]); equations.push(faceCentreEquation(extra[e], b, sp.mids[e])) }
        })
      }
      gmsh.model.mesh.removeElements(3, v, Array.from(els.elementTags[k]))
      const n = tets.length / (tetType === 4 ? 4 : 10)
      const tags = Array.from({ length: n }, (_, i) => next + i)
      next += n
      gmsh.model.mesh.addElementsByType(v, tetType, tags, tets)
    })
  }
  const per = order === 1 ? 4 : 2
  warnings.push(`${count} pyramid element(s) from the inflation layers were split into ${per} tetrahedra each (CalculiX has no pyramid element).` +
    (equations.length ? ` ${equations.length} node(s) added on pyramid bases are tied to the neighbouring prism faces (*EQUATION) to keep the mesh conforming.` : ''))
  emit.log(`Split ${count} pyramid(s) into ${per * count} tetrahedra for CalculiX`)
  return { count, equations }
}

export interface MeshInput {
  filename: string
  source: Uint8Array
  settings: MeshSettings
  mode: 'mesh' | 'estimate'
  bodyNames: Record<number, string>
  meshName: string
  units?: string
}

export interface MeshResultSummary {
  num_nodes: number; num_elements: number; element_counts: Record<string, number>; per_body: { tag: number; name: string; elements: number }[]
  quality: QualityMetric[]; gates: MeshGates; dof: number; worst_elements: WorstElement[]; wall_seconds: number; mesh_seconds: number; cpu_cores: number; exports: string[]
  warnings: string[]; bbox: number[]; dim: number; order: number; sizes: Sizes; skin_triangles: number
  selections: { name: string; dim: number; count: number }[]
  /** what actually ran (parity metadata, F-37 / D6) */
  deterministic: boolean; threads_used: number; algorithm_3d_used: string | null; gmsh_version: string; retries: string[]
}
export interface RawEstimate { surface_elements: number; elements: number; nodes: number; volume: number; area: number; hmax: number; hmin: number }

export type MeshOutput =
  | { mode: 'mesh'; summary: MeshResultSummary; buffer: ArrayBuffer; inp: string[]; msh: Uint8Array | null; seconds: number }
  | { mode: 'estimate'; estimate: RawEstimate; warnings: string[]; seconds: number }

// ----------------------------------------------------------------------------------------------
// helpers
// ----------------------------------------------------------------------------------------------
function entitySets(gmsh: Gmsh) {
  return { face: new Set(tagsOf(gmsh, 2)), edge: new Set(tagsOf(gmsh, 1)), vol: new Set(tagsOf(gmsh, 3)), vertex: new Set(tagsOf(gmsh, 0)) }
}

const PARALLEL = 0.7 // |cos| for "facing each other" (sizing.ts PROXIMITY_PARALLEL)
type Vec = [number, number, number]
const sub = (p: number[], q: number[]): Vec => [p[0] - q[0], p[1] - q[1], p[2] - q[2]]
const add = (p: number[], q: number[], k = 1): Vec => [p[0] + k * q[0], p[1] + k * q[1], p[2] + k * q[2]]
const dot3 = (p: number[], q: number[]) => p[0] * q[0] + p[1] * q[1] + p[2] * q[2]
const norm3 = (p: number[]) => Math.hypot(p[0], p[1], p[2])

function unitNormal(gmsh: Gmsh, f: number, xyz: number[]): Vec | null {
  try {
    const uv = Array.from(gmsh.model.getParametrization(2, f, xyz).parametricCoord)
    const n = Array.from(gmsh.model.getNormal(f, uv).normals).slice(0, 3)
    const l = norm3(n)
    return l > 0 ? [n[0] / l, n[1] / l, n[2] / l] : null
  } catch {
    return null
  }
}

/** n turned to point out of body v at p (material behind it), by testing the points p -/+ eps n (twin of _outward). */
function outward(gmsh: Gmsh, v: number, p: number[], n: Vec, eps: number): Vec | null {
  const inner = gmsh.model.isInside(3, v, add(p, n, -eps)), outer = gmsh.model.isInside(3, v, add(p, n, eps))
  if (inner && !outer) return n
  if (outer && !inner) return [-n[0], -n[1], -n[2]]
  return null
}

/** Smallest radius of curvature among the given faces of body v where the surface curves around the body's inside
 * (an outer fillet, a boss, the outside of a tube): inward offsets converge there and cross once the stack is thicker
 * than the radius (twin of mesh_worker.convex_radius). The side of the centre is found geometrically: of p -/+ r n_out,
 * the centre is the one that stays at distance r from a second point of the face along the principal direction. */
export function convexRadius(gmsh: Gmsh, v: number, faces: number[]): number | null {
  let best: number | null = null
  for (const f of faces) {
    if (gmsh.model.getType(2, f).entityType === 'Plane') continue
    let uv: number[], c: ReturnType<Gmsh['model']['getPrincipalCurvatures']>, xyz: number[], nrm: number[]
    try {
      const { min, max } = gmsh.model.getParametrizationBounds(2, f)
      uv = []
      for (const i of [1, 2, 3]) for (const j of [1, 2, 3]) uv.push(min[0] + ((max[0] - min[0]) * i) / 4, min[1] + ((max[1] - min[1]) * j) / 4)
      c = gmsh.model.getPrincipalCurvatures(f, uv)
      xyz = Array.from(gmsh.model.getValue(2, f, uv).coord)
      nrm = Array.from(gmsh.model.getNormal(f, uv).normals)
    } catch {
      continue
    }
    for (let i = 0; i < uv.length / 2; i++) {
      const p = xyz.slice(3 * i, 3 * i + 3)
      for (const [k, d] of [[c.curvatureMax[i], Array.from(c.directionMax).slice(3 * i, 3 * i + 3)], [c.curvatureMin[i], Array.from(c.directionMin).slice(3 * i, 3 * i + 3)]] as [number, number[]][]) {
        if (!Number.isFinite(k) || Math.abs(k) < 1e-12 || (best !== null && 1 / Math.abs(k) >= best)) continue
        const r = 1 / Math.abs(k)
        const n0 = nrm.slice(3 * i, 3 * i + 3)
        const n = outward(gmsh, v, p, [n0[0], n0[1], n0[2]], 1e-3 * r)
        const dl = norm3(d)
        if (!n || dl === 0) continue
        let q: number[]
        try {
          q = Array.from(gmsh.model.getClosestPoint(2, f, add(p, d, (0.3 * r) / dl)).closestCoord).slice(0, 3)
        } catch {
          continue
        }
        const cIn = add(p, n, -r), cOut = add(p, n, r)
        if (Math.abs(norm3(sub(cIn, q)) - r) < Math.abs(norm3(sub(cOut, q)) - r)) best = r
      }
    }
  }
  return best
}

/** Thicknesses of the walls of body v that touch a selected face: proximity pairs whose faces face away from each other
 * with material between them (twin of mesh_worker.wall_gaps). A slot or a step does not limit inward layers. */
export function wallGaps(gmsh: Gmsh, v: number, faces: number[], proximity: ProximityPair[]): number[] {
  const sel = new Set(faces)
  const mine = new Set(uniqueAbsTags(boundary(gmsh, [[3, v]], false, false, false)))
  const out: number[] = []
  for (const [a, b, gap] of proximity) {
    if ((!sel.has(a) && !sel.has(b)) || !mine.has(a) || !mine.has(b)) continue
    try {
      const r = gmsh.model.occ.getDistance(2, a, 2, b)
      const pa = [r.x1, r.y1, r.z1], pb = [r.x2, r.y2, r.z2]
      const na = unitNormal(gmsh, a, pa), nb = unitNormal(gmsh, b, pb)
      if (!na || !nb || dot3(na, nb) > -PARALLEL) continue // facing the same way: a step, not a wall
      const { min, max } = gmsh.model.getParametrizationBounds(2, a)
      const ca = Array.from(gmsh.model.getValue(2, a, [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2]).coord).slice(0, 3)
      const cb = Array.from(gmsh.model.getClosestPoint(2, b, ca).closestCoord).slice(0, 3)
      const mid = norm3(sub(cb, ca)) <= 1.5 * gap ? add(ca, sub(cb, ca), 0.5) : add(pa, sub(pb, pa), 0.5)
      if (gmsh.model.isInside(3, v, mid)) out.push(gap)
    } catch {
      continue
    }
  }
  return out
}

/** The local thickness cap of the layer stack on body v (D7) and its reason (twin of mesh_worker.layer_limit). */
export function layerLimit(gmsh: Gmsh, v: number, faces: number[], proximity: ProximityPair[]): [number, string] | null {
  const out: [number, string][] = []
  const gaps = wallGaps(gmsh, v, faces, proximity)
  if (gaps.length) out.push([Math.min(...gaps) / 2, `half the thinnest wall between its faces (${fmt4(Math.min(...gaps))})`])
  const r = convexRadius(gmsh, v, faces)
  if (r !== null) out.push([r, `the smallest radius of a curved face the layers grow into (${fmt4(r)})`])
  return out.length ? out.reduce((m, x) => (x[0] < m[0] ? x : m)) : null
}

export interface LayerPlan { faces: number[]; heights: number[]; layers: number; controls: string[] }

/** Decide per body, before anything is meshed, whether its prism_layers controls are extruded or fall back to graded
 * near-wall refinement (twin of mesh_worker._plan_inflation). Fallbacks map a control id to its graded wall size: null
 * (the first-layer thickness) for a face-scoped control, the layer stack's height (never below hmin) for a
 * body-scoped one, whose whole surface would otherwise be refined to the first-layer thickness. */
export function planInflation(gmsh: Gmsh, settings: MeshSettings, diag: number, hmin: number, warnings: string[]): { plan: Map<number, LayerPlan>; fallbacks: Map<string, number | null> } {
  const plan = new Map<number, LayerPlan>()
  const fallbacks = new Map<string, number | null>()
  const controls = settings.inflation_controls.filter((c) => c.enabled && c.method === 'prism_layers')
  if (!controls.length) return { plan, fallbacks }
  let proximity: ProximityPair[] | null = null
  const scope = new Map(controls.map((c) => [c.id, c.scope]))
  const stacks = new Map(controls.map((c) => { const h = layerHeights(c.first_layer_thickness, c.growth_rate, c.num_layers); return [c.id, h[h.length - 1]] }))
  const fall = (ids: string[]): string => {
    for (const i of ids) fallbacks.set(i, scope.get(i) === 'body' ? Math.max(stacks.get(i)!, hmin) : null)
    const walls = [...new Set(ids.map((i) => fallbacks.get(i)).filter((w): w is number => w != null))].sort((x, y) => x - y)
    return walls.length ? ` (near-wall size ${walls.map(fmt4).join(', ')}: the layer stack's height or the global minimum size)` : ''
  }
  for (const v of tagsOf(gmsh, 3)) {
    const vfaces = uniqueAbsTags(boundary(gmsh, [[3, v]], false, false, false))
    let sel: number[] = []
    let first: number | null = null, growth = 1, nlay = 1
    const used: string[] = []
    for (const c of controls) {
      const bodyScoped = c.scope === 'body' && c.entities.some((e) => e.dim === 3 && e.tag === v)
      const faceScoped = c.scope === 'faces' ? c.entities.filter((e) => e.dim === 2 && vfaces.includes(e.tag)).map((e) => e.tag) : []
      if (!bodyScoped && !faceScoped.length) continue
      sel = bodyScoped ? vfaces : [...sel, ...faceScoped]
      used.push(c.id)
      if (first === null) { first = c.first_layer_thickness; growth = c.growth_rate; nlay = c.num_layers }
    }
    sel = [...new Set(sel)].sort((a, b) => a - b)
    if (!sel.length || first === null) continue
    // faces shared with another body (conformal interfaces) cannot carry one-sided prism layers
    const shared = sel.filter((f) => gmsh.model.getAdjacencies(2, f).upward.length > 1)
    if (shared.length) {
      warnings.push(`Body ${v}: ${shared.length} interface face(s) shared with another body were excluded from the inflation layers.`)
      sel = sel.filter((f) => !shared.includes(f))
      if (!sel.length) { fall(used); continue }
    }
    if (sel.length !== vfaces.length) {
      warnings.push(`Body ${v}: inflation on a subset of faces uses graded near-wall refinement (extruded prism layers need the whole body surface).`)
      fall(used)
      continue
    }
    const heights = layerHeights(first, growth, nlay)
    const stack = heights[heights.length - 1]
    const bb = bbox(gmsh, 3, v)
    const extent = Math.min(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2])
    if (stack > MAX_LAYER_FRACTION * extent) {
      warnings.push(`Body ${v}: total inflation thickness ${fmt4(stack)} exceeds ${Math.round(MAX_LAYER_FRACTION * 100)}% of the body's smallest extent ` +
        `(${fmt4(extent)}); prism layers would self-intersect, so graded near-wall refinement was used instead${fall(used)}.`)
      continue
    }
    // local cap (D7): layers grown from facing walls meet in the middle, inward offsets of a convex face cross at its centre
    proximity ??= findProximity(gmsh, 2 * Math.max(...stacks.values()) * (1 + 1e-6), diag)
    const lim = layerLimit(gmsh, v, sel, proximity)
    if (lim && stack > lim[0]) {
      warnings.push(`Body ${v}: total inflation thickness ${fmt4(stack)} exceeds ${lim[1]}; prism layers would collide there, ` +
        `so graded near-wall refinement was used instead${fall(used)}.`)
      continue
    }
    plan.set(v, { faces: sel, heights, layers: nlay, controls: used })
  }
  return { plan, fallbacks }
}

/** Settings whose prism_layers controls in fallbacks become graded near-wall refinement (twin of with_graded). */
export function withGraded(settings: MeshSettings, fallbacks: Map<string, number | null>): MeshSettings {
  return {
    ...settings,
    inflation_controls: settings.inflation_controls.map((c) => {
      if (c.method !== 'prism_layers' || !fallbacks.has(c.id)) return c
      const wall = fallbacks.get(c.id)
      return wall == null ? { ...c, method: 'graded_refinement' } : { ...c, method: 'graded_refinement', first_layer_thickness: wall, num_layers: 1 }
    }),
  }
}

/** Settings with every prism_layers control switched off (the no-layers retry, D7; twin of without_layers). */
export function withoutLayers(settings: MeshSettings): MeshSettings {
  return { ...settings, inflation_controls: settings.inflation_controls.map((c) => (c.method === 'prism_layers' ? { ...c, enabled: false } : c)) }
}

/** Extrude true boundary layers *into* each planned body from its whole surface (needs the surface mesh).
 * Returns {original volume: [replacement volumes]}; a failed extrusion throws InflationError (twin of _prism_layers). */
function prismLayers(gmsh: Gmsh, plan: Map<number, LayerPlan>, emit: Emitter): Map<number, number[]> {
  const replaced = new Map<number, number[]>()
  for (const [v, p] of plan) {
    try {
      // negative surface tags extrude along the inward normal (OCC solid faces point outward)
      const ext: DimTag[] = []
      const flat = gmsh.model.geo.extrudeBoundaryLayer(p.faces.flatMap((f) => [2, -f]), new Array(p.layers).fill(1), p.heights, true).outDimTags
      for (let i = 0; i + 1 < flat.length; i += 2) ext.push([flat[i], flat[i + 1]])
      const tops = ext.filter((e, i) => i < ext.length - 1 && e[0] === 2 && ext[i + 1][0] === 3)
      const blVols = ext.filter((e) => e[0] === 3).map((e) => e[1])
      gmsh.model.geo.synchronize()
      gmsh.model.removeEntities([3, v], false)
      const sl = gmsh.model.geo.addSurfaceLoop(tops.map(([, t]) => t)) // whole body: the layer tops close the core
      const nv = gmsh.model.geo.addVolume([sl])
      gmsh.model.geo.synchronize()
      replaced.set(v, [...blVols, nv])
    } catch (e) {
      throw new InflationError(errorText(e), [v])
    }
    emit.log(`Inflation: ${p.layers} layers on ${p.faces.length} face(s) of body ${v} (prisms)`)
  }
  return replaced
}

/** {body: elements with a negative minimum scaled Jacobian} in the layer volumes of each layered body (all replacement
 * volumes but the last, the tetrahedral core; twin of _inverted_layer_elements). */
export function invertedLayerElements(gmsh: Gmsh, replaced: Map<number, number[]>): Map<number, number> {
  const out = new Map<number, number>()
  for (const [v, vols] of replaced) {
    let n = 0
    for (const vol of vols.slice(0, -1)) {
      for (const tags of gmsh.model.mesh.getElements(3, vol).elementTags) {
        if (!tags.length) continue
        for (const q of gmsh.model.mesh.getElementQualities(Array.from(tags, Number), 'minSICN').elementsQuality) if (q < 0) n++
      }
    }
    if (n) out.set(v, n)
  }
  return out
}

/** Layered bodies whose volumes a failed volume mesh left empty; all layered bodies when that cannot be told apart. */
function failedLayeredBodies(gmsh: Gmsh, replaced: Map<number, number[]>): number[] {
  if (!replaced.size) return []
  let empty = new Set<number>()
  try { empty = new Set(emptyVolumes(gmsh)) } catch { /* gmsh state after a failure */ }
  const hit = [...replaced].filter(([, vols]) => vols.some((x) => empty.has(x))).map(([v]) => v).sort((a, b) => a - b)
  return hit.length ? hit : [...replaced.keys()].sort((a, b) => a - b)
}

/** Python's "{:.4g}" for the messages above. */
function fmt4(x: number): string {
  return String(Number(x.toPrecision(4)))
}

interface Groups {
  bodies: { tag: number; name: string; physical: number; volumes: number[] }[]
  selections: { name: string; dim: number; tags: number[] }[]
}

function physicalGroups(gmsh: Gmsh, settings: MeshSettings, bodyNames: Record<number, string>, replaced: Map<number, number[]>, warnings: string[]): Groups {
  gmsh.model.removePhysicalGroups([])
  const groups: Groups = { bodies: [], selections: [] }
  const bodyTags = new Set(tagsOf(gmsh, 3))
  const assigned = new Set<number>()
  for (const [orig, name] of Object.entries(bodyNames)) {
    const o = Number(orig)
    const tags = (replaced.get(o) ?? [o]).filter((t) => bodyTags.has(t))
    if (!tags.length) continue
    const pg = gmsh.model.addPhysicalGroup(3, tags, -1, `Body_${name}`)
    groups.bodies.push({ tag: o, name, physical: pg, volumes: tags })
    tags.forEach((t) => assigned.add(t))
  }
  for (const t of [...bodyTags].sort((a, b) => a - b)) {
    if (assigned.has(t)) continue
    const pg = gmsh.model.addPhysicalGroup(3, [t], -1, `Body_${t}`)
    groups.bodies.push({ tag: t, name: `Body ${t}`, physical: pg, volumes: [t] })
  }
  for (const sel of settings.named_selections) {
    const bydim = new Map<number, number[]>()
    for (const e of sel.entities) bydim.set(e.dim, [...(bydim.get(e.dim) ?? []), e.tag])
    for (const [dim, all] of bydim) {
      const existing = new Set(tagsOf(gmsh, dim))
      const tags = all.filter((t) => existing.has(t))
      if (!tags.length) { warnings.push(`Named selection '${sel.name}': entities no longer exist after healing`); continue }
      gmsh.model.addPhysicalGroup(dim, tags, -1, sel.name)
      groups.selections.push({ name: sel.name, dim, tags })
    }
  }
  return groups
}

interface Block { gmshType: number; ccx: string; tags: number[]; conn: Int32Array; nn: number; nc: number; dim: number; offset: number }

/** Nodes (sorted by tag, compact 0-based ids) and element blocks (3D if present else 2D). */
/** A *SURFACE for each side of every tied interface (touching bodies of different share-topology groups) and the *TIE
 * that joins them. The slave is the side with the smaller area; for equal areas, the finer mesh. */
function tieSurfaces(gmsh: Gmsh, ties: Tie[], faceElements: Map<number, [number, number][]>, groups: Groups, surfaces: Map<string, [number, number][]>,
  dim: number, warnings: string[], emit: Emitter): { name: string; slave: string; master: string; comment: string }[] {
  if (!ties.length) return []
  if (dim !== 3) {
    warnings.push('Tied interfaces between body groups need a volume mesh; no *TIE was written.')
    return []
  }
  const nameOf = new Map(groups.bodies.map((g) => [g.tag, g.name]))
  const out: { name: string; slave: string; master: string; comment: string }[] = []
  for (const t of ties) {
    const sides = ([[t.a, t.faces_a], [t.b, t.faces_b]] as const).map(([body, faces]) => {
      const fe = faces.flatMap((f) => faceElements.get(f) ?? []).filter(([e]) => e !== NO_PARENT)
      const area = faces.reduce((s, f) => s + mass(gmsh, 2, f), 0)
      return { body, faces: uniquePairs(fe).map(([e, l]): [number, number] => [e + 1, l + 1]), area }
    })
    if (!sides[0].faces.length || !sides[1].faces.length) continue // a body that is not meshed (Bodies to mesh)
    const [a, b] = sides
    const [slave, master] = Math.abs(a.area - b.area) <= 1e-6 * Math.max(a.area, b.area)
      ? (a.faces.length >= b.faces.length ? [a, b] : [b, a])
      : (a.area < b.area ? [a, b] : [b, a])
    const k = out.length + 1
    surfaces.set(`TIE${k}_SLAVE`, slave.faces)
    surfaces.set(`TIE${k}_MASTER`, master.faces)
    const ns = nameOf.get(slave.body) ?? `Body ${slave.body}`, nm = nameOf.get(master.body) ?? `Body ${master.body}`
    out.push({ name: `TIE${k}`, slave: `TIE${k}_SLAVE`, master: `TIE${k}_MASTER`, comment: `Tie ${k}: ${ns} (slave) to ${nm} (master), bodies in different share-topology groups` })
  }
  if (out.length) emit.log(`Tied interfaces: ${out.length} *TIE between body groups`)
  return out
}

/** Compact ids (0-based) of the mesh nodes on both sides of every tied interface (faces with their boundary). */
function tieNodes(gmsh: Gmsh, ties: Tie[], lut: Int32Array): number[] {
  const ids = new Set<number>()
  for (const t of ties) {
    for (const f of [...t.faces_a, ...t.faces_b]) {
      let tags: ArrayLike<number>
      try { tags = gmsh.model.mesh.getNodes(2, f, true, false).nodeTags } catch { continue }
      for (const n of Array.from(tags)) {
        const id = nodeId(lut, n)
        if (id >= 0) ids.add(id)
      }
    }
  }
  return [...ids].sort((a, b) => a - b)
}

/** One warning listing the body and selection names the deck had to change (beyond case and spaces). */
export function solverNameWarnings(names: Record<'elset' | 'nset' | 'surface', Map<string, string>>, groups: Pick<Groups, 'bodies' | 'selections'>): string[] {
  const changed: string[] = []
  for (const g of groups.bodies) {
    const key = `BODY_${g.name}`
    const w = names.elset.get(key)
    if (w && renamed(key, w)) changed.push(`body '${g.name}' -> ${w}`)
  }
  for (const sel of new Set(groups.selections.map((s) => s.name))) {
    for (const kind of ['nset', 'elset', 'surface'] as const) {
      const w = names[kind].get(sel)
      if (w) {
        if (renamed(sel, w)) changed.push(`selection '${sel}' -> ${w}`)
        break
      }
    }
  }
  if (!changed.length) return []
  return ['Names changed for CalculiX, which takes only letters, digits, _ and - (up to 70 characters, not starting with a digit): ' + changed.join('; ') + '.']
}

function collectMesh(gmsh: Gmsh): { coords: Float64Array; lut: Int32Array; blocks: Block[]; dim: number } {
  const { nodeTags, coord } = gmsh.model.mesh.getNodes(-1, -1, false, false)
  const order = Array.from(nodeTags.keys()).sort((a, b) => nodeTags[a] - nodeTags[b])
  const coords = new Float64Array(nodeTags.length * 3)
  let maxTag = 0
  for (const t of nodeTags) if (t > maxTag) maxTag = t
  // dense lookup table: compact id = position in sorted tags (tags are near-contiguous)
  const lut = new Int32Array(maxTag + 1).fill(-1)
  order.forEach((src, i) => {
    coords[i * 3] = coord[src * 3]; coords[i * 3 + 1] = coord[src * 3 + 1]; coords[i * 3 + 2] = coord[src * 3 + 2]
    lut[nodeTags[src]] = i
  })
  const dim = entities(gmsh, 3).length && gmsh.model.mesh.getElements(3, -1).elementTypes.length ? 3 : 2
  const els = gmsh.model.mesh.getElements(dim, -1)
  const blocks: Block[] = []
  els.elementTypes.forEach((et, k) => {
    if (!(et in GMSH_TYPES)) return
    const [ccx, , nn, nc] = GMSH_TYPES[et]
    const nd = els.nodeTags[k]
    const conn = new Int32Array(nd.length)
    for (let i = 0; i < nd.length; i++) conn[i] = lut[nd[i]]
    blocks.push({ gmshType: et, ccx, tags: els.elementTags[k], conn, nn, nc, dim, offset: 0 })
  })
  // order: tets, hexes, wedges, pyramids, then 2D (stable, like Python's list.sort)
  const rank: Record<number, number> = { 4: 0, 11: 0, 5: 1, 17: 1, 12: 1, 6: 2, 18: 2, 13: 2, 7: 3, 19: 3, 14: 3 }
  blocks.sort((a, b) => (rank[a.gmshType] ?? 9) - (rank[b.gmshType] ?? 9))
  let off = 0
  for (const b of blocks) { b.offset = off; off += b.tags.length }
  // only nodes the collected elements use: quality, deck and viewer never see a free node (N-1, N-2)
  const compact = compactNodes(coords, lut, blocks.map((b) => b.conn))
  return { coords: compact.coords, lut: compact.lut, blocks, dim }
}

function corners(b: Block): Int32Array {
  if (b.nc === b.nn) return b.conn
  const E = b.tags.length
  const out = new Int32Array(E * b.nc)
  for (let e = 0; e < E; e++) for (let k = 0; k < b.nc; k++) out[e * b.nc + k] = b.conn[e * b.nn + k]
  return out
}

interface Skin { tris: Uint32Array; face: Uint32Array; elem: Uint32Array; flag: Uint8Array }

/** Boundary faces of the volume mesh -> triangles, parent element, local face, geometric face tag. */
function skin(gmsh: Gmsh, blocks: Block[], dim: number, lut: Int32Array): { skin: Skin; faceElements: Map<number, [number, number][]> } {
  let table: FaceTable | null = null
  let faceParent = new Int32Array(0)
  let faceLocal = new Int8Array(0)
  if (dim === 3) {
    const total = blocks.reduce((a, b) => a + b.tags.length * FACES[FAMILY[b.gmshType]].length, 0)
    table = new FaceTable(total)
    faceParent = new Int32Array(total)
    faceLocal = new Int8Array(total)
    let idx = 0
    for (const b of blocks) {
      const faces = FACES[FAMILY[b.gmshType]]
      for (let e = 0; e < b.tags.length; e++) {
        const base = e * b.nn
        for (let k = 0; k < faces.length; k++) {
          const ids = faces[k].map((c) => b.conn[base + c] + 1) // 1-based for hashing (0 = padding)
          const [p, q, r, s] = sortedKey(ids)
          table.add(p, q, r, s, idx)
          faceParent[idx] = b.offset + e
          faceLocal[idx] = k
          idx++
        }
      }
    }
  }

  // map geometric faces -> boundary faces using the 2D elements of each surface entity
  const tris: number[] = [], triFace: number[] = [], triElem: number[] = [], triFlag: number[] = []
  const faceElements = new Map<number, [number, number][]>()
  for (const [, f] of entities(gmsh, 2)) {
    const els = gmsh.model.mesh.getElements(2, f)
    els.elementTypes.forEach((et, k) => {
      if (!(et in GMSH_TYPES)) return
      const nn = GMSH_TYPES[et][2], nc = GMSH_TYPES[et][3]
      const nd = els.nodeTags[k]
      const cs: number[][] = []
      const par: number[] = []
      const loc: number[] = []
      for (let i = 0; i < nd.length; i += nn) {
        const c = Array.from({ length: nc }, (_, j) => nodeId(lut, nd[i + j]))
        if (c.some((x) => x < 0)) continue // surface element whose nodes no volume element uses
        if (table) {
          const [p, q, r, s] = sortedKey(c.map((x) => x + 1))
          const slot = table.find(p, q, r, s)
          if (slot < 0 || table.count[slot] !== 1) continue // interior interface between bodies: not part of the skin
          const fi = table.first[slot]
          cs.push(c); par.push(faceParent[fi]); loc.push(faceLocal[fi])
        } else {
          cs.push(c); par.push(NO_PARENT); loc.push(0)
        }
      }
      if (!cs.length) return
      if (nc === 3) {
        for (let i = 0; i < cs.length; i++) { tris.push(...cs[i]); triFlag.push(0); triFace.push(f); triElem.push(par[i]) }
      } else {
        for (let i = 0; i < cs.length; i++) { tris.push(cs[i][0], cs[i][1], cs[i][2]); triFlag.push(1); triFace.push(f); triElem.push(par[i]) }
        for (let i = 0; i < cs.length; i++) { tris.push(cs[i][0], cs[i][2], cs[i][3]); triFlag.push(2); triFace.push(f); triElem.push(par[i]) }
      }
      const list = faceElements.get(f) ?? []
      for (let i = 0; i < cs.length; i++) list.push([par[i], loc[i]])
      faceElements.set(f, list)
    })
  }
  return {
    skin: { tris: Uint32Array.from(tris), face: Uint32Array.from(triFace), elem: Uint32Array.from(triElem), flag: Uint8Array.from(triFlag) },
    faceElements,
  }
}

/** Volume and area from OCC when available, else from the surface mesh (divergence theorem). */
function volumeAndArea(gmsh: Gmsh): { V: number; A: number } {
  const vols = tagsOf(gmsh, 3)
  const faces = tagsOf(gmsh, 2)
  try {
    const V = vols.reduce((a, v) => a + gmsh.model.occ.getMass(3, v).mass, 0)
    const A = faces.reduce((a, f) => a + gmsh.model.occ.getMass(2, f).mass, 0) || 1.0
    return { V, A }
  } catch { /* discrete geometry: fall back to the surface mesh */ }
  const { nodeTags, coord } = gmsh.model.mesh.getNodes(-1, -1, false, false)
  const local = new Map<number, number>()
  nodeTags.forEach((t, i) => local.set(t, i))
  let V = 0, A = 0
  const els = gmsh.model.mesh.getElements(2, -1)
  els.elementTypes.forEach((et, k) => {
    const info = GMSH_TYPES[et]
    if (!info || info[3] !== 3) return
    const nn = info[2]
    const nd = els.nodeTags[k]
    for (let i = 0; i < nd.length; i += nn) {
      const [a, b, c] = [local.get(nd[i])! * 3, local.get(nd[i + 1])! * 3, local.get(nd[i + 2])! * 3]
      const ux = coord[b] - coord[a], uy = coord[b + 1] - coord[a + 1], uz = coord[b + 2] - coord[a + 2]
      const vx = coord[c] - coord[a], vy = coord[c + 1] - coord[a + 1], vz = coord[c + 2] - coord[a + 2]
      const cx = uy * vz - uz * vy, cy = uz * vx - ux * vz, cz = ux * vy - uy * vx
      A += Math.hypot(cx, cy, cz) / 2
      V += (coord[a] * cx + coord[a + 1] * cy + coord[a + 2] * cz) / 6
    }
  })
  return { V: Math.abs(V), A: A || 1.0 }
}

/** Cheap estimate from the surface mesh: N3D ~ k * V * (T/A)^1.5 for a size-graded tet mesh. */
function estimateFromSurface(gmsh: Gmsh, settings: MeshSettings): Omit<RawEstimate, 'hmax' | 'hmin'> {
  const T = gmsh.model.mesh.getElements(2, -1).elementTags.reduce((a, t) => a + t.length, 0)
  const { V, A } = volumeAndArea(gmsh)
  const gs = settings.global_settings
  let nEl: number, nNodes: number
  if (gs.element_type.startsWith('surface') || V <= 0) {
    nEl = T
    nNodes = Math.trunc(T * (gs.element_order === 1 ? 0.55 : 2.1))
  } else {
    // calibrated on gmsh HXT meshes (bracket, housing, flange at several sizes); interior coarsening: surface
    // refinement does not extend to the core
    const nTet = Math.max(T, Math.trunc(1.13 * V * (T / A) ** 1.5))
    if (gs.element_type === 'hexahedral') {
      nEl = nTet * 4
      nNodes = Math.trunc(nEl * (gs.element_order === 1 ? 1.1 : 4.2))
    } else {
      nEl = nTet
      nNodes = Math.trunc(nEl * (gs.element_order === 1 ? 0.27 : 1.45))
    }
  }
  return { surface_elements: T, elements: Math.trunc(nEl), nodes: nNodes, volume: V, area: A }
}

/** Sorted unique pairs (np.unique(axis=0)). */
function uniquePairs(list: [number, number][]): [number, number][] {
  const s = list.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1])
  return s.filter((p, i) => i === 0 || p[0] !== s[i - 1][0] || p[1] !== s[i - 1][1])
}

// ----------------------------------------------------------------------------------------------
// main
// ----------------------------------------------------------------------------------------------
function run(gmsh: Gmsh, input: MeshInput, settingsIn: MeshSettings, warnings: string[], tStart: number, emit: Emitter, checkSlivers: boolean, retries: string[] = []): MeshOutput {
  let settings = resolveScopedControls(settingsIn) // controls scoped by a named selection take that set's entities
  const gs = settings.global_settings
  gmsh.model.add('mesh')
  emit.progress(2, 'import', `Importing ${input.filename}`)
  const path = writeSource(gmsh, input.filename, input.source)
  const notes = loadGeometry(gmsh, path, settings.healing, emit, false, settings.operations ?? [])
  warnings.push(...notes.warnings)
  const { bbox: box, diag } = modelBbox(gmsh)

  const solid = gs.element_type === 'tetrahedral' || gs.element_type === 'hexahedral'
  // D05 (D3): a triangle-mesh import without a closed volume cannot give a solid deck; CAD surface models keep the
  // warned surface fallback below
  if (solid && notes.source_kind === 'mesh' && !entities(gmsh, 3).length) throw new NoVolumeError(noVolumeMessage(notes))

  // restrict to selected bodies; controls on the bodies left out are reported as suppressed, not stale (C-8)
  if (settings.bodies.length) {
    const keep = new Set(settings.bodies)
    const drop = entities(gmsh, 3).filter(([, t]) => !keep.has(t))
    if (drop.length) {
      const owned = ownedEntities(gmsh, drop)
      gmsh.model.removeEntities(flatten(drop), true)
      const left = new Set(entities(gmsh).map(([d, t]) => `${d}:${t}`))
      settings = dropSuppressed(settings, new Set([...owned].filter((k) => !left.has(k))), warnings)
    }
  }
  const hasVolume = entities(gmsh, 3).length > 0
  const wantVolume = solid && hasVolume
  if (solid && !hasVolume) warnings.push('No solid body available; generating a surface mesh instead.')

  const compounds = applyVirtualTopology(gmsh, settings, warnings, emit)

  // inflation: decide prism layers vs graded fallback per body before anything is sized or meshed (F-20), so that the
  // converted controls lower Mesh.MeshSizeMin and get their size fields before the surface pre-mesh
  let plan = new Map<number, LayerPlan>()
  if (wantVolume && settings.inflation_controls.some((c) => c.enabled && c.method === 'prism_layers')) {
    if (gs.element_type === 'hexahedral') {
      warnings.push('Prism inflation layers are not combined with hexahedral subdivision; layers skipped.')
    } else {
      let [hmax0, hmin0] = resolveSizes(gs, diag)
      const floor0 = sizeFloor(gs, diag, settings)
      if (floor0 !== null) hmin0 = Math.max(hmin0, Math.min(floor0, hmax0)) // the global minimum applyGlobal sets
      const r = planInflation(gmsh, settings, diag, hmin0, warnings)
      plan = r.plan
      if (r.fallbacks.size) settings = withGraded(settings, r.fallbacks)
    }
  }

  const sizes = applyGlobal(gmsh, gs, diag, wantVolume, settings, compounds.length, notes.source_kind === 'mesh')
  if (compounds.length && gs.element_order === 2) {
    warnings.push('Quadratic elements with virtual topology use straight mid-side nodes (no curved-element optimisation): curved mid-side nodes invert the elements that cross a dissolved edge.')
  }
  if (gs.quad_recombine_surface && wantVolume) warnings.push('Quad surface recombination is ignored for volume meshes: it would create pyramid elements that CalculiX cannot read.')
  let sets = entitySets(gmsh)
  emit.log(`Global size: max ${fmt4(sizes.hmax)}, min ${fmt4(sizes.hmin)} (model diagonal ${fmt4(diag)})`)
  if (sizes.floor !== null && Math.abs(sizes.hmin - sizes.floor) <= sizes.floor * 1e-9) emit.log(`Minimum size raised to the small-feature threshold ${fmt4(sizes.floor)}: features below it are not resolved`)
  if (sizes.effective_min < sizes.hmin) emit.log(`Minimum size lowered to ${fmt4(sizes.effective_min)} so that local controls are honoured`)
  // stale references after a re-import are reported before any compute is spent
  const existing = (dim: number) => ({ 0: sets.vertex, 1: sets.edge, 2: sets.face, 3: sets.vol } as Record<number, Set<number>>)[dim] ?? new Set<number>()
  for (const sel of settings.named_selections) {
    const missing = sel.entities.filter((e) => !existing(e.dim).has(e.tag))
    if (missing.length) warnings.push(`Named selection '${sel.name}': ${missing.length} entit${missing.length === 1 ? 'y' : 'ies'} no longer exist (geometry was re-imported).`)
  }
  for (const c of settings.sizing_controls) {
    if (c.enabled && c.entities.some((e) => !existing(e.dim).has(e.tag))) warnings.push(`Sizing '${c.name}' refers to entities that no longer exist.`)
  }

  // proximity pairs are measured on the CAD faces, before inflation layers replace any of them
  let proximity: ProximityPair[] = []
  if (gs.capture_proximity) {
    proximity = findProximity(gmsh, proximityLimit(gs, sizes.hmax), diag)
    if (proximity.length) {
      emit.log(`Proximity: ${proximity.length} narrow face pair(s), smallest gap ${fmt4(Math.min(...proximity.map((p) => p[2])))}`)
      for (const line of proximityFloorNotes(proximity, sets.face, sizes, gs.proximity_cells_across)) emit.log(line)
    }
  }

  if (input.mode === 'estimate') {
    warnings.push(...buildFields(gmsh, settings, sizes.hmax, sizes.hmin, sets.face, sets.edge, sets.vol, sets.vertex, new Map(), proximity, sizes.floor, sizes.hmin_free))
    emit.progress(20, 'estimate', 'Surface meshing for estimate')
    gmsh.option.setNumber('Mesh.ElementOrder', 1)
    gmsh.model.mesh.generate(2)
    const est = { ...estimateFromSurface(gmsh, settings), hmax: sizes.hmax, hmin: sizes.hmin }
    emit.progress(100, 'done', 'Estimate ready')
    return { mode: 'estimate', estimate: est, warnings, seconds: (performance.now() - tStart) / 1000 }
  }

  let replaced = new Map<number, number[]>()
  const order = gs.element_order
  if (plan.size) {
    // every size field exists before the surface pre-mesh: gmsh does not remesh meshed surfaces (F-20, F-21)
    warnings.push(...buildFields(gmsh, settings, sizes.hmax, sizes.hmin, sets.face, sets.edge, sets.vol, sets.vertex, new Map(), proximity, sizes.floor, sizes.hmin_free))
    emit.progress(8, 'surface', 'Surface meshing before inflation layers')
    gmsh.option.setNumber('Mesh.ElementOrder', 1)
    gmsh.model.mesh.generate(2)
    replaced = prismLayers(gmsh, plan, emit)
    gmsh.option.setNumber('Mesh.ElementOrder', order)
    if (order === 2) {
      // curved mid-side nodes in thin extruded layers invert elements and stall the high-order optimiser
      gmsh.option.setNumber('Mesh.SecondOrderLinear', 1)
      gmsh.option.setNumber('Mesh.HighOrderOptimize', 0)
      warnings.push('Quadratic elements with inflation layers use straight mid-side nodes (no curved-element optimisation).')
    }
    for (const f of gmsh.model.mesh.field.list().tags) gmsh.model.mesh.field.remove(f)
  }

  // size fields (rebuilt after the layer step) so that body-scoped controls follow the replacement volumes
  sets = entitySets(gmsh)
  for (const n of buildFields(gmsh, settings, sizes.hmax, sizes.hmin, sets.face, sets.edge, sets.vol, sets.vertex, replaced, proximity, sizes.floor, sizes.hmin_free)) if (!warnings.includes(n)) warnings.push(n)
  const groups = physicalGroups(gmsh, settings, input.bodyNames, replaced, warnings)

  emit.progress(10, 'meshing', 'Meshing')
  const tMesh = performance.now()
  try {
    gmsh.model.mesh.generate(wantVolume ? 3 : 2)
  } catch (e) {
    // gmsh reports HXT failures ("HXT 3D mesh failed", PLC errors) as plain errors; the caller rebuilds gmsh and may retry
    if (wantVolume) {
      // name the crossing faces ourselves while the surface mesh is still in the model (F-29, M1-N3)
      reportIntersections(gmsh, (t, l) => emit.log(t, l))
      throw new VolumeMeshError(errorText(e), failedLayeredBodies(gmsh, replaced))
    }
    throw e
  }
  let pyramidEquations: [number, number][][] = []
  if (wantVolume) {
    // a volume without elements is a failed volume mesh, never a surface-only "success" (F-27)
    const empty = emptyVolumes(gmsh)
    if (empty.length) {
      reportIntersections(gmsh, (t, l) => emit.log(t, l))
      throw new VolumeMeshError(`Volume${empty.length > 1 ? 's' : ''} ${empty.join(', ')} produced no elements (open shell or failed boundary recovery); check the geometry for gaps.`)
    }
    // folded layers (offsets crossing at a rim) give inverted prisms: a layer failure, retried without layers (D01)
    const inverted = invertedLayerElements(gmsh, replaced)
    if (inverted.size) {
      const n = [...inverted.values()].reduce((x, y) => x + y, 0)
      throw new VolumeMeshError(`${n.toLocaleString('en-US')} inflation layer element${n !== 1 ? 's are' : ' is'} inverted`, [...inverted.keys()].sort((x, y) => x - y))
    }
    pyramidEquations = splitPyramidsInModel(gmsh, order, warnings, emit).equations
  }
  if (compounds.length) dissolveInternalEdges(gmsh, compounds)
  const dropped = purgeUnusedGmshNodes(gmsh)
  if (dropped) emit.log(`Removed ${dropped.toLocaleString('en-US')} node(s) no element uses (virtual topology / inflation leftovers)`)
  const meshSeconds = (performance.now() - tMesh) / 1000
  emit.progress(72, 'quality', 'Computing quality metrics')

  const { coords, lut, blocks, dim } = collectMesh(gmsh)
  // never write a deck, .msh or viewer buffer from NaN/inf coordinates (M1-N1); runMesh retries once deterministically
  const bad = nonFiniteNodes(coords)
  if (bad) throw new NonFiniteNodesError(bad)
  const hexWarning = hexFormulationWarning(blocks.map((b) => b.ccx), gs.hex_formulation ?? 'default')
  if (hexWarning) warnings.push(hexWarning)
  for (const b of blocks) b.ccx = solverType(b.ccx, gs.hex_formulation ?? 'default') // solver formulation names the block everywhere
  if (!blocks.length) throw new Error('Mesher produced no elements')
  const metric = computeMetrics(gmsh, blocks.map((b) => ({ gmshType: b.gmshType, tags: b.tags, corners: corners(b), nc: b.nc })), order, coords)
  const arrays: MetricArrays = metric.arrays
  warnings.push(...metric.warnings)
  if (checkSlivers) {
    let slivers = 0
    for (const b of blocks) {
      if (b.gmshType !== 4 && b.gmshType !== 11) continue
      for (let i = b.offset; i < b.offset + b.tags.length; i++) if (arrays.gamma[i] < SLIVER_GAMMA) slivers++
    }
    if (slivers) throw new VolumeMeshError(`left ${slivers} near-degenerate tetrahedr${slivers === 1 ? 'on' : 'a'} with gamma < ${SLIVER_GAMMA}`)
  }
  const nElem = blocks.reduce((a, b) => a + b.tags.length, 0)
  // centroids on corner nodes
  const cent = new Float64Array(nElem * 3)
  const typeNames: string[] = new Array(nElem)
  for (const b of blocks) {
    for (let e = 0; e < b.tags.length; e++) {
      const g = b.offset + e
      typeNames[g] = b.ccx
      for (let k = 0; k < b.nc; k++) {
        const n = b.conn[e * b.nn + k] * 3
        cent[g * 3] += coords[n]; cent[g * 3 + 1] += coords[n + 1]; cent[g * 3 + 2] += coords[n + 2]
      }
      cent[g * 3] /= b.nc; cent[g * 3 + 1] /= b.nc; cent[g * 3 + 2] /= b.nc
    }
  }
  const quality = summarize(arrays)
  const worst = worstElements(arrays, cent, typeNames)
  const gate = evaluateGates(arrays, gateMasks(blocks.map((b) => ({ gmshType: b.gmshType, tags: b.tags })), order))

  emit.progress(80, 'skin', 'Extracting surface skin')
  const { skin: sk, faceElements } = skin(gmsh, blocks, dim, lut)

  // element -> body index
  const elemBody = new Uint16Array(nElem)
  const perBody: { tag: number; name: string; elements: number }[] = []
  if (dim === 3) {
    const index = new Map<number, number>()
    for (const b of blocks) b.tags.forEach((t, i) => index.set(t, b.offset + i))
    groups.bodies.forEach((g, bi) => {
      let count = 0
      for (const v of g.volumes) {
        for (const tags of gmsh.model.mesh.getElements(3, v).elementTags) {
          for (const t of tags) {
            const gi = index.get(t)
            if (gi === undefined) continue
            elemBody[gi] = bi
            count++
          }
        }
      }
      perBody.push({ tag: g.tag, name: g.name, elements: count })
    })
  }

  emit.progress(86, 'export', 'Writing solver files')
  const exports: string[] = []
  // --- CalculiX deck ---
  const inpBlocks: InpBlock[] = []
  let first = 1
  for (const b of blocks) {
    const ab = toAbaqus(b.conn, b.nn, b.gmshType)
    const conn = new Int32Array(ab.conn.length)
    for (let i = 0; i < conn.length; i++) conn[i] = ab.conn[i] + 1
    inpBlocks.push({ ccx: b.ccx, conn, width: ab.width, elset: `ALL_${b.ccx}`, firstId: first })
    first += b.tags.length
  }
  const elsets = new Map<string, number[]>()
  groups.bodies.forEach((g, bi) => {
    const ids: number[] = []
    for (let i = 0; i < nElem; i++) if (elemBody[i] === bi) ids.push(i + 1)
    elsets.set(`BODY_${g.name}`, ids)
  })
  const nodeSets = new Map<string, number[]>()
  const surfaces = new Map<string, [number, number][]>()
  for (const s of groups.selections) {
    const ids = new Set<number>()
    for (const t of s.tags) {
      for (const n of gmsh.model.mesh.getNodes(s.dim, t, true, false).nodeTags) {
        const id = nodeId(lut, n)
        if (id >= 0) ids.add(id + 1)
      }
    }
    nodeSets.set(s.name, [...ids].sort((a, b) => a - b))
    if (s.dim === 2 && dim === 3) {
      const fe = s.tags.flatMap((t) => faceElements.get(t) ?? []).filter(([e]) => e !== NO_PARENT)
      if (s.tags.some((t) => faceElements.has(t))) surfaces.set(s.name, uniquePairs(fe).map(([e, l]) => [e + 1, l + 1]))
    }
    if (s.dim === 3) {
      const tagsSet = new Set(s.tags)
      const selIdx = new Set(groups.bodies.map((g, bi) => (tagsSet.has(g.tag) || g.volumes.some((v) => tagsSet.has(v)) ? bi : -1)).filter((bi) => bi >= 0))
      if (selIdx.size) {
        const ids: number[] = []
        for (let i = 0; i < nElem; i++) if (selIdx.has(elemBody[i])) ids.push(i + 1)
        elsets.set(s.name, ids)
      }
    }
  }
  const skipped = unsupportedTypes(blocks.map((b) => b.ccx))
  if (skipped.length) {
    // a deck with holes is a wrong result: fail instead of writing it (C-3)
    const nSkip = blocks.filter((b) => skipped.includes(b.ccx)).reduce((a, b) => a + b.tags.length, 0)
    throw new Error(`The CalculiX deck would leave out ${nSkip.toLocaleString('en-US')} element(s) of type ${skipped.join(', ')}, which CalculiX cannot read.`)
  }
  const ties = tieSurfaces(gmsh, notes.ties ?? [], faceElements, groups, surfaces, dim, warnings, emit)
  // node gates after the ties are known: coincident nodes of tied surfaces are separate on purpose (F-1)
  const gates = gateSummary(gate.status, [...gate.rules, ...nodeChecks(coords, blocks.map((b) => b.conn), diag, ties.length ? tieNodes(gmsh, notes.ties ?? [], lut) : undefined)])
  const written = new Uint8Array(nElem + 1)
  for (const ib of inpBlocks) if (CCX_SUPPORTED.has(ib.ccx)) written.fill(1, ib.firstId, ib.firstId + ib.conn.length / ib.width)
  // elements that fail / warn the quality gates, ready to inspect in the solver pre-processor
  for (const [name, level] of [['QUALITY_FAIL', 2], ['QUALITY_WARN', 1]] as const) {
    const ids: number[] = []
    for (let i = 0; i < nElem; i++) if (gate.status[i] === level) ids.push(i + 1)
    if (ids.length) elsets.set(name, ids)
  }
  for (const [k, v] of elsets) elsets.set(k, v.filter((id) => written[id]))
  for (const [k, v] of surfaces) surfaces.set(k, v.filter(([e]) => written[e]))
  const deck = writeInp({
    heading: `mesh0 - ${input.meshName || 'mesh'} - ${input.filename}`, nodes: coords, blocks: inpBlocks, nodeSets, elementSets: elsets, surfaces, units: settings.healing.target_unit ?? input.units ?? 'mm', ties,
    equations: pyramidEquations.map((eq) => eq.map(([n, c]) => [nodeId(lut, n) + 1, c] as [number, number])),
  })
  exports.push('inp')
  warnings.push(...solverNameWarnings(deck.names, groups))
  if (deck.skippedTypes.length) throw new Error(`Element types not supported by CalculiX were left out of the .inp: ${deck.skippedTypes.join(', ')}`)
  // --- gmsh master file (binary, internal); the user's msh/vtk/unv/bdf are derived from it on demand (see exportMesh) ---
  gmsh.option.setNumber('Mesh.SaveAll', 1)
  gmsh.option.setNumber('Mesh.Binary', 1)
  gmsh.option.setNumber('Mesh.MshFileVersion', 4.1)
  let msh: Uint8Array | null = null
  try {
    gmsh.write('/job/mesh.msh')
    msh = gmsh.FS.readFile('/job/mesh.msh') as Uint8Array
    exports.push('msh', 'vtk', 'unv', 'bdf')
  } catch (e) {
    warnings.push(`Export msh failed: ${errorText(e)}`)
  }

  emit.progress(94, 'pack', 'Packing viewer buffers')
  const buffers: Record<string, PackBuffer> = { nodes: { data: Float32Array.from(coords), shape: [coords.length / 3, 3] } }
  const typeMeta = []
  for (const b of blocks) {
    const name = `conn_${b.gmshType}`
    buffers[name] = { data: Uint32Array.from(corners(b)), shape: [b.tags.length, b.nc] }
    typeMeta.push({ gmsh_type: b.gmshType, ccx: b.ccx, count: b.tags.length, corners: b.nc, nodes_per_element: b.nn, offset: b.offset, buffer: name, dim: b.dim })
  }
  for (const [k, a] of Object.entries(arrays)) {
    // np.nan_to_num(a, nan=0.0, posinf=1e6, neginf=-1e6)
    buffers[`q_${k}`] = { data: Float32Array.from(a, (v) => (Number.isNaN(v) ? 0 : v === Infinity ? 1e6 : v === -Infinity ? -1e6 : v)), shape: [a.length] }
  }
  // gate status as a colour-by value: 1 pass, 0.5 warn, 0 fail (higher is better)
  buffers.q_gate = { data: Float32Array.from(gate.status, (v) => (v === 2 ? 0 : v === 1 ? 0.5 : 1)), shape: [nElem] }
  buffers.elemBody = { data: elemBody, shape: [nElem] }
  buffers.skinTris = { data: sk.tris, shape: [sk.tris.length / 3, 3] }
  buffers.skinFace = { data: sk.face, shape: [sk.face.length] }
  buffers.skinElem = { data: sk.elem, shape: [sk.elem.length] }
  buffers.skinFlag = { data: sk.flag, shape: [sk.flag.length] }
  const elementCounts: Record<string, number> = {}
  for (const b of blocks) elementCounts[b.ccx] = (elementCounts[b.ccx] ?? 0) + b.tags.length
  const wall = (performance.now() - tStart) / 1000
  const meta = {
    kind: 'mesh', dim, order, types: typeMeta, num_nodes: coords.length / 3, num_elements: nElem, bbox: box, bodies: perBody, skin_triangles: sk.tris.length / 3,
  }
  const buffer = pack(buffers, meta)
  const summary: MeshResultSummary = {
    num_nodes: coords.length / 3, num_elements: nElem, element_counts: elementCounts, per_body: perBody, quality, gates, dof: 3 * (coords.length / 3), worst_elements: worst,
    wall_seconds: round3(wall), mesh_seconds: round3(meshSeconds), cpu_cores: threadsFor(gs), exports, warnings, bbox: box, dim, order, sizes,
    skin_triangles: sk.tris.length / 3, selections: groups.selections.map((s) => ({ name: s.name, dim: s.dim, count: s.tags.length })),
    deterministic: runsDeterministic(gs), threads_used: threadsFor(gs), algorithm_3d_used: dim === 3 ? algorithm3dFor(gs) : null,
    gmsh_version: gmsh.option.getString('General.Version').value, retries: [...retries],
  }
  emit.progress(100, 'done', `${nElem.toLocaleString('en-US')} elements, ${(coords.length / 3).toLocaleString('en-US')} nodes`)
  return { mode: 'mesh', summary, buffer, inp: deck.text, msh, seconds: wall }
}

function round3(x: number): number {
  return Math.round(x * 1000) / 1000
}

/** Run a mesh or estimate job (twin of mesh_worker.main). At most one automatic retry per job, and it is deterministic
 * (one thread, Delaunay; D6): for a volume failure of a mesh with inflation layers (the retry has no layers on any
 * body, PR-11 / D7), for an HXT volume failure or slivers (HXT is fastest but strict), or for nodes with non-finite
 * coordinates (M1-N1). Without layers, a deterministic run would give the same result again, so it is not retried. */
export function runMesh(gmsh: Gmsh, input: MeshInput, emit: Emitter): MeshOutput {
  const tStart = performance.now()
  const settings = input.settings
  const warnings: string[] = []
  const retries: string[] = []
  let current = settings
  let dropLayers = false
  for (;;) {
    const gs = current.global_settings
    initGmsh(gmsh, threadsFor(gs), 4)
    gmsh.option.setNumber('General.Terminal', 1) // gmsh's own log lines are relayed to the job log
    const canRetry = !retries.length && !gs.deterministic
    const hxtTets = gs.element_type === 'tetrahedral' && algorithm3dFor(gs) === 'hxt'
    let msg: string
    try {
      return run(gmsh, input, current, warnings, tStart, emit, canRetry && hxtTets && input.mode === 'mesh', retries)
    } catch (e) {
      if (e instanceof VolumeMeshError && !retries.length && e.layered.length) {
        const bodies = e.layered.join(', ')
        msg = `Inflation layers removed: they intersect on body ${bodies} (${e.message}). Remeshed once without inflation layers on any body (one thread, Delaunay).`
        retries.push(`inflation_layers_removed: body ${bodies}: ${e.message}`)
        dropLayers = true
      } else if (e instanceof VolumeMeshError && canRetry && hxtTets) {
        msg = `HXT could not mesh this geometry (${e.message}); retrying with the Delaunay algorithm on one thread (deterministic).`
        retries.push(`hxt_volume_failure: ${e.message}`)
      } else if (e instanceof NonFiniteNodesError && canRetry) {
        msg = `${e.count.toLocaleString('en-US')} node(s) came out with non-finite coordinates; retrying once deterministically (one thread, Delaunay).`
        retries.push(`non_finite_nodes: ${e.count}`)
      } else if (e instanceof VolumeMeshError) {
        throw new Error(`Volume meshing failed: ${e.message}`)
      } else {
        throw e
      }
    } finally {
      try { gmsh.finalize() } catch { /* already finalised */ }
    }
    // warnings collected by the failed attempt are re-collected by the retry
    warnings.length = 0
    warnings.push(msg)
    emit.log(msg, 'warning')
    emit.progress(10, 'meshing', retries[0].startsWith('hxt') ? 'Retrying with Delaunay' : retries[0].startsWith('inflation') ? 'Retrying without inflation layers' : 'Retrying deterministically')
    current = { ...settings, global_settings: { ...settings.global_settings, deterministic: true } }
    if (dropLayers) current = withoutLayers(current)
  }
}

/** Derive the user's downloads from the binary .msh master (twin of worker/export_worker.py): vtk/unv/bdf, and the
 * user's .msh itself (F-24/F-31). The master is written by wasm32 gmsh, so binary MSH 4.1 records sizeof(size_t) = 4 and
 * 64-bit gmsh, its Python API and meshio refuse it; the download is re-encoded here as ASCII MSH 4.1, which has no
 * size_t fields. The binary master stays internal (smaller, and the source of every derived format). */
export function exportMesh(gmsh: Gmsh, msh: Uint8Array, format: Exclude<ExportFormat, 'inp'>): Uint8Array {
  gmsh.initialize()
  gmsh.option.setNumber('General.Terminal', 0)
  try {
    try { gmsh.FS.mkdirTree('/job') } catch { /* exists */ }
    gmsh.FS.writeFile('/job/master.msh', msh)
    gmsh.open('/job/master.msh')
    gmsh.option.setNumber('Mesh.SaveAll', 1)
    gmsh.option.setNumber('Mesh.Binary', 0)
    if (format === 'msh') gmsh.option.setNumber('Mesh.MshFileVersion', 4.1)
    gmsh.write(`/job/${EXPORTS[format]}`)
    return gmsh.FS.readFile(`/job/${EXPORTS[format]}`) as Uint8Array
  } finally {
    gmsh.finalize()
  }
}


/** Shared geometry import + healing so that the topology analysis and the meshing job see the exact same
 * entity tags (twin of services/mesher/mesh0_mesher/worker/geometry_io.py). */
import type { HealingSettings, OperationStatus, SplitOperation } from '../lib/types.ts'
import { bbox, entities, flatten, mass, pairs as dimTagPairs, type DimTag, type Emitter, type Gmsh } from './gmsh.ts'
import { activeGroups, applyGroups, type GroupPart, type Tie } from './groups.ts'
import { applyOperations } from './operations.ts'
import { buildShell, closureWarning, type MassProps, type ShellStats } from './meshShell.ts'

export const CAD_FORMATS = ['.step', '.stp', '.iges', '.igs', '.brep', '.brp']
export const MESH_FORMATS = ['.stl', '.obj', '.off', '.ply']
export const SUPPORTED = [...CAD_FORMATS, ...MESH_FORMATS].sort()

export function detectFormat(filename: string): string {
  const m = /\.[^./\\]+$/.exec(filename)
  const ext = m ? m[0].toLowerCase() : ''
  if (!SUPPORTED.includes(ext)) throw new Error(`Unsupported geometry format '${ext}'. Supported: ${SUPPORTED.join(', ')}`)
  return ext
}

export function initGmsh(gmsh: Gmsh, threads = 1, verbosity = 4): void {
  gmsh.initialize()
  gmsh.option.setNumber('General.Terminal', 0)
  gmsh.option.setNumber('General.Verbosity', verbosity)
  gmsh.option.setNumber('General.NumThreads', threads)
  gmsh.option.setNumber('Geometry.OCCImportLabels', 1)
  gmsh.option.setNumber('Geometry.OCCParallel', 1)
}

export function applyHealingOptions(gmsh: Gmsh, h: HealingSettings): void {
  // No import-time ShapeFix: with OCCFix* on, gmsh runs ShapeFix inside importShapes even when the transfer is empty
  // (an IGES with an invalid units flag), dereferences a null shape and kills the engine (F-6). The explicit
  // healShapes pass in loadGeometry applies the same fixes after a successful import.
  gmsh.option.setNumber('Geometry.OCCFixDegenerated', 0)
  gmsh.option.setNumber('Geometry.OCCFixSmallEdges', 0)
  gmsh.option.setNumber('Geometry.OCCFixSmallFaces', 0)
  // Sewing at import time merges the faces of touching bodies into one shell and silently drops the solids of
  // multi-body files, so sewing / solid creation is only applied as a fallback for surface-only input.
  gmsh.option.setNumber('Geometry.OCCSewFaces', 0)
  gmsh.option.setNumber('Geometry.OCCMakeSolids', 0)
  if (h.tolerance && h.tolerance > 0) gmsh.option.setNumber('Geometry.Tolerance', h.tolerance)
}

export interface ImportNotes {
  format: string; warnings: string[]; source_kind: 'cad' | 'mesh'; fragmented?: boolean; classified_faces?: number
  declared_units: string | null; source_unit: string; units: string; scale: number
}

/** Millimetres per unit (source_unit takes mm/cm/m/in/ft; the others can only be declared by a STEP file). */
export const UNIT_MM: Record<string, number> = {
  mm: 1, cm: 10, m: 1000, in: 25.4, ft: 304.8, um: 1e-3, dm: 100, km: 1e6, mil: 0.0254, yd: 914.4, mi: 1609344,
}

/**
 * Uniform scale to apply on import, and the unit the file's numbers were read in. OpenCASCADE converts STEP/IGES
 * coordinates to millimetres using the unit the file declares (no unit: taken as mm); BREP and mesh formats are
 * unitless and taken as mm unless `source_unit` says otherwise. Twin of geometry_io.resolve_scale.
 */
export function resolveScale(ext: string, declared: string | null, h: HealingSettings): { scale: number; source: string } {
  const native = (ext === '.step' || ext === '.stp') && declared && declared in UNIT_MM ? declared : 'mm'
  const source = (h.source_unit ?? 'auto') === 'auto' ? native : h.source_unit
  const scale = UNIT_MM[source] / UNIT_MM[native] / UNIT_MM[h.target_unit ?? 'mm'] * (h.scale_factor ?? 1)
  return { scale, source }
}

/**
 * Warnings about how a STEP file's declared unit and a source_unit override combine. OpenCASCADE already converts a
 * STEP file's coordinates from the declared unit to millimetres, so an override that differs from the declared unit
 * rescales a model that is already the right size (F-12). Twin of geometry_io.unit_warnings.
 */
export function unitWarnings(ext: string, declared: string | null, h: HealingSettings): string[] {
  if ((ext !== '.step' && ext !== '.stp') || declared === null) return []
  if (!(declared in UNIT_MM)) {
    return ['The file declares a length unit mesh0 does not recognise; OpenCASCADE converted it to millimetres on import. Check the model size.']
  }
  const source = h.source_unit ?? 'auto'
  if (source === 'auto' || source === declared) return []
  const ratio = UNIT_MM[source] / UNIT_MM[declared]
  const occ = UNIT_MM[declared] // OpenCASCADE's own conversion factor (declared unit -> mm)
  const undo = Math.abs(ratio * occ - 1) < 1e-9 || Math.abs(ratio - occ) < 1e-9 * occ
  return [`The file declares ${declared} and OpenCASCADE already converted it to millimetres on import; `
    + `reading its numbers as ${source} rescales the model by ${fmtG(ratio)}`
    + (undo && occ !== 1 ? `, which ${ratio < 1 ? 'undoes' : 'repeats'} that ${declared} conversion` : '')
    + '. Use source unit auto unless the file\'s declared unit is wrong.']
}

/** Python's '%g' (6 significant digits, trailing zeros dropped), so both engines word warnings identically. */
function fmtG(x: number): string {
  if (x === 0) return '0'
  const e = Math.floor(Math.log10(Math.abs(x)))
  if (e < -4 || e >= 6) {
    const [m, ex] = x.toExponential(5).split('e')
    const n = Number(ex)
    return `${m.replace(/\.?0+$/, '')}e${n < 0 ? '-' : '+'}${String(Math.abs(n)).padStart(2, '0')}`
  }
  return String(Number(x.toPrecision(6)))
}

export const NO_GEOMETRY = 'No geometry could be read from this file: OpenCASCADE transferred no shapes. The file may be corrupt, '
  + 'truncated or written in a variant mesh0 cannot read.'

/** Sewing tolerances to try, in order, for surface-only input: the healing tolerance, then 1e-7, 1e-6 and 1e-5 of the
 * model diagonal. Trimmed-surface IGES (F-7) leaves gaps far wider than the 1e-8 default. Twin of geometry_io.sew_ladder. */
export function sewLadder(base: number, diag: number): number[] {
  const out: number[] = []
  for (const r of [base, 1e-7 * diag, 1e-6 * diag, 1e-5 * diag]) {
    const t = Math.max(r, base)
    if (!out.length || t > out[out.length - 1] * (1 + 1e-9)) out.push(t)
  }
  return out
}

/** importShapes, from a rewritten copy when the IGES units had to be fixed (see igesUnits); throws when nothing was
 * transferred. Twin of geometry_io._import_cad. */
function importCad(gmsh: Gmsh, path: string, ext: string, fixed: Uint8Array | null): void {
  const importPath = fixed ? `${path}.units-mm${ext}` : path
  if (fixed) gmsh.FS.writeFile(importPath, fixed)
  try {
    gmsh.model.occ.importShapes(importPath, false)
  } finally {
    if (importPath !== path) gmsh.FS.unlink(importPath)
  }
  gmsh.model.occ.synchronize()
  if (![0, 1, 2, 3].some((d) => entities(gmsh, d).length)) throw new Error(NO_GEOMETRY)
}

/** ShapeFix pass over the whole model, or, with keep, over every top-level entity except those. Surface-only input is
 * sewn as a whole, so there keep switches the three small-feature fixes off for the whole pass (they are what removes
 * the pole edges) instead of leaving faces out of the sewing. Twin of geometry_io._heal. */
function heal(gmsh: Gmsh, h: HealingSettings, tolerance: number, surfaceOnly: boolean, keep: number[] = []): void {
  if (!keep.length) {
    gmsh.model.occ.healShapes([], tolerance, h.fix_degenerated, h.fix_small_edges, h.fix_small_faces, h.sew_faces && surfaceOnly, h.make_solids && surfaceOnly)
    gmsh.model.occ.synchronize()
    return
  }
  if (surfaceOnly) {
    gmsh.model.occ.healShapes([], tolerance, false, false, false, h.sew_faces, h.make_solids)
    gmsh.model.occ.synchronize()
    return
  }
  const others = entities(gmsh, 3).filter(([, t]) => !keep.includes(t))
  if (others.length) {
    gmsh.model.occ.healShapes(flatten(others), tolerance, h.fix_degenerated, h.fix_small_edges, h.fix_small_faces, false, false)
    gmsh.model.occ.synchronize()
    removeUnbound(gmsh, 3)
  }
}

/** Number of degenerated curves (zero length: the pole edges of a sphere or a cone apex) in each top-level entity of
 * dimension top (3: bodies, 2: faces); entities without any are left out. Twin of geometry_io.degenerate_curves. */
export function degenerateCurves(gmsh: Gmsh, top: number): Map<number, number> {
  const out = new Map<number, number>()
  const { diag } = modelBbox(gmsh)
  for (const [, t] of entities(gmsh, top)) {
    let curves: Set<number>
    try {
      curves = new Set(dimTagPairs(gmsh.model.getBoundary([top, t], false, false, false).outDimTags).map(([, c]) => Math.abs(c)))
      if (top === 3) {
        curves = new Set([...curves].flatMap((f) => dimTagPairs(gmsh.model.getBoundary([2, f], false, false, false).outDimTags).map(([, c]) => Math.abs(c))))
      }
    } catch {
      continue
    }
    const n = [...curves].filter((c) => isDegenerate(gmsh, c, diag)).length
    if (n) out.set(t, n)
  }
  return out
}

/** A closed curve of (numerically) zero length, as ShapeFix's degenerated edges are: both ends on the same point, length
 * at most 1e-9 of the model diagonal (OCC reports 0 or round-off like 2e-14). */
function isDegenerate(gmsh: Gmsh, curve: number, diag: number): boolean {
  const ends = new Set(dimTagPairs(gmsh.model.getBoundary([1, curve], false, false, false).outDimTags).map(([, p]) => Math.abs(p)))
  return ends.size <= 1 && mass(gmsh, 1, curve) <= 1e-9 * diag
}

/** Top-level entities that had degenerated curves before healing and have fewer now. Healing keeps the tags of the
 * entities it fixes; when it changed them, every entity that had degenerated curves counts. Twin of geometry_io.lost_poles. */
export function lostPoles(gmsh: Gmsh, top: number, before: Map<number, number>): number[] {
  if (!before.size) return []
  const after = degenerateCurves(gmsh, top)
  const tags = new Set(entities(gmsh, top).map(([, t]) => t))
  const sorted = [...before.keys()].sort((a, b) => a - b)
  if (!sorted.every((t) => tags.has(t))) {
    const sum = (m: Map<number, number>) => [...m.values()].reduce((a, b) => a + b, 0)
    return sum(after) < sum(before) ? sorted : []
  }
  return sorted.filter((t) => (after.get(t) ?? 0) < before.get(t)!)
}

/** Remove the lower-dimensional entities left without a parent: healing part of a model leaves the old faces, curves
 * and points of the healed bodies behind as free entities. Twin of geometry_io._remove_unbound. */
function removeUnbound(gmsh: Gmsh, top: number): void {
  for (let dim = top - 1; dim >= 0; dim--) {
    const free = entities(gmsh, dim).filter(([d, t]) => gmsh.model.getAdjacencies(d, t).upward.length === 0)
    if (free.length) {
      gmsh.model.occ.remove(flatten(free))
      gmsh.model.occ.synchronize()
    }
  }
}

/** Surface-only input that the healing tolerance did not close: sew and make solids with the larger tolerances of
 * sewLadder until a solid forms; records the tolerance in notes.sew_tolerance and a warning. When no tolerance closes
 * it (an open box), restore() re-imports the file so its faces stay exactly as the healing tolerance left them.
 * Twin of geometry_io._sew_surfaces. */
function sewSurfaces(gmsh: Gmsh, base: number, units: string, notes: ImportNotes, restore: () => void, emit: Emitter): void {
  const ladder = sewLadder(base, modelBbox(gmsh).diag)
  for (const t of ladder.slice(1)) {
    gmsh.model.occ.healShapes([], t, false, false, false, true, true)
    gmsh.model.occ.synchronize()
    if (entities(gmsh, 3).length) {
      notes.sew_tolerance = t
      emit.log(`Sewed surfaces into solids at tolerance ${fmtG(t)} ${units}`)
      notes.warnings.push(`Surfaces were sewn into solid bodies during healing (sewing tolerance ${fmtG(t)} ${units}).`)
      return
    }
  }
  if (ladder.length > 1) restore()
  notes.warnings.push(`Surfaces could not be sewn into a closed solid (tried sewing tolerances up to ${fmtG(ladder[ladder.length - 1])} ${units}).`)
}

/** [volume, cx, cy, cz] of a solid: finds a body again after merging / fragmenting renumbered it. */
export type Fingerprint = number[]
export type InterferencePair =
  | { kind: 'overlap'; a: number; b: number; volume: number; region: Fingerprint[] }
  | { kind: 'contact'; a: number; b: number }
  | { kind: 'gap'; a: number; b: number; distance: number; point_a: number[]; point_b: number[] }
export interface Interference { pairs: InterferencePair[]; bodies: Record<number, { full: Fingerprint; pieces: Fingerprint[] }> }

export interface ImportNotes { format: string; warnings: string[]; source_kind: 'cad' | 'mesh'; fragmented?: boolean; classified_faces?: number; mesh_shell?: MeshShellNotes; sew_tolerance?: number; interference?: Interference; operations: OperationStatus[]; groups?: GroupPart[]; ties?: Tie[] }

/** Import CAD or mesh geometry (already written to `path` in gmsh's MEMFS) into the current model and replay the
 * geometry operations; notes.operations holds one status per operation (see operations.ts).
 * detectInterfaces: check body pairs for overlaps, contacts and gaps before they are merged (notes.interference); the
 * checks leave the model and its entity tags exactly as without them. */
export function loadGeometry(gmsh: Gmsh, path: string, healing: HealingSettings, emit: Emitter, detectInterfaces = false, operations: SplitOperation[] = []): ImportNotes {
  const ext = detectFormat(path)
  applyHealingOptions(gmsh, healing)
  const declared = ext === '.step' || ext === '.stp' ? detectStepUnits(gmsh.FS.readFile(path) as Uint8Array) : null
  const { scale, source } = resolveScale(ext, declared, healing)
  const units = healing.target_unit ?? 'mm'
  const notes: ImportNotes = {
    format: ext, warnings: [], source_kind: CAD_FORMATS.includes(ext) ? 'cad' : 'mesh',
    declared_units: declared, source_unit: source, units, scale, operations: [],
  }
  notes.warnings.push(...unitWarnings(ext, declared, healing))
  const scaled = Math.abs(scale - 1) > 1e-12

  if (CAD_FORMATS.includes(ext)) {
    // scale at import (a similarity transform: planes, cylinders, ... stay analytic, unlike occ.dilate);
    // healing and the small-feature checks then work in model units
    gmsh.option.setNumber('Geometry.OCCScaling', scale)
    const fixed = ext === '.iges' || ext === '.igs' ? igesUnits(gmsh.FS.readFile(path) as Uint8Array) : null
    if (fixed?.problem) {
      if ((healing.source_unit ?? 'auto') === 'auto') {
        throw new Error(`The IGES file declares an invalid length unit (${fixed.problem}), so the size of the model is unknown. `
          + 'Set the source unit to the unit its coordinates are in, or export the file again (preferably as STEP).')
      }
      notes.warnings.push(`The IGES file declares an invalid length unit (${fixed.problem}); its coordinates were read as ${healing.source_unit}, the source unit you set.`)
    }
    importCad(gmsh, path, ext, fixed?.fixed ?? null)
    if (scaled) emit.log(`Scaled geometry by ${scale} (${source} -> ${units})`)
    const nvol = entities(gmsh, 3).length
    if (healing.enabled) {
      // ShapeFix pass. Sewing + solid creation only when the file carries no solids (IGES, surface-only STEP):
      // on solid models it would merge touching bodies.
      const surfaceOnly = nvol === 0 && entities(gmsh, 2).length > 0
      const base = healing.tolerance > 0 ? healing.tolerance : 1e-8
      const top = nvol ? 3 : 2
      const poles = degenerateCurves(gmsh, top)
      heal(gmsh, healing, base, surfaceOnly)
      const keep = lostPoles(gmsh, top, poles)
      if (keep.length) {
        // ShapeFix removed the degenerated (pole) edges of a periodic face (a sphere): gmsh cannot mesh that face any
        // more (F-4). Import again and leave those bodies unhealed.
        gmsh.clear()
        importCad(gmsh, path, ext, fixed?.fixed ?? null)
        heal(gmsh, healing, base, surfaceOnly, keep)
        const what = keep.length === 1 ? (top === 3 ? 'body' : 'face') : (top === 3 ? 'bodies' : 'faces')
        const shown = keep.join(', ')
        emit.log(`Healing would remove the degenerated (pole) edges of periodic faces in ${what} ${shown}; kept them unhealed`)
        notes.warnings.push(`Healing left ${what} ${shown} unhealed: it would remove the degenerated (pole) edges of periodic faces (spheres, cones, ...), which then cannot be meshed.`)
      }
      if (surfaceOnly && healing.sew_faces && healing.make_solids && !entities(gmsh, 3).length) {
        sewSurfaces(gmsh, base, units, notes, () => {
          gmsh.clear()
          importCad(gmsh, path, ext, fixed?.fixed ?? null)
          heal(gmsh, healing, base, surfaceOnly, keep)
        }, emit)
      } else if (surfaceOnly && entities(gmsh, 3).length) {
        notes.warnings.push(`Surfaces were sewn into solid bodies during healing (sewing tolerance ${fmtG(base)} ${units}).`)
        notes.sew_tolerance = base
      }
    }
    if (detectInterfaces && entities(gmsh, 3).length > 1) {
      // before removeAllDuplicates / fragment: both merge interfering bodies, which hides the overlap
      notes.interference = detectInterference(gmsh, entities(gmsh, 3).map(([, t]) => t), healing, notes.warnings)
    }
    const groups = nvol > 0 ? activeGroups(healing) : []
    if (healing.remove_duplicates && healing.enabled && healing.conformal_assembly && !groups.length) {
      // removeAllDuplicates fragments everything: it would share faces across groups (each group's own fragment removes
      // the duplicates within it), share faces with conformal assembly off (F-14) and change the topology with healing
      // off (F-15)
      gmsh.model.occ.removeAllDuplicates()
      gmsh.model.occ.synchronize()
    }
    // before the conformal fragment, which then makes the new interfaces shared with touching bodies
    if (operations.length) notes.operations = applyOperations(gmsh, operations, (t, l) => emit.log(t, l), scale)
    const vols = entities(gmsh, 3)
    if (vols.length === 0 && entities(gmsh, 2).length) {
      notes.warnings.push('No solid bodies found; geometry imported as surfaces (shell). Volume meshing is unavailable unless the surfaces form a closed shell.')
    }
    if (groups.length && vols.length > 1) {
      // share topology per group: fragment within each group, tie touching bodies of different groups
      const { diag } = modelBbox(gmsh)
      const res = applyGroups(gmsh, groups, scale, Math.max(healing.tolerance, 1e-7 * diag), diag, notes.warnings, (t) => emit.log(t))
      notes.fragmented = true
      notes.groups = res.groups
      notes.ties = res.ties
    } else if (healing.conformal_assembly && vols.length > 1) {
      // fragment all bodies against each other so touching bodies share faces -> conformal mesh
      try {
        gmsh.model.occ.fragment(flatten(vols.slice(0, 1)), flatten(vols.slice(1)))
        gmsh.model.occ.synchronize()
        notes.fragmented = true
      } catch (e) {
        notes.warnings.push(`Could not make assembly conformal: ${errorText(e)}`)
      }
    }
    const nNow = entities(gmsh, 3).length
    if (nvol !== nNow) emit.log(`Healing changed body count ${nvol} -> ${nNow}`)
    removeStrayEntities(gmsh) // free lower-dimensional entities that are not part of any body
  } else {
    gmsh.merge(path)
    if (scaled) {
      gmsh.model.mesh.affineTransform([scale, 0, 0, 0, 0, scale, 0, 0, 0, 0, scale, 0])
      emit.log(`Scaled geometry by ${scale} (${source} -> ${units})`)
    }
    // reconstruct CAD-like topology from the input triangles in our own code (meshShell), not gmsh's classifySurfaces,
    // so both engines get the same faces (F-17); no volume unless the shell is closed (F-16)
    buildMeshSource(gmsh, notes, emit)
    notes.operations = operations.map((o) => ({ id: o.id ?? '', status: 'unsupported', body_tag: null, candidates: [], pieces: [], message: 'Geometry operations need CAD input (STEP, IGES, BREP).' }))
  }
  return notes
}

/** Mass properties of a mesh source's closed shells (bodies by volume tag), face areas and curve lengths. */
export interface MeshShellNotes {
  closed: boolean; stats: ShellStats; bodies: Map<number, MassProps>; faces: Map<number, { area: number; centroid: number[] }>
  edges: Map<number, number>
}

/** Replace the merged triangles by discrete entities from meshShell.buildShell: points, curves and faces carrying the
 * input triangles, reparametrised for meshing (createGeometry), and one volume per closed shell (cavities as inner
 * loops). An open or non-manifold shell gets a "not closed" warning and no volume. Twin of
 * geometry_io.build_mesh_source. */
export function buildMeshSource(gmsh: Gmsh, notes: ImportNotes, emit: Emitter): void {
  const all = gmsh.model.mesh.getNodes(-1, -1, false, false)
  const pos = new Map<number, number>()
  all.nodeTags.forEach((t, i) => pos.set(t, i))
  const els = gmsh.model.mesh.getElements(2, -1)
  const tris: number[] = []
  els.elementTypes.forEach((et, k) => {
    const en = els.nodeTags[k]
    if (et === 2) for (const x of en) tris.push(pos.get(x)!)
    else if (et === 3) { // quads (OBJ/PLY): two triangles each
      for (let q = 0; q < en.length; q += 4) {
        const [a, b, c, d] = [pos.get(en[q])!, pos.get(en[q + 1])!, pos.get(en[q + 2])!, pos.get(en[q + 3])!]
        tris.push(a, b, c, a, c, d)
      }
    }
  })
  const shell = buildShell(all.coord, tris)
  const st = shell.stats
  emit.log(`Mesh source: ${st.triangles} triangles, ${st.nodes} nodes, ${st.shells} shell(s), ${st.free_edges} free / `
    + `${st.nonmanifold_edges} non-manifold edges -> ${shell.faces.length} faces, ${shell.curves.length} curves`)
  if (st.degenerate_triangles || st.duplicate_triangles) {
    notes.warnings.push(`Mesh source: ignored ${st.degenerate_triangles} degenerate and ${st.duplicate_triangles} duplicate triangles.`)
  }
  const w = closureWarning(st)
  if (w) notes.warnings.push(w)
  gmsh.model.removeEntities(gmsh.model.getEntities(-1).dimTags, true)
  gmsh.model.mesh.clear()
  const owner = new Uint8Array(shell.nodes.length)
  const addNodes = (dim: number, tag: number, ids: number[]) => {
    const mine = ids.filter((v) => !owner[v])
    for (const v of mine) owner[v] = 1
    if (mine.length) gmsh.model.mesh.addNodes(dim, tag, mine.map((v) => v + 1), mine.flatMap((v) => shell.nodes[v]))
  }
  const pointTag = new Map(shell.points.map((v, i) => [v, i + 1]))
  for (const [v, t] of pointTag) {
    gmsh.model.addDiscreteEntity(0, t)
    addNodes(0, t, [v])
  }
  for (const c of shell.curves) {
    const ch = c.nodes
    gmsh.model.addDiscreteEntity(1, c.tag, [pointTag.get(ch[0])!, pointTag.get(ch[ch.length - 1])!])
    addNodes(1, c.tag, ch.slice(1, -1))
    const seg: number[] = []
    for (let k = 0; k < ch.length - 1; k++) seg.push(ch[k] + 1, ch[k + 1] + 1)
    gmsh.model.mesh.addElementsByType(c.tag, 1, [], seg)
  }
  for (const f of shell.faces) {
    gmsh.model.addDiscreteEntity(2, f.tag, f.curves)
    addNodes(2, f.tag, [...new Set(f.tris)].sort((p, q) => p - q))
    gmsh.model.mesh.addElementsByType(f.tag, 2, [], f.tris.map((v) => v + 1))
  }
  gmsh.model.mesh.createGeometry()
  for (const b of shell.bodies) {
    try {
      const loops = b.shells.map((fs) => gmsh.model.geo.addSurfaceLoop(fs))
      gmsh.model.geo.addVolume(loops, b.tag)
    } catch (e) {
      notes.warnings.push(`Closed surface ${b.tag} could not be turned into a volume (${errorText(e)}).`)
    }
  }
  gmsh.model.geo.synchronize()
  notes.classified_faces = shell.faces.length
  notes.mesh_shell = {
    closed: shell.closed, stats: st,
    bodies: new Map(shell.bodies.map((b) => [b.tag, { volume: b.volume, area: b.area, centroid: b.centroid, inertia: b.inertia }])),
    faces: new Map(shell.faces.map((f) => [f.tag, { area: f.area, centroid: f.centroid }])),
    edges: shell.curve_length,
  }
}

export const MAX_INTERFERENCE_PAIRS = 2000

/** Largest axis separation of two boxes (negative when they overlap on every axis). */
function bboxGap(a: number[], b: number[]): number {
  return Math.max(...[0, 1, 2].map((k) => Math.max(a[k] - b[k + 3], b[k] - a[k + 3])))
}

/** Classify body pairs before they are merged: overlap (interfering volumes), contact (touching) or gap (closer than
 * healing.gap_tolerance). Pairs are prefiltered by bounding box. Booleans are computed with their inputs kept and their
 * results removed again, so the model and its entity tags stay exactly as without the checks.
 *
 * Removing duplicates / fragmenting renumbers bodies and splits overlapping ones, so every body is described by
 * fingerprints of the pieces it will become: itself, or itself minus the bodies it overlaps, plus the overlap regions.
 * buildInterfaces (geometry.ts) matches them against the final bodies. */
export function detectInterference(gmsh: Gmsh, volTags: number[], healing: HealingSettings, warnings: string[]): Interference {
  const { diag } = modelBbox(gmsh)
  const touch = Math.max(healing.tolerance, 1e-7 * diag)
  const reach = Math.max(healing.gap_tolerance, 0) + touch
  const boxes = new Map(volTags.map((t) => [t, bbox(gmsh, 3, t)]))
  const volumes = new Map(volTags.map((t) => [t, mass(gmsh, 3, t)]))
  let candidates: [number, number][] = []
  volTags.forEach((a, i) => { for (const b of volTags.slice(i + 1)) if (bboxGap(boxes.get(a)!, boxes.get(b)!) <= reach) candidates.push([a, b]) })
  if (candidates.length > MAX_INTERFERENCE_PAIRS) {
    warnings.push(`Interface detection checked the first ${MAX_INTERFERENCE_PAIRS} of ${candidates.length} candidate body pairs.`)
    candidates = candidates.slice(0, MAX_INTERFERENCE_PAIRS)
  }
  const pairs: InterferencePair[] = []
  const partners = new Map<number, number[]>()
  for (const [a, b] of candidates) {
    let overlap = 0
    let region: Fingerprint[] = []
    if (bboxGap(boxes.get(a)!, boxes.get(b)!) < -touch) {
      region = booleanFingerprints(gmsh, 'intersect', a, [b]).filter((fp) => fp[0] > 0)
      overlap = region.reduce((s, fp) => s + fp[0], 0)
    }
    if (overlap > Math.max(1e-12 * diag ** 3, 1e-6 * Math.min(volumes.get(a)!, volumes.get(b)!))) {
      pairs.push({ kind: 'overlap', a, b, volume: overlap, region })
      partners.set(a, [...(partners.get(a) ?? []), b])
      partners.set(b, [...(partners.get(b) ?? []), a])
      continue
    }
    let d: ReturnType<Gmsh['model']['occ']['getDistance']>
    try { d = gmsh.model.occ.getDistance(3, a, 3, b) } catch { continue }
    if (d.distance <= touch) pairs.push({ kind: 'contact', a, b })
    else if (d.distance <= healing.gap_tolerance) pairs.push({ kind: 'gap', a, b, distance: d.distance, point_a: [d.x1, d.y1, d.z1], point_b: [d.x2, d.y2, d.z2] })
  }
  const bodies: Interference['bodies'] = {}
  for (const t of [...new Set(pairs.flatMap((p) => [p.a, p.b]))].sort((x, y) => x - y)) {
    const pieces = partners.has(t) ? booleanFingerprints(gmsh, 'cut', t, partners.get(t)!).filter((fp) => fp[0] > 0) : []
    bodies[t] = { full: [volumes.get(t)!, ...occCenter(gmsh, t)], pieces }
  }
  gmsh.model.occ.synchronize()
  return { pairs, bodies }
}

/** Fingerprints of the solids of a boolean whose inputs are kept; the result is removed again. */
function booleanFingerprints(gmsh: Gmsh, op: 'intersect' | 'cut', obj: number, tools: number[]): Fingerprint[] {
  let out: DimTag[]
  try {
    out = dimTagPairs(gmsh.model.occ[op]([3, obj], flatten(tools.map((t) => [3, t])), -1, false, false).outDimTags)
  } catch {
    return []
  }
  const fps = out.filter(([d]) => d === 3).map(([, t]) => [mass(gmsh, 3, t), ...occCenter(gmsh, t)])
  if (out.length) gmsh.model.occ.remove(flatten(out), true)
  return fps
}

function occCenter(gmsh: Gmsh, tag: number): number[] {
  try {
    const c = gmsh.model.occ.getCenterOfMass(3, tag)
    return [c.x, c.y, c.z]
  } catch {
    return [0, 0, 0]
  }
}

function removeStrayEntities(gmsh: Gmsh): void {
  for (const dim of [2, 1, 0]) {
    const stray: [number, number][] = []
    for (const [d, t] of entities(gmsh, dim)) {
      const up = gmsh.model.getAdjacencies(d, t).upward
      if (up.length === 0 && entities(gmsh, dim + 1).length > 0) stray.push([d, t])
    }
    if (stray.length) {
      try { gmsh.model.removeEntities(flatten(stray), false) } catch { /* keep them */ }
    }
  }
}

// STEP length units: SI prefixes on METRE and the names of the common conversion-based units, in mm per unit.
const SI_PREFIX_MM: Record<string, number> = { '': 1000, KILO: 1e6, DECI: 100, CENTI: 10, MILLI: 1, MICRO: 1e-3, NANO: 1e-6 }
const CONVERSION_MM: Record<string, number> = {
  INCH: 25.4, FOOT: 304.8, FEET: 304.8, YARD: 914.4, MILE: 1609344, MIL: 0.0254, THOU: 0.0254, MILLIMETRE: 1, MILLIMETER: 1,
  CENTIMETRE: 10, CENTIMETER: 10, METRE: 1000, METER: 1000, MICRON: 1e-3,
}
const GUAC = /GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\s*\(([^)]*)\)/gi
const SI_LEN = /SI_UNIT\s*\(\s*(?:\.(\w+)\.|\$)\s*,\s*\.METRE\.\s*\)/i
const CONV = /CONVERSION_BASED_UNIT\s*\(\s*'([^']*)'\s*,\s*#(\d+)/i
const MEASURE = /\(\s*([-+0-9.EeDd]+)\s*\)\s*,\s*#(\d+)/
const LENGTH_UNIT = /\bLENGTH_UNIT\s*\(/i

/** Looks up STEP entity instances (#n = ...;) by number without parsing the whole file. */
class StepEntities {
  private cache = new Map<number, string | null>()
  readonly text: string
  constructor(text: string) { this.text = text }
  get(ref: number): string | null {
    if (!this.cache.has(ref)) {
      // an instance ends at the first ';' outside a string
      const m = new RegExp(`(?<![\\w#])#${ref}\\s*=\\s*((?:'(?:[^']|'')*'|[^;'])*);`).exec(this.text)
      this.cache.set(ref, m ? m[1] : null)
    }
    return this.cache.get(ref) ?? null
  }
}

/** Name in UNIT_MM of a length unit given in mm per unit (null when it is not one of them). */
export function unitName(mm: number): string | null {
  for (const [name, v] of Object.entries(UNIT_MM)) if (Math.abs(v - mm) <= 1e-6 * v) return name
  return null
}

function lengthUnitMm(ent: StepEntities, ref: number, depth = 0): number | null {
  const text = ent.get(ref)
  if (text === null || depth > 4) return null
  // Conversion-based first: an INCH unit is defined through a SI_UNIT(.MILLI.,.METRE.) instance, which a complex
  // instance may also carry inline.
  const c = CONV.exec(text)
  if (c) {
    const named = CONVERSION_MM[c[1].trim().toUpperCase()]
    if (named !== undefined) return named
    const m = MEASURE.exec(ent.get(Number(c[2])) ?? '') // LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#352)
    if (m) {
      const base = lengthUnitMm(ent, Number(m[2]), depth + 1)
      const v = Number(m[1].replace(/[Dd]/, 'E'))
      if (base !== null && Number.isFinite(v)) return v * base
    }
    return null
  }
  const s = SI_LEN.exec(text)
  if (s) return SI_PREFIX_MM[(s[1] ?? '').toUpperCase()] ?? null
  return null
}

/**
 * mm per unit of the length unit a STEP file's geometry is declared in (null when none is declared). Follows
 * GLOBAL_UNIT_ASSIGNED_CONTEXT to its LENGTH_UNIT instance. Matching unit patterns anywhere in the file is wrong: the
 * INCH conversion-based unit is defined through a SI_UNIT(.MILLI.,.METRE.) instance (F-5). Twin of
 * geometry_io.parse_step_length_unit.
 */
export function parseStepLengthUnit(text: string): number | null {
  const ent = new StepEntities(text)
  for (const g of text.matchAll(GUAC)) {
    for (const r of g[1].matchAll(/#(\d+)/g)) {
      if (LENGTH_UNIT.test(ent.get(Number(r[1])) ?? '')) {
        const v = lengthUnitMm(ent, Number(r[1]))
        if (v !== null) return v
      }
    }
  }
  // No context to follow (truncated or unusual file): any length unit instance, conversion-based ones first.
  for (const pat of [CONV, SI_LEN]) {
    for (const m of text.matchAll(new RegExp(pat.source, 'gi'))) {
      const heads = [...text.slice(Math.max(0, m.index - 4000), m.index).matchAll(/#(\d+)\s*=/g)]
      const num = heads.length ? Number(heads[heads.length - 1][1]) : null
      if (num !== null && LENGTH_UNIT.test(ent.get(num) ?? '')) {
        const v = lengthUnitMm(ent, num)
        if (v !== null) return v
      }
    }
  }
  return null
}

/** Length unit declared in a STEP file (gmsh exposes no API for it): a UNIT_MM name, 'other' for a declared unit
 * outside that table, null when the file declares none. Twin of geometry_io.detect_step_units. */
export function detectStepUnits(bytes: Uint8Array): string | null {
  const mm = parseStepLengthUnit(new TextDecoder('latin1').decode(bytes))
  return mm === null ? null : unitName(mm) ?? 'other'
}

export function modelBbox(gmsh: Gmsh): { bbox: number[]; diag: number } {
  let b: number[]
  try {
    b = bbox(gmsh, -1, -1)
  } catch {
    b = [0, 0, 0, 1, 1, 1]
  }
  const diag = Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) || 1.0
  return { bbox: b, diag }
}

export function entityName(gmsh: Gmsh, dim: number, tag: number, fallback: string): string {
  let name = ''
  try { name = gmsh.model.getEntityName(dim, tag).name || '' } catch { /* unnamed */ }
  name = (name.split('/').pop() ?? '').trim()
  if (!name || name.toLowerCase().startsWith('open cascade step translator') || OCC_SHAPE_TYPES.has(name)) return fallback
  return name
}

/** Labels OpenCASCADE gives unnamed shapes (the shape type). Not a name: an unnamed IGES compound's label even lands on
 * the solid that sewing creates later (F05). Twin of geometry_io.OCC_SHAPE_TYPES. */
const OCC_SHAPE_TYPES = new Set(['COMPOUND', 'COMPSOLID', 'SOLID', 'SHELL', 'FACE', 'WIRE', 'EDGE', 'VERTEX'])

export function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

// IGES global section, parameters 14 (units flag) and 15 (units name). Flag 3 means "the name says".
const IGES_UNIT_FLAGS: Record<number, string> = { 1: 'in', 2: 'mm', 4: 'ft', 5: 'mi', 6: 'm', 7: 'km', 8: 'mil', 9: 'um', 10: 'cm', 11: 'uin' }
const IGES_UNIT_NAMES: Record<string, string> = {
  IN: 'in', INCH: 'in', MM: 'mm', FT: 'ft', MI: 'mi', M: 'm', KM: 'km', MIL: 'mil', UM: 'um', MICRON: 'um', CM: 'cm', UIN: 'uin',
}

/** [value, start, end] of each global-section parameter; Hollerith strings (nH...) are unwrapped. The parameter and
 * record delimiters are parameters 1 and 2 themselves (',' and ';' when empty). Twin of geometry_io._iges_params. */
export function igesParams(g: string): [string, number, number][] | null {
  let pd = ','
  let rd = ';'
  const m = /^\s*1H(.)/.exec(g)
  if (m) pd = m[1]
  const out: [string, number, number][] = []
  const n = g.length
  let i = 0
  while (i <= n) {
    const start = i
    const h = /^\s*(\d+)H/.exec(g.slice(i))
    let value: string
    if (h) {
      const j = i + h[0].length
      const k = Number(h[1])
      if (j + k > n) return null
      value = g.slice(j, j + k)
      i = j + k
      while (i < n && g[i] === ' ') i++
    } else {
      const j = i
      while (i < n && g[i] !== pd && g[i] !== rd) i++
      value = g.slice(j, i).trim()
    }
    out.push([value, start, i])
    if (out.length === 2 && value) rd = value
    if (i >= n || g[i] === rd) break
    if (g[i] !== pd) return null // not where a delimiter should be: not a global section we understand
    i++
  }
  return out
}

/**
 * Check the IGES global-section units flag: { fixed: the file rewritten with flag 2 / "MM", unit: the declared unit,
 * problem: "units flag ..." when it is invalid }. OpenCASCADE transfers nothing from a file whose units flag is invalid,
 * and (with import-time ShapeFix) used to crash on that empty transfer (F-6). loadGeometry rejects such a file unless
 * source_unit names the unit, and then imports the rewritten copy (read as mm) and scales it from that unit.
 * Twin of geometry_io.iges_units.
 */
export function igesUnits(bytes: Uint8Array): { fixed: Uint8Array | null; unit: string | null; problem: string | null } {
  const none = { fixed: null, unit: null, problem: null }
  const text = new TextDecoder('latin1').decode(bytes)
  const lines = text.match(/[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$/g) ?? []
  const gidx = lines.map((ln, k) => (ln.replace(/[\r\n]+$/, '').length >= 73 && ln[72] === 'G' ? k : -1)).filter((k) => k >= 0)
  if (!gidx.length) return none
  const g = gidx.map((k) => lines[k].slice(0, 72)).join('')
  const params = igesParams(g)
  if (!params || params.length < 14) return none
  const flagText = params[13][0].trim()
  const name = params.length > 14 ? params[14][0].trim().toUpperCase() : ''
  let flag: number | null = flagText ? Math.trunc(Number(flagText)) : 1 // empty: the IGES default, inches
  if (Number.isNaN(flag)) flag = null
  const unit = flag === 3 ? IGES_UNIT_NAMES[name] ?? null : flag !== null ? IGES_UNIT_FLAGS[flag] ?? null : null
  if (unit !== null) return { fixed: null, unit, problem: null }
  const shown = flagText + (name ? ` ('${params[14][0].trim()}')` : '')
  // replace parameters 14 and 15 and re-wrap the global section into 72-column records
  const end15 = params.length > 14 ? params[14][2] : params[13][2]
  const sep = params.length > 14 ? g[params[13][2]] : ''
  const g2 = (g.slice(0, params[13][1]) + '2' + sep + '2HMM' + g.slice(end15)).replace(/ +$/, '')
  const recs: string[] = []
  for (let k = 0; k < g2.length; k += 72) recs.push(g2.slice(k, k + 72))
  if (!recs.length) recs.push('')
  const nl = lines[gidx[0]].endsWith('\r\n') ? '\r\n' : '\n'
  const newG = recs.map((r, k) => `${r.padEnd(72)}G${String(k + 1).padStart(7, '0')}${nl}`)
  const rest = [...lines.slice(0, gidx[0]), ...newG, ...lines.slice(gidx[gidx.length - 1] + 1)]
  for (let k = rest.length - 1; k >= 0; k--) {
    if (rest[k].length >= 73 && rest[k][72] === 'T') {
      rest[k] = rest[k].replace(/G\s*\d{7}/, `G${String(newG.length).padStart(7, '0')}`)
      break
    }
  }
  const out = rest.join('')
  const fixed = new Uint8Array(out.length)
  for (let k = 0; k < out.length; k++) fixed[k] = out.charCodeAt(k) & 0xff
  return { fixed, unit: null, problem: `units flag ${shown}` }
}

/** A WebAssembly trap ("null function", "unreachable", "memory access out of bounds") means the kernel crashed rather
 * than rejecting the input; say that instead of the trap text (F-6). Twin of jobs.exit_message for negative exit codes. */
export function crashMessage(kind: string, e: unknown): string | null {
  const trap = (typeof WebAssembly !== 'undefined' && e instanceof WebAssembly.RuntimeError) || (e as Error | null)?.name === 'RuntimeError'
  if (!trap) return null
  if (kind === 'geometry') {
    return 'The geometry kernel crashed while reading the file. The file may be corrupt or use a variant mesh0 cannot read; '
      + 'try exporting it again, preferably as STEP.'
  }
  return 'The meshing engine crashed. Try other mesh settings, or simplify the geometry.'
}

/** Shared geometry import + healing so that the topology analysis and the meshing job see the exact same
 * entity tags (twin of services/mesher/mesh0_mesher/worker/geometry_io.py). */
import type { HealingSettings } from '../lib/types.ts'
import { bbox, entities, flatten, type Emitter, type Gmsh } from './gmsh.ts'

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
  const on = h.enabled ? 1 : 0
  gmsh.option.setNumber('Geometry.OCCFixDegenerated', on && Number(h.fix_degenerated))
  gmsh.option.setNumber('Geometry.OCCFixSmallEdges', on && Number(h.fix_small_edges))
  gmsh.option.setNumber('Geometry.OCCFixSmallFaces', on && Number(h.fix_small_faces))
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

/** Millimetres per unit. */
export const UNIT_MM: Record<string, number> = { mm: 1, cm: 10, m: 1000, in: 25.4, ft: 304.8 }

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

/** Import CAD or mesh geometry (already written to `path` in gmsh's MEMFS) into the current model. */
export function loadGeometry(gmsh: Gmsh, path: string, healing: HealingSettings, emit: Emitter): ImportNotes {
  const ext = detectFormat(path)
  applyHealingOptions(gmsh, healing)
  const declared = ext === '.step' || ext === '.stp' ? detectStepUnits(gmsh.FS.readFile(path) as Uint8Array) : null
  const { scale, source } = resolveScale(ext, declared, healing)
  const units = healing.target_unit ?? 'mm'
  const notes: ImportNotes = {
    format: ext, warnings: [], source_kind: CAD_FORMATS.includes(ext) ? 'cad' : 'mesh',
    declared_units: declared, source_unit: source, units, scale,
  }
  const scaled = Math.abs(scale - 1) > 1e-12

  if (CAD_FORMATS.includes(ext)) {
    // scale at import (a similarity transform: planes, cylinders, ... stay analytic, unlike occ.dilate);
    // healing and the small-feature checks then work in model units
    gmsh.option.setNumber('Geometry.OCCScaling', scale)
    gmsh.model.occ.importShapes(path, false)
    gmsh.model.occ.synchronize()
    if (scaled) emit.log(`Scaled geometry by ${scale} (${source} -> ${units})`)
    const nvol = entities(gmsh, 3).length
    if (healing.enabled) {
      // ShapeFix pass. Sewing + solid creation only when the file carries no solids (IGES, surface-only STEP):
      // on solid models it would merge touching bodies.
      const surfaceOnly = nvol === 0 && entities(gmsh, 2).length > 0
      gmsh.model.occ.healShapes([], healing.tolerance > 0 ? healing.tolerance : 1e-8, healing.fix_degenerated, healing.fix_small_edges,
        healing.fix_small_faces, healing.sew_faces && surfaceOnly, healing.make_solids && surfaceOnly)
      gmsh.model.occ.synchronize()
      if (surfaceOnly && entities(gmsh, 3).length) notes.warnings.push('Surfaces were sewn into solid bodies during healing.')
    }
    if (healing.remove_duplicates) {
      gmsh.model.occ.removeAllDuplicates()
      gmsh.model.occ.synchronize()
    }
    const vols = entities(gmsh, 3)
    if (vols.length === 0 && entities(gmsh, 2).length) {
      notes.warnings.push('No solid bodies found; geometry imported as surfaces (shell). Volume meshing is unavailable unless the surfaces form a closed shell.')
    }
    if (healing.conformal_assembly && vols.length > 1) {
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
    // reconstruct CAD-like topology from the discrete surface: classify by dihedral angle
    const angle = 40.0
    gmsh.model.mesh.classifySurfaces((angle * Math.PI) / 180, true, true, Math.PI)
    gmsh.model.mesh.createGeometry()
    const surfaces = entities(gmsh, 2)
    try {
      const loop = gmsh.model.geo.addSurfaceLoop(surfaces.map(([, t]) => t))
      gmsh.model.geo.addVolume([loop])
      gmsh.model.geo.synchronize()
    } catch (e) {
      notes.warnings.push(`Surface mesh is not a closed shell; volume could not be created (${errorText(e)}).`)
      gmsh.model.geo.synchronize()
    }
    notes.classified_faces = surfaces.length
  }
  return notes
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

const UNIT_PATTERNS: [RegExp, string][] = [
  [/SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)/i, 'mm'],
  [/SI_UNIT\s*\(\s*\.CENTI\.\s*,\s*\.METRE\.\s*\)/i, 'cm'],
  [/SI_UNIT\s*\(\s*\$\s*,\s*\.METRE\.\s*\)/i, 'm'],
  [/CONVERSION_BASED_UNIT\s*\(\s*'INCH'/i, 'in'],
  [/CONVERSION_BASED_UNIT\s*\(\s*'FOOT'/i, 'ft'],
]

/** Length unit declared in a STEP file header (gmsh exposes no API for it). */
export function detectStepUnits(bytes: Uint8Array): string | null {
  const head = new TextDecoder('latin1').decode(bytes.subarray(0, 2_000_000))
  for (const [pat, unit] of UNIT_PATTERNS) if (pat.test(head)) return unit
  return null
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
  if (!name || name.toLowerCase().startsWith('open cascade step translator')) return fallback
  return name
}

export function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

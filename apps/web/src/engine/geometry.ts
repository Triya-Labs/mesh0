/** Geometry job: import -> heal -> topology report -> small-feature detection -> viewport tessellation
 * (twin of worker/geometry_worker.py). */
import type { BodyInfo, EdgeInfo, FaceInfo, Gap, GeometryTopology, HealingSettings, Interface, SmallFeature, SplitOperation, VertexInfo } from '../lib/types.ts'
import { DEFAULT_GLOBAL } from '../lib/types.ts'
import { pack, type PackBuffer } from './binary.ts'
import { bbox, boundary, entities, mass, uniqueAbsTags, type Emitter, type Gmsh } from './gmsh.ts'
import { entityName, errorText, initGmsh, loadGeometry, modelBbox, type Fingerprint, type ImportNotes } from './geometryIo.ts'
import { resolveSizes } from './sizing.ts'
import { bodyContactArea, commonEdgeLength } from './groups.ts'

/** Inertia tensor about the centre of mass for unit density (OCC GProp), row-major 3x3. */
function inertia(gmsh: Gmsh, dim: number, tag: number): number[] {
  try {
    return Array.from(gmsh.model.occ.getMatrixOfInertia(dim, tag).mat)
  } catch {
    return []
  }
}

function center(gmsh: Gmsh, dim: number, tag: number): number[] {
  try {
    const c = gmsh.model.occ.getCenterOfMass(dim, tag)
    return [c.x, c.y, c.z]
  } catch {
    const b = bbox(gmsh, dim, tag)
    return [(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2]
  }
}

const bboxCenter = (b: number[]) => [(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2]

/** Bodies sharing a name (patterned parts, unnamed STEP solids) get ' (2)', ' (3)' ... suffixes. */
export function uniqueBodyNames(bodies: { name: string }[]): void {
  const seen = new Map<string, number>()
  const taken = new Set(bodies.map((b) => b.name))
  for (const b of bodies) {
    const n = (seen.get(b.name) ?? 0) + 1
    seen.set(b.name, n)
    if (n > 1) {
      let k = n
      while (taken.has(`${b.name} (${k})`)) k++
      b.name = `${b.name} (${k})`
      taken.add(b.name)
    }
  }
}

export function analyzeTopology(gmsh: Gmsh, filename: string, fmt: string, healing: HealingSettings, notes: ImportNotes): GeometryTopology {
  const { bbox: box, diag } = modelBbox(gmsh)
  const bodies: BodyInfo[] = []
  const faces: FaceInfo[] = []
  const edges: EdgeInfo[] = []
  const vertices: VertexInfo[] = []
  const bodyOfFace = new Map<number, number[]>()
  const isCad = notes.source_kind === 'cad'
  // mesh sources: mass properties from the closed triangle shells (meshShell, divergence theorem; F-8)
  const shellBodies = notes.mesh_shell?.bodies ?? new Map()
  const shellFaces = notes.mesh_shell?.faces ?? new Map()
  const shellEdges = notes.mesh_shell?.edges ?? new Map()

  for (const [i, [d, t]] of entities(gmsh, 3).entries()) {
    const ftags = uniqueAbsTags(boundary(gmsh, [[d, t]], false, false, false))
    // combined=false: shared edges would cancel out in a combined boundary of a closed shell
    const etags = uniqueAbsTags(boundary(gmsh, ftags.map((f) => [2, f]), false, false, false))
    for (const f of ftags) bodyOfFace.set(f, [...(bodyOfFace.get(f) ?? []), t])
    const sb = shellBodies.get(t)
    bodies.push({
      tag: t,
      name: entityName(gmsh, d, t, `Body ${i + 1}`),
      volume: isCad ? mass(gmsh, 3, t) : (sb?.volume ?? 0.0),
      area: isCad ? ftags.reduce((a, f) => a + mass(gmsh, 2, f), 0) : (sb?.area ?? 0.0),
      bbox: bbox(gmsh, d, t),
      centroid: isCad ? center(gmsh, d, t) : (sb ? [...sb.centroid] : [0, 0, 0]),
      inertia: isCad ? inertia(gmsh, d, t) : (sb ? [...sb.inertia] : []),
      face_tags: ftags,
      edge_tags: etags,
    })
  }
  uniqueBodyNames(bodies)

  for (const [d, t] of entities(gmsh, 2)) {
    const fbb = bbox(gmsh, d, t)
    faces.push({
      tag: t,
      type: gmsh.model.getType(d, t).entityType,
      area: isCad ? mass(gmsh, 2, t) : (shellFaces.get(t)?.area ?? 0.0),
      body_tags: bodyOfFace.get(t) ?? [],
      edge_tags: uniqueAbsTags(boundary(gmsh, [[d, t]], false, false, false)),
      bbox: fbb,
      centroid: isCad ? center(gmsh, d, t) : (shellFaces.has(t) ? [...shellFaces.get(t)!.centroid] : bboxCenter(fbb)),
    })
  }

  for (const [d, t] of entities(gmsh, 1)) {
    const adj = gmsh.model.getAdjacencies(d, t)
    const ebb = bbox(gmsh, d, t)
    edges.push({ tag: t, type: gmsh.model.getType(d, t).entityType, length: isCad ? mass(gmsh, 1, t) : (shellEdges.get(t) ?? 0.0), face_tags: [...adj.upward], vertex_tags: [...adj.downward],
      bbox: ebb, centroid: isCad ? center(gmsh, d, t) : bboxCenter(ebb) })
  }

  for (const [d, t] of entities(gmsh, 0)) {
    const up = gmsh.model.getAdjacencies(d, t).upward
    const b = bbox(gmsh, d, t)
    vertices.push({ tag: t, xyz: [b[0], b[1], b[2]], edge_tags: [...up] })
  }

  // ---- small feature detection -------------------------------------------------------
  const thr = healing.small_feature_fraction * diag
  const small: SmallFeature[] = []
  const lengthByTag = new Map(edges.map((e) => [e.tag, e.length]))
  if (isCad) {
    for (const e of edges) {
      if (e.length > 0 && e.length < thr) {
        small.push({ kind: 'short_edge', dim: 1, tag: e.tag, value: e.length, threshold: thr,
          hint: 'Short edge forces tiny elements nearby. Consider merging adjacent faces (virtual topology) or a local minimum size.' })
      }
    }
    for (const f of faces) {
      if (f.area <= 0) continue
      const perim = f.edge_tags.reduce((a, et) => a + (lengthByTag.get(et) ?? 0), 0)
      if (f.area < thr * thr) {
        small.push({ kind: 'small_face', dim: 2, tag: f.tag, value: f.area, threshold: thr * thr,
          hint: 'Very small face. It will be captured by small elements; merge it into a neighbour if it is not structurally relevant.' })
      } else if (perim > 0 && f.area / (perim * perim) < 0.006) {
        small.push({ kind: 'sliver_face', dim: 2, tag: f.tag, value: f.area / (perim * perim), threshold: 0.006,
          hint: 'Sliver face (very high aspect ratio). Expect poorly shaped elements unless it is merged or refined.' })
      }
    }
    for (const b of bodies) {
      if (b.volume > 0 && b.volume < thr ** 3) {
        small.push({ kind: 'tiny_body', dim: 3, tag: b.tag, value: b.volume, threshold: thr ** 3, hint: 'Tiny body; probably a modelling artefact.' })
      }
    }
  }

  const lineWarnings: string[] = []
  const { interfaces, gaps } = buildInterfaces(gmsh, notes, faces, bodies, diag, Math.max(healing.tolerance, 1e-7 * diag), lineWarnings)

  // ---- suggested sizing: identical to the automatic sizing at the default fineness ----
  const [suggMax, suggMin] = resolveSizes(DEFAULT_GLOBAL, diag)
  const totalVolume = bodies.reduce((a, b) => a + b.volume, 0)
  const suggested = {
    max_size: round(suggMax, 4),
    min_size: round(suggMin, 4),
    curvature_normal_angle: DEFAULT_GLOBAL.curvature_normal_angle,
    growth_rate: DEFAULT_GLOBAL.growth_rate,
    estimated_elements_default: totalVolume > 0 ? Math.trunc(totalVolume / (0.14 * (suggMax * 0.65) ** 3)) : 0,
  }

  const isStep = fmt === '.step' || fmt === '.stp'
  const auto = (healing.source_unit ?? 'auto') === 'auto'
  const warningsExtra: string[] = [...lineWarnings]
  if (isStep && notes.declared_units === null && auto) {
    warningsExtra.push('No length unit declared in the file; assuming millimetres. Set the source unit in Healing & units if that is wrong.')
  } else if (!isStep && !['.iges', '.igs'].includes(fmt) && auto) {
    warningsExtra.push(`${fmt.replace('.', '').toUpperCase()} files carry no length unit; numbers were read as millimetres.`)
  }
  return {
    source_filename: filename, format: fmt, units: notes.units, source_units: notes.declared_units, scale_applied: notes.scale, bbox: box, diagonal: diag, bodies, faces, edges, vertices, small_features: small,
    interfaces, gaps,
    healing_applied: { ...healing },
    stats: {
      bodies: bodies.length, faces: faces.length, edges: edges.length, vertices: vertices.length,
      volume: totalVolume, area: bodies.reduce((a, b) => a + b.area, 0),
      small_features: small.length,
      interfaces: interfaces.length, overlaps: interfaces.filter((i) => i.kind === 'overlap').length, gaps: gaps.length,
      fragmented: Boolean(notes.fragmented), source_kind: notes.source_kind,
    },
    suggested,
    warnings: [...notes.warnings, ...warningsExtra],
    operations: notes.operations,
  }
}

/** Interfaces and gaps between bodies, in the tags of the final (merged / fragmented) model (twin of
 * geometry_worker.build_interfaces). Overlaps and gaps come from the checks before merging, whose bodies are found again
 * by fingerprint (volume + centre of mass). Contacts are the faces two final bodies share; an overlap region that became
 * its own body is reported with its overlap, not as two contacts.
 *
 * Touching bodies that were not fragmented get the area of their coincident faces from the live gmsh model; touching
 * bodies with no common area that meet along an edge are a line contact (non-manifold edge): no interface, one warning
 * in `warnings`. touch is at least 1e-7 of the diagonal. */
export function buildInterfaces(gmsh: Gmsh, notes: ImportNotes, faces: FaceInfo[], bodies: BodyInfo[], diag: number, touch = 0, warnings?: string[]): { interfaces: Interface[]; gaps: Gap[] } {
  touch = Math.max(touch, 1e-7 * diag)
  const inter = notes.interference ?? { pairs: [], bodies: {} }
  const areaOf = new Map(faces.map((f) => [f.tag, f.area]))
  const facesOf = new Map(bodies.map((b) => [b.tag, b.face_tags]))
  const finals = bodies.map((b) => [b.tag, [b.volume, ...b.centroid]] as const)
  const match = (fp: Fingerprint): number | null => {
    for (const [tag, g] of finals) {
      if (Math.abs(g[0] - fp[0]) <= 1e-5 * Math.max(fp[0], 1e-30) && Math.hypot(g[1] - fp[1], g[2] - fp[2], g[3] - fp[3]) <= 1e-5 * diag) return tag
    }
    return null
  }
  const final = (t: number): number => {
    const info = inter.bodies[t]
    for (const fp of info?.pieces ?? []) {
      const m = match(fp)
      if (m !== null) return m
    }
    return (info ? match(info.full) : null) ?? t
  }
  const sumArea = (tags: number[]) => tags.reduce((a, f) => a + (areaOf.get(f) ?? 0), 0)

  const interfaces: Interface[] = []
  const gaps: Gap[] = []
  const overlapBodies = new Set<number>()
  const touching = new Map<string, [number, number]>()
  for (const p of inter.pairs) {
    const a = final(p.a), b = final(p.b)
    const [lo, hi] = [Math.min(a, b), Math.max(a, b)]
    if (p.kind === 'overlap') {
      const shared = [...new Set(p.region.map(match).filter((m): m is number => m !== null && m !== a && m !== b))].sort((x, y) => x - y)
      for (const s of shared) overlapBodies.add(s)
      const ftags = [...new Set(shared.flatMap((s) => facesOf.get(s) ?? []))].sort((x, y) => x - y)
      interfaces.push({ id: `overlap-${lo}-${hi}`, kind: 'overlap', body_a: lo, body_b: hi, face_tags: ftags, area: sumArea(ftags), volume: p.volume, overlap_bodies: shared })
    } else if (p.kind === 'gap') {
      const [pa, pb] = a <= b ? [p.point_a, p.point_b] : [p.point_b, p.point_a]
      gaps.push({ body_a: lo, body_b: hi, distance: p.distance, point_a: pa, point_b: pb })
    } else {
      touching.set(`${lo}-${hi}`, [lo, hi])
      if (notes.fragmented || a === b) continue
      // touching bodies that were not fragmented share no faces: their meshes will not be conformal there.
      // Their coincident faces give the contact area (faces_a / faces_b are each body's own faces).
      const c = bodyContactArea(gmsh, lo, hi, touch, diag)
      if (c.area > 0) {
        interfaces.push({ id: `contact-${lo}-${hi}`, kind: 'contact', body_a: lo, body_b: hi, face_tags: [...new Set([...c.faces_a, ...c.faces_b])].sort((x, y) => x - y),
          area: c.area, volume: 0, overlap_bodies: [], faces_a: c.faces_a, faces_b: c.faces_b })
      }
    }
  }

  const contacts = new Map<string, { a: number; b: number; tags: number[] }>()
  for (const f of faces) {
    const bt = f.body_tags
    if (bt.length !== 2 || bt.some((t) => overlapBodies.has(t))) continue
    const [a, b] = [Math.min(...bt), Math.max(...bt)]
    const c = contacts.get(`${a}-${b}`) ?? { a, b, tags: [] }
    c.tags.push(f.tag)
    contacts.set(`${a}-${b}`, c)
  }
  const seen = new Set(interfaces.map((i) => i.id))
  for (const { a, b, tags } of [...contacts.values()].sort((x, y) => x.a - y.a || x.b - y.b)) {
    if (seen.has(`contact-${a}-${b}`)) continue
    const ftags = [...tags].sort((x, y) => x - y)
    interfaces.push({ id: `contact-${a}-${b}`, kind: 'contact', body_a: a, body_b: b, face_tags: ftags, area: sumArea(ftags), volume: 0, overlap_bodies: [] })
  }
  for (const t of notes.ties ?? []) {
    // touching bodies of different share-topology groups: coincident faces, tied in the solver deck
    if (seen.has(`contact-${t.a}-${t.b}`)) continue
    interfaces.push({ id: `contact-${t.a}-${t.b}`, kind: 'contact', body_a: t.a, body_b: t.b, face_tags: [...t.faces_a, ...t.faces_b].sort((x, y) => x - y),
      area: t.area, volume: 0, overlap_bodies: [], tied: true, faces_a: t.faces_a, faces_b: t.faces_b })
  }
  const known = new Set(interfaces.map((i) => i.id))
  for (const [a, b] of [...touching.values()].sort((x, y) => x[0] - y[0] || x[1] - y[1])) {
    if (known.has(`contact-${a}-${b}`) || overlapBodies.has(a) || overlapBodies.has(b)) continue
    // touching without a common area: an edge (line contact, non-manifold) or a point
    const { length } = commonEdgeLength(gmsh, a, b, touch, 1e-7 * diag)
    if (length > 0 && warnings) {
      warnings.push(`Line contact (non-manifold edge): bodies ${a} and ${b} touch only along an edge (${fmtG(length)} long). No contact face: a conformal mesh shares the edge's nodes, a tie or contact between them transfers no load there.`)
    }
  }
  interfaces.sort((x, y) => Number(x.kind !== 'overlap') - Number(y.kind !== 'overlap') || x.body_a - y.body_a || x.body_b - y.body_b)
  gaps.sort((x, y) => x.body_a - y.body_a || x.body_b - y.body_b)
  return { interfaces, gaps }
}

/** Python's f"{x:.6g}" for the lengths in messages. */
function fmtG(x: number): string {
  const p = Number(x.toPrecision(6))
  return Math.abs(p) >= 1e-4 && Math.abs(p) < 1e6 ? String(p) : p.toExponential().replace(/e([+-])(\d)$/, 'e$10$2')
}

/** Python's round(x, n) for display values (half-even differences are irrelevant at 4 decimals). */
function round(x: number, n: number): number {
  return Number(x.toFixed(n))
}

/** Map gmsh node tags to their position in the returned node list (np.argsort + searchsorted in Python). */
function tagIndex(tags: number[]): Map<number, number> {
  const m = new Map<number, number>()
  for (let i = 0; i < tags.length; i++) m.set(tags[i], i)
  return m
}

/** generate(2), skipping the faces gmsh cannot mesh: an error names the face ("Impossible to mesh periodic surface 1"),
 * which is hidden (Mesh.MeshOnlyVisible) before the next try. Twin of geometry_worker._generate_display_mesh. */
function generateDisplayMesh(gmsh: Gmsh, faces: number[]): { skipped: Set<number>; errors: string[] } {
  const skipped = new Set<number>()
  const errors: string[] = []
  try {
    for (let k = 0; k <= faces.length; k++) {
      try {
        gmsh.model.mesh.generate(2)
        break
      } catch (e) {
        // gmsh-wasm prefixes the C-API function name ("gmshModelMeshGenerate: "), Python's message has none
        const msg = errorText(e).replace(/^(Error: )?gmsh\w+: /, '')
        errors.push(msg)
        const m = /surface (\d+)/.exec(msg)
        const tag = m ? Number(m[1]) : null
        if (tag === null || skipped.has(tag) || !faces.includes(tag)) break // no face to blame: keep what was meshed
        skipped.add(tag)
        gmsh.model.mesh.clear()
        gmsh.option.setNumber('Mesh.MeshOnlyVisible', 1)
        gmsh.model.setVisibility([2, tag], 0, false)
      }
    }
  } finally {
    if (skipped.size) {
      gmsh.model.setVisibility([...skipped].sort((a, b) => a - b).flatMap((t) => [2, t]), 1, false)
      gmsh.option.setNumber('Mesh.MeshOnlyVisible', 0)
    }
  }
  return { skipped, errors }
}

/** Warning naming the faces the display tessellation left out. Twin of geometry_worker.tessellation_warning. */
export function tessellationWarning(missing: number[], errors: string[]): string {
  const one = missing.length === 1
  const why = errors.length ? ` (gmsh: ${errors[0]})` : ''
  return `${one ? 'Face' : 'Faces'} ${missing.join(', ')} could not be tessellated for display and ${one ? 'is' : 'are'} not drawn${why}. `
    + `Meshing ${one ? 'it' : 'them'} will probably fail too.`
}

/** Coarse curvature-adapted surface mesh used only for display + picking.
 * Fault tolerant per face, so a display problem never fails an import (F-4): a face gmsh cannot mesh, or whose
 * triangles cannot be read, is left out and named in a warning (pushed to warnings and logged). */
/** mesh_source: the faces already carry the input triangles (geometryIo.buildMeshSource); they are drawn as they are,
 * with normals from the triangles, instead of re-meshing the discrete surfaces (F-38). */
export function tessellate(gmsh: Gmsh, diag: number, warnings?: string[], emit?: Emitter, meshSource = false): { buffers: Record<string, PackBuffer>; meta: Record<string, unknown> } {
  gmsh.option.setNumber('Mesh.MeshSizeFromCurvature', 40)
  gmsh.option.setNumber('Mesh.MeshSizeMax', diag / 30)
  gmsh.option.setNumber('Mesh.MeshSizeMin', diag / 1500)
  gmsh.option.setNumber('Mesh.MeshSizeExtendFromBoundary', 1)
  gmsh.option.setNumber('Mesh.Algorithm', 6)
  gmsh.option.setNumber('Mesh.ElementOrder', 1)
  gmsh.option.setNumber('Mesh.Optimize', 0)
  const faceTags = entities(gmsh, 2).map(([, f]) => f)
  const errors = meshSource ? [] : generateDisplayMesh(gmsh, faceTags).errors

  const positions: Float32Array[] = []
  const normals: Float32Array[] = []
  const indices: Uint32Array[] = []
  const faceOfVertex: Uint32Array[] = []
  const faceRanges: { tag: number; start: number; count: number }[] = []
  const missing: number[] = []
  let vcount = 0
  let icount = 0
  for (const f of faceTags) {
    let nodes: { nodeTags: number[]; coord: number[]; parametricCoord: number[] }
    let els: { elementTypes: number[]; nodeTags: number[][] }
    try {
      nodes = gmsh.model.mesh.getNodes(2, f, true, true)
      els = gmsh.model.mesh.getElements(2, f)
    } catch {
      missing.push(f)
      continue
    }
    const nv = nodes.nodeTags.length
    if (nv === 0) { missing.push(f); continue }
    const local = tagIndex(nodes.nodeTags)
    const tri: number[] = []
    let corrupt = false
    const at = (n: number): number => {
      const i = local.get(n)
      if (i === undefined) { corrupt = true; return 0 }
      return i
    }
    els.elementTypes.forEach((et, k) => {
      const en = els.nodeTags[k]
      if (et === 2) for (const n of en) tri.push(at(n))
      else if (et === 3) {
        for (let q = 0; q < en.length; q += 4) {
          const [a, b, c, d] = [at(en[q]), at(en[q + 1]), at(en[q + 2]), at(en[q + 3])]
          tri.push(a, b, c, a, c, d)
        }
      }
    })
    if (!tri.length || corrupt) { missing.push(f); continue } // corrupt: a triangle node that is not on the face
    // python orders quads' two halves after all triangles of the block: [q012 for all] + [q023 for all]
    reorderQuadHalves(els, tri)
    const coords = nodes.coord
    // normals from parametrisation, oriented to agree with the triangle winding
    let nrm: Float64Array
    try {
      if (meshSource) throw new Error('facet normals') // the parametrisation of a discrete face is not its surface normal
      const n = gmsh.model.getNormal(f, nodes.parametricCoord).normals
      if (n.length !== coords.length) throw new Error('normal count')
      nrm = Float64Array.from(n)
    } catch {
      nrm = new Float64Array(coords.length)
    }
    const nt = tri.length / 3
    const acc = new Float64Array(coords.length)
    let agree = 0
    const fn = new Float64Array(nt * 3)
    for (let t = 0; t < nt; t++) {
      const i0 = tri[t * 3] * 3, i1 = tri[t * 3 + 1] * 3, i2 = tri[t * 3 + 2] * 3
      const ax = coords[i1] - coords[i0], ay = coords[i1 + 1] - coords[i0 + 1], az = coords[i1 + 2] - coords[i0 + 2]
      const bx = coords[i2] - coords[i0], by = coords[i2 + 1] - coords[i0 + 1], bz = coords[i2 + 2] - coords[i0 + 2]
      const cx = ay * bz - az * by, cy = az * bx - ax * bz, cz = ax * by - ay * bx
      fn[t * 3] = cx; fn[t * 3 + 1] = cy; fn[t * 3 + 2] = cz
      // accumulate geometric normals for vertices lacking a parametric normal
      for (const i of [i0, i1, i2]) { acc[i] += cx; acc[i + 1] += cy; acc[i + 2] += cz }
    }
    for (let v = 0; v < nv; v++) {
      if (Math.hypot(nrm[v * 3], nrm[v * 3 + 1], nrm[v * 3 + 2]) < 1e-12) { nrm[v * 3] = acc[v * 3]; nrm[v * 3 + 1] = acc[v * 3 + 1]; nrm[v * 3 + 2] = acc[v * 3 + 2] }
    }
    for (let t = 0; t < nt; t++) {
      for (let c = 0; c < 3; c++) {
        let s = 0
        for (let k = 0; k < 3; k++) s += nrm[tri[t * 3 + k] * 3 + c]
        agree += fn[t * 3 + c] * s
      }
    }
    const sign = agree < 0 ? -1 : 1
    const n32 = new Float32Array(nv * 3)
    for (let v = 0; v < nv; v++) {
      const l = Math.hypot(nrm[v * 3], nrm[v * 3 + 1], nrm[v * 3 + 2]) || 1
      for (let c = 0; c < 3; c++) n32[v * 3 + c] = (sign * nrm[v * 3 + c]) / l
    }
    positions.push(Float32Array.from(coords))
    normals.push(n32)
    indices.push(Uint32Array.from(tri, (x) => x + vcount))
    faceOfVertex.push(new Uint32Array(nv).fill(f))
    faceRanges.push({ tag: f, start: icount, count: tri.length })
    vcount += nv
    icount += tri.length
  }

  const edgePos: Float32Array[] = []
  const edgeIds: Uint32Array[] = []
  const edgeRanges: { tag: number; start: number; count: number }[] = []
  let ecount = 0
  for (const [, e] of entities(gmsh, 1)) {
    let els: { elementTypes: number[]; nodeTags: number[][] }
    let nodes: { nodeTags: number[]; coord: number[] }
    try {
      els = gmsh.model.mesh.getElements(1, e)
      nodes = gmsh.model.mesh.getNodes(1, e, true, false)
    } catch {
      continue
    }
    const seg: number[] = []
    els.elementTypes.forEach((et, k) => { if (et === 1) for (const n of els.nodeTags[k]) seg.push(n) })
    if (!seg.length) continue
    const local = tagIndex(nodes.nodeTags)
    if (seg.some((n) => !local.has(n))) continue
    const pts = new Float32Array(seg.length * 3)
    seg.forEach((n, i) => { const j = local.get(n)! * 3; pts[i * 3] = nodes.coord[j]; pts[i * 3 + 1] = nodes.coord[j + 1]; pts[i * 3 + 2] = nodes.coord[j + 2] })
    edgePos.push(pts)
    edgeIds.push(new Uint32Array(seg.length).fill(e))
    edgeRanges.push({ tag: e, start: ecount, count: seg.length })
    ecount += seg.length
  }

  const vertPos: number[] = []
  const vertTags: number[] = []
  for (const [d, v] of entities(gmsh, 0)) {
    const b = bbox(gmsh, d, v)
    vertPos.push(b[0], b[1], b[2])
    vertTags.push(v)
  }

  const cat = <T extends Float32Array | Uint32Array>(parts: T[], Ctor: { new (n: number): T }): T => {
    const out = new Ctor(parts.reduce((a, p) => a + p.length, 0))
    let o = 0
    for (const p of parts) { out.set(p, o); o += p.length }
    return out
  }
  const P = cat(positions, Float32Array)
  const E = cat(edgePos, Float32Array)
  const buffers: Record<string, PackBuffer> = {
    positions: { data: P, shape: [P.length / 3, 3] },
    normals: { data: cat(normals, Float32Array), shape: [P.length / 3, 3] },
    indices: { data: cat(indices, Uint32Array), shape: [icount] },
    faceId: { data: cat(faceOfVertex, Uint32Array), shape: [vcount] },
    edgePositions: { data: E, shape: [E.length / 3, 3] },
    edgeId: { data: cat(edgeIds, Uint32Array), shape: [ecount] },
    vertexPositions: { data: Float32Array.from(vertPos), shape: [vertTags.length, 3] },
    vertexTag: { data: Uint32Array.from(vertTags), shape: [vertTags.length] },
  }
  if (missing.length) {
    const w = tessellationWarning(missing, errors)
    emit?.log(w, 'warning')
    warnings?.push(w)
  }
  return { buffers, meta: { kind: 'tessellation', faces: faceRanges, edges: edgeRanges, triangles: Math.trunc(icount / 3) } }
}

/** The Python worker emits per element block: triangles, or for quads [all (0,1,2) halves] then [all (0,2,3) halves]. */
function reorderQuadHalves(els: { elementTypes: number[]; nodeTags: number[][] }, tri: number[]): void {
  if (!els.elementTypes.includes(3)) return
  let o = 0
  els.elementTypes.forEach((et, k) => {
    const n = els.nodeTags[k].length
    if (et === 2) { o += n; return }
    if (et !== 3) return
    const nq = n / 4
    const block = tri.slice(o, o + nq * 6)
    const first: number[] = []
    const second: number[] = []
    for (let q = 0; q < nq; q++) { first.push(...block.slice(q * 6, q * 6 + 3)); second.push(...block.slice(q * 6 + 3, q * 6 + 6)) }
    tri.splice(o, nq * 6, ...first, ...second)
    o += nq * 6
  })
}

export interface GeometryInput { filename: string; source: Uint8Array; healing: HealingSettings; operations?: SplitOperation[]; threads?: number }
export interface GeometryOutput { topology: GeometryTopology; tessellation: ArrayBuffer; stats: GeometryTopology['stats']; units: string; triangles: number }

/** Run the whole geometry job on an initialised-but-idle gmsh module. */
export function runGeometry(gmsh: Gmsh, input: GeometryInput, emit: Emitter): GeometryOutput {
  initGmsh(gmsh, input.threads ?? 1)
  try {
    gmsh.model.add('geometry')
    emit.progress(5, 'import', `Importing ${input.filename}`)
    const path = writeSource(gmsh, input.filename, input.source)
    const notes = loadGeometry(gmsh, path, input.healing, emit, true, input.operations ?? [])
    for (const w of notes.warnings) emit.log(w, 'warning')
    emit.progress(35, 'topology', 'Analysing topology')
    const topo = analyzeTopology(gmsh, input.filename, notes.format, input.healing, notes)
    emit.log(`Topology: ${topo.stats.bodies} bodies, ${topo.stats.faces} faces, ${topo.stats.edges} edges, ${topo.stats.small_features} small features flagged`)
    emit.progress(55, 'tessellate', 'Tessellating for display')
    const { buffers, meta } = tessellate(gmsh, topo.diagonal, topo.warnings, emit, notes.source_kind === 'mesh')
    meta.bbox = topo.bbox
    const tessellation = pack(buffers, meta)
    emit.progress(100, 'done', 'Geometry ready')
    return { topology: topo, tessellation, stats: topo.stats, units: topo.units, triangles: meta.triangles as number }
  } finally {
    try { gmsh.finalize() } catch { /* already finalised */ }
  }
}

/** Stage the source file in gmsh's in-memory filesystem; the extension decides the importer. */
export function writeSource(gmsh: Gmsh, filename: string, bytes: Uint8Array): string {
  const m = /\.[^./\\]+$/.exec(filename)
  const path = `/job/source${m ? m[0].toLowerCase() : ''}`
  try { gmsh.FS.mkdirTree('/job') } catch { /* exists */ }
  gmsh.FS.writeFile(path, bytes)
  return path
}

/** Swept hexahedra (server, Wave B PR-B2): what the settings panel, the generate card and the mesh statistics say about
 * the `hex_method` setting and the `hex` block of a mesh summary. Under "Hex" the server sweeps every body it can
 * (one quad-meshed end face carried along a prism; since PR-B3 the plane section of a stack of prisms carried through
 * its levels, and the section of a solid of revolution turned about its axis) and gives the others tetrahedra with the
 * reason, body by body;
 * `hex_method: "subdivision"` is the legacy mesher (every tetrahedron cut into four hexahedra). The in-browser engine
 * only knows subdivision, so nothing here is shown with the local backend. */
import type { EntityRef, Estimate, GlobalMeshSettings, HexFormulation, HexMethod, HexMethodChoice, MeshBodyRow, MeshSettings, MeshSummary } from './types.ts'

export function hexMethodOf(gs: Pick<GlobalMeshSettings, 'hex_method'>): HexMethod {
  return gs.hex_method === 'subdivision' ? 'subdivision' : 'auto'
}

/** A hex job that sweeps: the server backend with the default method. */
export function isSwept(gs: Pick<GlobalMeshSettings, 'element_type' | 'hex_method'>, local: boolean): boolean {
  return !local && gs.element_type === 'hexahedral' && hexMethodOf(gs) === 'auto'
}

/** The CalculiX type swept hexahedra are written as (worker/elements.py SWEPT_HEX_FORMULATIONS): linear swept
 * hexahedra default to incompatible modes, C3D8I. */
export function sweptSolverType(order: 1 | 2, formulation: HexFormulation | undefined): string {
  const f = formulation ?? 'default'
  if (order === 2) return f === 'full' ? 'C3D20' : 'C3D20R'
  return f === 'full' ? 'C3D8' : f === 'reduced' ? 'C3D8R' : 'C3D8I'
}

export const SWEPT_FORMULATION_OPTIONS: Record<1 | 2, { value: HexFormulation; label: string }[]> = {
  2: [
    { value: 'default', label: 'Reduced integration, C3D20R (recommended)' },
    { value: 'full', label: 'Full integration, C3D20' },
  ],
  1: [
    { value: 'default', label: 'Incompatible modes, C3D8I (recommended)' },
    { value: 'reduced', label: 'Reduced integration, C3D8R (hourglassing)' },
    { value: 'full', label: 'Full integration, C3D8 (stiff in bending)' },
  ],
}

const RUNG_LABEL: Record<string, string> = {
  mapped: 'mapped', grid: 'grid', polar: 'polar rings', disc: 'disc with a block core', rings: 'concentric rings', quasi_structured: 'quasi-structured quads', full_quad: 'full-quad recombination', graded_quad: 'graded quads', triangle: 'three-block triangle',
}

/** The name of a source method ("rung" of the source ladder) as the reports say it. */
export function rungLabel(rung: string | undefined | null): string {
  return rung ? RUNG_LABEL[rung] ?? rung : ''
}

/** "3 of 4 bodies swept" with "75% hexahedra · 1 body with tetrahedra" for a mesh of a hex job that sweeps; null for
 * every other mesh (tets, shells, subdivision, summaries from before PR-B2). */
export function meshHexLine(m: Pick<MeshSummary, 'hex'>, fmt: (n: number) => string = String): { value: string; sub: string } | null {
  const h = m.hex
  if (!h || h.method !== 'auto') return null
  const bodies = h.bodies ?? 0
  const swept = h.swept_bodies ?? 0
  const tets = h.tet_bodies ?? 0
  const pct = Math.floor((h.hex_fraction ?? 0) * 1000) / 10
  const share = swept === bodies ? '100% hexahedra' : `${pct}% hexahedra`
  const parts = [share]
  if (tets) parts.push(h.chosen_tet_bodies === tets ? `${fmt(tets)} with tetrahedra as chosen` : `${fmt(tets)} with tetrahedra`)
  if (h.ties) parts.push(`${fmt(h.ties)} ${h.ties === 1 ? 'tie' : 'ties'} to neighbours`)
  return { value: `${fmt(swept)} of ${fmt(bodies)} ${bodies === 1 ? 'body' : 'bodies'} swept`, sub: parts.join(' · ') }
}

/** Tetrahedra that are not a fallback: chosen for the body, or simply the element shape of a tet job (PR-B5). */
export function tetByChoice(row: Pick<MeshBodyRow, 'method' | 'reason'>): boolean {
  return row.method === 'tet' && (row.reason?.code === 'chosen' || row.reason?.code === 'not_asked')
}

// ---- the mesh method of single bodies (PR-B5) ----
export type BodyMethod = 'default' | 'auto' | 'tet'

/** What was chosen for this body: the later entry that names it counts, as on the server (worker/hex_sweep.py wanted). */
export function bodyMethodOf(settings: Pick<MeshSettings, 'hex_methods'>, tag: number): BodyMethod {
  let out: BodyMethod = 'default'
  for (const h of settings.hex_methods ?? []) {
    if (h.enabled === false) continue
    if (h.bodies.some((e) => e.dim === 3 && e.tag === tag)) out = h.method
  }
  return out
}

/** The hex_methods list with this body set to a method (ref given) or back to the job's element shape ('default'):
 * one entry per method, bodies in tag order, empty entries dropped. */
export function withBodyMethod(settings: Pick<MeshSettings, 'hex_methods'>, tag: number, method: BodyMethod, ref: EntityRef | null): HexMethodChoice[] {
  const rest = (settings.hex_methods ?? []).map((h) => ({ ...h, bodies: h.bodies.filter((e) => !(e.dim === 3 && e.tag === tag)) }))
  if (method !== 'default' && ref) {
    const at = rest.findIndex((h) => h.method === method && h.enabled !== false)
    if (at >= 0) rest[at] = { ...rest[at], bodies: [...rest[at].bodies, ref].sort((a, b) => a.tag - b.tag) }
    else rest.push({ id: `hxm_${method}`, name: method === 'tet' ? 'Tetrahedra' : 'Swept hexahedra', enabled: true, method, bodies: [ref] })
  }
  return rest.filter((h) => h.bodies.length > 0 || (h.unresolved ?? []).length > 0)
}

/** The bodies with a chosen method, as the mesh-status comparison reads them: [tag, method] in tag order. */
export function bodyMethods(settings: Pick<MeshSettings, 'hex_methods'>): [number, 'auto' | 'tet'][] {
  const map = new Map<number, 'auto' | 'tet'>()
  for (const h of settings.hex_methods ?? []) {
    if (h.enabled === false) continue
    for (const e of h.bodies) if (e.dim === 3) map.set(e.tag, h.method)
  }
  return [...map.entries()].sort((a, b) => a[0] - b[0])
}

/** What the body panel says under the method choice: what the choice does with this element shape. */
export function bodyMethodHint(method: BodyMethod, gs: Pick<GlobalMeshSettings, 'element_type' | 'hex_method'>): string {
  const hexJob = gs.element_type === 'hexahedral'
  if (hexJob && hexMethodOf(gs) === 'subdivision') return 'The subdivision method cuts every tetrahedron of the model into hexahedra: a method chosen for one body acts with swept hexahedra only.'
  if (method === 'tet') return hexJob ? 'This body keeps tetrahedra while the other bodies are swept where they can be.' : 'Tetrahedra, as the mesh settings say for every body.'
  if (method === 'auto') return hexJob ? 'Swept hexahedra where the body can be swept, as the mesh settings say for every body.' : 'This body is swept with hexahedra where it can be (tetrahedra otherwise, with the reason); the other bodies get tetrahedra. Where it touches another body the two are joined by a tie.'
  return hexJob ? 'Follows the mesh settings: swept hexahedra where the body can be swept.' : 'Follows the mesh settings: tetrahedra.'
}

function sj(v: number): string {
  return (Math.floor(v * 100) / 100).toFixed(2)
}

/** How a swept body was swept (PR-B3): a prism is "swept", a stack of prisms a "stacked sweep", a solid of revolution
 * "revolved". */
export function sweepWord(row: Pick<MeshBodyRow, 'class' | 'blocks'>): string {
  if (row.class === 'blocks') return `swept in ${row.blocks?.length ?? 'several'} blocks`
  return row.class === 'stacked' ? 'stacked sweep' : row.class === 'revolve' ? 'revolved' : 'swept'
}

/** "one mesh with bodies 2, 3" for a body that shares nodes with its neighbours (PR-B4); '' otherwise. */
export function conformalWord(row: Pick<MeshBodyRow, 'conformal_with'>): string {
  const w = row.conformal_with ?? []
  return w.length ? `one mesh with ${w.length === 1 ? 'body' : 'bodies'} ${w.join(', ')}` : ''
}

/** The line under a body in the statistics: "swept · mapped · 32 layers · scaled Jacobian min 1.00, median 1.00" or
 * "tetrahedra"; null when the row carries no method (not a hex job that sweeps). */
export function bodyHexLine(row: MeshBodyRow): string | null {
  if (row.method === 'sweep') {
    const parts = [sweepWord(row) + (row.mesh_of != null ? ' (copy)' : ''), rungLabel(row.source_rung), row.layers != null ? `${row.layers} ${row.layers === 1 ? 'layer' : 'layers'}` : '', conformalWord(row)]
    if (row.scaled_jacobian) parts.push(`scaled Jacobian min ${sj(row.scaled_jacobian.min)}, median ${sj(row.scaled_jacobian.median)}`)
    return parts.filter(Boolean).join(' · ')
  }
  if (row.method === 'tet') return row.reason?.code === 'chosen' ? 'tetrahedra (chosen for this body)' : 'tetrahedra'
  return null
}

/** Why a body of a hex job got tetrahedra, and what a swept body could not honour: the tooltip of its line. */
export function bodyHexWhy(row: MeshBodyRow): string {
  if (row.method === 'tet') return row.reason?.text ?? ''
  const notes = [...(row.size_limits ?? []), ...(row.controls_not_applied ?? [])]
  if (row.partition) {
    const p = row.partition
    notes.unshift(`${p.cuts.length} ${p.cuts.length === 1 ? 'cut' : 'cuts'}${p.recorded ? ' (recorded)' : ''}, ${p.blocks} blocks, no free element face on a cut; the blocks add up to the body's volume within ${Math.abs(p.volume_change).toExponential(1)}.`)
  }
  if (row.straightened) notes.push(`${row.straightened} quadratic ${row.straightened === 1 ? 'hexahedron uses' : 'hexahedra use'} straight edges`)
  const tolerant = recipeDeviationLine(row)
  if (tolerant) notes.push(tolerant)
  const dense = denseSweepLine(row)
  if (dense) notes.push(dense)
  return notes.join(' ')
}

/** "Swept within the recipe step's deviation 0.004: nodes up to 0.004 from the CAD." for a body whose virtual-topology
 * step moved its edges (Wave C PR-C6, decision D4 a); '' for every other body. */
export function recipeDeviationLine(row: Pick<MeshBodyRow, 'recipe_deviation' | 'cad_deviation'>): string {
  const d = row.recipe_deviation
  if (!d || !(d > 0)) return ''
  const got = row.cad_deviation
  return `Swept within the recipe step's deviation ${sig(d)}` + (got != null ? `: nodes up to ${sig(got)} from the CAD.` : '.')
}

/** How many times the hexahedra of a swept body its tetrahedral estimate is, once that is many (the server sets
 * `thin_levels` or the ratio passes DENSE_SWEEP_TIMES), with the thin levels that cause it; '' otherwise. */
export const DENSE_SWEEP_TIMES = 4
export function denseSweepLine(row: Pick<MeshBodyRow, 'tet_estimate' | 'thin_levels' | 'elements'>): string {
  const t = row.tet_estimate
  if (!t || !(t.times >= DENSE_SWEEP_TIMES)) return ''
  const thin = (row.thin_levels ?? []).map((l) => `level ${l.interval} of ${l.of} (${sig(l.thickness)} thick)`)
  return `About ${Math.round(t.times)} times the ${t.elements} tetrahedra estimated at size ${sig(t.size)}` + (thin.length ? `: ${thin.join(', ')}.` : '.')
}

function sig(v: number): string {
  return String(Number(v.toPrecision(3)))
}

/** "exact for 3 swept bodies" under the estimate of a hex job that sweeps; null otherwise. */
export function estimateHexLine(e: Pick<Estimate, 'hex'> | null | undefined, fmt: (n: number) => string = String): string | null {
  const h = e?.hex
  if (!h || h.method !== 'auto' || !h.bodies) return null
  const swept = h.swept_bodies ?? 0
  if (!swept) return `no body can be swept: tetrahedra`
  return `${fmt(swept)} of ${fmt(h.bodies)} ${h.bodies === 1 ? 'body' : 'bodies'} swept` + (h.tet_bodies ? '' : ' · exact count')
}

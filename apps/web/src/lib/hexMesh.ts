/** Swept hexahedra (server, Wave B PR-B2): what the settings panel, the generate card and the mesh statistics say about
 * the `hex_method` setting and the `hex` block of a mesh summary. Under "Hex" the server sweeps every body it can
 * (one quad-meshed end face carried along a prism; since PR-B3 the plane section of a stack of prisms carried through
 * its levels, and the section of a solid of revolution turned about its axis) and gives the others tetrahedra with the
 * reason, body by body;
 * `hex_method: "subdivision"` is the legacy mesher (every tetrahedron cut into four hexahedra). The in-browser engine
 * only knows subdivision, so nothing here is shown with the local backend. */
import type { Estimate, GlobalMeshSettings, HexFormulation, HexMethod, MeshBodyRow, MeshSummary } from './types.ts'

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
  mapped: 'mapped', grid: 'grid', polar: 'polar rings', disc: 'disc with a block core', rings: 'concentric rings', quasi_structured: 'quasi-structured quads', full_quad: 'full-quad recombination',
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
  return {
    value: `${fmt(swept)} of ${fmt(bodies)} ${bodies === 1 ? 'body' : 'bodies'} swept`,
    sub: tets ? `${share} · ${fmt(tets)} with tetrahedra` : share,
  }
}

function sj(v: number): string {
  return (Math.floor(v * 100) / 100).toFixed(2)
}

/** How a swept body was swept (PR-B3): a prism is "swept", a stack of prisms a "stacked sweep", a solid of revolution
 * "revolved". */
export function sweepWord(row: Pick<MeshBodyRow, 'class'>): string {
  return row.class === 'stacked' ? 'stacked sweep' : row.class === 'revolve' ? 'revolved' : 'swept'
}

/** The line under a body in the statistics: "swept · mapped · 32 layers · scaled Jacobian min 1.00, median 1.00" or
 * "tetrahedra"; null when the row carries no method (not a hex job that sweeps). */
export function bodyHexLine(row: MeshBodyRow): string | null {
  if (row.method === 'sweep') {
    const parts = [sweepWord(row), rungLabel(row.source_rung), row.layers != null ? `${row.layers} ${row.layers === 1 ? 'layer' : 'layers'}` : '']
    if (row.scaled_jacobian) parts.push(`scaled Jacobian min ${sj(row.scaled_jacobian.min)}, median ${sj(row.scaled_jacobian.median)}`)
    return parts.filter(Boolean).join(' · ')
  }
  if (row.method === 'tet') return 'tetrahedra'
  return null
}

/** Why a body of a hex job got tetrahedra, and what a swept body could not honour: the tooltip of its line. */
export function bodyHexWhy(row: MeshBodyRow): string {
  if (row.method === 'tet') return row.reason?.text ?? ''
  const notes = [...(row.size_limits ?? []), ...(row.controls_not_applied ?? [])]
  if (row.straightened) notes.push(`${row.straightened} quadratic ${row.straightened === 1 ? 'hexahedron uses' : 'hexahedra use'} straight edges`)
  return notes.join(' ')
}

/** "exact for 3 swept bodies" under the estimate of a hex job that sweeps; null otherwise. */
export function estimateHexLine(e: Pick<Estimate, 'hex'> | null | undefined, fmt: (n: number) => string = String): string | null {
  const h = e?.hex
  if (!h || h.method !== 'auto' || !h.bodies) return null
  const swept = h.swept_bodies ?? 0
  if (!swept) return `no body can be swept: tetrahedra`
  return `${fmt(swept)} of ${fmt(h.bodies)} ${h.bodies === 1 ? 'body' : 'bodies'} swept` + (h.tet_bodies ? '' : ' · exact count')
}

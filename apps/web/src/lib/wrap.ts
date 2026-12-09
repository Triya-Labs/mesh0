/** Wrap and mesh (server, Wave C PR-C4): what the page says about the offer on a failed mesh job and about a mesh that
 * was made of a watertight wrap of the geometry. The wrap is never the page's own idea: the server offers it on the
 * failure diagnostics, the user asks for it, and every wrapped mesh carries the numbers below for good. */
import type { GlobalMeshSettings, JobDiagnostics, MeshSummary, WrapOffer, WrapReport } from './types.ts'

/** The server's offer on a failed job, or null (not offered, already wrapping, or the frozen browser engine). */
export function wrapOffer(d: Pick<JobDiagnostics, 'wrap'> | null | undefined, gs: Pick<GlobalMeshSettings, 'wrap'>, local: boolean): WrapOffer | null {
  if (local || gs.wrap || !d?.wrap?.offered) return null
  return d.wrap
}

function sig(v: number, digits = 3): string {
  return String(Number(v.toPrecision(digits)))
}

/** "+2.96 %", "-0.18 %", "0.00 %"; "not available" when the source encloses no volume. */
export function wrapDelta(w: Pick<WrapReport, 'volume_delta_percent'>): string {
  const d = w.volume_delta_percent
  if (d == null || !Number.isFinite(d)) return 'not available'
  const r = Number(d.toFixed(2))
  return `${r > 0 ? '+' : r < 0 ? '-' : ''}${Math.abs(r).toFixed(2)} %`
}

export interface WrapBanner {
  title: string
  /** "Volume +2.96 % against the volume of the CAD bodies" */
  volume: string
  /** "Largest distance from the source 0.374 mm (mean 0.0121)" */
  distance: string
  /** what else the wrap changed: thin walls, faces that are not on the wrap, settings not applied */
  notes: string[]
  /** the finer element size the server proposes when the volume is outside 1 % (Wave D PR-D7); null inside it */
  proposal: string | null
}

/** "Volume outside 1 %: try an element size of about 2.1 mm (now 3.4), about 180,000 elements." */
export function wrapProposal(w: Pick<WrapReport, 'proposal' | 'units'>): string | null {
  const p = w.proposal
  if (!p) return null
  const why = p.because === 'thin_walls' ? 'two elements across the thinnest wall' : 'the volume a wrap is off by goes with the square of the element size'
  return `Volume outside 1 %: try an element size of about ${sig(p.element_size)} ${w.units} (now ${sig(p.now)}; ${why}), about ${p.estimated_elements.toLocaleString('en-US')} elements${p.over_cap ? ', which is over the limit per part' : ''}.`
}

/** The permanent banner of a wrapped mesh; null for every other mesh. */
export function wrapBanner(m: Pick<MeshSummary, 'wrap'> | null | undefined): WrapBanner | null {
  const w = m?.wrap
  if (!w) return null
  const notes: string[] = []
  const thin = w.thin_walls ?? []
  if (thin.length) {
    const least = Math.min(...thin.map((t) => t.thickness))
    notes.push(`${thin.length} ${thin.length === 1 ? 'face is' : 'faces are'} on walls thinner than two elements (thinnest ${sig(least)} ${w.units}): the wrap fills or drops such walls.`)
  }
  const lost = w.faces?.not_on_wrap ?? []
  if (lost.length) notes.push(`${lost.length} source ${lost.length === 1 ? 'face is' : 'faces are'} not on the wrap (inside it, or smaller than an element).`)
  const aside = w.not_applied ?? []
  if (aside.length) notes.push(`Not applied to the wrap: ${aside.join(', ')}.`)
  return {
    title: 'Wrapped geometry: the mesh follows a wrap of the source, not the source itself',
    volume: w.volume_delta_percent == null
      ? 'Volume delta not available (the source encloses no volume)'
      : `Volume ${wrapDelta(w)} against the ${w.reference}${w.reference_exact ? '' : ` (approximate: ${w.reference_note ?? 'the source does not close'})`}`,
    distance: w.distance.max_in_element_sizes == null
      ? `Largest distance from the source ${sig(w.distance.max)} ${w.units} (mean ${sig(w.distance.mean)})`
      : `Largest distance from the source ${sig(w.distance.max)} ${w.units} (${sig(w.distance.max_in_element_sizes, 2)} element sizes; mean ${sig(w.distance.mean)})`,
    notes,
    proposal: wrapProposal(w),
  }
}

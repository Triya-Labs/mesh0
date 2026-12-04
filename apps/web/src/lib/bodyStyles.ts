/** Per-body display styles saved with the project (F-36). The store keeps styles by body tag; the project keeps them by
 * body fingerprint, so a style follows its body when a re-heal or a replaced file hands it another tag (the same
 * matching rule as engine/remap.ts uses for mesh controls). Pure functions, shared by both backends' clients. */
import { fingerprintOf, sameEntity, scaleFingerprint } from '../engine/remap.ts'
import type { GeometryTopology, ProjectDisplay, SavedBodyStyle } from './types.ts'

export interface BodyStyle { color: string | null; opacity: number }

type Topo = Pick<GeometryTopology, 'bodies' | 'diagonal'> & Partial<Pick<GeometryTopology, 'scale_applied'>>

const COLOR = /^#[0-9a-fA-F]{6}$/

/** A style worth saving: a valid colour or a visible change of opacity. Returns null for the default look. */
export function cleanStyle(st: Partial<BodyStyle> | null | undefined): BodyStyle | null {
  if (!st) return null
  const color = typeof st.color === 'string' && COLOR.test(st.color) ? st.color.toLowerCase() : null
  const o = Number(st.opacity)
  const opacity = Number.isFinite(o) ? Math.min(1, Math.max(0, o)) : 1
  return color === null && opacity >= 1 ? null : { color, opacity }
}

/** Only the bodies, so building the fingerprint index does not walk every face and edge. */
const bodiesOnly = (topo: Topo) => ({ bodies: topo.bodies, diagonal: topo.diagonal })

/** The body tag a saved style belongs to in `topo`, or null when it is gone or ambiguous. */
export function matchBody(entry: SavedBodyStyle, topo: Topo): number | null {
  const tags = topo.bodies.map((b) => b.tag)
  const r = (topo.scale_applied || 1) / (entry.scale || topo.scale_applied || 1)
  const fp = scaleFingerprint(entry.entity?.fingerprint ?? null, 3, r)
  const t = entry.entity?.tag
  if (!fp) return tags.includes(t) ? t : null
  const idx = bodiesOnly(topo)
  const diag = topo.diagonal || 1
  const here = (tag: number) => { const f = fingerprintOf(idx, 3, tag); return !!f && sameEntity(fp, f, diag) }
  if (tags.includes(t) && here(t)) return t
  const cands = tags.filter(here)
  return cands.length === 1 ? cands[0] : null
}

/** Styles by body tag for the geometry now loaded; entries whose body cannot be found are left out. */
export function restoreBodyStyles(display: ProjectDisplay | null | undefined, topo: Topo | null | undefined): Record<number, BodyStyle> {
  const out: Record<number, BodyStyle> = {}
  if (!topo) return out
  for (const e of display?.body_styles ?? []) {
    const st = cleanStyle(e)
    if (!st) continue
    const tag = matchBody(e, topo)
    if (tag !== null && !(tag in out)) out[tag] = st
  }
  return out
}

/** The project's display with the current styles. Saved entries whose body is not in this geometry (an ambiguous match,
 * or a body a replace dropped) are kept, so an unrelated colour change does not erase them. */
export function saveBodyStyles(styles: Record<number, BodyStyle>, topo: Topo, prev: ProjectDisplay | null | undefined): ProjectDisplay {
  const scale = topo.scale_applied || 1
  const idx = bodiesOnly(topo)
  const known = new Set(topo.bodies.map((b) => b.tag))
  const body_styles: SavedBodyStyle[] = (prev?.body_styles ?? []).filter((e) => cleanStyle(e) && matchBody(e, topo) === null)
  for (const [k, v] of Object.entries(styles)) {
    const tag = Number(k)
    const st = cleanStyle(v)
    if (!st || !known.has(tag)) continue
    body_styles.push({ entity: { dim: 3, tag, fingerprint: fingerprintOf(idx, 3, tag) }, color: st.color, opacity: st.opacity, scale })
  }
  return { body_styles }
}

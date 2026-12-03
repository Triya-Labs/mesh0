/** Keep mesh controls attached when the geometry changes (twin of services/mesher/mesh0_mesher/remap.py).
 *
 * gmsh numbers entities in import order, so a re-heal with other settings or a replaced CAD file can hand the same face
 * a different tag, or give its old tag to another face. Every reference a control makes carries a fingerprint (type,
 * centroid, size, bounding box) from the topology report. After each geometry reload the references are matched again:
 * same tag and fingerprint -> kept; else exactly one entity of the same dimension and type with its centroid within 0.1 %
 * of the model diagonal and size within 1 % -> remapped; two or more -> ambiguous; none -> unmatched. Unmatched and
 * ambiguous references move to the control's `unresolved` list and the control is flagged `outdated`. */
import type { BodyGroup, EntityRef, Fingerprint, GeometryTopology, MappingItem, MappingStatus, MeshSettings, SplitOperation } from '../lib/types.ts'

export const CENTROID_TOL = 1e-3
export const SIZE_TOL = 0.01

type Topo = Pick<GeometryTopology, 'diagonal' | 'bodies' | 'faces' | 'edges' | 'vertices' | 'operations' | 'scale_applied'>
type Dim = 0 | 1 | 2 | 3

const center = (bb: number[]) => [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]

class Index {
  diag: number
  byDim: Map<number, Map<number, Fingerprint>>
  constructor(topo: Partial<Topo> | null | undefined) {
    this.diag = topo?.diagonal || 1.0
    this.byDim = new Map()
    const put = (dim: number, tag: number, fp: Fingerprint) => {
      if (!this.byDim.has(dim)) this.byDim.set(dim, new Map())
      this.byDim.get(dim)!.set(tag, fp)
    }
    for (const dim of [3, 2, 1, 0]) this.byDim.set(dim, new Map())
    for (const b of topo?.bodies ?? []) {
      let c = [...(b.centroid ?? [])]
      if (!c.some((v) => v) && b.bbox?.length) c = center(b.bbox)
      put(3, b.tag, { type: 'Volume', centroid: c, size: b.volume || 0, bbox: [...(b.bbox ?? [])] })
    }
    for (const f of topo?.faces ?? []) {
      const bb = [...(f.bbox ?? [])]
      put(2, f.tag, { type: f.type ?? '', centroid: f.centroid?.length ? [...f.centroid] : bb.length ? center(bb) : [], size: f.area || 0, bbox: bb })
    }
    for (const e of topo?.edges ?? []) {
      const bb = [...(e.bbox ?? [])]
      put(1, e.tag, { type: e.type ?? '', centroid: e.centroid?.length ? [...e.centroid] : bb.length ? center(bb) : [], size: e.length || 0, bbox: bb })
    }
    for (const v of topo?.vertices ?? []) put(0, v.tag, { type: 'Point', centroid: [...v.xyz], size: 0, bbox: [...v.xyz, ...v.xyz] })
  }
  get(dim: number, tag: number): Fingerprint | null {
    return this.byDim.get(dim)?.get(tag) ?? null
  }
}

export function fingerprintOf(topo: Partial<Topo>, dim: number, tag: number): Fingerprint | null {
  return new Index(topo).get(dim, tag)
}

/** True when fingerprint b describes the entity a described. */
export function sameEntity(a: Fingerprint, b: Fingerprint, diag: number): boolean {
  if (a.type !== b.type) return false
  const ca = a.centroid ?? [], cb = b.centroid ?? []
  if (ca.length !== 3 || cb.length !== 3) return false
  if (Math.hypot(ca[0] - cb[0], ca[1] - cb[1], ca[2] - cb[2]) > CENTROID_TOL * diag) return false
  const sa = a.size || 0, sb = b.size || 0
  return Math.abs(sa - sb) <= SIZE_TOL * Math.max(Math.abs(sa), Math.abs(sb))
}

export function matchRef(dim: number, tag: number, fp: Fingerprint | null, next: Index): [MappingStatus, number | null, number[]] {
  const ents = next.byDim.get(dim) ?? new Map<number, Fingerprint>()
  if (!fp) return ents.has(tag) ? ['kept', tag, []] : ['unmatched', null, []]
  const same = ents.get(tag)
  if (same && sameEntity(fp, same, next.diag)) return ['kept', tag, []]
  const cands: number[] = []
  for (const [t, f] of ents) if (sameEntity(fp, f, next.diag)) cands.push(t)
  if (cands.length === 1) return ['remapped', cands[0], []]
  if (cands.length > 1) return ['ambiguous', null, cands.sort((x, y) => x - y)]
  return ['unmatched', null, []]
}

const ref = (dim: number, tag: number, fingerprint: Fingerprint | null): EntityRef => ({ dim: dim as Dim, tag, fingerprint })

/** The fingerprint of the same entity after a uniform scale by r about the origin (a unit / scale change). */
export function scaleFingerprint(fp: Fingerprint | null, dim: number, r: number): Fingerprint | null {
  if (!fp || r === 1) return fp
  return { ...fp, centroid: (fp.centroid ?? []).map((c) => c * r), bbox: (fp.bbox ?? []).map((c) => c * r), size: (fp.size || 0) * r ** dim }
}

export interface RemapReport { counts: Record<MappingStatus, number>; items: MappingItem[] }

/** Re-attach every entity reference in `settings` to `newTopo` (pure: returns a new settings object and the report). */
export function remapSettings(settings: MeshSettings, oldTopo: Partial<Topo> | null | undefined, newTopo: Partial<Topo>): { settings: MeshSettings; report: RemapReport } {
  const s: MeshSettings = structuredClone(settings)
  const old = new Index(oldTopo), next = new Index(newTopo)
  // a unit or scale change moves every entity: compare the old fingerprints scaled to the new geometry
  const ratio = oldTopo ? (newTopo.scale_applied || 1.0) / (oldTopo.scale_applied || 1.0) : 1.0
  const prior = (dim: number, fp: Fingerprint | null) => scaleFingerprint(fp, dim, ratio)
  const counts: Record<MappingStatus, number> = { kept: 0, remapped: 0, unmatched: 0, ambiguous: 0 }
  const items: MappingItem[] = []
  const note = (kind: MappingItem['owner_kind'], owner: { id?: string; name?: string }, dim: number, tag: number, status: MappingStatus, newTag: number | null, cands: number[]) => {
    counts[status] += 1
    if (status !== 'kept') items.push({ owner_kind: kind, owner_id: owner.id ?? '', owner_name: owner.name ?? '', dim, old_tag: tag, new_tag: newTag, status, candidates: cands })
  }

  const remapRefs = (kind: MappingItem['owner_kind'], owner: { id?: string; name?: string }, refs: EntityRef[], unresolved: EntityRef[]): [EntityRef[], EntityRef[]] => {
    const out: EntityRef[] = []
    const lost: EntityRef[] = []
    const seen = new Set<string>()
    // previously unresolved references come back when a later geometry matches them again
    const all: [EntityRef, boolean][] = [...refs.map((r): [EntityRef, boolean] => [r, false]), ...unresolved.map((r): [EntityRef, boolean] => [r, true])]
    for (const [r, wasLost] of all) {
      const dim = Number(r.dim), tag = Number(r.tag)
      const fp = r.fingerprint || (wasLost ? null : old.get(dim, tag))
      if (wasLost && !fp) { lost.push(r); continue }
      const [status, nt, cands] = matchRef(dim, tag, prior(dim, fp), next)
      if (wasLost && (status === 'unmatched' || status === 'ambiguous')) { lost.push(r); continue }
      note(kind, owner, dim, tag, status, nt, cands)
      if (nt === null) lost.push(ref(dim, tag, prior(dim, fp)))
      else if (!seen.has(`${dim}:${nt}`)) {
        seen.add(`${dim}:${nt}`)
        out.push(ref(dim, nt, next.get(dim, nt)))
      }
    }
    return [out, lost]
  }

  for (const [kind, list] of [['sizing', s.sizing_controls], ['inflation', s.inflation_controls], ['selection', s.named_selections]] as const) {
    for (const c of list) {
      const [ents, lost] = remapRefs(kind, c, c.entities ?? [], c.unresolved ?? [])
      c.entities = ents
      c.unresolved = lost
      c.outdated = lost.length > 0
    }
  }

  for (const vt of s.virtual_topology ?? []) {
    const dim = Number(vt.dim ?? 2)
    const tags: number[] = []
    const lostTags: number[] = [...(vt.unresolved ?? [])]
    for (const t of vt.tags ?? []) {
      const [status, nt, cands] = matchRef(dim, Number(t), prior(dim, old.get(dim, Number(t))), next)
      note('virtual', vt, dim, Number(t), status, nt, cands)
      if (nt === null) lostTags.push(Number(t))
      else if (!tags.includes(nt)) tags.push(nt)
    }
    vt.tags = tags
    vt.unresolved = lostTags
    vt.outdated = lostTags.length > 0
  }

  if (s.bodies?.length) {
    const owner = { id: 'bodies', name: 'Bodies to mesh' }
    const kept: number[] = []
    for (const t of s.bodies) {
      const [status, nt, cands] = matchRef(3, Number(t), prior(3, old.get(3, Number(t))), next)
      note('bodies', owner, 3, Number(t), status, nt, cands)
      if (nt !== null && !kept.includes(nt)) kept.push(nt)
    }
    s.bodies = kept
  }

  for (const bn of s.body_names ?? []) {
    const r = bn.entity
    const dim = Number(r.dim), tag = Number(r.tag)
    const fp = r.fingerprint || (bn.outdated ? null : old.get(dim, tag))
    if (!fp && bn.outdated) continue
    const [status, nt, cands] = matchRef(dim, tag, prior(dim, fp), next)
    if (bn.outdated && nt === null) continue
    note('body_name', { id: `body:${tag}`, name: bn.name ?? '' }, dim, tag, status, nt, cands)
    if (nt === null) { bn.entity = ref(dim, tag, prior(dim, fp)); bn.outdated = true }
    else { bn.entity = ref(dim, nt, next.get(dim, nt)); bn.outdated = false }
  }

  // share-topology groups: their bodies follow the geometry like any reference; `scale` records the geometry they now
  // describe, so the next import can scale them (groups.ts)
  for (const g of s.healing?.body_groups ?? []) {
    const [ents, lost] = remapRefs('body_group', g, g.bodies ?? [], g.unresolved ?? [])
    g.bodies = ents
    g.unresolved = lost
    g.outdated = lost.length > 0
    g.scale = newTopo.scale_applied || 1.0
  }

  // geometry operations find their body themselves when they are replayed (operations.ts); the new topology says how
  const statusOf = new Map((newTopo.operations ?? []).map((o) => [o.id, o]))
  for (const op of s.operations ?? []) {
    const st = statusOf.get(op.id)
    if (!st || st.status === 'disabled') continue
    const r = op.body ?? { dim: 3, tag: -1 }
    const dim = Number(r.dim ?? 3), tag = Number(r.tag ?? -1)
    const status: MappingStatus = ({ applied: 'kept', remapped: 'remapped', ambiguous: 'ambiguous' } as Record<string, MappingStatus>)[st.status] ?? 'unmatched'
    const newTag = status === 'kept' || status === 'remapped' ? st.body_tag : null
    note('operation', op, dim, tag, status, newTag, [...(st.candidates ?? [])])
    op.outdated = status !== 'kept' && status !== 'remapped'
    if (newTag !== null) op.body = { ...r, tag: Number(newTag) } // the fingerprint keeps describing the body before the split
  }

  return { settings: s, report: { counts, items } }
}

/** Fill in the fingerprint of every reference that has none, from the topology it was made against. Returns the same
 * object when nothing was missing (cheap to call on every settings change). */
export function withFingerprints(settings: MeshSettings, topo: Partial<Topo> | null | undefined): MeshSettings {
  if (!topo) return settings
  const missing = (r: EntityRef) => !r.fingerprint
  const lists = [settings.sizing_controls, settings.inflation_controls, settings.named_selections]
  const groups = settings.healing?.body_groups ?? []
  const need = lists.some((l) => l.some((c) => c.entities.some(missing))) || (settings.body_names ?? []).some((b) => !b.outdated && missing(b.entity)) ||
    groups.some((g) => g.bodies.some(missing))
  if (!need) return settings
  const idx = new Index(topo)
  const fill = (r: EntityRef): EntityRef => (r.fingerprint ? r : { ...r, fingerprint: idx.get(r.dim, r.tag) })
  return {
    ...settings,
    sizing_controls: settings.sizing_controls.map((c) => ({ ...c, entities: c.entities.map(fill) })),
    inflation_controls: settings.inflation_controls.map((c) => ({ ...c, entities: c.entities.map(fill) })),
    named_selections: settings.named_selections.map((c) => ({ ...c, entities: c.entities.map(fill) })),
    body_names: (settings.body_names ?? []).map((b) => (b.outdated ? b : { ...b, entity: fill(b.entity) })),
    healing: groups.length ? { ...settings.healing, body_groups: groups.map((g) => ({ ...g, bodies: g.bodies.map(fill) })) } : settings.healing,
  }
}

/** Body names from the topology report with the user's renames (F2) on top. */
export function bodyNames(topo: Pick<GeometryTopology, 'bodies'>, settings: Pick<MeshSettings, 'body_names'>): Record<number, string> {
  const names: Record<number, string> = Object.fromEntries(topo.bodies.map((b) => [b.tag, b.name]))
  for (const bn of settings.body_names ?? []) {
    if (!bn.outdated && bn.entity.tag in names && bn.name.trim()) names[bn.entity.tag] = bn.name.trim()
  }
  return names
}

// ---- geometry hash --------------------------------------------------------------------------------
function num(v: unknown): string {
  if (v === null || v === undefined) return 'null'
  if (typeof v === 'boolean') return v ? 'true' : 'false'
  if (typeof v === 'number') return v.toExponential(14).replace(/e([+-])0*(\d)/, 'e$1$2')
  return String(v)
}

function opKey(op: SplitOperation): string {
  const fp = op.body?.fingerprint
  return [String(op.kind ?? 'split'), num(op.enabled !== false), String(op.keep ?? 'both'), (op.point ?? []).map(num).join(','), (op.normal ?? []).map(num).join(','),
    String(op.body?.tag ?? ''), num(fp?.size ?? 0), (fp?.centroid ?? []).map(num).join(',')].join('|')
}

/** A body group by the bodies it names (size and centroid, not tags, which a re-import may change). */
function groupKey(g: BodyGroup): string {
  const bodies = (g.bodies ?? []).map((r) => {
    const fp = r.fingerprint
    return fp ? num(fp.size ?? 0) + '@' + (fp.centroid ?? []).map(num).join(',') : `#${r.tag ?? ''}`
  })
  return `${g.id ?? ''}|` + bodies.sort().join(';')
}

/** sha256 of the source file, the healing settings and the geometry operations: equal hashes mean the same imported
 * geometry. */
export async function geometryHash(source: Uint8Array, healing: object, operations: SplitOperation[] = []): Promise<string> {
  const h = healing as Record<string, unknown>
  let text = Object.keys(h).filter((k) => k !== 'body_groups').sort().map((k) => `${k}=${num(h[k])}`).join(';')
  const groups = ((h.body_groups ?? []) as BodyGroup[]).filter((g) => g.bodies?.length)
  if (groups.length) text += '\0groups\0' + groups.map(groupKey).join('\n')
  if (operations.length) text += '\0' + operations.map(opKey).join('\n')
  const tail = new TextEncoder().encode(text)
  const buf = new Uint8Array(source.byteLength + 1 + tail.byteLength)
  buf.set(source, 0)
  buf[source.byteLength] = 0
  buf.set(tail, source.byteLength + 1)
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', buf))
  return Array.from(digest, (b) => b.toString(16).padStart(2, '0')).join('')
}

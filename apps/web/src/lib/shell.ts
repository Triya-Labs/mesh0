/** Shell meshing of thin-walled bodies (server, Wave D PR-D3): what the body panel offers and what a shell mesh says.
 * The import's wall report (BodyInfo.thin_wall, PR-D1) says whether a body has a mid-surface the kernel could build
 * (`shell.offered`); only then the panel shows the choice "Shell". The choice is stored in settings.body_methods and
 * recorded as a `midsurface` step of the Prep Recipe. A mesh job meshes the bodies set to "Shell" as shells; the
 * other bodies stay solids, tied to the shells where they touch (PR-D4): the mesh summary's `shell` entry then has the
 * walls, the mass of the shell against the solid, the share of quadrilaterals and the ties. Reports and meshes from before Wave D, and the
 * in-browser engine, have none of this: nothing is shown for them. */
import type { BodyInfo, BodyMethodChoice, EntityRef, GeometryTopology, JobDiagnostics, MeshSettings, MeshSummary, ShellFormulation, ShellOffer, ThinWallInfo } from './types.ts'

export type ShellChoice = 'solid' | 'shell'

/** The mid-surface the import offers for a body, or null (no wall report, not a sheet, refused). */
export function shellOffer(body: Pick<BodyInfo, 'thin_wall'> | null | undefined): NonNullable<ThinWallInfo['shell']> | null {
  const s = body?.thin_wall?.shell
  return s && s.offered && s.status === 'shell' ? s : null
}

/** What the body is set to: the later entry of settings.body_methods counts, entries switched off do not. */
export function shellChoiceOf(settings: Pick<MeshSettings, 'body_methods'>, tag: number): ShellChoice {
  let v: ShellChoice = 'solid'
  for (const c of settings.body_methods ?? []) {
    if (c.enabled === false) continue
    if (c.bodies.some((e) => e.dim === 3 && e.tag === tag)) v = c.method
  }
  return v
}

/** The body_methods list with this body set to "shell" (ref given) or back to a solid (null). The body leaves every
 * entry it was in; entries left without bodies are dropped. */
export function withShellChoice(settings: Pick<MeshSettings, 'body_methods'>, tag: number, ref: EntityRef | null): BodyMethodChoice[] {
  const rest = (settings.body_methods ?? []).map((c) => ({ ...c, bodies: c.bodies.filter((e) => !(e.dim === 3 && e.tag === tag)) }))
  if (ref) {
    const at = rest.findIndex((c) => c.method === 'shell' && c.enabled !== false)
    if (at >= 0) rest[at] = { ...rest[at], bodies: [...rest[at].bodies, ref] }
    else rest.push({ id: 'bdm_shell', name: 'Shell', enabled: true, method: 'shell', bodies: [ref] })
  }
  return rest.filter((c) => c.bodies.length > 0 || (c.unresolved?.length ?? 0) > 0)
}

/** Sorted tags of the bodies set to "shell": the part of the settings a mesh depends on. */
export function shellBodies(settings: Pick<MeshSettings, 'body_methods'>): number[] {
  const chosen = new Map<number, ShellChoice>()
  for (const c of settings.body_methods ?? []) {
    if (c.enabled === false) continue
    for (const e of c.bodies) if (e.dim === 3) chosen.set(e.tag, c.method)
  }
  return [...chosen].filter(([, m]) => m === 'shell').map(([t]) => t).sort((a, b) => a - b)
}

/** The rows of the wall table: one per wall thickness of the mid-surface. */
export function wallRows(offer: NonNullable<ThinWallInfo['shell']>): { thickness: number; faces: number; area: number }[] {
  if (offer.thickness_table?.length) return offer.thickness_table.map((r) => ({ thickness: r.thickness, faces: r.faces, area: r.area }))
  const by = new Map<number, { thickness: number; faces: number; area: number }>()
  for (const f of offer.faces ?? []) {
    const r = by.get(f.thickness) ?? { thickness: f.thickness, faces: 0, area: 0 }
    r.faces += 1
    r.area += f.area
    by.set(f.thickness, r)
  }
  return [...by.values()].sort((a, b) => a.thickness - b.thickness)
}

/** "+2.35 %", "−0.0045 %", "0 %": the mass of the shell (area x thickness) against the solid. */
export function massDeltaText(percent: number | null | undefined): string {
  if (percent == null || !Number.isFinite(percent)) return '–'
  if (Math.abs(percent) < 5e-5) return '0 %'
  const digits = Math.abs(percent) >= 0.1 ? 2 : 4
  return `${percent > 0 ? '+' : '−'}${Math.abs(percent).toFixed(digits)} %`
}

/** Why a job with this choice will not mesh a body set to "Shell" as a shell, or null when it will. `bodies`: the
 * tags the job meshes (settings.bodies, or every body when empty). Solid bodies beside the shells are meshed as solids
 * and tied to the shells where they touch (PR-D4). */
export function shellJobNote(settings: Pick<MeshSettings, 'body_methods' | 'bodies'>, topology: Pick<GeometryTopology, 'bodies'>): string | null {
  const shells = new Set(shellBodies(settings))
  if (!shells.size) return null
  const meshed = meshedBodies(settings, topology)
  const refused = meshed.filter((b) => shells.has(b.tag) && !shellOffer(b))
  if (refused.length) return `${refused.length === 1 ? `"${refused[0].name}" has` : `${refused.length} bodies have`} no mid-surface: the mesh job keeps ${refused.length === 1 ? 'it' : 'them'} solid and says so.`
  return null
}

function meshedBodies(settings: Pick<MeshSettings, 'bodies'>, topology: Pick<GeometryTopology, 'bodies'>) {
  return settings.bodies?.length ? topology.bodies.filter((b) => settings.bodies!.includes(b.tag)) : topology.bodies
}

/** True when a mesh job with these settings makes a shell mesh: every body it meshes is set to "Shell" and has a mid-surface. */
export function isShellJob(settings: Pick<MeshSettings, 'body_methods' | 'bodies'>, topology: Pick<GeometryTopology, 'bodies'> | null | undefined): boolean {
  if (!topology) return false
  const shells = new Set(shellBodies(settings))
  const meshed = meshedBodies(settings, topology)
  return meshed.length > 0 && meshed.every((b) => shells.has(b.tag) && shellOffer(b))
}

/** True when a mesh job with these settings meshes shells beside solids (PR-D4): some meshed bodies are shells with a
 * mid-surface, the others solids. */
export function isMixedJob(settings: Pick<MeshSettings, 'body_methods' | 'bodies'>, topology: Pick<GeometryTopology, 'bodies'> | null | undefined): boolean {
  if (!topology) return false
  const shells = new Set(shellBodies(settings))
  const meshed = meshedBodies(settings, topology)
  const asShell = meshed.filter((b) => shells.has(b.tag) && shellOffer(b))
  return asShell.length > 0 && asShell.length < meshed.length
}

/** The server's shell offer on a failed job, or null (not offered, or the frozen browser engine). */
export function shellOfferOnFailure(d: Pick<JobDiagnostics, 'shell'> | null | undefined, local: boolean): ShellOffer | null {
  if (local || !d?.shell?.offered || !d.shell.bodies?.length) return null
  return d.shell
}

/** The body_methods list with these bodies set to "Shell" (the offer on a failed volume mesh, PR-D4). */
export function withShells(settings: Pick<MeshSettings, 'body_methods'>, refs: EntityRef[]): BodyMethodChoice[] {
  let out = settings.body_methods ?? []
  for (const r of refs) out = withShellChoice({ body_methods: out }, r.tag, r)
  return out
}

/** The element the deck names for a shell quadrilateral and what is left as triangles. */
export function shellSolverTypes(order: 1 | 2, formulation: ShellFormulation | undefined): { quad: string; tri: string } {
  const f = formulation ?? 'default'
  if (order === 2) return { quad: f === 'full' ? 'S8' : 'S8R', tri: 'S6' }
  return { quad: f === 'reduced' ? 'S4R' : 'S4', tri: 'S3' }
}

export const SHELL_FORMULATION_OPTIONS: { value: ShellFormulation; label: string }[] = [
  { value: 'default', label: 'Default (S8R / S4)' },
  { value: 'reduced', label: 'Reduced integration (S8R / S4R)' },
  { value: 'full', label: 'Full integration (S8 / S4)' },
]

/** The tile of a shell mesh in the mesh panel: "99.3 % quads" and "wall 1.5 · mass +0.00 % · 1 body". */
export function meshShellLine(m: Pick<MeshSummary, 'shell'>, fmtNum: (v: number) => string): { value: string; sub: string } | null {
  const sh = m.shell
  if (!sh || !sh.bodies?.length) return null
  const walls = [...new Set(sh.bodies.flatMap((b) => b.sections.map((s) => (s.nodal ? `${fmtNum(s.thickness_min ?? s.thickness)} to ${fmtNum(s.thickness_max ?? s.thickness)}` : fmtNum(s.thickness)))))]
  const solid = sh.bodies.reduce((a, b) => a + b.volume, 0)
  const shell = sh.bodies.reduce((a, b) => a + b.shell_volume, 0)
  const delta = solid > 0 ? (100 * (shell - solid)) / solid : null
  const pct = 100 * sh.quad_fraction
  return {
    value: `${pct >= 99.95 ? '100' : pct.toFixed(1)} % quads`,
    sub: `wall ${walls.slice(0, 3).join(', ')}${walls.length > 3 ? ', …' : ''} · mass ${massDeltaText(delta)}${sh.bodies.length > 1 ? ` · ${sh.bodies.length} bodies` : ''}${tieText(sh)}`,
  }
}

/** " · 2 ties, 1 contact not tied" for a mixed job (PR-D4); "" otherwise. */
export function tieText(sh: Pick<NonNullable<MeshSummary['shell']>, 'mixed' | 'interfaces'>): string {
  if (!sh.mixed && !sh.interfaces?.length) return ''
  const rows = sh.interfaces ?? []
  const tied = rows.filter((r) => r.tied).length
  const loose = rows.length - tied
  return ` · ${tied} tie${tied === 1 ? '' : 's'}${loose ? `, ${loose} contact${loose === 1 ? '' : 's'} not tied` : ''}`
}

/** One line per shell body for the statistics list: "shell, wall 1.5, 1,149 quads of 1,157 (99.3 %), mass 0 %". */
export function bodyShellLine(row: { method?: string; thickness?: number | null; mass_delta_percent?: number | null; quad_fraction?: number }, fmtNum: (v: number) => string): string | null {
  if (row.method !== 'shell') return null
  const parts = ['shell on the mid-surface']
  if (row.thickness != null) parts.push(`wall ${fmtNum(row.thickness)}`)
  if (row.quad_fraction != null) parts.push(`${(100 * row.quad_fraction).toFixed(row.quad_fraction >= 0.9995 ? 0 : 1)} % quads`)
  if (row.mass_delta_percent != null) parts.push(`mass ${massDeltaText(row.mass_delta_percent)}`)
  return parts.join(', ')
}

/** Sweep classes of the bodies (server, Wave B PR-B1): what the outline tag and the inspector say about a body's
 * `sweep` entry. The entry is the geometric verdict of the sweep analyser (services/mesher geometry_kernel/sweep.py):
 * a body is a prism (one-to-one), a stack of prisms (stacked), a solid of revolution (revolve) or none of these, with
 * the reason. Reports from before PR-B1 and from the in-browser engine have no entry: nothing is shown for them. */
import type { BodyInfo, EntityRef, GeometryTopology, MeshSettings, PartitionChoice, SweepInfo, SweepPartition } from './types.ts'

export type SweepTone = 'ok' | 'none' | 'unknown'

/** The sweep entry of a body, or null when the report has none. */
export function sweepOf(body: BodyInfo | undefined | null): SweepInfo | null {
  return body?.sweep ?? null
}

export function sweepTone(s: SweepInfo): SweepTone {
  if (!s.analysed) return 'unknown'
  return s.class === 'none' ? 'none' : 'ok'
}

/** The line of the inspector: "Sweepable: one-to-one along Z", "Sweepable: 2 blocks, 1 cut", "Not sweepable",
 * "Not analysed". */
export function sweepLine(s: SweepInfo): string {
  if (!s.analysed) return 'Not analysed'
  if (s.class === 'none') return 'Not sweepable'
  return `Sweepable: ${s.summary}`
}

/** What explains the line: the reason a body is not sweepable or was not analysed; for a sweepable body what the
 * verdict means. */
export function sweepWhy(s: SweepInfo): string {
  if (s.class === 'none' && s.reason?.text && s.no_partition?.text) return `${s.reason.text} No cut into sweepable blocks either: ${s.no_partition.text.charAt(0).toLowerCase()}${s.no_partition.text.slice(1)}`
  if (s.reason?.text) return s.reason.text
  if (s.class === 'blocks') return 'No single sweep direction, but plane cuts at its inside corners divide it into blocks that each have one. A hex job meshes the blocks as one mesh with common nodes on the cuts; the body itself is not divided.'
  if (s.class === 'one_to_one') return 'A prism: one end can be meshed with quadrilaterals and swept to the other.'
  if (s.class === 'stacked') return 'A stack of prisms along one direction: a many-to-one sweep.'
  if (s.class === 'revolve') return 'A solid of revolution whose section does not touch the axis.'
  return ''
}

/** The short tag of the outline row: "1:1 Z", "stack Z", "rev Z", "no sweep"; null when there is nothing to say
 * (not analysed, or a direction that is not a coordinate axis gets the tag without it). */
export function sweepTag(s: SweepInfo): string | null {
  if (!s.analysed) return null
  const along = s.axis_label ? ` ${s.axis_label}` : ''
  if (s.class === 'one_to_one') return `1:1${along}`
  if (s.class === 'stacked') return `stack${along}`
  if (s.class === 'revolve') return `rev${along}`
  if (s.class === 'blocks') return `${s.partition?.blocks.length ?? ''} blocks`.trim()
  return 'no sweep'
}

/** Tooltip of the outline tag: the inspector's line and, for a body that is not sweepable, the reason. */
export function sweepTitle(s: SweepInfo): string {
  const why = s.class === 'none' || !s.analysed ? s.reason?.text : null
  return why ? `${sweepLine(s)}. ${why}` : sweepLine(s)
}

/** "12 of 15 bodies sweepable (9 one-to-one, 2 stacked, 1 revolve)" for the geometry panel; null without a summary. */
export function sweepSummaryLine(topology: Pick<GeometryTopology, 'sweep'>): string | null {
  const s = topology.sweep
  if (!s) return null
  if (!s.analysed) return 'not analysed'
  const c = s.classes
  const parts = [c.one_to_one ? `${c.one_to_one} one-to-one` : '', c.stacked ? `${c.stacked} stacked` : '', c.revolve ? `${c.revolve} revolve` : '', c.blocks ? `${c.blocks} in blocks` : ''].filter(Boolean)
  const total = s.analysed + s.not_analysed
  return `${s.sweepable} of ${total} ${total === 1 ? 'body' : 'bodies'} sweepable` + (parts.length ? ` (${parts.join(', ')})` : '')
}

// ---- blocks (PR-B4): the cuts of a body into sweepable blocks ----

/** The partition of a body the analyser cut into blocks, or null. */
export function partitionOf(body: BodyInfo | undefined | null): SweepPartition | null {
  const s = body?.sweep
  return s && s.analysed && s.class === 'blocks' ? s.partition ?? null : null
}

/** How one block is swept: "one-to-one along X", "stacked" (a direction that is no coordinate axis is not named). */
export function blockWord(b: SweepPartition['blocks'][number]): string {
  return `${b.class === 'stacked' ? 'stacked' : 'one-to-one'}${b.axis_label ? ` along ${b.axis_label}` : ''}`
}

/** "2 blocks: one-to-one along X, one-to-one along Z" */
export function blocksLine(p: SweepPartition): string {
  return `${p.blocks.length} blocks: ${p.blocks.map(blockWord).join(', ')}`
}

/** The colour of block i in the viewport preview and in the body panel. */
export const BLOCK_COLORS = ['#f472b6', '#fbbf24', '#a78bfa', '#34d399', '#60a5fa', '#fb7185']
export function blockColor(i: number): string {
  return BLOCK_COLORS[i % BLOCK_COLORS.length]
}

/** How far the blocks miss the volume of the body, as a fraction of it (a partition must add up). */
export function partitionVolumeChange(p: Pick<SweepPartition, 'volume_before' | 'volume_after'>): number {
  return p.volume_before > 0 ? (p.volume_after - p.volume_before) / p.volume_before : 0
}

/** The recorded cuts of a body (settings.partitions), in list order; outdated entries included. */
export function recordedCuts(settings: Pick<MeshSettings, 'partitions'>, tag: number): PartitionChoice[] {
  return (settings.partitions ?? []).filter((c) => c.body.dim === 3 && c.body.tag === tag)
}

/** 'recorded': the body has cuts in the settings that a hex job applies; 'outdated': it has, but they lost their
 * body or are switched off (the job searches); 'searched': none (the job searches). */
export function cutsState(settings: Pick<MeshSettings, 'partitions'>, tag: number): 'recorded' | 'outdated' | 'searched' {
  const mine = recordedCuts(settings, tag)
  if (!mine.length) return 'searched'
  return mine.some((c) => c.enabled !== false && !c.outdated) ? 'recorded' : 'outdated'
}

/** settings.partitions with the cuts of this body replaced by the ones the analyser found (`partition` given: one
 * entry per cut, the body and the concave edges by reference) or removed (null). ref(dim, tag): the entity
 * reference with its fingerprint. */
export function withRecordedCuts(settings: Pick<MeshSettings, 'partitions'>, tag: number, partition: SweepPartition | null,
  ref: (dim: 1 | 3, tag: number) => EntityRef): PartitionChoice[] {
  const rest = (settings.partitions ?? []).filter((c) => !(c.body.dim === 3 && c.body.tag === tag))
  if (!partition) return rest
  const cuts = partition.cuts.map((c, i): PartitionChoice => ({
    id: `cut_${tag}_${i + 1}`, name: `Cut ${i + 1} of body ${tag}`, enabled: true, body: ref(3, tag), point: [...c.point], normal: [...c.normal],
    edges: c.edges.map((e) => ref(1, e)),
  }))
  return [...rest, ...cuts]
}

/** The recorded cuts as the mesh-status comparison reads them: [body, point, normal] of every cut a job applies. */
export function recordedCutsKey(settings: Pick<MeshSettings, 'partitions'>): [number, number[], number[]][] {
  return (settings.partitions ?? []).filter((c) => c.enabled !== false && !c.outdated && c.body.dim === 3).map((c): [number, number[], number[]] => [c.body.tag, c.point, c.normal])
}

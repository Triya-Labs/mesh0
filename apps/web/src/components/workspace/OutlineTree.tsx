import { clsx } from 'clsx'
import { AlertTriangle, Box, XCircle, ChevronRight, Circle, Copy, Eye, EyeOff, Hexagon, Layers, Minus, Plus, Ruler, Settings2, Square, Tag, Wrench, Boxes, Crosshair, Scissors, Focus, Eraser } from 'lucide-react'
import { useMemo, useRef, useState, type ReactNode } from 'react'
import { fmtCompact, fmtInt } from '../../lib/format'
import { groupLabel, outlineItems, type InstanceGroup } from '../../lib/instances'
import type { BodyInfo, EntityRef } from '../../lib/types'
import { lastFailedMeshJob, meshStaleness } from '../../lib/meshStatus'
import { displayBodyName, entityKey, sameEntity, useWorkspace, type InspectorTarget } from '../../store/workspace'
import { isLocal } from '../../lib/api'
import { sweepOf, sweepTag, sweepTitle, sweepTone } from '../../lib/sweep'
import { Badge, Spinner } from '../ui'
import { geometryOperations } from '../../lib/virtualTopology'

function Node({ depth = 0, icon, label, right, selected, hovered, onClick, onHover, expandable, open, onToggle, muted, className, data }: {
  depth?: number; icon?: ReactNode; label: ReactNode; right?: ReactNode; selected?: boolean; hovered?: boolean; onClick?: () => void; onHover?: (h: boolean) => void
  expandable?: boolean; open?: boolean; onToggle?: () => void; muted?: boolean; className?: string
  /** data-* attributes (data-testid and friends): stable selectors for tests */
  data?: Record<`data-${string}`, string | number | undefined>
}) {
  return (
    <div className={clsx('tree-row group', selected && 'selected', hovered && !selected && 'hovered', muted && 'opacity-50', className)} style={{ paddingLeft: 6 + depth * 14 }}
      role="button" tabIndex={0} aria-selected={selected} {...data} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick?.() } }}
      onClick={onClick} onMouseEnter={() => onHover?.(true)} onMouseLeave={() => onHover?.(false)}>
      <button className={clsx('size-4 flex items-center justify-center text-fg-4 hover:text-fg-1 rounded', !expandable && 'invisible')} onClick={(e) => { e.stopPropagation(); onToggle?.() }}>
        <ChevronRight size={11} className={clsx('transition-transform', open && 'rotate-90')} />
      </button>
      {icon && <span className="text-fg-3 shrink-0">{icon}</span>}
      <span className="truncate flex-1">{label}</span>
      {right}
    </div>
  )
}

export function OutlineTree() {
  const project = useWorkspace((s) => s.project)
  const topology = useWorkspace((s) => s.topology)
  const geometryLoading = useWorkspace((s) => s.geometryLoading)
  const settings = useWorkspace((s) => s.settings)
  const meshes = useWorkspace((s) => s.meshes)
  const inspector = useWorkspace((s) => s.inspector)
  const selected = useWorkspace((s) => s.selected)
  const hovered = useWorkspace((s) => s.hovered)
  const activeMeshId = useWorkspace((s) => s.activeMeshId)
  const hiddenBodies = useWorkspace((s) => s.display.hiddenBodies)
  const bodyStyles = useWorkspace((s) => s.display.bodyStyles)
  const renamingBody = useWorkspace((s) => s.renamingBody)
  const { inspect, select, hover, focus, toggleBodyHidden, openMesh, addSizing, addInflation, addRegion, addNamedSelection, addSplit, setSelectionMode, setDock } = useWorkspace.getState()
  const [open, setOpen] = useState<Record<string, boolean>>({ geometry: true, mesh: true, meshes: true })
  const [openBody, setOpenBody] = useState<Record<number, boolean>>({})
  const [faceLimit, setFaceLimit] = useState<Record<number, number>>({})
  const [openGroup, setOpenGroup] = useState<Record<number, boolean>>({})
  // copies of one shape (instanced import, server) are gathered under one row; other reports give one row per body
  const items = useMemo(() => (topology ? outlineItems(topology) : []), [topology])
  const toggle = (k: string) => setOpen((o) => ({ ...o, [k]: !o[k] }))
  const is = (t: InspectorTarget) => JSON.stringify(inspector) === JSON.stringify(t)
  const isSel = (e: EntityRef) => selected.some((x) => sameEntity(x, e))

  const currentHash = project?.geometry?.hash
  const jobs = useWorkspace((s) => s.jobs)
  const failedMesh = useMemo(() => lastFailedMeshJob(jobs), [jobs])
  const stale = useMemo(() => Object.fromEntries(meshes.map((m) => [m.id, meshStaleness(m, currentHash, settings)])), [meshes, currentHash, settings])
  const healWarnings = topology?.warnings ?? []
  const small = topology?.small_features ?? []
  const bodyRow = (b: BodyInfo, depth: number) => {
    const hidden = hiddenBodies.includes(b.tag)
    const ref: EntityRef = { dim: 3, tag: b.tag }
    const name = displayBodyName({ settings }, b.tag, b.name)
    // sweep class of the body (server): a short tag, the sentence in its tooltip
    const sweep = isLocal ? null : sweepOf(b)
    const tag = sweep ? sweepTag(sweep) : null
    const label = renamingBody === b.tag
      ? <RenameInput initial={name} onDone={(v) => { if (v !== null) useWorkspace.getState().renameBody(b.tag, v); useWorkspace.getState().setRenamingBody(null) }} />
      : <span title={name !== b.name ? `Renamed from ${b.name} (F2)` : 'F2 to rename'} onDoubleClick={(e) => { e.stopPropagation(); useWorkspace.getState().setRenamingBody(b.tag) }}>{name}</span>
    return (
      <div key={b.tag}>
        <Node depth={depth} icon={<Boxes size={12} />} label={label} expandable open={openBody[b.tag]} onToggle={() => setOpenBody((o) => ({ ...o, [b.tag]: !o[b.tag] }))}
          selected={isSel(ref) || is({ kind: 'body', tag: b.tag })} hovered={sameEntity(hovered, ref)} muted={hidden}
          data={{ 'data-testid': 'outline-body', 'data-body-tag': b.tag, 'data-hidden': hidden ? 'true' : 'false' }}
          onClick={() => { setSelectionMode('body'); select(ref); inspect({ kind: 'body', tag: b.tag }) }} onHover={(h) => hover(h ? ref : null)}
          right={
            <span className="flex items-center gap-1">
              {sweep && tag && <span className={clsx('text-[10.5px] whitespace-nowrap', sweepTone(sweep) === 'ok' ? 'text-fg-3' : 'text-fg-4')} title={sweepTitle(sweep)}
                data-testid="outline-body-sweep" data-class={sweep.class} data-axis={sweep.axis_label ?? ''}>{tag}</span>}
              {bodyStyles[b.tag] && <span className="size-2.5 rounded-full border border-line-2" title="Display colour" style={{ background: bodyStyles[b.tag].color ?? '#9fb0c3', opacity: Math.max(0.3, bodyStyles[b.tag].opacity) }} />}
              <button className="icon-btn size-5 opacity-0 group-hover:opacity-100" title="Zoom to body" onClick={(e) => { e.stopPropagation(); focus(b.bbox) }}><Crosshair size={11} /></button>
              <button className="icon-btn size-5 opacity-0 group-hover:opacity-100" title="Isolate (I)" data-testid="outline-body-isolate" onClick={(e) => { e.stopPropagation(); useWorkspace.getState().isolateBodies([b.tag]) }}><Focus size={11} /></button>
              <button className={clsx('icon-btn size-5', hidden ? 'opacity-100 text-fg-4' : 'opacity-0 group-hover:opacity-100')} title={hidden ? 'Show body' : 'Hide body'} data-testid="outline-body-visibility" onClick={(e) => { e.stopPropagation(); toggleBodyHidden(b.tag) }}>{hidden ? <EyeOff size={11} /> : <Eye size={11} />}</button>
            </span>
          } />
        {openBody[b.tag] && (
          <>
            <Node depth={depth + 1} icon={<Square size={11} />} label={`Faces`} right={<span className="text-fg-4 text-[11px]">{b.face_tags.length}</span>} onClick={() => { setSelectionMode('face'); useWorkspace.getState().setSelected(b.face_tags.map((t) => ({ dim: 2, tag: t }))) }} />
            {b.face_tags.slice(0, faceLimit[b.tag] ?? 200).map((t) => {
              const f = topology?.faces.find((x) => x.tag === t)
              const r: EntityRef = { dim: 2, tag: t }
              return <Node key={t} depth={depth + 2} label={f?.name ? `Face ${t} · ${f.name}` : `Face ${t}`} right={<span className="text-fg-4 text-[10.5px]">{f?.type}</span>} selected={isSel(r)} hovered={sameEntity(hovered, r)}
                onClick={() => { setSelectionMode('face'); select(r) }} onHover={(h) => hover(h ? r : null)} />
            })}
            {b.face_tags.length > (faceLimit[b.tag] ?? 200) && <Node depth={depth + 2} label={`+${b.face_tags.length - (faceLimit[b.tag] ?? 200)} more faces…`} onClick={() => setFaceLimit((o) => ({ ...o, [b.tag]: (o[b.tag] ?? 200) + 500 }))} />}
            <Node depth={depth + 1} icon={<Minus size={11} />} label="Edges" right={<span className="text-fg-4 text-[11px]">{b.edge_tags.length}</span>} onClick={() => { setSelectionMode('edge'); useWorkspace.getState().setSelected(b.edge_tags.map((t) => ({ dim: 1, tag: t }))) }} />
          </>
        )}
      </div>
    )
  }
  return (
    <div className="flex flex-col h-full overflow-y-auto overflow-x-hidden text-[12.5px]">
      <Section id="geometry" title="Geometry" icon={<Box size={12} />} open={open} toggle={toggle} right={small.length > 0 ? <button className="chip text-warning border-warning/30" onClick={() => setDock(true, 'issues')} title="Small features detected"><AlertTriangle size={10} />{small.length}</button> : null}>
        {!project?.geometry && <div className="px-4 py-2 text-fg-4 text-[12px]">No geometry yet. Upload a STEP file.</div>}
        {project?.geometry?.status === 'processing' && <div className="px-4 py-2 flex items-center gap-2 text-fg-3"><Spinner /> Processing {project.geometry.filename}…</div>}
        {project?.geometry?.status === 'failed' && <Node depth={1} label={<StatusLabel name={`${project.geometry.filename}: processing failed`} tone="danger" why={project.geometry.error ?? 'Geometry processing failed'} />} onClick={() => setDock(true, 'log')} />}
        {project?.geometry?.status === 'failed' && project.geometry.error && <div className="px-4 pb-2 text-danger text-[12px]">{project.geometry.error}</div>}
        {geometryLoading && <div className="px-4 py-2 flex items-center gap-2 text-fg-3"><Spinner /> Loading…</div>}
        {topology && (
          <>
            <Node depth={1} icon={<Settings2 size={12} />} label={healWarnings.length ? <StatusLabel name={topology.source_filename} tone="warning" why={`Geometry healing reported ${healWarnings.length} warning${healWarnings.length > 1 ? 's' : ''}:\n${healWarnings.join('\n')}`} /> : topology.source_filename} right={<span className="text-fg-4 text-[11px]">{topology.units}</span>} data={{ 'data-testid': 'outline-geometry-file' }} selected={is({ kind: 'geometry' })} onClick={() => inspect({ kind: 'geometry' })} />
            {!isLocal && (
              <Node depth={1} icon={<Eraser size={12} />} data={{ 'data-testid': 'outline-defeature' }} selected={is({ kind: 'defeature' })} onClick={() => inspect({ kind: 'defeature' })}
                label={(settings.defeature_steps ?? []).some((d) => d.outdated) || (topology.defeature && (!topology.defeature.valid || topology.defeature.steps.some((d) => d.status === 'failed' || d.status === 'unsupported')))
                  ? <StatusLabel name="Defeature" tone="warning" why="Some defeature steps did not apply. Open the panel for the report." /> : 'Defeature'}
                right={topology.defeature?.totals ? <span className="text-fg-4 text-[10.5px] mono">{topology.defeature.totals.features_removed} removed</span> : null} />
            )}
            {(settings.operations ?? []).length > 0 && (
              <Group label="Geometry operations" icon={<Scissors size={12} />} count={(settings.operations ?? []).length} onAdd={() => { const t = topology.bodies[0]?.tag; if (t !== undefined) addSplit(t) }}>
                {geometryOperations(settings).map((o) => (
                  <Node key={o.id} depth={2} label={<ControlLabel name={o.name} outdated={o.outdated} />} muted={!o.enabled} selected={is({ kind: 'operation', id: o.id })} onClick={() => inspect({ kind: 'operation', id: o.id })}
                    right={<span className="text-fg-4 text-[10.5px]">{o.kind === 'merge_faces' ? 'strip faces' : o.kind === 'collapse_edges' ? 'short edges' : o.keep === 'both' ? 'split' : 'trim'}</span>} />
                ))}
              </Group>
            )}
            {items.map((item) => {
              if (item.kind === 'body') return bodyRow(item.body, 1)
              const g = item.group
              const refs: EntityRef[] = g.bodies.map((x) => ({ dim: 3, tag: x.tag }))
              const allSelected = refs.every(isSel)
              const allHidden = g.bodies.every((x) => hiddenBodies.includes(x.tag))
              const isOpen = !!openGroup[g.prototype]
              return (
                <div key={`group-${g.prototype}`}>
                  <Node depth={1} icon={<Copy size={12} />} label={<span title={`${g.bodies.length} bodies with the same shape. Click to select them all.`}>{groupLabel(g)}</span>}
                    expandable open={isOpen} onToggle={() => setOpenGroup((o) => ({ ...o, [g.prototype]: !o[g.prototype] }))}
                    selected={allSelected} muted={allHidden}
                    data={{ 'data-testid': 'outline-instance-group', 'data-prototype': g.prototype, 'data-count': g.bodies.length, 'data-open': isOpen ? 'true' : 'false' }}
                    onClick={() => { setSelectionMode('body'); useWorkspace.getState().setSelected(refs); inspect({ kind: 'body', tag: g.prototype }) }}
                    right={
                      <span className="flex items-center gap-1">
                        <button className="icon-btn size-5 opacity-0 group-hover:opacity-100" title="Zoom to these bodies" onClick={(e) => { e.stopPropagation(); focus(groupBox(g)) }}><Crosshair size={11} /></button>
                        <button className="icon-btn size-5 opacity-0 group-hover:opacity-100" title="Isolate these bodies" onClick={(e) => { e.stopPropagation(); useWorkspace.getState().isolateBodies(g.bodies.map((x) => x.tag)) }}><Focus size={11} /></button>
                      </span>
                    } />
                  {isOpen && g.bodies.map((x) => bodyRow(x, 2))}
                </div>
              )
            })}
          </>
        )}
      </Section>

      <Section id="mesh" title="Mesh" icon={<Hexagon size={12} />} open={open} toggle={toggle}>
        <Node depth={1} icon={<Settings2 size={12} />} label="Global settings" data={{ 'data-testid': 'outline-global-settings' }} selected={is({ kind: 'global' })} onClick={() => inspect({ kind: 'global' })}
          right={<span className="text-fg-4 text-[10.5px] capitalize">{settings.global_settings.element_type.replace('_', ' ')} · {settings.global_settings.element_order === 2 ? 'quadratic' : 'linear'}</span>} />
        <Node depth={1} icon={<Wrench size={12} />} label="Healing & units" data={{ 'data-testid': 'outline-healing' }} selected={is({ kind: 'healing' })} onClick={() => inspect({ kind: 'healing' })} />

        <Group label="Sizing controls" icon={<Ruler size={12} />} count={settings.sizing_controls.length} onAdd={() => addSizing()}>
          {settings.sizing_controls.map((c) => (
            <Node key={c.id} depth={2} label={<ControlLabel name={c.name} outdated={c.outdated} />} muted={!c.enabled} selected={is({ kind: 'sizing', id: c.id })} onClick={() => inspect({ kind: 'sizing', id: c.id })}
              right={<span className="text-fg-4 text-[10.5px] mono">{c.entities.length} · {fmtCompact(c.element_size)}</span>} />
          ))}
        </Group>
        <Group label="Inflation" icon={<Layers size={12} />} count={settings.inflation_controls.length} onAdd={() => addInflation()}>
          {settings.inflation_controls.map((c) => (
            <Node key={c.id} depth={2} label={<ControlLabel name={c.name} outdated={c.outdated} />} muted={!c.enabled} selected={is({ kind: 'inflation', id: c.id })} onClick={() => inspect({ kind: 'inflation', id: c.id })}
              right={<span className="text-fg-4 text-[10.5px] mono">{c.num_layers} layers</span>} />
          ))}
        </Group>
        <Group label="Regions of influence" icon={<Circle size={12} />} count={settings.refinement_regions.length} onAdd={() => addRegion()}>
          {settings.refinement_regions.map((c) => (
            <Node key={c.id} depth={2} label={c.name} muted={!c.enabled} selected={is({ kind: 'region', id: c.id })} onClick={() => inspect({ kind: 'region', id: c.id })}
              right={<span className="text-fg-4 text-[10.5px] mono">{fmtCompact(c.element_size)}</span>} />
          ))}
        </Group>
        <Group label="Named selections" icon={<Tag size={12} />} count={settings.named_selections.length} onAdd={() => addNamedSelection()}>
          {settings.named_selections.map((c) => (
            <Node key={c.id} depth={2} label={<ControlLabel name={c.name} outdated={c.outdated} />} data={{ 'data-testid': 'outline-named-selection', 'data-id': c.id }} selected={is({ kind: 'selection', id: c.id })} onClick={() => { inspect({ kind: 'selection', id: c.id }); useWorkspace.getState().setSelected(c.entities) }}
              right={<span className="text-fg-4 text-[10.5px] mono">{c.entities.length}</span>} />
          ))}
        </Group>
      </Section>

      <Section id="meshes" title="Generated meshes" icon={<Hexagon size={12} />} open={open} toggle={toggle} right={meshes.length ? <Badge>{meshes.length}</Badge> : null}>
        {meshes.length === 0 && <div className="px-4 py-2 text-fg-4 text-[12px]">No meshes yet.</div>}
        {failedMesh && (
          <Node depth={1} icon={<Hexagon size={12} />} data={{ 'data-testid': 'mesh-row-failed' }} label={<StatusLabel name="Last mesh job failed" tone="danger" why={`${failedMesh.error ?? 'Meshing failed'}\nOpen the log for details.`} />}
            onClick={() => setDock(true, 'log')} />
        )}
        {meshes.map((m) => (
          <Node key={m.id} depth={1} icon={<Hexagon size={12} className={m.id === activeMeshId ? 'text-accent' : ''} />}
            data={{ 'data-testid': 'mesh-row', 'data-mesh-id': m.id, 'data-active': m.id === activeMeshId ? 'true' : 'false', 'data-out-of-date': stale[m.id]?.outOfDate ? 'true' : 'false' }}
            label={stale[m.id]?.outOfDate ? <StatusLabel name={m.name} tone="warning" why={`Out of date:\n${stale[m.id].reasons.join('\n')}`} /> : m.name}
            selected={is({ kind: 'mesh', id: m.id })} onClick={() => { inspect({ kind: 'mesh', id: m.id }); if (m.id !== activeMeshId) void openMesh(m.id) }}
            right={<span className="inline-flex items-center gap-1.5 text-fg-4 text-[10.5px] mono">{m.gates && m.gates.verdict !== 'pass' && <span title={`Quality gates: ${m.gates.verdict}`} className={clsx('inline-block size-1.5 rounded-full', m.gates.verdict === 'fail' ? 'bg-danger' : 'bg-warning')} />}{fmtInt(m.num_elements)} el</span>} />
        ))}
      </Section>
    </div>
  )
}

/** The box around all bodies of a group (for zoom). */
function groupBox(g: InstanceGroup): number[] {
  const box = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity]
  for (const b of g.bodies) for (let k = 0; k < 3; k++) { box[k] = Math.min(box[k], b.bbox[k]); box[k + 3] = Math.max(box[k + 3], b.bbox[k + 3]) }
  return box
}

/** A tree label with a status mark in front (warning triangle or failure cross); the tooltip says why. */
export function StatusLabel({ name, tone, why }: { name: ReactNode; tone: 'warning' | 'danger'; why: string }) {
  const Icon = tone === 'danger' ? XCircle : AlertTriangle
  return (
    <span className="inline-flex items-center gap-1 min-w-0" title={why} data-status={tone}>
      <Icon size={11} className={clsx('shrink-0', tone === 'danger' ? 'text-danger' : 'text-warning')} aria-label={tone === 'danger' ? 'failed' : 'warning'} />
      <span className="truncate">{name}</span>
    </span>
  )
}

/** A control's name, with a warning when a geometry change left some of its references unmatched. */
function ControlLabel({ name, outdated }: { name: string; outdated?: boolean }) {
  if (!outdated) return <>{name}</>
  return <StatusLabel name={name} tone="warning" why="Outdated: some entities could not be found after the geometry changed" />
}

function RenameInput({ initial, onDone }: { initial: string; onDone: (v: string | null) => void }) {
  const [v, setV] = useState(initial)
  const done = useRef(false) // Enter / Escape unmount the input, and its blur must not commit a second time
  const finish = (value: string | null) => { if (!done.current) { done.current = true; onDone(value) } }
  return (
    <input autoFocus className="input h-5 px-1 text-[12.5px] w-full" value={v} aria-label="Body name" onChange={(e) => setV(e.target.value)}
      onFocus={(e) => e.target.select()} onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => { e.stopPropagation(); if (e.key === 'Enter') finish(v); else if (e.key === 'Escape') finish(null) }} onBlur={() => finish(v)} />
  )
}

function Section({ id, title, icon, right, children, open, toggle }: { id: string; title: string; icon: ReactNode; right?: ReactNode; children: ReactNode; open: Record<string, boolean>; toggle: (k: string) => void }) {
  return (
    <div className="flex flex-col">
      <div className="flex items-center h-8 px-2 gap-1.5 sticky top-0 bg-bg-2 z-10">
        <button className="flex items-center gap-1.5 flex-1 section-title hover:text-fg-1" onClick={() => toggle(id)}>
          <ChevronRight size={11} className={clsx('transition-transform', open[id] && 'rotate-90')} />
          {icon}{title}
        </button>
        {right}
      </div>
      {open[id] && <div className="flex flex-col pb-2">{children}</div>}
    </div>
  )
}

function Group({ label, icon, count, onAdd, children }: { label: string; icon: ReactNode; count: number; onAdd: () => void; children: ReactNode }) {
  const [open, setOpen] = useState(true)
  return (
    <div>
      <div className="tree-row group" style={{ paddingLeft: 20 }} onClick={() => setOpen(!open)}>
        <ChevronRight size={11} className={clsx('text-fg-4 transition-transform', open && 'rotate-90')} />
        <span className="text-fg-3">{icon}</span>
        <span className="flex-1 truncate">{label}</span>
        {count > 0 && <span className="text-fg-4 text-[11px] mono">{count}</span>}
        <button className="icon-btn size-5" title={`Add ${label.toLowerCase()}`} data-testid={`outline-add-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`} onClick={(e) => { e.stopPropagation(); onAdd() }}><Plus size={12} /></button>
      </div>
      {open && children}
    </div>
  )
}

export { entityKey }

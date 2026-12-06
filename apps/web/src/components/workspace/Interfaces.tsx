/** Interfaces, overlaps and gaps between bodies (topology report), and the two-entity Measure tool. */
import { AlertTriangle, Crosshair, Loader2, Ruler, Tag } from 'lucide-react'
import { useState } from 'react'
import { api } from '../../lib/api'
import { ENTITY_LABEL, fmtNum } from '../../lib/format'
import { bodyName, gapsOf, interfaceEntities, interfaceLabel, interfacesOf, locate, makeNamedSelection } from '../../lib/interfaces'
import type { EntityRef, GeometryTopology, Measurement } from '../../lib/types'
import { useWorkspace } from '../../store/workspace'
import { Badge, Row } from '../ui'

/** "n interfaces found" with one row per interface and gap: Locate and make-named-selection. */
export function InterfacesSection({ topology }: { topology: GeometryTopology }) {
  const interfaces = interfacesOf(topology)
  const gaps = gapsOf(topology)
  const units = topology.units
  if (topology.bodies.length < 2) return null
  // instanced import (server): the geometry is shown first and the interface checks follow as a stage of their own
  const status = topology.interface_status ?? 'done'
  if (status === 'checking') {
    return (
      <div className="mt-4" data-testid="interfaces-section" data-status="checking">
        <div className="section-title mb-1.5">Interfaces</div>
        <div className="rounded-md border border-line-1 bg-bg-1 px-2 py-2 text-[12px] text-fg-3 flex items-center gap-2">
          <Loader2 size={12} className="animate-spin shrink-0" />
          <span>Checking interfaces… Contacts, overlaps and gaps between the {topology.bodies.length.toLocaleString('en-US')} bodies appear here when the check ends. You can already view the model and set up the mesh.</span>
        </div>
      </div>
    )
  }
  if (status === 'failed') {
    return (
      <div className="mt-4" data-testid="interfaces-section" data-status="failed">
        <div className="section-title mb-1.5">Interfaces not checked</div>
        <div className="rounded-md border border-warning/30 bg-warning-soft px-2 py-2 text-[12px] flex items-start gap-2">
          <AlertTriangle size={12} className="text-warning shrink-0 mt-0.5" />
          <span>The interface check did not finish, so contacts, overlaps and gaps between bodies are unknown (not "none"). The warnings above say why. Process the geometry again to retry.</span>
        </div>
      </div>
    )
  }
  return (
    <div className="mt-4" data-testid="interfaces-section" data-status="done" data-interfaces={interfaces.length} data-gaps={gaps.length}>
      <div className="section-title mb-1.5">
        {interfaces.length} {interfaces.length === 1 ? 'interface' : 'interfaces'} found{gaps.length ? ` · ${gaps.length} ${gaps.length === 1 ? 'gap' : 'gaps'}` : ''}
      </div>
      <div className="rounded-md border border-line-1 bg-bg-1 divide-y divide-line-1/60">
        {interfaces.map((i) => (
          <div key={i.id} className="flex items-center gap-1.5 px-2 py-1.5 text-[12px] group">
            <Badge tone={i.kind === 'overlap' ? 'warning' : i.tied ? 'violet' : 'neutral'}>{i.kind === 'overlap' ? 'Overlap' : i.tied ? <span title="Bodies in different share-topology groups: meshed separately and joined by *TIE in the deck">Tied</span> : 'Contact'}</Badge>
            <span className="truncate flex-1" title={interfaceLabel(topology, i)}>{interfaceLabel(topology, i)}</span>
            <span className="mono text-fg-3 shrink-0">{i.kind === 'overlap' ? `${fmtNum(i.volume, 3)} ${units}³` : i.area ? `${fmtNum(i.area, 3)} ${units}²` : 'touching'}</span>
            <button className="icon-btn" title="Locate" onClick={() => locate(topology, interfaceEntities(i))}><Crosshair size={11} /></button>
            <button className="icon-btn" title="Create a named selection" onClick={() => makeNamedSelection(interfaceEntities(i), `${i.kind === 'overlap' ? 'Overlap' : i.tied ? 'Tie' : 'Contact'} ${i.body_a}-${i.body_b}`)}><Tag size={11} /></button>
          </div>
        ))}
        {gaps.map((g) => (
          <div key={`gap-${g.body_a}-${g.body_b}`} className="flex items-center gap-1.5 px-2 py-1.5 text-[12px]">
            <Badge tone="warning">Gap</Badge>
            <span className="truncate flex-1">{bodyName(topology, g.body_a)} ↔ {bodyName(topology, g.body_b)}</span>
            <span className="mono text-fg-3 shrink-0">{fmtNum(g.distance, 3)} {units}</span>
            <button className="icon-btn" title="Locate" onClick={() => locate(topology, [{ dim: 3, tag: g.body_a }, { dim: 3, tag: g.body_b }])}><Crosshair size={11} /></button>
          </div>
        ))}
        {!interfaces.length && !gaps.length && <div className="px-2 py-1.5 text-[12px] text-fg-4">The bodies do not touch.</div>}
      </div>
    </div>
  )
}

/** Overlap and gap rows for the Issues dock. */
export function InterferenceIssues({ topology }: { topology: GeometryTopology }) {
  const overlaps = interfacesOf(topology).filter((i) => i.kind === 'overlap')
  const gaps = gapsOf(topology)
  const hover = useWorkspace((s) => s.hover)
  if (!overlaps.length && !gaps.length) return null
  const units = topology.units
  return (
    <div className="mb-3">
      <div className="section-title mb-2">Interference · {overlaps.length + gaps.length}</div>
      <div className="rounded-md border border-line-1 bg-bg-1 divide-y divide-line-1/60">
        {overlaps.map((i) => (
          <div key={i.id} className="flex items-center gap-2 px-2 py-1.5 text-[12px] hover:bg-bg-3 group" onMouseEnter={() => hover({ dim: 3, tag: i.body_a })} onMouseLeave={() => hover(null)}>
            <AlertTriangle size={12} className="text-warning shrink-0" />
            <span className="font-medium w-24 shrink-0">Overlap</span>
            <span className="mono text-fg-3 w-44 shrink-0 truncate">{interfaceLabel(topology, i)}</span>
            <span className="mono text-fg-3 w-28 shrink-0">{fmtNum(i.volume, 3)} {units}³</span>
            <span className="text-fg-4 truncate flex-1">Bodies interfere. If this is not an intended interference fit, fix the CAD; fragmenting made the overlap a separate body.</span>
            <button className="btn-ghost btn-sm opacity-0 group-hover:opacity-100" onClick={() => locate(topology, interfaceEntities(i))}><Crosshair size={11} /> Locate</button>
          </div>
        ))}
        {gaps.map((g) => (
          <div key={`gap-${g.body_a}-${g.body_b}`} className="flex items-center gap-2 px-2 py-1.5 text-[12px] hover:bg-bg-3 group" onMouseEnter={() => hover({ dim: 3, tag: g.body_a })} onMouseLeave={() => hover(null)}>
            <AlertTriangle size={12} className="text-warning shrink-0" />
            <span className="font-medium w-24 shrink-0">Gap</span>
            <span className="mono text-fg-3 w-44 shrink-0 truncate">{bodyName(topology, g.body_a)} ↔ {bodyName(topology, g.body_b)}</span>
            <span className="mono text-fg-3 w-28 shrink-0">{fmtNum(g.distance, 3)} {units}</span>
            <span className="text-fg-4 truncate flex-1">Bodies almost touch: the meshes will not be connected here. Close the gap in CAD or plan a contact / tie.</span>
            <button className="btn-ghost btn-sm opacity-0 group-hover:opacity-100" onClick={() => locate(topology, [{ dim: 3, tag: g.body_a }, { dim: 3, tag: g.body_b }])}><Crosshair size={11} /> Locate</button>
          </div>
        ))}
      </div>
    </div>
  )
}

/** Measure the two selected entities: minimum distance and, between faces / edges, the angle. */
export function MeasurePanel({ a, b, units }: { a: EntityRef; b: EntityRef; units: string }) {
  const projectId = useWorkspace((s) => s.projectId)
  const toast = useWorkspace((s) => s.toast)
  const topology = useWorkspace((s) => s.topology)
  const label = (e: EntityRef) => (e.dim === 3 && topology ? bodyName(topology, e.tag) : `${ENTITY_LABEL[e.dim].toLowerCase()} ${e.tag}`)
  const key = `${a.dim}:${a.tag}-${b.dim}:${b.tag}`
  const [result, setResult] = useState<{ key: string; m: Measurement } | null>(null)
  const [busy, setBusy] = useState(false)
  const run = async () => {
    if (!projectId) return
    setBusy(true)
    try {
      setResult({ key, m: await api.measure(projectId, a, b) })
    } catch (e) {
      toast({ kind: 'error', title: 'Measurement failed', detail: (e as Error).message })
    } finally {
      setBusy(false)
    }
  }
  const m = result?.key === key ? result.m : null
  return (
    <div className="mt-3">
      <button className="btn-secondary btn-sm w-full" disabled={busy} onClick={() => void run()}>
        {busy ? <Loader2 size={12} className="animate-spin" /> : <Ruler size={12} />} Measure {label(a)} to {label(b)}
      </button>
      {m && (
        <div className="mt-2">
          <Row label="Distance" value={`${fmtNum(m.distance, 5)} ${units}`} />
          {m.angle_deg !== null && <Row label="Angle" value={`${fmtNum(m.angle_deg, 4)}°`} />}
          <Row label="Closest points" value={<span className="mono text-[11px]">{m.point_a.map((v) => fmtNum(v)).join(', ')} → {m.point_b.map((v) => fmtNum(v)).join(', ')}</span>} />
        </div>
      )}
    </div>
  )
}

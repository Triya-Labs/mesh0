/** Connections (server, Wave D PR-D5): the fasteners the import found in an assembly, read-only. Groups that are
 * pre-selected come first, each with the evidence behind it; candidates that are in no group follow with the reason.
 * Nothing here changes the model or the mesh. */
import { AlertTriangle, ChevronDown, ChevronRight, Crosshair, Loader2 } from 'lucide-react'
import { useState } from 'react'
import { isLocal } from '../../lib/api'
import { KIND_LABEL, KIND_TITLE, bearingEntities, fastenerFamilies, fastenerHeadline, fastenerSummaryLine, fastenersOf, groupEntities, groupParts, otherCandidates } from '../../lib/fasteners'
import { fmtNum } from '../../lib/format'
import { locate } from '../../lib/interfaces'
import type { FastenerGroup, GeometryTopology } from '../../lib/types'
import { Badge } from '../ui'

const SHOWN = 12   // instances listed under an open row before "and n more"

export function ConnectionsSection({ topology }: { topology: GeometryTopology }) {
  const report = isLocal ? null : fastenersOf(topology)
  const [open, setOpen] = useState<string | null>(null)
  if (!report || topology.bodies.length < 2) return null
  const units = topology.units
  if (report.status === 'checking') {
    return (
      <div className="mt-4" data-testid="connections-section" data-status="checking">
        <div className="section-title mb-1.5">Connections</div>
        <div className="rounded-md border border-line-1 bg-bg-1 px-2 py-2 text-[12px] text-fg-3 flex items-center gap-2">
          <Loader2 size={12} className="animate-spin shrink-0" />
          <span>Looking for bolts, screws, nuts and washers… The groups appear here when the check ends.</span>
        </div>
      </div>
    )
  }
  if (report.status !== 'done' || !report.summary) {
    return (
      <div className="mt-4" data-testid="connections-section" data-status="not_analysed">
        <div className="section-title mb-1.5">Connections</div>
        <div className="rounded-md border border-warning/30 bg-warning-soft px-2 py-2 text-[12px] flex items-start gap-2">
          <AlertTriangle size={12} className="text-warning shrink-0 mt-0.5" />
          <span>{report.reason ?? 'Fasteners were not looked for.'}</span>
        </div>
      </div>
    )
  }
  const families = fastenerFamilies(topology, report)
  const others = otherCandidates(report)
  const s = report.summary
  return (
    <div className="mt-4" data-testid="connections-section" data-status="done" data-groups={s.groups} data-joints={s.joints} data-seated={s.seated}
      data-bodies={s.preselected_bodies} data-other={s.not_preselected}>
      <div className="section-title mb-1.5" data-testid="connections-headline">Connections · {fastenerHeadline(report)}</div>
      {s.candidates > 0 && (
        <div className="text-[11.5px] text-fg-3 mb-1.5" data-testid="connections-summary">
          {fastenerSummaryLine(report)}. Found from names, shapes and what each fastener passes through. This list is read-only: the mesh keeps every body.
        </div>
      )}
      {families.length > 0 && (
        <div className="rounded-md border border-line-1 bg-bg-1 divide-y divide-line-1/60">
          {families.map((fam) => {
            const isOpen = open === fam.key
            return (
              <div key={fam.key} data-testid="connections-family" data-kind={fam.kind} data-count={fam.groups.length}>
                <div className="flex items-center gap-1.5 px-2 py-1.5 text-[12px]">
                  <button className="icon-btn" aria-expanded={isOpen} title={isOpen ? 'Hide the evidence' : 'Show the evidence'} data-testid="connections-toggle" onClick={() => setOpen(isOpen ? null : fam.key)}>
                    {isOpen ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                  </button>
                  <Badge tone={fam.kind === 'seated_screw' ? 'neutral' : 'accent'}><span title={KIND_TITLE[fam.kind]}>{KIND_LABEL[fam.kind]}</span></Badge>
                  <span className="truncate flex-1" title={fam.name}>{fam.name}</span>
                  <span className="mono text-fg-3 shrink-0">× {fam.groups.length.toLocaleString('en-US')}</span>
                  <button className="icon-btn" title="Select the fastener bodies of these groups" data-testid="connections-locate" onClick={() => locate(topology, groupEntities(fam.groups))}><Crosshair size={11} /></button>
                </div>
                {isOpen && (
                  <div className="px-2 pb-2 text-[11.5px] text-fg-3 space-y-1.5" data-testid="connections-evidence">
                    <Evidence g={fam.groups[0]} units={units} />
                    {fam.groups.slice(0, SHOWN).map((g) => (
                      <div key={g.id} className="flex items-center gap-1.5" data-testid="connections-group" data-id={g.id}>
                        <span className="mono text-fg-4 shrink-0 w-7">#{g.id}</span>
                        <span className="truncate flex-1" title={`${g.label}. ${g.evidence.context}`}>{groupParts(topology, g)}</span>
                        {g.joint && <span className="mono shrink-0" title="Grip length: between the faces the joint bears on">{fmtNum(g.grip_length, 3)} {units}</span>}
                        {g.joint && <button className="icon-btn" title="Select the faces this joint bears on" onClick={() => locate(topology, bearingEntities(g))}><span className="text-[10px] font-semibold">F</span></button>}
                        <button className="icon-btn" title="Select the fastener bodies of this group" onClick={() => locate(topology, groupEntities([g]))}><Crosshair size={11} /></button>
                      </div>
                    ))}
                    {fam.groups.length > SHOWN && <div className="text-fg-4">and {(fam.groups.length - SHOWN).toLocaleString('en-US')} more like these</div>}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
      {others.length > 0 && (
        <>
          <div className="text-[11.5px] text-fg-3 mt-2 mb-1" data-testid="connections-other-title">Listed, not pre-selected</div>
          <div className="rounded-md border border-line-1 bg-bg-1 divide-y divide-line-1/60">
            {others.map((r) => (
              <div key={r.key} className="px-2 py-1.5 text-[12px]" data-testid="connections-candidate" data-count={r.bodies.length}>
                <div className="flex items-center gap-1.5">
                  <Badge tone="neutral">{r.cls}</Badge>
                  <span className="truncate flex-1" title={r.name}>{r.name || 'unnamed body'}</span>
                  <span className="mono text-fg-3 shrink-0">× {r.bodies.length.toLocaleString('en-US')}</span>
                  <button className="icon-btn" title="Select these bodies" onClick={() => locate(topology, r.bodies.map((tag) => ({ dim: 3, tag })))}><Crosshair size={11} /></button>
                </div>
                <div className="text-[11px] text-fg-4 mt-0.5">A {r.cls} {r.evidence}. {r.reason}</div>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}

/** The three kinds of evidence of a group, one line each, and its numbers. */
function Evidence({ g, units }: { g: FastenerGroup; units: string }) {
  return (
    <div className="rounded bg-bg-2 px-2 py-1.5 space-y-0.5">
      <div><span className="text-fg-4">Name:</span> {g.evidence.name}</div>
      <div><span className="text-fg-4">Shape:</span> {g.evidence.shape} (lengths in {units})</div>
      <div><span className="text-fg-4">Context:</span> {g.evidence.context}</div>
    </div>
  )
}

/** Connections (server): the fasteners the import found in an assembly (Wave D PR-D5), and the connection manager
 * (PR-D6). Groups that are pre-selected come first, each with the evidence behind it; candidates that are in no group
 * follow with the reason. "Idealise selected" accepts the ticked rows: the mesh job then leaves their bodies out and
 * writes a pre-tensioned beam bolt for each, with one preload per size class. The interface table says how touching
 * bodies are joined in the deck: tie, contact or nothing. Nothing is idealised until the button is pressed. */
import { AlertTriangle, ChevronDown, ChevronRight, Crosshair, Loader2, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { isLocal } from '../../lib/api'
import { PRELOAD_RULE, acceptedBolts, bodiesLeftOut, connectionsOf, defaultPreload, interfaceRows, withFriction, withIdealised, withInterface, withPreload, withoutIdealised } from '../../lib/connections'
import { KIND_LABEL, KIND_TITLE, bearingEntities, fastenerFamilies, fastenerHeadline, fastenerSummaryLine, fastenersOf, groupEntities, groupParts, otherCandidates } from '../../lib/fasteners'
import { fmtInt, fmtNum } from '../../lib/format'
import { bodyName, locate } from '../../lib/interfaces'
import type { ConnectionSettings, FastenerGroup, FastenerReport, GeometryTopology, InterfaceKind } from '../../lib/types'
import { fingerprintOf } from '../../engine/remap'
import { useWorkspace } from '../../store/workspace'
import { Badge, NumberField, Select } from '../ui'

const SHOWN = 12   // instances listed under an open row before "and n more"
const INTERFACES_SHOWN = 30

function save(connections: ConnectionSettings) {
  useWorkspace.setState((s) => ({ settings: { ...s.settings, connections }, settingsDirty: true, estimateStale: true }))
  void useWorkspace.getState().saveSettings()
}

export function ConnectionsSection({ topology }: { topology: GeometryTopology }) {
  const report = isLocal ? null : fastenersOf(topology)
  const settings = useWorkspace((s) => s.settings)
  const [open, setOpen] = useState<string | null>(null)
  const [picks, setPicks] = useState<Record<string, boolean>>({})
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
  const accepted = acceptedBolts(settings)
  const ref = (tag: number) => ({ dim: 3 as const, tag, fingerprint: fingerprintOf(topology, 3, tag) })
  // a row is ticked when the import pre-selected its groups, until the user says otherwise
  const picked = (key: string, groups: FastenerGroup[]) => picks[key] ?? groups.some((g) => g.preselected)
  const toIdealise = families.filter((f) => picked(f.key, f.groups)).flatMap((f) => f.groups.filter((g) => !accepted.has(g.bolt)))
  return (
    <div className="mt-4" data-testid="connections-section" data-status="done" data-groups={s.groups} data-joints={s.joints} data-seated={s.seated}
      data-bodies={s.preselected_bodies} data-other={s.not_preselected}>
      <div className="section-title mb-1.5" data-testid="connections-headline">Connections · {fastenerHeadline(report)}</div>
      {s.candidates > 0 && (
        <div className="text-[11.5px] text-fg-3 mb-1.5" data-testid="connections-summary">
          {fastenerSummaryLine(report)}. Found from names, shapes and what each fastener passes through. Nothing is idealised until you ask: the mesh keeps every body that is not idealised below.
        </div>
      )}
      {families.length > 0 && (
        <div className="rounded-md border border-line-1 bg-bg-1 divide-y divide-line-1/60">
          {families.map((fam) => {
            const isOpen = open === fam.key
            const done = fam.groups.filter((g) => accepted.has(g.bolt)).length
            return (
              <div key={fam.key} data-testid="connections-family" data-kind={fam.kind} data-count={fam.groups.length} data-idealised={done}>
                <div className="flex items-center gap-1.5 px-2 py-1.5 text-[12px]">
                  <input type="checkbox" className="shrink-0" data-testid="connections-pick" aria-label={`Idealise ${fam.name}`} title="Tick the rows to idealise, then press Idealise selected"
                    checked={picked(fam.key, fam.groups)} disabled={done === fam.groups.length} onChange={(e) => setPicks({ ...picks, [fam.key]: e.target.checked })} />
                  <button className="icon-btn" aria-expanded={isOpen} title={isOpen ? 'Hide the evidence' : 'Show the evidence'} data-testid="connections-toggle" onClick={() => setOpen(isOpen ? null : fam.key)}>
                    {isOpen ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                  </button>
                  <Badge tone={fam.kind === 'seated_screw' ? 'neutral' : 'accent'}><span title={KIND_TITLE[fam.kind]}>{KIND_LABEL[fam.kind]}</span></Badge>
                  <span className="truncate flex-1" title={fam.name}>{fam.name}</span>
                  {done > 0 && <Badge tone="violet"><span title="Idealised: the mesh job writes a beam bolt for each and leaves their bodies out">{fam.kind === 'seated_screw' ? 'Left out' : 'Beam bolt'}{done < fam.groups.length ? ` ${done}` : ''}</span></Badge>}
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
      {families.length > 0 && (
        <div className="flex items-center gap-2 mt-1.5">
          <button className="btn-secondary btn-sm" data-testid="connections-idealise" data-count={toIdealise.length} disabled={!toIdealise.length}
            title="The mesh job leaves the bodies of the ticked fasteners out and writes a pre-tensioned beam bolt for each, coupled to the faces it bears on"
            onClick={() => save(withIdealised(settings, toIdealise, units, ref))}>Idealise selected</button>
          <span className="text-[11.5px] text-fg-4">{toIdealise.length ? `${fmtInt(toIdealise.length)} ${toIdealise.length === 1 ? 'fastener' : 'fasteners'} ticked` : accepted.size ? 'Every ticked fastener is idealised' : 'Tick the rows to idealise'}</span>
        </div>
      )}
      <Idealised topology={topology} report={report} />
      <InterfaceTable topology={topology} />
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

/** The accepted fasteners, one row per size class: how many, the preload of each bolt, and the way back. */
function Idealised({ topology, report }: { topology: GeometryTopology; report: FastenerReport }) {
  const settings = useWorkspace((s) => s.settings)
  const choices = connectionsOf(settings).fasteners.filter((f) => f.enabled !== false && (f.bolts.length > 0 || (f.unresolved ?? []).length > 0))
  if (!choices.length) return null
  const byBolt = new Map(report.groups.map((g) => [g.bolt, g]))
  const out = bodiesLeftOut(settings, report)
  return (
    <div className="mt-2" data-testid="connections-choices" data-bolts={acceptedBolts(settings).size} data-left-out={out.size}>
      <div className="text-[11.5px] text-fg-3 mb-1">Idealised · {fmtInt(out.size)} {out.size === 1 ? 'body leaves' : 'bodies leave'} the mesh</div>
      <div className="rounded-md border border-line-1 bg-bg-1 divide-y divide-line-1/60">
        {choices.map((c) => {
          const groups = c.bolts.map((b) => byBolt.get(b.tag)).filter((g): g is FastenerGroup => !!g)
          const joints = groups.filter((g) => g.joint)
          const rule = joints.length ? defaultPreload(2 * joints[0].shank_radius, topology.units) : null
          const lost = (c.unresolved ?? []).length + (c.bolts.length - groups.length)
          return (
            <div key={c.id} className="px-2 py-1.5 text-[12px]" data-testid="connections-choice" data-id={c.id} data-count={c.bolts.length} data-preload={c.preload ?? rule ?? ''} data-preload-source={c.preload != null ? 'user' : 'rule'}>
              <div className="flex items-center gap-1.5">
                <span className="truncate flex-1" title={c.name}>{c.name || 'Fasteners'}</span>
                <span className="mono text-fg-3 shrink-0">× {fmtInt(c.bolts.length)}</span>
                <button className="icon-btn" title="Select the bodies these fasteners take out of the mesh" onClick={() => locate(topology, groupEntities(groups))}><Crosshair size={11} /></button>
                <button className="icon-btn hover:text-danger" title="Keep these fasteners as solids again" data-testid="connections-remove" onClick={() => save(withoutIdealised(settings, c.bolts.map((b) => b.tag)))}><Trash2 size={11} /></button>
              </div>
              {joints.length > 0 ? (
                <div className="flex items-center gap-1.5 mt-1">
                  <span className="text-fg-4 shrink-0" title={`With no value: ${PRELOAD_RULE}`}>Preload per bolt</span>
                  <div data-testid="connections-preload" className="flex-1">
                    <NumberField value={c.preload ?? null} unit="N" min={0} precision={6} placeholder={rule != null ? `${fmtInt(rule)} (rule)` : ''}
                      onChange={(v) => save(withPreload(settings, c.id, v))} onClear={() => save(withPreload(settings, c.id, null))} />
                  </div>
                </div>
              ) : <div className="text-[11px] text-fg-4 mt-0.5">These hold nothing in this model: they are only left out of the mesh.</div>}
              {lost > 0 && <div className="text-[11px] text-warning mt-0.5 flex gap-1"><AlertTriangle size={11} className="shrink-0 mt-0.5" />{fmtInt(lost)} of these are no longer recognised fasteners in this geometry and stay solids.</div>}
            </div>
          )
        })}
      </div>
    </div>
  )
}

const KIND_OPTIONS: { value: InterfaceKind; label: string; hint: string }[] = [
  { value: 'tie', label: 'Tie', hint: 'The two faces are glued (*TIE)' },
  { value: 'contact', label: 'Contact', hint: 'The two faces can press on each other and separate (*CONTACT PAIR, penalty)' },
  { value: 'none', label: 'None', hint: 'Nothing is written between the two bodies' },
]

/** How touching bodies are joined in the deck, per pair. Bodies that share their nodes are one mesh and have no choice. */
function InterfaceTable({ topology }: { topology: GeometryTopology }) {
  const settings = useWorkspace((s) => s.settings)
  const rows = interfaceRows(topology, settings)
  if (!rows.length) return null
  const ref = (tag: number) => ({ dim: 3 as const, tag, fingerprint: fingerprintOf(topology, 3, tag) })
  const contact = rows.some((r) => r.kind === 'contact')
  const merged = rows.filter((r) => !r.separate).length
  // pairs with a choice to make come first
  const shown = [...rows].sort((a, b) => Number(b.separate) - Number(a.separate)).slice(0, INTERFACES_SHOWN)
  return (
    <div className="mt-2" data-testid="connections-interfaces" data-count={rows.length} data-separate={rows.length - merged} data-contact={rows.filter((r) => r.kind === 'contact').length}>
      <div className="text-[11.5px] text-fg-3 mb-1">Interfaces in the deck</div>
      <div className="rounded-md border border-line-1 bg-bg-1 divide-y divide-line-1/60">
        {shown.map((r) => (
          <div key={r.id} className="flex items-center gap-1.5 px-2 py-1.5 text-[12px]" data-testid="connections-interface" data-a={r.a} data-b={r.b} data-kind={r.separate ? r.kind : 'merged'}>
            <span className="truncate flex-1" title={`${bodyName(topology, r.a)} ↔ ${bodyName(topology, r.b)}`}>{bodyName(topology, r.a)} ↔ {bodyName(topology, r.b)}</span>
            {r.separate
              ? <Select className="w-[92px] shrink-0" testId="connections-interface-kind" ariaLabel="How this interface is written" value={r.kind} options={KIND_OPTIONS}
                  onChange={(k) => save(withInterface(settings, r, k, ref, `${bodyName(topology, r.a)} ↔ ${bodyName(topology, r.b)}`))} />
              : <span className="text-fg-4 shrink-0" title="These bodies share their nodes: they are one mesh and there is no interface to write. For contact or a tie, give each its own share-topology group or switch the conformal assembly off under Import and healing, then process the geometry again.">one mesh</span>}
          </div>
        ))}
      </div>
      {rows.length > shown.length && <div className="text-[11px] text-fg-4 mt-1">and {fmtInt(rows.length - shown.length)} more pairs that share their nodes</div>}
      {contact && (
        <div className="flex items-center gap-1.5 mt-1.5 text-[12px]">
          <span className="text-fg-4 shrink-0" title="Coefficient of every contact pair. 0: the faces slide freely, so the model needs another hold across the interface (bolts, a boundary condition).">Friction</span>
          <div data-testid="connections-friction" className="w-[92px]"><NumberField value={connectionsOf(settings).friction ?? 0} min={0} max={2} precision={3} onChange={(v) => save(withFriction(settings, v))} /></div>
        </div>
      )}
      {merged > 0 && merged === rows.length && <div className="text-[11px] text-fg-4 mt-1">Every pair shares its nodes (conformal import). For contact, give the bodies their own share-topology groups or switch the conformal assembly off under Import and healing.</div>}
    </div>
  )
}

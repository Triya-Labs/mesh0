/** "Shell" per body (server, Wave D PR-D3). Shown in the body panel only when the import offers a mid-surface for the
 * body (the wall report of PR-D1): the choice between a solid mesh and a shell mesh on the mid-surface, the wall
 * table (thickness, faces, area) and what the idealisation changes (the mass of the shell against the solid). The
 * choice is stored in settings.body_methods and becomes a `midsurface` step of the Prep Recipe. */
import { AlertTriangle } from 'lucide-react'
import { fingerprintOf } from '../../engine/remap'
import { isLocal } from '../../lib/api'
import { fmtInt, fmtNum } from '../../lib/format'
import { type ShellChoice, massDeltaText, shellChoiceOf, shellJobNote, shellOffer, shellSolverTypes, wallRows, withShellChoice } from '../../lib/shell'
import { useWorkspace } from '../../store/workspace'
import { Field, Row, Segmented } from '../ui'

export function ShellBody({ tag }: { tag: number }) {
  const topology = useWorkspace((s) => s.topology)
  const settings = useWorkspace((s) => s.settings)
  const body = topology?.bodies.find((b) => b.tag === tag)
  const offer = isLocal ? null : shellOffer(body)
  if (!topology || !body || !offer) return null
  const value = shellChoiceOf(settings, tag)
  const rows = wallRows(offer)
  const note = value === 'shell' ? shellJobNote(settings, topology) : null
  const types = shellSolverTypes(settings.global_settings.element_order, settings.global_settings.shell_formulation)
  const set = (m: ShellChoice) => {
    useWorkspace.setState((s) => ({
      settings: { ...s.settings, body_methods: withShellChoice(s.settings, tag, m === 'shell' ? { dim: 3, tag, fingerprint: fingerprintOf(topology, 3, tag) } : null) },
      settingsDirty: true, estimateStale: true,
    }))
    void useWorkspace.getState().saveSettings()
  }
  const delta = offer.mass_delta_percent
  return (
    <div className="mt-2" data-testid="body-shell" data-value={value} data-thickness={offer.thickness ?? ''} data-faces={offer.face_count ?? offer.faces?.length ?? ''}
      data-mass-delta={delta ?? ''}>
      <Field label="Mesh as" hint={value === 'shell'
        ? `Quadrilateral shell elements (${types.quad}, a few ${types.tri}) on the mid-surface, with the wall thickness in the deck's shell sections.`
        : 'This body is thin-walled: it can be meshed as a shell on its mid-surface instead of a solid.'}>
        <div data-testid="body-shell-method" data-value={value}>
          <Segmented value={value} onChange={set} className="w-full" options={[
            { value: 'solid', label: 'Solid' },
            { value: 'shell', label: 'Shell', title: 'Mesh the mid-surface of the walls with shell elements' },
          ]} />
        </div>
      </Field>
      <div className="mt-2 rounded-md border border-line-1 bg-bg-1" data-testid="body-shell-walls" data-rows={rows.length}>
        <div className="grid grid-cols-[1fr_auto_auto] gap-x-3 px-2 py-1 text-[11px] text-fg-4 border-b border-line-1/60">
          <span>Wall thickness</span><span className="text-right">Faces</span><span className="text-right">Area ({topology.units}²)</span>
        </div>
        {rows.map((r) => (
          <div key={r.thickness} className="grid grid-cols-[1fr_auto_auto] gap-x-3 px-2 py-1 text-[12px] mono" data-testid="body-shell-wall" data-thickness={r.thickness} data-faces={r.faces} data-area={r.area}>
            <span>{fmtNum(r.thickness)} {topology.units}</span><span className="text-right">{fmtInt(r.faces)}</span><span className="text-right">{fmtNum(r.area, 5)}</span>
          </div>
        ))}
      </div>
      <Row label="Mass as a shell" testId="body-shell-mass-delta" dataValue={delta ?? ''} value={
        <span title={offer.shell_volume != null && offer.volume != null ? `Area × thickness of the mid-surface is ${fmtNum(offer.shell_volume, 6)} ${topology.units}³; the solid has ${fmtNum(offer.volume, 6)} ${topology.units}³. Where walls meet, a mid-surface counts the corner twice or not at all.` : undefined}>
          {massDeltaText(delta)} of the solid
        </span>} />
      <Row label="Mid-surface" testId="body-shell-edges" value={`${fmtInt(offer.face_count ?? offer.faces?.length ?? 0)} faces · ${fmtInt(offer.free_edges ?? 0)} free edges${offer.junction_edges ? ` · ${fmtInt(offer.junction_edges)} junction edges` : ''}`} />
      {note && (
        <div className="mt-1.5 flex items-start gap-1.5 text-[11.5px] text-warning" data-testid="body-shell-note">
          <AlertTriangle size={12} className="shrink-0 mt-0.5" /><span>{note}</span>
        </div>
      )}
    </div>
  )
}

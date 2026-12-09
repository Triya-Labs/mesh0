import { Package } from 'lucide-react'
import { isLocal } from '../../lib/api'
import { wrapBanner } from '../../lib/wrap'
import { isBusy, useWorkspace } from '../../store/workspace'

/** The permanent banner of a wrapped mesh (Wave C PR-C4, server backend): in a corner of the viewport for as long as
 * the mesh shown is a wrap. It cannot be dismissed: a wrapped mesh is never shown without its volume delta and its
 * largest distance from the source. What else the wrap changed (thin walls, faces not on it) is in the mesh panel. */
export function WrapBanner() {
  const mesh = useWorkspace((s) => s.meshes.find((m) => m.id === s.activeMeshId))
  const shown = useWorkspace((s) => s.display.mode !== 'geometry')
  const b = isLocal ? null : wrapBanner(mesh)
  if (!b || !mesh?.wrap || !shown) return null
  const w = mesh.wrap
  return (
    <div className="absolute left-3 bottom-3 z-10 max-w-[min(70%,470px)] px-2.5 py-2 rounded-md border border-warning/40 bg-bg-2/95 text-[11.5px] flex gap-2 shadow-sm pointer-events-auto"
      role="status" data-testid="wrap-banner" data-mesh-id={mesh.id} data-volume-delta={w.volume_delta_percent ?? ''} data-distance-max={w.distance.max} data-distance-mean={w.distance.mean}>
      <Package size={14} className="text-warning shrink-0 mt-0.5" />
      <div className="flex flex-col gap-0.5 min-w-0" title={[b.title, ...b.notes, 'Sharp edges are rounded at about the element size. The details are in the mesh panel.'].join('\n')}>
        <div className="font-medium text-warning" data-testid="wrap-banner-title">{b.title}</div>
        <div className="text-fg-2" data-testid="wrap-banner-volume">{b.volume}</div>
        <div className="text-fg-2" data-testid="wrap-banner-distance">{b.distance}</div>
      </div>
    </div>
  )
}

/** The same numbers in the mesh panel, and the way back: turn the wrap off for the next mesh. */
export function WrapPanelNote({ meshId }: { meshId: string }) {
  const mesh = useWorkspace((s) => s.meshes.find((m) => m.id === meshId))
  const on = useWorkspace((s) => !!s.settings.global_settings.wrap)
  const b = isLocal ? null : wrapBanner(mesh)
  if (!b) return null
  return (
    <div className="flex flex-col gap-1 p-2 rounded-md bg-warning-soft border border-warning/30 text-[12px]" data-testid="mesh-wrap" data-volume-delta={mesh?.wrap?.volume_delta_percent ?? ''} data-distance-max={mesh?.wrap?.distance.max}>
      <div className="flex items-center gap-2 font-medium"><Package size={13} className="text-warning shrink-0" />Wrapped geometry</div>
      <div className="text-fg-2">{b.volume}.</div>
      <div className="text-fg-2">{b.distance}.</div>
      {b.notes.map((n) => <div key={n} className="text-fg-3">{n}</div>)}
      {b.proposal && mesh?.wrap?.proposal && (
        <div className="flex flex-col gap-1" data-testid="wrap-proposal" data-element-size={mesh.wrap.proposal.element_size} data-over-cap={mesh.wrap.proposal.over_cap ? '1' : '0'}>
          <div className="text-fg-2">{b.proposal}</div>
          {!mesh.wrap.proposal.over_cap && <WrapUseSize size={mesh.wrap.proposal.element_size} units={mesh.wrap.units} />}
        </div>
      )}
      {on && <WrapSwitchOff className="self-start" />}
    </div>
  )
}

/** "Wrap and mesh is on" beside Generate, with the switch back: the wrap is used only while the user keeps it on. */
export function WrapOnNote() {
  const on = useWorkspace((s) => !!s.settings.global_settings.wrap)
  if (isLocal || !on) return null
  return (
    <div className="flex items-start gap-1.5 text-[11.5px] text-warning" data-testid="wrap-on">
      <Package size={12} className="shrink-0 mt-0.5" />
      <span className="flex-1">Wrap and mesh is on: the next mesh is made of a watertight wrap of the geometry, not of the geometry itself.</span>
      <WrapSwitchOff />
    </div>
  )
}

/** One click takes the proposed element size for the next mesh (manual size mode; the wrap stays as it is set). */
function WrapUseSize({ size, units }: { size: number; units: string }) {
  const busy = useWorkspace(isBusy)
  return <button className="btn-secondary btn-sm self-start" disabled={busy} data-testid="wrap-use-size" title="Sets the element size of the next mesh; generate again to wrap at that size"
    onClick={() => useWorkspace.getState().updateGlobal({ size_mode: 'manual', max_size: size })}>Use {size} {units} for the next mesh</button>
}

function WrapSwitchOff({ className = '' }: { className?: string }) {
  const busy = useWorkspace(isBusy)
  return <button className={`btn-secondary btn-sm shrink-0 ${className}`} disabled={busy} data-testid="wrap-off" title="The next mesh is made of the geometry itself again" onClick={() => useWorkspace.getState().updateGlobal({ wrap: false })}>Turn the wrap off</button>
}

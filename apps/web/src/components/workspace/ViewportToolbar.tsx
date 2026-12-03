import { clsx } from 'clsx'
import { Box, Circle, Eye, EyeOff, Grid3X3, Maximize, Minus, MousePointer2, Palette, Scissors, Square, Triangle, Layers2, FlipHorizontal2, SquareDashedMousePointer } from 'lucide-react'
import { fmtInt, fmtNum } from '../../lib/format'
import type { EntityRef, GeometryTopology } from '../../lib/types'
import { useWorkspace, type SelectionMode } from '../../store/workspace'
import { Kbd, Segmented, Slider, Tooltip } from '../ui'
import { cssGradient } from '../../lib/colormap'
import { metricFor } from '../../lib/gates'

export function ViewportToolbar() {
  const mode = useWorkspace((s) => s.selectionMode)
  const setSelectionMode = useWorkspace((s) => s.setSelectionMode)
  const boxMode = useWorkspace((s) => s.boxMode)
  const setBoxMode = useWorkspace((s) => s.setBoxMode)
  const display = useWorkspace((s) => s.display)
  const { setDisplay, setClip, focus } = useWorkspace.getState()
  const topology = useWorkspace((s) => s.topology)
  const meshBuffers = useWorkspace((s) => s.meshBuffers)
  const meshLoading = useWorkspace((s) => s.meshLoading)
  const selected = useWorkspace((s) => s.selected)
  const hovered = useWorkspace((s) => s.hovered)
  const hiddenCount = useWorkspace((s) => s.display.hiddenBodies.length)
  const quality = useWorkspace((s) => metricFor(s.meshes.find((m) => m.id === s.activeMeshId), s.display.qualityMetric))
  const modes: { value: SelectionMode; label: React.ReactNode; title: string }[] = [
    { value: 'body', label: <Box size={13} />, title: 'Select bodies (1)' },
    { value: 'face', label: <Square size={13} />, title: 'Select faces (2)' },
    { value: 'edge', label: <Minus size={13} />, title: 'Select edges (3)' },
    { value: 'vertex', label: <Circle size={13} />, title: 'Select vertices (4)' },
  ]
  return (
    <>
      <div className="absolute top-3 left-1/2 -translate-x-1/2 flex items-center gap-2 pointer-events-none">
        <div className="glass rounded-lg border border-line-2 p-1 flex items-center gap-1 pointer-events-auto shadow-lg">
          <MousePointer2 size={13} className="text-fg-4 ml-1" />
          <Segmented size="sm" value={mode} onChange={setSelectionMode} options={modes} />
          <Tooltip label={<span>Box select <Kbd>B</Kbd> · or Shift+drag. Left to right: entirely inside; right to left: touching</span>}>
            <button aria-label="Box select" aria-pressed={boxMode} className={clsx('icon-btn', boxMode && 'active')} onClick={() => setBoxMode(!boxMode)}><SquareDashedMousePointer size={13} /></button>
          </Tooltip>
          <div className="w-px h-5 bg-line-2 mx-0.5" />
          {meshBuffers && (
            <Segmented size="sm" value={display.mode} onChange={(v) => setDisplay({ mode: v })} options={[{ value: 'geometry', label: 'CAD' }, { value: 'mesh', label: 'Mesh' }]} />
          )}
          <Tooltip label="Feature edges"><button aria-label="Feature edges" className={clsx('icon-btn', display.showEdges && 'active')} onClick={() => setDisplay({ showEdges: !display.showEdges })}><Triangle size={13} /></button></Tooltip>
          <Tooltip label="Element edges"><button aria-label="Element edges" className={clsx('icon-btn', display.showMeshEdges && 'active')} onClick={() => setDisplay({ showMeshEdges: !display.showMeshEdges })}><Grid3X3 size={13} /></button></Tooltip>
          <Tooltip label="Transparent"><button aria-label="Transparent" className={clsx('icon-btn', display.transparent && 'active')} onClick={() => setDisplay({ transparent: !display.transparent })}>{display.transparent ? <EyeOff size={13} /> : <Eye size={13} />}</button></Tooltip>
          <Tooltip label="Grid"><button aria-label="Grid" className={clsx('icon-btn', display.showGrid && 'active')} onClick={() => setDisplay({ showGrid: !display.showGrid })}><Layers2 size={13} /></button></Tooltip>
          <Tooltip label={<span>Section cut <Kbd>X</Kbd></span>}><button aria-label="Section cut" className={clsx('icon-btn', display.clip.enabled && 'active')} onClick={() => setClip({ enabled: !display.clip.enabled })}><Scissors size={13} /></button></Tooltip>
          <Tooltip label="Color by quality"><button aria-label="Color by quality" className={clsx('icon-btn', display.qualityMetric && 'active')} disabled={!meshBuffers} onClick={() => setDisplay({ qualityMetric: display.qualityMetric ? null : 'element_quality' })}><Palette size={13} /></button></Tooltip>
          <div className="w-px h-5 bg-line-2 mx-0.5" />
          <Tooltip label={<span>Fit view <Kbd>F</Kbd></span>}><button aria-label="Fit view" className="icon-btn" onClick={() => focus(topology?.bbox ?? null)}><Maximize size={13} /></button></Tooltip>
        </div>
      </div>

      {display.clip.enabled && (
        <div className="absolute top-14 left-1/2 -translate-x-1/2 glass rounded-lg border border-line-2 px-3 py-2 flex items-center gap-3 shadow-lg w-[420px]">
          <Scissors size={13} className="text-accent" />
          <Segmented size="sm" value={display.clip.axis} onChange={(v) => setClip({ axis: v })} options={[{ value: 'x', label: 'X' }, { value: 'y', label: 'Y' }, { value: 'z', label: 'Z' },
            { value: 'custom', label: 'Plane', title: 'Point and normal (set from a split operation)', disabled: !display.clip.point }]} />
          {display.clip.axis === 'custom' ? (
            <span className="flex-1 mono text-[11px] text-fg-3 truncate">n = ({(display.clip.normal ?? []).map((v) => v.toFixed(2)).join(', ')})</span>
          ) : (
            <>
              <Slider className="flex-1" value={display.clip.offset} onChange={(v) => setClip({ offset: v })} min={0.001} max={0.999} step={0.001} />
              <span className="mono text-[11px] text-fg-3 w-10 text-right">{Math.round(display.clip.offset * 100)}%</span>
            </>
          )}
          <Tooltip label="Flip side"><button className="icon-btn" onClick={() => setClip({ flip: !display.clip.flip })}><FlipHorizontal2 size={13} /></button></Tooltip>
        </div>
      )}

      {quality && display.mode === 'mesh' && (
        <div className="absolute left-3 bottom-3 glass rounded-lg border border-line-2 p-2.5 w-56 shadow-lg">
          <div className="text-[11px] text-fg-2 font-medium mb-1">{quality.label}</div>
          <div className="h-2.5 rounded" style={{ background: quality.higher_is_better ? cssGradient('quality') : `linear-gradient(90deg, ${cssGradient('quality').replace('linear-gradient(90deg, ', '').replace(/\)$/, '')})`.replace('90deg', '270deg') }} />
          {quality.name === 'gate'
            ? <div className="flex justify-between text-[10px] mono text-fg-4 mt-0.5"><span>fail</span><span>warn</span><span>pass</span></div>
            : <div className="flex justify-between text-[10px] mono text-fg-4 mt-0.5"><span>{quality.range_min}</span><span>threshold {quality.threshold}</span><span>{quality.range_max}</span></div>}
        </div>
      )}

      {display.isolate && display.mode === 'mesh' && (
        <div className="absolute left-1/2 -translate-x-1/2 top-14 glass rounded-lg border border-accent/40 px-3 py-1.5 flex items-center gap-2 text-[11.5px] shadow-lg">
          <span className="text-fg-3">Isolated</span><span className="text-fg-1">{display.isolate.label}</span>
          <button className="btn-ghost btn-sm" onClick={() => setDisplay({ isolate: null })}>Show all</button>
        </div>
      )}

      <div className="absolute right-3 top-3 flex flex-col items-end gap-1 pointer-events-none">
        {meshLoading && <div className="glass rounded-md border border-line-2 px-2.5 py-1 text-[11px] text-fg-2">Loading mesh… {meshLoading.total ? `${Math.round((meshLoading.loaded / meshLoading.total) * 100)}%` : ''}</div>}
        {hovered && <div className="glass rounded-md border border-line-2 px-2.5 py-1 text-[11px] text-fg-2 mono">{['Vertex', 'Edge', 'Face', 'Body'][hovered.dim]} {hovered.tag}{topology && hoverSize(topology, hovered)}</div>}
        {hiddenCount > 0 && <button className="glass rounded-md border border-line-2 px-2.5 py-1 text-[11px] text-fg-2 pointer-events-auto hover:text-fg-1" title="Show all bodies (Shift+A)" onClick={() => useWorkspace.getState().showAllBodies()}>{hiddenCount} hidden · Show all</button>}
        {selected.length > 0 && <div className="glass rounded-md border border-accent/40 px-2.5 py-1 text-[11px] text-fg-1">{selected.length} selected <span className="text-fg-4">· Esc to clear</span></div>}
        {meshBuffers && display.mode === 'mesh' && <div className="glass rounded-md border border-line-2 px-2.5 py-1 text-[11px] text-fg-3 mono">{fmtInt(meshBuffers.meta.num_elements)} elements · {fmtInt(meshBuffers.meta.num_nodes)} nodes</div>}
      </div>
    </>
  )
}

/** " · 12.5 mm²" for faces, " · 30 mm" for edges, " · 1200 mm³" for bodies (from the topology report). */
function hoverSize(t: GeometryTopology, e: EntityRef): string {
  const u = t.units
  if (e.dim === 2) { const f = t.faces.find((x) => x.tag === e.tag); return f ? ` · ${fmtNum(f.area, 4)} ${u}²` : '' }
  if (e.dim === 1) { const x = t.edges.find((y) => y.tag === e.tag); return x ? ` · ${fmtNum(x.length, 4)} ${u}` : '' }
  if (e.dim === 3) { const b = t.bodies.find((y) => y.tag === e.tag); return b ? ` · ${fmtNum(b.volume, 4)} ${u}³` : '' }
  return ''
}

import { clsx } from 'clsx'
import { Box, Circle, Crosshair, X, Compass, HelpCircle, Home, Eye, EyeOff, Grid3X3, Maximize, Minus, MousePointer2, Palette, Scissors, Square, Triangle, Layers2, FlipHorizontal2, SquareDashedMousePointer } from 'lucide-react'
import { fmtInt, fmtNum } from '../../lib/format'
import type { EntityRef, GeometryTopology } from '../../lib/types'
import { useWorkspace, type SelectionMode } from '../../store/workspace'
import { Kbd, Segmented, Slider, Tooltip } from '../ui'
import { cssGradient } from '../../lib/colormap'
import { shortcutLabel, type ShortcutAction } from '../../lib/shortcuts'
import { RENDER_MODE_LABELS, RENDER_MODES, VIEW_LABELS, renderModeOf, renderModePatch, type StandardView } from '../../lib/views'
import { useEffect, useRef, useState } from 'react'
import { metricFor } from '../../lib/gates'
import { pickedDistance } from '../../lib/nodes'

export function ViewportToolbar() {
  const mode = useWorkspace((s) => s.selectionMode)
  const setSelectionMode = useWorkspace((s) => s.setSelectionMode)
  const boxMode = useWorkspace((s) => s.boxMode)
  const setBoxMode = useWorkspace((s) => s.setBoxMode)
  const display = useWorkspace((s) => s.display)
  const { setDisplay, setClip, focusEntities, setShortcutsOpen } = useWorkspace.getState()
  const topology = useWorkspace((s) => s.topology)
  const meshBuffers = useWorkspace((s) => s.meshBuffers)
  const meshLoading = useWorkspace((s) => s.meshLoading)
  const selected = useWorkspace((s) => s.selected)
  const hovered = useWorkspace((s) => s.hovered)
  const hiddenCount = useWorkspace((s) => s.display.hiddenBodies.length)
  const quality = useWorkspace((s) => metricFor(s.meshes.find((m) => m.id === s.activeMeshId), s.display.qualityMetric))
  const modes: { value: SelectionMode; label: React.ReactNode; title: string; disabled?: boolean }[] = [
    { value: 'body', label: <Box size={13} />, title: 'Select bodies (1)' },
    { value: 'face', label: <Square size={13} />, title: 'Select faces (2)' },
    { value: 'edge', label: <Minus size={13} />, title: 'Select edges (3)' },
    { value: 'vertex', label: <Circle size={13} />, title: 'Select vertices (4)' },
    { value: 'node', label: <Crosshair size={13} />, title: meshBuffers ? 'Pick mesh nodes (5)' : 'Pick mesh nodes (5): generate or open a mesh first', disabled: !meshBuffers },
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
          <Tooltip label={<span>Fit all <Kbd>A</Kbd> · selection <Kbd>F</Kbd></span>}><button aria-label="Fit view" className="icon-btn" disabled={!topology} onClick={() => focusEntities([])}><Maximize size={13} /></button></Tooltip>
          <Tooltip label={<span>Keyboard shortcuts <Kbd>?</Kbd></span>}><button aria-label="Keyboard shortcuts" className="icon-btn" onClick={() => setShortcutsOpen(true)}><HelpCircle size={13} /></button></Tooltip>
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

      <ViewsMenu />
      {display.isolate && display.mode === 'mesh' && (
        <div data-testid="isolate-chip" data-metric={display.isolate.metric} className="absolute left-1/2 -translate-x-1/2 top-14 glass rounded-lg border border-accent/40 px-3 py-1.5 flex items-center gap-2 text-[11.5px] shadow-lg">
          <span className="text-fg-3">Isolated</span><span className="text-fg-1" data-testid="isolate-label">{display.isolate.label}</span>
          <button className="btn-ghost btn-sm" onClick={() => setDisplay({ isolate: null })}>Show all</button>
        </div>
      )}
      {mode === 'node' && meshBuffers && <NodePanel />}

      <div className="absolute right-3 top-3 flex flex-col items-end gap-1 pointer-events-none">
        {meshLoading && <div className="glass rounded-md border border-line-2 px-2.5 py-1 text-[11px] text-fg-2">Loading mesh… {meshLoading.total ? `${Math.round((meshLoading.loaded / meshLoading.total) * 100)}%` : ''}</div>}
        {hovered && <div className="glass rounded-md border border-line-2 px-2.5 py-1 text-[11px] text-fg-2 mono">{['Vertex', 'Edge', 'Face', 'Body'][hovered.dim]} {hovered.tag}{topology && hoverSize(topology, hovered)}</div>}
        {hiddenCount > 0 && <button className="glass rounded-md border border-line-2 px-2.5 py-1 text-[11px] text-fg-2 pointer-events-auto hover:text-fg-1" title="Show all bodies (Shift+A)" data-testid="hidden-bodies-chip" data-count={hiddenCount} onClick={() => useWorkspace.getState().showAllBodies()}>{hiddenCount} hidden · Show all</button>}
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

const VIEW_ACTIONS: [StandardView, ShortcutAction][] = [
  ['home', 'view-home'], ['front', 'view-front'], ['back', 'view-back'], ['right', 'view-right'], ['left', 'view-left'], ['top', 'view-top'], ['bottom', 'view-bottom'],
]

/** Standard views, projection and render mode, next to the view cube. */
function ViewsMenu() {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const display = useWorkspace((s) => s.display)
  const { setView, setDisplay } = useWorkspace.getState()
  const renderMode = renderModeOf(display)
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false) }
    window.addEventListener('mousedown', onDown)
    return () => window.removeEventListener('mousedown', onDown)
  }, [open])
  const ortho = display.projection === 'orthographic'
  return (
    <div ref={ref} className="absolute right-3 bottom-[132px] flex flex-col items-end gap-1">
      {open && (
        <div role="menu" aria-label="Views" className="glass rounded-lg border border-line-2 p-1 shadow-lg w-60 text-[12px] mb-1">
          {VIEW_ACTIONS.map(([v, a]) => (
            <button key={v} role="menuitem" data-view={v} className="w-full flex items-center justify-between px-2 py-1 rounded hover:bg-bg-3 text-fg-2"
              onClick={() => { setView(v); setOpen(false) }}>
              <span>{VIEW_LABELS[v]}</span><span className="mono text-[10.5px] text-fg-4">{shortcutLabel(a)}</span>
            </button>
          ))}
          <div className="h-px bg-line-2 my-1" />
          <button role="menuitemcheckbox" aria-checked={ortho} className="w-full flex items-center justify-between px-2 py-1 rounded hover:bg-bg-3 text-fg-2"
            onClick={() => setDisplay({ projection: ortho ? 'perspective' : 'orthographic' })}>
            <span>{ortho ? 'Orthographic' : 'Perspective'}</span><span className="mono text-[10.5px] text-fg-4">{shortcutLabel('toggle-projection')}</span>
          </button>
          <div className="h-px bg-line-2 my-1" />
          {RENDER_MODES.map((m) => (
            <button key={m} role="menuitemradio" aria-checked={renderMode === m} data-render-mode={m}
              className={clsx('w-full flex items-center justify-between px-2 py-1 rounded hover:bg-bg-3', renderMode === m ? 'text-accent' : 'text-fg-2')}
              onClick={() => setDisplay(renderModePatch(m))}>
              <span>{RENDER_MODE_LABELS[m]}</span>{m === 'shaded_edges' && <span className="mono text-[10.5px] text-fg-4 shrink-0">F6 / W</span>}
            </button>
          ))}
        </div>
      )}
      <div className="glass rounded-lg border border-line-2 p-1 flex items-center gap-1 shadow-lg">
        <Tooltip label={<span>Home view <Kbd>Home</Kbd></span>} side="left"><button aria-label="Home view" className="icon-btn" onClick={() => setView('home')}><Home size={13} /></button></Tooltip>
        <Tooltip label="Views, projection and render mode" side="left">
          <button aria-label="Views" aria-expanded={open} className={clsx('icon-btn', open && 'active')} onClick={() => setOpen(!open)}><Compass size={13} /></button>
        </Tooltip>
      </div>
    </div>
  )
}

/** Picked mesh nodes: id (as in the .inp deck) and coordinates, and the distance between two. */
function NodePanel() {
  // bottom-left, above the quality legend when it shows
  const legend = useWorkspace((s) => !!s.display.qualityMetric && s.display.mode === 'mesh')
  const picked = useWorkspace((s) => s.pickedNodes)
  const units = useWorkspace((s) => s.topology?.units ?? '')
  const pickNode = useWorkspace((s) => s.pickNode)
  const dist = pickedDistance(picked)
  const fmt = (v: number) => (Math.abs(v) >= 1e4 || (v !== 0 && Math.abs(v) < 1e-3) ? v.toExponential(4) : v.toFixed(4))
  return (
    <div aria-label="Picked nodes" className={clsx('absolute left-3 glass rounded-lg border border-line-2 p-2.5 w-[300px] shadow-lg text-[11.5px]', legend ? 'bottom-[100px]' : 'bottom-3')}>
      <div className="flex items-center justify-between mb-1">
        <span className="text-fg-2 font-medium flex items-center gap-1.5"><Crosshair size={12} className="text-accent" /> Nodes</span>
        {picked.length > 0 && <button className="icon-btn" aria-label="Clear picked nodes" onClick={() => pickNode(null)}><X size={12} /></button>}
      </div>
      {picked.length === 0 && <div className="text-fg-4">Click the mesh to pick the nearest node. Shift-click adds more.</div>}
      <div className="max-h-48 overflow-y-auto">
        {picked.map((n) => (
          <div key={n.id} data-node-id={n.id} className="flex items-baseline gap-2 py-0.5 mono">
            <span className="text-accent w-16 shrink-0">{n.id}</span>
            <span className="text-fg-3 truncate">{n.xyz.map(fmt).join(', ')}</span>
          </div>
        ))}
      </div>
      {dist !== null && <div className="mt-1 pt-1 border-t border-line-1 text-fg-2 mono">distance {fmt(dist)} {units}</div>}
      {picked.length > 0 && <div className="text-[10.5px] text-fg-4 mt-1">Node ids match the exported .inp deck{units ? `; coordinates in ${units}` : ''}.</div>}
    </div>
  )
}

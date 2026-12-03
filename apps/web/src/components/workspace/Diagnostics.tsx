import { AlertOctagon, ChevronDown, Crosshair, RotateCcw } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { Algorithm3D, EntityRef, Job, JobDiagnostics } from '../../lib/types'
import { isBusy, regenerateAfterNextGeometry, useWorkspace, type SelectionMode } from '../../store/workspace'

const DIM_NAME = ['Point', 'Curve', 'Surface', 'Volume']
const MODE: Record<number, SelectionMode> = { 0: 'vertex', 1: 'edge', 2: 'face', 3: 'body' }
const ALGO_LABEL: Record<Algorithm3D, string> = { delaunay: 'Delaunay', hxt: 'HXT', frontal: 'Frontal' }

export function jobDiagnostics(job: Job | null | undefined): JobDiagnostics | null {
  const d = (job?.result as { diagnostics?: JobDiagnostics } | null)?.diagnostics
  return job?.status === 'failed' && d ? d : null
}

/** Bounding box around the failing entities (and the intersection point gmsh reported), for "Locate". */
function boundsOf(d: JobDiagnostics): number[] | null {
  const topo = useWorkspace.getState().topology
  const boxes: number[][] = []
  for (const e of d.entities) {
    const bb = e.dim === 3 ? topo?.bodies.find((b) => b.tag === e.tag)?.bbox
      : e.dim === 2 ? topo?.faces.find((f) => f.tag === e.tag)?.bbox
        : e.dim === 1 ? topo?.edges.find((x) => x.tag === e.tag)?.bbox
          : (() => { const v = topo?.vertices.find((x) => x.tag === e.tag)?.xyz; return v ? [...v, ...v] : undefined })()
    if (bb) boxes.push(bb)
  }
  if (d.point) {
    const r = (topo?.diagonal ?? 1) * 0.03
    boxes.push([d.point[0] - r, d.point[1] - r, d.point[2] - r, d.point[0] + r, d.point[1] + r, d.point[2] + r])
  }
  if (!boxes.length) return null
  return [0, 1, 2].map((k) => Math.min(...boxes.map((b) => b[k]))).concat([3, 4, 5].map((k) => Math.max(...boxes.map((b) => b[k]))))
}

export function locate(d: JobDiagnostics) {
  const s = useWorkspace.getState()
  const known = (e: EntityRef) => {
    const t = s.topology
    if (!t) return false
    return e.dim === 3 ? t.bodies.some((b) => b.tag === e.tag) : e.dim === 2 ? t.faces.some((f) => f.tag === e.tag) : e.dim === 1 ? t.edges.some((x) => x.tag === e.tag) : t.vertices.some((v) => v.tag === e.tag)
  }
  const ents = d.entities.filter(known)
  // show the geometry, select the failing entities in the mode of the first one, and frame them
  if (s.display.mode !== 'geometry') s.setDisplay({ mode: 'geometry' })
  if (ents.length) {
    s.setSelectionMode(MODE[ents[0].dim])
    s.setSelected(ents.filter((e) => e.dim === ents[0].dim))
  }
  const bb = boundsOf({ ...d, entities: ents })
  if (bb) s.focus(bb)
}

type Retry = { key: string; label: string; detail: string; disabled?: boolean; run: () => Promise<void> | void }

function retries(d: JobDiagnostics): Retry[] {
  const s = useWorkspace.getState()
  const gs = s.settings.global_settings
  const h = s.settings.healing
  const faces = d.entities.filter((e) => e.dim === 2)
  const algos: Retry[] = (['delaunay', 'hxt', 'frontal'] as const).filter((a) => a !== gs.algorithm_3d).map((a) => ({
    key: `algo-${a}`, label: `Retry with ${ALGO_LABEL[a]}`, detail: `Switch the 3D algorithm from ${ALGO_LABEL[gs.algorithm_3d]} to ${ALGO_LABEL[a]}`,
    disabled: gs.element_type !== 'tetrahedral',
    run: async () => { s.updateGlobal({ algorithm_3d: a }); await useWorkspace.getState().generateMesh() },
  }))
  const size = s.estimate?.hmax ?? s.topology?.suggested.max_size ?? null
  const coarsen: Retry = {
    key: 'coarsen', label: 'Coarsen the failing faces', disabled: !faces.length || !size,
    detail: faces.length ? `Add a face sizing control at ${size ? Number(size.toPrecision(3)) : '?'} on ${faces.length} face${faces.length > 1 ? 's' : ''}` : 'No failing faces were named',
    run: async () => {
      s.setSelectionMode('face')
      s.setSelected(faces)
      const id = s.addSizing('face')
      s.updateSizing(id, { name: 'Coarsen failing faces', element_size: Number(size!.toPrecision(3)), growth_rate: 1.2 })
      await useWorkspace.getState().generateMesh()
    },
  }
  const frac = Math.min(0.1, h.small_feature_fraction * 2.5)
  const defeature: Retry = {
    key: 'defeature', label: 'Raise the defeature threshold', disabled: frac <= h.small_feature_fraction,
    detail: `Small-feature threshold ${(h.small_feature_fraction * 100).toFixed(2)}% → ${(frac * 100).toFixed(2)}% of the diagonal; rebuilds the geometry, then meshes`,
    run: async () => {
      const next = { ...h, small_feature_fraction: frac }
      regenerateAfterNextGeometry()
      await s.reprocess(next)
    },
  }
  const allOn = h.enabled && h.fix_degenerated && h.fix_small_edges && h.fix_small_faces && h.sew_faces && h.make_solids
  const tol = allOn ? Math.min(1e-3, h.tolerance * 10) : h.tolerance
  const heal: Retry = {
    key: 'heal', label: allOn ? 'Retry with stronger healing' : 'Retry with geometry healing',
    detail: allOn ? `Healing tolerance ${h.tolerance} → ${Number(tol.toPrecision(2))}; rebuilds the geometry, then meshes` : 'Turn on every healing step (fix, sew faces, make solids); rebuilds the geometry, then meshes',
    disabled: allOn && tol <= h.tolerance,
    run: async () => {
      const next = { ...h, enabled: true, fix_degenerated: true, fix_small_edges: true, fix_small_faces: true, sew_faces: true, make_solids: true, tolerance: tol }
      regenerateAfterNextGeometry()
      await s.reprocess(next)
    },
  }
  // the most likely fix first
  const order: Record<JobDiagnostics['category'], string[]> = {
    intersection: ['algo', 'coarsen', 'defeature', 'heal'],
    boundary_recovery: ['algo', 'coarsen', 'heal', 'defeature'],
    empty_volume: ['heal', 'defeature', 'algo', 'coarsen'],
    slivers: ['algo', 'coarsen', 'defeature', 'heal'],
    surface: ['coarsen', 'defeature', 'heal', 'algo'],
    curve: ['defeature', 'heal', 'coarsen', 'algo'],
    volume: ['algo', 'heal', 'coarsen', 'defeature'],
    other: ['algo', 'heal', 'defeature', 'coarsen'],
  }
  const groups: Record<string, Retry[]> = { algo: algos, coarsen: [coarsen], defeature: [defeature], heal: [heal] }
  return order[d.category].flatMap((k) => groups[k])
}

/** Above the raw log of a failed mesh job: what went wrong in plain words, where, and what to try. */
export function DiagnosticsCard({ job }: { job: Job }) {
  const d = jobDiagnostics(job)
  const busy = useWorkspace(isBusy)
  const hasTopology = useWorkspace((s) => !!s.topology)
  const [menu, setMenu] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!menu) return
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setMenu(false) }
    window.addEventListener('mousedown', close)
    return () => window.removeEventListener('mousedown', close)
  }, [menu])
  if (!d) return null
  const where = d.entities.slice(0, 8).map((e) => `${DIM_NAME[e.dim]} ${e.tag}`)
  return (
    <div className="mx-3 mt-2 p-2.5 rounded-md border border-danger/30 bg-danger-soft flex flex-col gap-2 text-[12px] shrink-0 max-h-[75%] overflow-y-auto" data-testid="diagnostics-card" ref={ref}>
      <div className="flex gap-2.5">
        <AlertOctagon size={15} className="text-danger shrink-0 mt-0.5" />
        <div className="flex-1 min-w-0 flex flex-col gap-1">
          <div className="font-medium text-fg-1">{d.message}</div>
          <div className="text-fg-3">{d.hint}</div>
          {where.length > 0 && <div className="flex flex-wrap gap-1">{where.map((w) => <span key={w} className="chip mono">{w}</span>)}{d.entities.length > 8 && <span className="chip">+{d.entities.length - 8}</span>}</div>}
        </div>
        <div className="flex flex-col gap-1.5 shrink-0 items-end">
          <button className="btn-secondary btn-sm" disabled={!hasTopology || (!d.entities.length && !d.point)} onClick={() => locate(d)} title="Select and frame the failing entities"><Crosshair size={11} /> Locate</button>
          <button className="btn-primary btn-sm" disabled={busy} onClick={() => setMenu(!menu)} aria-haspopup="menu" aria-expanded={menu}><RotateCcw size={11} /> Retry <ChevronDown size={11} className={menu ? 'rotate-180' : ''} /></button>
        </div>
      </div>
      {menu && (
        <div role="menu" className="grid grid-cols-2 gap-1 pl-6">
          {retries(d).map((r) => (
            <button key={r.key} role="menuitem" disabled={r.disabled} className="text-left px-2 py-1.5 rounded border border-line-1 bg-bg-1 hover:bg-bg-3 disabled:opacity-40 disabled:hover:bg-bg-1"
              onClick={() => { setMenu(false); void r.run() }} onKeyDown={(e) => { if (e.key === 'Escape') setMenu(false) }}>
              <div className="text-[12px] text-fg-1">{r.label}</div>
              <div className="text-[10.5px] text-fg-4">{r.detail}</div>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

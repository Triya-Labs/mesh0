import { useThree } from '@react-three/fiber'
import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import { boxSelect, isCrossing, type Rect } from '../../lib/boxSelect'
import { useWorkspace } from '../../store/workspace'
import { useClipPlane } from './CadModel'
import { view } from './viewBridge'

/** Inside the canvas: keeps `view` up to date. */
export function ViewBridge() {
  const camera = useThree((s) => s.camera)
  const size = useThree((s) => s.size)
  const controls = useThree((s) => s.controls) as unknown as { enabled: boolean } | null
  const clip = useClipPlane()
  useEffect(() => {
    view.camera = camera
    view.size = { width: size.width, height: size.height }
    view.controls = controls
    view.clip = clip
  }, [camera, size, controls, clip])
  return null
}

/** Box selection over the viewport. Shift+drag (or a plain drag in box mode) draws the box: left to right selects
 * what is entirely inside (window), right to left selects anything it touches (crossing). Shift adds to the
 * selection; a plain drag in box mode replaces it. The camera controls are paused while the box is drawn. */
export function useBoxSelect() {
  const [rect, setRect] = useState<Rect | null>(null)
  const start = useRef<{ x: number; y: number; additive: boolean; host: HTMLElement } | null>(null)
  const restore = useRef<boolean | null>(null)

  useEffect(() => {
    const move = (e: PointerEvent) => {
      const s = start.current
      if (!s) return
      const box = s.host.getBoundingClientRect()
      const x = e.clientX - box.left, y = e.clientY - box.top
      if (Math.hypot(x - s.x, y - s.y) < 4) return
      setRect({ x0: s.x, y0: s.y, x1: x, y1: y })
    }
    const up = (e: PointerEvent) => {
      const s = start.current
      if (!s) return
      start.current = null
      if (view.controls && restore.current !== null) view.controls.enabled = restore.current
      restore.current = null
      const box = s.host.getBoundingClientRect()
      const x = e.clientX - box.left, y = e.clientY - box.top
      setRect(null)
      if (Math.hypot(x - s.x, y - s.y) < 4) return // a click: the canvas handles it
      run({ x0: s.x, y0: s.y, x1: x, y1: y }, s.additive)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    return () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  }, [])

  const onPointerDownCapture = (e: React.PointerEvent<HTMLElement>) => {
    if (e.button !== 0) return
    const ws = useWorkspace.getState()
    if (!ws.topology || !ws.tessellation || !(e.shiftKey || ws.boxMode)) return
    if (ws.display.mode === 'mesh' && !ws.display.transparent) return
    if (ws.selectionMode === 'node') return // node mode picks single mesh nodes
    if ((e.target as HTMLElement).tagName !== 'CANVAS') return
    const box = e.currentTarget.getBoundingClientRect()
    start.current = { x: e.clientX - box.left, y: e.clientY - box.top, additive: e.shiftKey || e.ctrlKey || e.metaKey, host: e.currentTarget }
    // pause orbiting before the canvas sees the press; the canvas still gets it, so a click without a drag selects
    if (view.controls) { restore.current = view.controls.enabled; view.controls.enabled = false }
  }
  return { rect, onPointerDownCapture }
}

function run(r: Rect, additive: boolean) {
  const ws = useWorkspace.getState()
  const cam = view.camera
  if (!ws.topology || !ws.tessellation || !cam || ws.selectionMode === 'node') return
  cam.updateMatrixWorld()
  const v = new THREE.Vector3()
  const { width, height } = view.size
  const project = (x: number, y: number, z: number): [number, number] | null => {
    v.set(x, y, z).project(cam)
    if (v.z > 1 || v.z < -1) return null
    return [((v.x + 1) / 2) * width, ((1 - v.y) / 2) * height]
  }
  const c = view.clip
  const clipped = c ? (x: number, y: number, z: number) => x * c.x + y * c.y + z * c.z + c.w > 0 : undefined
  const list = boxSelect({
    topology: ws.topology, tessellation: ws.tessellation, mode: ws.selectionMode, rect: r, crossing: isCrossing(r.x0, r.x1),
    project, clipped, hiddenBodies: ws.display.hiddenBodies,
  })
  ws.selectMany(list, additive)
}

export function BoxOverlay({ rect }: { rect: Rect }) {
  const crossing = isCrossing(rect.x0, rect.x1)
  const style = { left: Math.min(rect.x0, rect.x1), top: Math.min(rect.y0, rect.y1), width: Math.abs(rect.x1 - rect.x0), height: Math.abs(rect.y1 - rect.y0) }
  return (
    <div aria-hidden className={crossing ? 'absolute pointer-events-none border border-dashed border-success bg-success/10' : 'absolute pointer-events-none border border-accent bg-accent/10'} style={style}>
      <span className="absolute -top-5 left-0 text-[10.5px] text-fg-3 whitespace-nowrap">{crossing ? 'Crossing: touches' : 'Window: entirely inside'}</span>
    </div>
  )
}

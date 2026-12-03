import { CameraControls, GizmoHelper, GizmoViewport, Grid } from '@react-three/drei'
import { Canvas, useThree } from '@react-three/fiber'
import { Component, useEffect, useRef, useState, type ReactNode } from 'react'
import * as THREE from 'three'
import { useWorkspace } from '../../store/workspace'
import { CadModel } from './CadModel'
import { MeshSkin } from './MeshSkin'
import { ClipPlaneGizmo, RegionGizmos, WorstElements } from './Overlays'
import { SelectionMenu } from './SelectionMenu'
import { BoxOverlay, useBoxSelect, ViewBridge } from './BoxSelect'

function CameraRig() {
  const controls = useRef<CameraControls>(null)
  const camera = useThree((s) => s.camera)
  const focusRequest = useWorkspace((s) => s.focusRequest)
  const bbox = useWorkspace((s) => s.topology?.bbox ?? null)
  const didInitial = useRef(false)
  useEffect(() => {
    camera.up.set(0, 0, 1)
    controls.current?.updateCameraUp()
  }, [camera])
  useEffect(() => {
    const c = controls.current
    if (!c) return
    const bb = focusRequest.bbox ?? bbox
    if (!bb) return
    const box = new THREE.Box3(new THREE.Vector3(bb[0], bb[1], bb[2]), new THREE.Vector3(bb[3], bb[4], bb[5]))
    const size = box.getSize(new THREE.Vector3()).length() || 1
    const cam = camera as THREE.PerspectiveCamera
    cam.near = size / 1000
    cam.far = size * 50
    cam.updateProjectionMatrix()
    const first = !didInitial.current
    if (first) {
      // three-quarter view from the front-right, above (CAD convention with Z up)
      const center = box.getCenter(new THREE.Vector3())
      const d = new THREE.Vector3(1, -1.15, 0.75).normalize().multiplyScalar(size * 2.2)
      c.setLookAt(center.x + d.x, center.y + d.y, center.z + d.z, center.x, center.y, center.z, false)
      didInitial.current = true
    }
    // fitToBox would snap to the nearest axis-aligned view; fitToSphere keeps the current orientation
    const sphere = box.getBoundingSphere(new THREE.Sphere())
    sphere.radius *= 1.08
    void c.fitToSphere(sphere, !first)
  }, [focusRequest, bbox, camera])
  return <CameraControls ref={controls} makeDefault smoothTime={0.18} draggingSmoothTime={0.08} dollyToCursor infinityDolly={false} minDistance={0.001} />
}

function Floor() {
  const bbox = useWorkspace((s) => s.meshBuffers?.meta.bbox ?? s.topology?.bbox ?? null)
  const show = useWorkspace((s) => s.display.showGrid)
  if (!show || !bbox) return null
  const diag = Math.hypot(bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2])
  const cell = niceStep(diag / 12)
  const cx = (bbox[0] + bbox[3]) / 2, cy = (bbox[1] + bbox[4]) / 2
  return (
    <Grid position={[cx, cy, bbox[2] - diag * 0.02]} rotation={[Math.PI / 2, 0, 0]} args={[diag * 4, diag * 4]} cellSize={cell} sectionSize={cell * 5}
      cellThickness={0.6} sectionThickness={1} cellColor="#1c2632" sectionColor="#27374a" fadeDistance={diag * 3} fadeStrength={1.5} infiniteGrid={false} />
  )
}

function niceStep(v: number) {
  const p = Math.pow(10, Math.floor(Math.log10(v)))
  const f = v / p
  return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * p
}

function Scene() {
  const tessellation = useWorkspace((s) => s.tessellation)
  const topology = useWorkspace((s) => s.topology)
  const meshBuffers = useWorkspace((s) => s.meshBuffers)
  const clearSelection = useWorkspace((s) => s.clearSelection)
  return (
    <>
      <CameraRig />
      <ViewBridge />
      <Floor />
      {tessellation && topology && <CadModel tessellation={tessellation} topology={topology} />}
      {meshBuffers && <MeshSkin mesh={meshBuffers} />}
      <RegionGizmos />
      <WorstElements />
      <ClipPlaneGizmo />
      <GizmoHelper alignment="bottom-right" margin={[64, 64]}>
        <GizmoViewport axisColors={['#f87171', '#4ade80', '#60a5fa']} labelColor="#e5e7eb" hideNegativeAxes />
      </GizmoHelper>
      {/* click on empty space clears the selection */}
      <mesh visible={false} onClick={(e) => { if (e.delta < 4) clearSelection() }} frustumCulled={false}>
        <sphereGeometry args={[1e6, 4, 4]} />
        <meshBasicMaterial side={THREE.BackSide} />
      </mesh>
    </>
  )
}

class ViewportBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }
  static getDerivedStateFromError(error: Error) { return { error } }
  render() {
    if (this.state.error) {
      return (
        <div className="absolute inset-0 flex items-center justify-center p-8">
          <div className="card p-5 max-w-md text-[12.5px]">
            <div className="font-semibold text-danger mb-1">The 3D viewport crashed</div>
            <div className="text-fg-3 mono break-words">{this.state.error.message}</div>
            <button className="btn-secondary btn-sm mt-3" onClick={() => this.setState({ error: null })}>Retry</button>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}

/** Right-click menu over the viewport: expand, invert, select other, clear. A right-drag pans the camera, so the menu
 * opens only when the pointer did not move between press and release. */
function useSelectionMenu() {
  const [at, setAt] = useState<{ x: number; y: number } | null>(null)
  const down = useRef<{ x: number; y: number } | null>(null)
  const handlers = {
    onPointerDownCapture: (e: React.PointerEvent) => { if (e.button === 2) down.current = { x: e.clientX, y: e.clientY } },
    onContextMenu: (e: React.MouseEvent) => {
      e.preventDefault()
      const d = down.current
      if (d && Math.hypot(e.clientX - d.x, e.clientY - d.y) > 4) return
      const box = (e.currentTarget as HTMLElement).getBoundingClientRect()
      setAt({ x: e.clientX - box.left, y: e.clientY - box.top })
    },
  }
  return { at, close: () => setAt(null), handlers }
}

export function Viewport() {
  const menu = useSelectionMenu()
  const box = useBoxSelect()
  return (
    <div className="absolute inset-0 viewport-bg" {...menu.handlers} onPointerDownCapture={(e) => { menu.handlers.onPointerDownCapture(e); box.onPointerDownCapture(e) }}>
      <ViewportBoundary>
      <Canvas dpr={[1, 2]} gl={{ antialias: true, alpha: true, powerPreference: 'high-performance', logarithmicDepthBuffer: false }} camera={{ fov: 35, near: 0.1, far: 10000, position: [120, -140, 100], up: [0, 0, 1] }}
        onCreated={({ gl }) => { gl.setClearColor(0x000000, 0); gl.toneMapping = THREE.NoToneMapping }} frameloop="always">
        <Scene />
      </Canvas>
      </ViewportBoundary>
      {box.rect && <BoxOverlay rect={box.rect} />}
      {menu.at && <SelectionMenu at={menu.at} onClose={menu.close} />}
    </div>
  )
}

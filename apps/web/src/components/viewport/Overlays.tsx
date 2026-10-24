import { useMemo } from 'react'
import * as THREE from 'three'
import { useWorkspace } from '../../store/workspace'

/** Refinement regions drawn as translucent volumes; the active one glows. */
export function RegionGizmos() {
  const regions = useWorkspace((s) => s.settings.refinement_regions)
  const inspector = useWorkspace((s) => s.inspector)
  const activeId = inspector.kind === 'region' ? inspector.id : null
  return (
    <group>
      {regions.filter((r) => r.enabled).map((r) => {
        const active = r.id === activeId
        const color = active ? '#22d3ee' : '#a78bfa'
        return (
          <group key={r.id} position={[r.center[0], r.center[1], r.center[2]]}>
            <mesh>
              {r.shape === 'sphere' ? <sphereGeometry args={[r.radius, 32, 24]} /> : <boxGeometry args={[r.size[0], r.size[1], r.size[2]]} />}
              <meshBasicMaterial color={color} transparent opacity={active ? 0.16 : 0.08} depthWrite={false} side={THREE.DoubleSide} />
            </mesh>
            <mesh>
              {r.shape === 'sphere' ? <sphereGeometry args={[r.radius, 24, 16]} /> : <boxGeometry args={[r.size[0], r.size[1], r.size[2]]} />}
              <meshBasicMaterial color={color} wireframe transparent opacity={active ? 0.45 : 0.2} depthWrite={false} />
            </mesh>
          </group>
        )
      })}
    </group>
  )
}

/** Worst elements as small diamonds; useful to locate quality problems. */
export function WorstElements() {
  const mesh = useWorkspace((s) => s.meshes.find((m) => m.id === s.activeMeshId))
  const show = useWorkspace((s) => s.display.showWorst && s.display.mode === 'mesh')
  const diag = useWorkspace((s) => s.topology?.diagonal ?? 100)
  const geometry = useMemo(() => new THREE.OctahedronGeometry(diag * 0.006, 0), [diag])
  if (!show || !mesh) return null
  return (
    <group>
      {mesh.worst_elements.slice(0, 25).map((w, i) => (
        <mesh key={w.index} geometry={geometry} position={[w.centroid[0], w.centroid[1], w.centroid[2]]} renderOrder={10}>
          <meshBasicMaterial color={i < 5 ? '#f87171' : '#fbbf24'} depthTest={false} transparent opacity={0.95} />
        </mesh>
      ))}
    </group>
  )
}

/** Section plane outline so the user sees where the cut is. */
export function ClipPlaneGizmo() {
  const clip = useWorkspace((s) => s.display.clip)
  const bbox = useWorkspace((s) => s.meshBuffers?.meta.bbox ?? s.topology?.bbox ?? null)
  if (!clip.enabled || !bbox) return null
  const i = { x: 0, y: 1, z: 2 }[clip.axis]
  const pos = bbox[i] + (bbox[i + 3] - bbox[i]) * clip.offset
  const c = [(bbox[0] + bbox[3]) / 2, (bbox[1] + bbox[4]) / 2, (bbox[2] + bbox[5]) / 2]
  const size = [bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2]].map((v) => v * 1.15)
  c[i] = pos
  const rot: [number, number, number] = clip.axis === 'x' ? [0, Math.PI / 2, 0] : clip.axis === 'y' ? [Math.PI / 2, 0, 0] : [0, 0, 0]
  const w = clip.axis === 'x' ? size[2] : size[0]
  const h = clip.axis === 'y' ? size[2] : size[1]
  return (
    <mesh position={[c[0], c[1], c[2]]} rotation={rot} renderOrder={5}>
      <planeGeometry args={[w, h]} />
      <meshBasicMaterial color="#22d3ee" transparent opacity={0.06} side={THREE.DoubleSide} depthWrite={false} />
      <lineSegments>
        <edgesGeometry args={[new THREE.PlaneGeometry(w, h)]} />
        <lineBasicMaterial color="#22d3ee" transparent opacity={0.6} />
      </lineSegments>
    </mesh>
  )
}

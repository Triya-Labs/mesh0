import { useMemo } from 'react'
import * as THREE from 'three'
import { sectionPlane } from '../../lib/plane'
import { repairBoxes } from '../../lib/repair'
import { blockColor, partitionOf } from '../../lib/sweep'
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

/** The places where the repair stage rewrote elements (server, PR-C2): one box per repaired patch, filled lightly and
 * outlined, drawn over the mesh. A strip repaired along its length is a long thin box. */
export function RepairRegions() {
  const mesh = useWorkspace((s) => s.meshes.find((m) => m.id === s.activeMeshId))
  const show = useWorkspace((s) => !!s.display.showRepair && s.display.mode === 'mesh')
  const diag = useWorkspace((s) => s.topology?.diagonal ?? 100)
  const boxes = useMemo(() => repairBoxes(show ? mesh?.repair : null, diag * 0.004), [show, mesh, diag])
  if (!boxes.length) return null
  return (
    <group renderOrder={11}>
      {boxes.map(([x0, y0, z0, x1, y1, z1], i) => {
        const box = new THREE.BoxGeometry(x1 - x0, y1 - y0, z1 - z0)
        return (
          <group key={i} position={[(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2]}>
            <mesh geometry={box} renderOrder={11}>
              <meshBasicMaterial color="#22d3ee" transparent opacity={0.18} depthWrite={false} depthTest={false} side={THREE.DoubleSide} />
            </mesh>
            <lineSegments renderOrder={12}>
              <edgesGeometry args={[box]} />
              <lineBasicMaterial color="#22d3ee" transparent opacity={0.95} depthTest={false} />
            </lineSegments>
          </group>
        )
      })}
    </group>
  )
}

/** Section plane outline so the user sees where the cut is. */
export function ClipPlaneGizmo() {
  const clip = useWorkspace((s) => s.display.clip)
  const bbox = useWorkspace((s) => s.meshBuffers?.meta.bbox ?? s.topology?.bbox ?? null)
  if (!clip.enabled || !bbox) return null
  const { point: c, normal: n } = sectionPlane(clip, bbox)
  // the plane through the point, turned from +z onto the normal, large enough to cover the model
  const diag = Math.hypot(bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2]) * 1.15
  const q = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), new THREE.Vector3(n[0], n[1], n[2]))
  const size = [bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2]].map((v) => v * 1.15)
  const axisAligned = clip.axis !== 'custom'
  const w = axisAligned ? (clip.axis === 'x' ? size[2] : size[0]) : diag
  const h = axisAligned ? (clip.axis === 'y' ? size[2] : size[1]) : diag
  const rot: [number, number, number] = clip.axis === 'x' ? [0, Math.PI / 2, 0] : clip.axis === 'y' ? [Math.PI / 2, 0, 0] : [0, 0, 0]
  return (
    <mesh position={[c[0], c[1], c[2]]} {...(axisAligned ? { rotation: rot } : { quaternion: q })} renderOrder={5}>
      <planeGeometry args={[w, h]} />
      <meshBasicMaterial color="#22d3ee" transparent opacity={0.06} side={THREE.DoubleSide} depthWrite={false} />
      <lineSegments>
        <edgesGeometry args={[new THREE.PlaneGeometry(w, h)]} />
        <lineBasicMaterial color="#22d3ee" transparent opacity={0.6} />
      </lineSegments>
    </mesh>
  )
}

/** The cuts of a body into sweepable blocks (server, PR-B4), before any mesh: every cut face filled and outlined, and
 * the box of every block in its own colour. Drawn for the body whose panel asks for it (display.blockPreview). */
export function BlockPreview() {
  const tag = useWorkspace((s) => s.display.blockPreview ?? null)
  const body = useWorkspace((s) => (tag == null ? null : s.topology?.bodies.find((b) => b.tag === tag) ?? null))
  const part = partitionOf(body)
  const faces = useMemo(() => (part?.interfaces ?? []).map((f) => {
    const pts = f.loop.map((p) => new THREE.Vector3(p[0], p[1], p[2]))
    if (pts.length < 3) return null
    // the outline is a plane polygon: triangulate it in its own plane
    const n = new THREE.Vector3()
    for (let i = 0; i < pts.length; i++) n.add(new THREE.Vector3().crossVectors(pts[i], pts[(i + 1) % pts.length]))
    n.normalize()
    const u = new THREE.Vector3().subVectors(pts[1], pts[0]).normalize()
    const v = new THREE.Vector3().crossVectors(n, u)
    const flat = pts.map((p) => new THREE.Vector2(p.clone().sub(pts[0]).dot(u), p.clone().sub(pts[0]).dot(v)))
    const fill = new THREE.BufferGeometry().setFromPoints(pts)
    fill.setIndex(THREE.ShapeUtils.triangulateShape(flat, []).flat())
    const line = new THREE.BufferGeometry().setFromPoints([...pts, pts[0]])
    return { fill, line }
  }).filter((x): x is { fill: THREE.BufferGeometry; line: THREE.BufferGeometry } => x !== null), [part])
  if (!part) return null
  return (
    <group renderOrder={8}>
      {faces.map((f, i) => (
        <group key={`cut${i}`}>
          <mesh geometry={f.fill} renderOrder={8}>
            <meshBasicMaterial color="#fb923c" transparent opacity={0.85} side={THREE.DoubleSide} depthWrite={false} depthTest={false} />
          </mesh>
          <primitive object={new THREE.Line(f.line, new THREE.LineBasicMaterial({ color: '#ffffff', depthTest: false, transparent: true, opacity: 0.95 }))} renderOrder={9} />
        </group>
      ))}
      {part.blocks.map((b, i) => {
        const [x0, y0, z0, x1, y1, z1] = b.bbox
        const box = new THREE.BoxGeometry(x1 - x0, y1 - y0, z1 - z0)
        return (
          <lineSegments key={`blk${i}`} position={[(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2]} renderOrder={9}>
            <edgesGeometry args={[box]} />
            <lineBasicMaterial color={blockColor(i)} transparent opacity={0.95} depthTest={false} />
          </lineSegments>
        )
      })}
    </group>
  )
}

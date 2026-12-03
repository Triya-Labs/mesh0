import { useFrame, useThree, type ThreeEvent } from '@react-three/fiber'
import { useEffect, useMemo, useRef } from 'react'
import * as THREE from 'three'
import { acceleratedRaycast, computeBoundsTree, disposeBoundsTree } from 'three-mesh-bvh'
import type { Tessellation } from '../../lib/m0b'
import type { EntityRef, GeometryTopology } from '../../lib/types'
import { sectionPlane } from '../../lib/plane'
import { controlEntities, useWorkspace } from '../../store/workspace'
import { CAD_FRAG, CAD_VERT, EDGE_FRAG, EDGE_VERT } from './shaders'
import { StateTexture, StyleTexture } from './stateTexture'

// three-mesh-bvh ships prototype augmentations whose signatures lag behind its exports; cast once here.
THREE.BufferGeometry.prototype.computeBoundsTree = computeBoundsTree as unknown as typeof THREE.BufferGeometry.prototype.computeBoundsTree
THREE.BufferGeometry.prototype.disposeBoundsTree = disposeBoundsTree as unknown as typeof THREE.BufferGeometry.prototype.disposeBoundsTree
THREE.Mesh.prototype.raycast = acceleratedRaycast as unknown as typeof THREE.Mesh.prototype.raycast

export const COLORS = {
  body: new THREE.Color('#9fb0c3'),
  hover: new THREE.Color('#f5b041'),
  select: new THREE.Color('#2dd4bf'),
  tint: new THREE.Color('#818cf8'),
  edge: new THREE.Color('#1b2430'),
  wire: new THREE.Color('#9fb0c3'),
  edgeHover: new THREE.Color('#fbbf24'),
  edgeSelect: new THREE.Color('#5eead4'),
  edgeTint: new THREE.Color('#a5b4fc'),
  meshSkin: new THREE.Color('#b9c6d6'),
  meshEdge: new THREE.Color('#2a3645'),
}

const noRaycast = () => null
const meshRaycast = THREE.Mesh.prototype.raycast
const lineRaycast = THREE.LineSegments.prototype.raycast
const pointsRaycast = THREE.Points.prototype.raycast

function facesOfBodies(topology: GeometryTopology, tags: Iterable<number>): number[] {
  const out: number[] = []
  const set = new Set(tags)
  for (const b of topology.bodies) if (set.has(b.tag)) out.push(...b.face_tags)
  return out
}

/** CAD faces + feature edges + vertices with GPU-side highlight states and BVH picking. */
export function CadModel({ tessellation, topology }: { tessellation: Tessellation; topology: GeometryTopology }) {
  const meshRef = useRef<THREE.Mesh>(null)
  const { gl } = useThree()
  const selectionMode = useWorkspace((s) => s.selectionMode)
  const selected = useWorkspace((s) => s.selected)
  const hovered = useWorkspace((s) => s.hovered)
  const tinted = useWorkspace(controlEntities)
  const display = useWorkspace((s) => s.display)
  const hover = useWorkspace((s) => s.hover)
  const select = useWorkspace((s) => s.select)
  const setPickStack = useWorkspace((s) => s.setPickStack)
  const focusEntities = useWorkspace((s) => s.focusEntities)
  const clipPlane = useClipPlane()

  const { geometry, edgeGeometry, pointGeometry, faceState, faceStyle, edgeState, vertState, maxFace } = useMemo(() => {
    const b = tessellation.buffers
    const geometry = new THREE.BufferGeometry()
    geometry.setAttribute('position', new THREE.BufferAttribute(b.positions as Float32Array, 3))
    geometry.setAttribute('normal', new THREE.BufferAttribute(b.normals as Float32Array, 3))
    geometry.setAttribute('faceId', new THREE.BufferAttribute(Float32Array.from(b.faceId as Uint32Array), 1))
    geometry.setIndex(new THREE.BufferAttribute(b.indices as Uint32Array, 1))
    geometry.computeBoundingSphere()
    geometry.computeBoundsTree()
    const edgeGeometry = new THREE.BufferGeometry()
    edgeGeometry.setAttribute('position', new THREE.BufferAttribute(b.edgePositions as Float32Array, 3))
    edgeGeometry.setAttribute('edgeId', new THREE.BufferAttribute(Float32Array.from(b.edgeId as Uint32Array), 1))
    const pointGeometry = new THREE.BufferGeometry()
    pointGeometry.setAttribute('position', new THREE.BufferAttribute(b.vertexPositions as Float32Array, 3))
    pointGeometry.setAttribute('edgeId', new THREE.BufferAttribute(Float32Array.from(b.vertexTag as Uint32Array), 1))
    const maxFace = Math.max(0, ...tessellation.meta.faces.map((f) => f.tag))
    const maxEdge = Math.max(0, ...tessellation.meta.edges.map((e) => e.tag))
    const maxVert = Math.max(0, ...Array.from(b.vertexTag as Uint32Array))
    return { geometry, edgeGeometry, pointGeometry, faceState: new StateTexture(maxFace), faceStyle: new StyleTexture(maxFace), edgeState: new StateTexture(maxEdge), vertState: new StateTexture(maxVert), maxFace }
  }, [tessellation])

  useEffect(() => () => { geometry.disposeBoundsTree(); geometry.dispose(); edgeGeometry.dispose(); pointGeometry.dispose(); faceState.dispose(); faceStyle.dispose(); edgeState.dispose(); vertState.dispose() }, [geometry, edgeGeometry, pointGeometry, faceState, faceStyle, edgeState, vertState])

  // two passes: opaque faces with depth writes, then see-through faces (body transparency, global transparency) without
  const [faceMaterial, glassMaterial] = useMemo(() => {
    const opaque = new THREE.ShaderMaterial({
      vertexShader: CAD_VERT, fragmentShader: CAD_FRAG, transparent: true, side: THREE.DoubleSide,
      uniforms: {
        stateTex: { value: faceState.texture }, stateW: { value: faceState.width }, baseColor: { value: COLORS.body }, hoverColor: { value: COLORS.hover },
        selectColor: { value: COLORS.select }, tintColor: { value: COLORS.tint }, opacity: { value: 1 }, clipPlane: { value: new THREE.Vector4() }, clipEnabled: { value: 0 },
        styleTex: { value: faceStyle.texture }, drawPass: { value: 1 },
      },
    })
    const glass = opaque.clone()
    glass.uniforms = { ...opaque.uniforms, drawPass: { value: 2 } }
    glass.depthWrite = false
    return [opaque, glass]
  }, [faceState, faceStyle])
  const edgeMaterial = useMemo(() => new THREE.ShaderMaterial({
    vertexShader: EDGE_VERT, fragmentShader: EDGE_FRAG, transparent: true, depthTest: true,
    uniforms: {
      stateTex: { value: edgeState.texture }, stateW: { value: edgeState.width }, baseColor: { value: COLORS.edge }, hoverColor: { value: COLORS.edgeHover },
      selectColor: { value: COLORS.edgeSelect }, tintColor: { value: COLORS.edgeTint }, opacity: { value: 0.9 }, clipPlane: { value: new THREE.Vector4() }, clipEnabled: { value: 0 },
    },
  }), [edgeState])
  const pointMaterial = useMemo(() => new THREE.ShaderMaterial({
    vertexShader: EDGE_VERT.replace('gl_Position = projectionMatrix * mv;', 'gl_Position = projectionMatrix * mv; gl_PointSize = 7.0;'),
    fragmentShader: EDGE_FRAG.replace('void main() {', 'void main() { if (length(gl_PointCoord - 0.5) > 0.5) discard;'), transparent: true,
    uniforms: {
      stateTex: { value: vertState.texture }, stateW: { value: vertState.width }, baseColor: { value: new THREE.Color('#64748b') }, hoverColor: { value: COLORS.edgeHover },
      selectColor: { value: COLORS.edgeSelect }, tintColor: { value: COLORS.edgeTint }, opacity: { value: 0.9 }, clipPlane: { value: new THREE.Vector4() }, clipEnabled: { value: 0 },
    },
  }), [vertState])
  useEffect(() => () => { faceMaterial.dispose(); glassMaterial.dispose(); edgeMaterial.dispose(); pointMaterial.dispose() }, [faceMaterial, glassMaterial, edgeMaterial, pointMaterial])

  // --- highlight states -------------------------------------------------------------------
  useEffect(() => {
    const fs = new Map<number, number>()
    const es = new Map<number, number>()
    const vs = new Map<number, number>()
    const put = (m: Map<number, number>, tag: number, s: number) => {
      const cur = m.get(tag) ?? 0
      if (s === 1 && cur === 2) m.set(tag, 5)
      else if (s === 2 && cur === 1) m.set(tag, 5)
      else if (cur === 0 || s === 2 || (s === 1 && cur !== 2)) m.set(tag, Math.max(cur === 3 ? 0 : cur, s))
    }
    const apply = (e: EntityRef, s: number) => {
      if (e.dim === 3) facesOfBodies(topology, [e.tag]).forEach((f) => put(fs, f, s))
      else if (e.dim === 2) put(fs, e.tag, s)
      else if (e.dim === 1) put(es, e.tag, s)
      else put(vs, e.tag, s)
    }
    tinted.forEach((e) => apply(e, 3))
    selected.forEach((e) => apply(e, 2))
    if (hovered) apply(hovered, 1)
    const hiddenFaces = new Set<number>()
    if (display.hiddenBodies.length) {
      const visibleFaces = new Set(facesOfBodies(topology, topology.bodies.filter((b) => !display.hiddenBodies.includes(b.tag)).map((b) => b.tag)))
      for (const f of facesOfBodies(topology, display.hiddenBodies)) if (!visibleFaces.has(f)) hiddenFaces.add(f)
    }
    const hiddenEdges = new Set<number>()
    if (hiddenFaces.size) for (const e of topology.edges) if (e.face_tags.length && e.face_tags.every((f) => hiddenFaces.has(f))) hiddenEdges.add(e.tag)
    faceState.update(fs, hiddenFaces)
    edgeState.update(es, hiddenEdges)
    vertState.update(vs, new Set())
  }, [selected, hovered, tinted, display.hiddenBodies, topology, faceState, edgeState, vertState])

  useEffect(() => {
    const styles = new Map<number, { rgb: [number, number, number]; opacity: number }>()
    const c = new THREE.Color()
    for (const b of topology.bodies) {
      const st = display.bodyStyles[b.tag]
      if (!st) continue
      c.set(st.color ?? COLORS.body)
      for (const f of b.face_tags) if (!styles.has(f)) styles.set(f, { rgb: [c.r, c.g, c.b], opacity: st.opacity })
    }
    faceStyle.setStyles(styles)
  }, [display.bodyStyles, topology, faceStyle])

  useFrame(() => {
    faceMaterial.uniforms.opacity.value = display.transparent ? 0.35 : 1
    faceMaterial.uniforms.clipEnabled.value = clipPlane ? 1 : 0
    edgeMaterial.uniforms.clipEnabled.value = clipPlane ? 1 : 0
    if (clipPlane) { faceMaterial.uniforms.clipPlane.value.copy(clipPlane); edgeMaterial.uniforms.clipPlane.value.copy(clipPlane) }
    // wireframe: faces stay pickable but draw nothing (no colour, no depth), so every edge shows
    faceMaterial.colorWrite = !display.wireframe
    glassMaterial.colorWrite = !display.wireframe
    edgeMaterial.uniforms.baseColor.value = display.wireframe ? COLORS.wire : COLORS.edge
    faceMaterial.depthWrite = !display.wireframe
  })

  // --- picking ----------------------------------------------------------------------------
  const faceAttr = geometry.getAttribute('faceId') as THREE.BufferAttribute
  const index = geometry.getIndex()!
  const hiddenFaceSet = useMemo(() => {
    const s = new Set<number>()
    if (!display.hiddenBodies.length) return s
    const visible = new Set(facesOfBodies(topology, topology.bodies.filter((b) => !display.hiddenBodies.includes(b.tag)).map((b) => b.tag)))
    for (const f of facesOfBodies(topology, display.hiddenBodies)) if (!visible.has(f)) s.add(f)
    return s
  }, [display.hiddenBodies, topology])
  const faceEvents = selectionMode === 'face' || selectionMode === 'body'
  /** Every pickable entity under the cursor, front to back (hidden faces and clipped-away fragments skipped). */
  const pickAll = (e: ThreeEvent<PointerEvent>): EntityRef[] => {
    const out: EntityRef[] = []
    const seen = new Set<string>()
    const push = (r: EntityRef) => { const k = `${r.dim}:${r.tag}`; if (!seen.has(k)) { seen.add(k); out.push(r) } }
    // R3F keeps only the nearest hit per object, so cast against the faces again for the whole stack
    const hits = faceEvents && meshRef.current ? raycaster.intersectObject(meshRef.current, false) : e.intersections
    for (const hit of hits) {
      if (clipPlane && hit.point.x * clipPlane.x + hit.point.y * clipPlane.y + hit.point.z * clipPlane.z + clipPlane.w > 0) continue
      if (selectionMode === 'edge' || selectionMode === 'vertex') {
        const obj = selectionMode === 'edge' ? lineRef.current : pointRef.current
        const attr = selectionMode === 'edge' ? lineAttr : vertAttr
        if (hit.object === obj && hit.index != null) push({ dim: selectionMode === 'edge' ? 1 : 0, tag: attr.getX(hit.index) })
        continue
      }
      if (hit.object !== meshRef.current || hit.faceIndex == null) continue
      const tag = faceAttr.getX(index.getX(hit.faceIndex * 3))
      if (hiddenFaceSet.has(tag)) continue
      if (selectionMode === 'body') {
        const f = topology.faces.find((x) => x.tag === tag)
        for (const b of f?.body_tags ?? []) if (!display.hiddenBodies.includes(b)) push({ dim: 3, tag: b })
      } else push({ dim: 2, tag })
    }
    return out
  }
  const track = (e: ThreeEvent<PointerEvent>): EntityRef | null => {
    const stack = pickAll(e)
    setPickStack(stack)
    return stack[0] ?? null
  }
  const additive = (e: ThreeEvent<MouseEvent>) => e.nativeEvent.shiftKey || e.nativeEvent.ctrlKey || e.nativeEvent.metaKey
  const onMove = (e: ThreeEvent<PointerEvent>) => { if (!faceEvents) return; e.stopPropagation(); hover(track(e)) }
  const onClick = (e: ThreeEvent<MouseEvent>) => {
    if (!faceEvents) return
    if (e.delta > 4) return // dragged camera
    e.stopPropagation()
    select(track(e as unknown as ThreeEvent<PointerEvent>), additive(e))
  }
  const lineRef = useRef<THREE.LineSegments>(null)
  const pointRef = useRef<THREE.Points>(null)
  const lineAttr = edgeGeometry.getAttribute('edgeId') as THREE.BufferAttribute
  const vertAttr = pointGeometry.getAttribute('edgeId') as THREE.BufferAttribute
  const onLineMove = (e: ThreeEvent<PointerEvent>) => { if (selectionMode !== 'edge' || e.index == null) return; e.stopPropagation(); hover(track(e)) }
  const onLineClick = (e: ThreeEvent<MouseEvent>) => { if (selectionMode !== 'edge' || e.index == null || e.delta > 4) return; e.stopPropagation(); select(track(e as unknown as ThreeEvent<PointerEvent>), additive(e)) }
  const onPointMove = (e: ThreeEvent<PointerEvent>) => { if (selectionMode !== 'vertex' || e.index == null) return; e.stopPropagation(); hover(track(e)) }
  const onPointClick = (e: ThreeEvent<MouseEvent>) => { if (selectionMode !== 'vertex' || e.index == null || e.delta > 4) return; e.stopPropagation(); select(track(e as unknown as ThreeEvent<PointerEvent>), additive(e)) }
  const onOut = () => { hover(null); setPickStack([]) }
  /** double-click frames the entity under the cursor (the two clicks before it have toggled it, so keep it selected) */
  const onDouble = (e: ThreeEvent<MouseEvent>) => {
    const ok = e.eventObject === meshRef.current ? faceEvents : e.eventObject === lineRef.current ? selectionMode === 'edge' : selectionMode === 'vertex'
    if (!ok) return
    e.stopPropagation()
    const ent = track(e as unknown as ThreeEvent<PointerEvent>)
    if (!ent) return
    const cur = useWorkspace.getState().selected
    if (!cur.some((x) => x.dim === ent.dim && x.tag === ent.tag)) useWorkspace.getState().setSelected([...cur, ent])
    focusEntities([ent])
  }

  // raycast thresholds scale with the model
  const raycaster = useThree((s) => s.raycaster)
  useEffect(() => {
    raycaster.params.Line = { threshold: topology.diagonal * 0.004 }
    raycaster.params.Points = { threshold: topology.diagonal * 0.008 }
  }, [raycaster, topology.diagonal])
  useEffect(() => { gl.domElement.style.cursor = hovered ? 'pointer' : 'default' }, [hovered, gl])

  const visible = display.mode === 'geometry' || display.transparent
  // R3F ignores `raycast={undefined}`, so always pass an explicit function
  return (
    <group visible={visible}>
      <mesh ref={meshRef} geometry={geometry} material={faceMaterial} frustumCulled={false}
        onPointerMove={onMove} onPointerOut={() => faceEvents && onOut()} onClick={onClick} onDoubleClick={onDouble}
        raycast={faceEvents && visible ? meshRaycast : noRaycast} renderOrder={0} />
      <mesh geometry={geometry} material={glassMaterial} frustumCulled={false} raycast={noRaycast} renderOrder={2} />
      {(display.showEdges || display.wireframe) && (
        <lineSegments ref={lineRef} geometry={edgeGeometry} material={edgeMaterial} frustumCulled={false} renderOrder={1}
          onPointerMove={onLineMove} onPointerOut={() => selectionMode === 'edge' && onOut()} onClick={onLineClick} onDoubleClick={onDouble}
          raycast={selectionMode === 'edge' && visible ? lineRaycast : noRaycast} />
      )}
      {selectionMode === 'vertex' && (
        <points ref={pointRef} geometry={pointGeometry} material={pointMaterial} frustumCulled={false} renderOrder={3}
          onPointerMove={onPointMove} onPointerOut={onOut} onClick={onPointClick} onDoubleClick={onDouble} raycast={visible ? pointsRaycast : noRaycast} />
      )}
      {maxFace < 0 && null}
    </group>
  )
}

/** World-space clipping plane (nx, ny, nz, d) from the display state, or null. */
export function useClipPlane(): THREE.Vector4 | null {
  const clip = useWorkspace((s) => s.display.clip)
  const bbox = useWorkspace((s) => s.meshBuffers?.meta.bbox ?? s.topology?.bbox ?? null)
  return useMemo(() => {
    if (!clip.enabled || !bbox) return null
    const { point: p, normal: n } = sectionPlane(clip, bbox)
    // keep points with n.p + d <= 0
    const d = -(n[0] * p[0] + n[1] * p[1] + n[2] * p[2])
    return new THREE.Vector4(n[0], n[1], n[2], d)
  }, [clip, bbox])
}

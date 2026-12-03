import { useFrame } from '@react-three/fiber'
import { useEffect, useMemo, useRef, useState } from 'react'
import * as THREE from 'three'
import { makeLUT } from '../../lib/colormap'
import type { MeshBuffers } from '../../lib/m0b'
import { useWorkspace, type DisplayState } from '../../store/workspace'
import { COLORS, useClipPlane } from './CadModel'
import { SKIN_FRAG, SKIN_VERT } from './shaders'
import { inRange, metricFor } from '../../lib/gates'

const INTERIOR_CUT_LIMIT = 1_500_000

interface CutResult { positions: Float32Array; bary: Float32Array; quality: Float32Array; elem: Uint32Array; kept: number }

/** Builds a flat-shaded triangle soup from the precomputed skin (fast path, no worker). */
function skinSoup(mb: MeshBuffers, metric: string | null, isolate: DisplayState['isolate']) {
  const nodes = mb.buffers.nodes as Float32Array
  const tris = mb.buffers.skinTris as Uint32Array
  const flag = mb.buffers.skinFlag as Uint8Array
  const elem = mb.buffers.skinElem as Uint32Array
  const q = metric ? (mb.buffers[`q_${metric}`] as Float32Array | undefined) : undefined
  const iso = isolate ? (mb.buffers[`q_${isolate.metric}`] as Float32Array | undefined) : undefined
  const keep = (e: number) => !iso || (e !== 0xffffffff && inRange(iso[e], isolate!.lo, isolate!.hi))
  let T = 0
  for (let t = 0; t < elem.length; t++) if (keep(elem[t])) T++
  const positions = new Float32Array(T * 9)
  const bary = new Float32Array(T * 9)
  const quality = new Float32Array(T * 3)
  const B = [1, 0, 0, 0, 1, 0, 0, 0, 1]
  for (let s = 0, t = 0; s < elem.length; s++) {
    const e = elem[s]
    if (!keep(e)) continue
    const hide = flag[s] === 1 ? 1 : flag[s] === 2 ? 2 : -1
    const qv = q && e !== 0xffffffff ? q[e] : 0
    for (let k = 0; k < 3; k++) {
      const n = tris[s * 3 + k]
      positions[t * 9 + k * 3] = nodes[n * 3]
      positions[t * 9 + k * 3 + 1] = nodes[n * 3 + 1]
      positions[t * 9 + k * 3 + 2] = nodes[n * 3 + 2]
      for (let c = 0; c < 3; c++) bary[t * 9 + k * 3 + c] = hide === c ? 1 : B[k * 3 + c]
      quality[t * 3 + k] = qv
    }
    t++
  }
  return { positions, bary, quality }
}

export function MeshSkin({ mesh }: { mesh: MeshBuffers }) {
  const display = useWorkspace((s) => s.display)
  const clipPlane = useClipPlane()
  const metric = display.qualityMetric
  const isolate = display.isolate
  const workerRef = useRef<Worker | null>(null)
  const [cut, setCut] = useState<CutResult | null>(null)
  const [workerReady, setWorkerReady] = useState(false)
  const reqId = useRef(0)
  const canCut = mesh.meta.dim === 3 && mesh.meta.num_elements <= INTERIOR_CUT_LIMIT

  // worker lifecycle: one per mesh
  useEffect(() => {
    setCut(null)
    setWorkerReady(false)
    if (!canCut) return
    const w = new Worker(new URL('../../workers/cut.worker.ts', import.meta.url), { type: 'module' })
    workerRef.current = w
    const blocks = mesh.meta.types.filter((t) => t.dim === 3).map((t) => ({ corners: mesh.buffers[t.buffer] as Uint32Array, nc: t.corners, offset: t.offset }))
    const qualities: Record<string, Float32Array> = {}
    for (const k of Object.keys(mesh.buffers)) if (k.startsWith('q_')) qualities[k] = mesh.buffers[k] as Float32Array
    w.postMessage({ type: 'init', nodes: mesh.buffers.nodes, blocks, qualities })
    w.onmessage = (ev) => {
      if (ev.data.type === 'ready') setWorkerReady(true)
      else if (ev.data.type === 'cut' && ev.data.id === reqId.current) setCut(ev.data as CutResult)
    }
    return () => { w.terminate(); workerRef.current = null }
  }, [mesh, canCut])

  // request a cut when the plane / metric changes (debounced)
  useEffect(() => {
    if (!workerReady || !workerRef.current) return
    if (!clipPlane && !isolate) { setCut(null); return }
    const id = ++reqId.current
    const plane = clipPlane ? [clipPlane.x, clipPlane.y, clipPlane.z, clipPlane.w] : null
    const t = setTimeout(() => workerRef.current?.postMessage({ type: 'cut', id, plane, metric, isolate }), 60)
    return () => clearTimeout(t)
  }, [clipPlane, metric, isolate, workerReady])

  // isolation on the skin is the fallback for surface meshes and very large volume meshes (no cut worker)
  const soup = useMemo(() => skinSoup(mesh, metric, isolate), [mesh, metric, isolate])
  const geometry = useMemo(() => {
    const src = cut ?? soup
    const g = new THREE.BufferGeometry()
    g.setAttribute('position', new THREE.BufferAttribute(src.positions, 3))
    g.setAttribute('bary', new THREE.BufferAttribute(src.bary, 3))
    g.setAttribute('quality', new THREE.BufferAttribute(src.quality, 1))
    g.computeBoundingSphere()
    return g
  }, [soup, cut])
  useEffect(() => () => geometry.dispose(), [geometry])

  const lut = useMemo(() => makeLUT('quality'), [])
  const material = useMemo(() => new THREE.ShaderMaterial({
    vertexShader: SKIN_VERT, fragmentShader: SKIN_FRAG, side: THREE.DoubleSide, transparent: true,
    uniforms: {
      baseColor: { value: COLORS.meshSkin }, edgeColor: { value: COLORS.meshEdge }, showEdges: { value: 1 }, wireOnly: { value: 0 }, useQuality: { value: 0 }, lut: { value: lut },
      qMin: { value: 0 }, qMax: { value: 1 }, qFlip: { value: 0 }, opacity: { value: 1 }, clipPlane: { value: new THREE.Vector4() }, clipEnabled: { value: 0 },
    },
  }), [lut])
  useEffect(() => () => { material.dispose(); lut.dispose() }, [material, lut])

  const activeMesh = useWorkspace((s) => s.meshes.find((m) => m.id === s.activeMeshId))
  useFrame(() => {
    const u = material.uniforms
    u.showEdges.value = display.showMeshEdges || display.wireframe ? 1 : 0
    u.wireOnly.value = display.wireframe ? 1 : 0
    u.opacity.value = display.transparent ? 0.5 : 1
    material.depthWrite = !display.transparent && !display.wireframe
    const qm = metricFor(activeMesh, metric)
    u.useQuality.value = qm ? 1 : 0
    if (qm) { u.qMin.value = qm.range_min; u.qMax.value = qm.range_max; u.qFlip.value = qm.higher_is_better ? 0 : 1 }
    // shader clipping only when the worker did not already remove the elements
    const shaderClip = clipPlane && !cut
    u.clipEnabled.value = shaderClip ? 1 : 0
    if (clipPlane) u.clipPlane.value.copy(clipPlane)
  })

  return <mesh geometry={geometry} material={material} frustumCulled={false} visible={display.mode === 'mesh'} />
}

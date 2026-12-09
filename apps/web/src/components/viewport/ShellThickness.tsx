/** The wall thickness of a shell mesh (server, Wave D PR-D3), drawn as a translucent slab around the mid-surface: both
 * sides of every shell element at half its thickness along the element normal, and a rim along every free edge. The
 * mesh itself (MeshSkin) stays the mid-surface with its element edges; this overlay is display only and is not
 * picked. Meshes without the `elemThickness` buffer (every solid mesh, and shell meshes of other tools) draw nothing. */
import { useEffect, useMemo } from 'react'
import * as THREE from 'three'
import type { MeshBuffers } from '../../lib/m0b'
import { shellSlab } from '../../lib/shellSlab'
import { useWorkspace } from '../../store/workspace'
import { COLORS, useClipPlane } from './CadModel'

const noRaycast = () => null

export function ShellThickness({ mesh }: { mesh: MeshBuffers }) {
  const on = useWorkspace((s) => s.display.mode === 'mesh' && s.display.showShellThickness !== false && !s.display.wireframe)
  const clipPlane = useClipPlane()
  const positions = useMemo(() => {
    const t = mesh.buffers.elemThickness as Float32Array | Float64Array | undefined
    if (!t || mesh.meta.dim !== 2) return null
    return shellSlab(mesh.buffers.nodes as Float32Array, mesh.buffers.skinTris as Uint32Array, mesh.buffers.skinElem as Uint32Array, t)
  }, [mesh])
  const geometry = useMemo(() => {
    if (!positions) return null
    const g = new THREE.BufferGeometry()
    g.setAttribute('position', new THREE.BufferAttribute(positions, 3))
    g.computeBoundingSphere()
    return g
  }, [positions])
  useEffect(() => () => geometry?.dispose(), [geometry])
  const material = useMemo(() => new THREE.MeshBasicMaterial({ color: COLORS.meshSkin, transparent: true, opacity: 0.32, side: THREE.DoubleSide, depthWrite: false }), [])
  useEffect(() => () => material.dispose(), [material])
  useEffect(() => {
    material.clippingPlanes = clipPlane ? [new THREE.Plane(new THREE.Vector3(-clipPlane.x, -clipPlane.y, -clipPlane.z), -clipPlane.w)] : []
    material.needsUpdate = true
  }, [material, clipPlane])
  if (!geometry || !on) return null
  return <mesh geometry={geometry} material={material} frustumCulled={false} raycast={noRaycast} renderOrder={2} />
}

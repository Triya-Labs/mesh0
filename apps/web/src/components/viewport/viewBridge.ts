/** The live camera, canvas size, camera controls and section plane, published from inside the R3F canvas so that
 * DOM-level tools (box selection) can project world points without being part of the scene graph. */
import type * as THREE from 'three'

export interface ViewHandles {
  camera: THREE.Camera | null
  size: { width: number; height: number }
  controls: { enabled: boolean } | null
  clip: THREE.Vector4 | null
}

export const view: ViewHandles = { camera: null, size: { width: 1, height: 1 }, controls: null, clip: null }

import * as THREE from 'three'

/** 1 byte per entity tag: 0 normal, 1 hover, 2 selected, 3 tinted (in active control), 4 hidden, 5 hover+selected */
export class StateTexture {
  readonly width: number
  readonly height: number
  readonly data: Uint8Array
  readonly texture: THREE.DataTexture

  constructor(maxTag: number) {
    const n = Math.max(1, maxTag + 1)
    this.width = Math.min(2048, n)
    this.height = Math.ceil(n / this.width)
    this.data = new Uint8Array(this.width * this.height * 4)
    this.texture = new THREE.DataTexture(this.data, this.width, this.height, THREE.RGBAFormat, THREE.UnsignedByteType)
    this.texture.minFilter = THREE.NearestFilter
    this.texture.magFilter = THREE.NearestFilter
    this.texture.needsUpdate = true
  }

  update(states: Map<number, number>, hidden: Set<number>) {
    this.data.fill(0)
    for (const t of hidden) this.data[t * 4] = 4
    for (const [t, s] of states) if (this.data[t * 4] !== 4) this.data[t * 4] = s
    this.texture.needsUpdate = true
  }

  dispose() { this.texture.dispose() }
}

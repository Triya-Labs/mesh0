/** Perceptual colormaps for quality display (viridis-like) + a diverging "good/bad" map. */
import * as THREE from 'three'

const VIRIDIS: [number, number, number][] = [
  [0.267, 0.005, 0.329], [0.283, 0.141, 0.458], [0.254, 0.265, 0.53], [0.207, 0.372, 0.553], [0.164, 0.471, 0.558],
  [0.128, 0.567, 0.551], [0.135, 0.659, 0.518], [0.267, 0.749, 0.441], [0.478, 0.821, 0.318], [0.741, 0.873, 0.15], [0.993, 0.906, 0.144],
]
// red (bad) -> amber -> green (good)
const QUALITY: [number, number, number][] = [
  [0.86, 0.2, 0.27], [0.93, 0.42, 0.25], [0.97, 0.65, 0.22], [0.93, 0.83, 0.3], [0.63, 0.82, 0.38], [0.33, 0.78, 0.5], [0.16, 0.7, 0.6],
]

function sample(stops: [number, number, number][], t: number): [number, number, number] {
  const x = Math.min(1, Math.max(0, t)) * (stops.length - 1)
  const i = Math.min(stops.length - 2, Math.floor(x))
  const f = x - i
  const a = stops[i], b = stops[i + 1]
  return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f]
}

export const colormaps = {
  viridis: (t: number) => sample(VIRIDIS, t),
  quality: (t: number) => sample(QUALITY, t),
}
export type ColormapName = keyof typeof colormaps

export function makeLUT(name: ColormapName, n = 256): THREE.DataTexture {
  const data = new Uint8Array(n * 4)
  for (let i = 0; i < n; i++) {
    const [r, g, b] = colormaps[name](i / (n - 1))
    data[i * 4] = Math.round(r * 255)
    data[i * 4 + 1] = Math.round(g * 255)
    data[i * 4 + 2] = Math.round(b * 255)
    data[i * 4 + 3] = 255
  }
  const tex = new THREE.DataTexture(data, n, 1, THREE.RGBAFormat)
  tex.minFilter = THREE.LinearFilter
  tex.magFilter = THREE.LinearFilter
  tex.needsUpdate = true
  return tex
}

export function cssGradient(name: ColormapName, steps = 12): string {
  const parts: string[] = []
  for (let i = 0; i <= steps; i++) {
    const [r, g, b] = colormaps[name](i / steps)
    parts.push(`rgb(${Math.round(r * 255)} ${Math.round(g * 255)} ${Math.round(b * 255)}) ${((i / steps) * 100).toFixed(1)}%`)
  }
  return `linear-gradient(90deg, ${parts.join(', ')})`
}

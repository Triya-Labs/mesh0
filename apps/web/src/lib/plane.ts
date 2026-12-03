/** The section plane of the viewport as a point and a unit normal (shared by the clip shader, its gizmo and Split). */
export interface ClipState { enabled: boolean; axis: 'x' | 'y' | 'z' | 'custom'; offset: number; flip: boolean; point?: number[] | null; normal?: number[] | null }
export interface Plane { point: number[]; normal: number[] }

export function unit(v: number[]): number[] | null {
  const n = Math.hypot(v[0] ?? 0, v[1] ?? 0, v[2] ?? 0)
  return n > 1e-12 ? [v[0] / n, v[1] / n, v[2] / n] : null
}

/** Points with normal . (x - point) > 0 are cut away; flip reverses the normal. */
export function sectionPlane(clip: ClipState, bbox: number[]): Plane {
  let point: number[]
  let normal: number[]
  if (clip.axis === 'custom' && clip.point?.length === 3 && clip.normal && unit(clip.normal)) {
    point = [...clip.point]
    normal = unit(clip.normal)!
  } else {
    const i = { x: 0, y: 1, z: 2, custom: 0 }[clip.axis]
    point = [(bbox[0] + bbox[3]) / 2, (bbox[1] + bbox[4]) / 2, (bbox[2] + bbox[5]) / 2]
    point[i] = bbox[i] + (bbox[i + 3] - bbox[i]) * clip.offset
    normal = [0, 0, 0]
    normal[i] = 1
  }
  if (clip.flip) normal = normal.map((v) => -v)
  return { point, normal }
}

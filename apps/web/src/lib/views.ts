/** Standard camera views for a Z-up model. Each view is the direction from the target to the eye plus a small
 * tilt for the top and bottom views, so that the camera's up vector (+Z) is never parallel to the view direction:
 * the top view then shows +X to the right and +Y up, the bottom view +X to the right and -Y up. */

export type StandardView = 'home' | 'front' | 'back' | 'right' | 'left' | 'top' | 'bottom'
export type RenderMode = 'shaded_edges' | 'shaded' | 'wireframe'
export type Projection = 'perspective' | 'orthographic'

export const VIEW_LABELS: Record<StandardView, string> = {
  home: 'Isometric', front: 'Front', back: 'Back', right: 'Right', left: 'Left', top: 'Top', bottom: 'Bottom',
}
export const RENDER_MODE_LABELS: Record<RenderMode, string> = { shaded_edges: 'Shaded with edges', shaded: 'Shaded', wireframe: 'Wireframe' }
export const RENDER_MODES: RenderMode[] = ['shaded_edges', 'shaded', 'wireframe']

const TILT = 1e-4

/** Unit vector from the view target to the eye. */
export function viewDirection(v: StandardView): [number, number, number] {
  const d: Record<StandardView, [number, number, number]> = {
    home: [1, -1.15, 0.75],
    front: [0, -1, 0],
    back: [0, 1, 0],
    right: [1, 0, 0],
    left: [-1, 0, 0],
    top: [0, -TILT, 1],
    bottom: [0, -TILT, -1],
  }
  const [x, y, z] = d[v]
  const n = Math.hypot(x, y, z)
  return [x / n, y / n, z / n]
}

/** Screen right and up axes (world space) seen from a view with world up +Z. */
export function screenAxes(v: StandardView): { right: [number, number, number]; up: [number, number, number] } {
  const e = viewDirection(v)
  const f: [number, number, number] = [-e[0], -e[1], -e[2]] // forward
  const cross = (a: number[], b: number[]): [number, number, number] => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
  const norm = (a: [number, number, number]): [number, number, number] => { const n = Math.hypot(...a); return [a[0] / n, a[1] / n, a[2] / n] }
  const right = norm(cross(f, [0, 0, 1]))
  const up = norm(cross(right, f))
  return { right, up }
}

export function nextRenderMode(m: RenderMode): RenderMode {
  return RENDER_MODES[(RENDER_MODES.indexOf(m) + 1) % RENDER_MODES.length]
}

/** Render mode as stored in the display state (feature edges on/off plus the wireframe flag). */
export function renderModeOf(d: { showEdges: boolean; wireframe: boolean }): RenderMode {
  return d.wireframe ? 'wireframe' : d.showEdges ? 'shaded_edges' : 'shaded'
}
export function renderModePatch(m: RenderMode): { showEdges: boolean; wireframe: boolean } {
  return { showEdges: m !== 'shaded', wireframe: m === 'wireframe' }
}

/** Orthographic zoom that shows the same height at the target as a perspective camera with this fov and distance. */
export function orthoZoomFor(fovDeg: number, distance: number, viewportHeightPx: number): number {
  const visible = 2 * distance * Math.tan((fovDeg * Math.PI) / 360)
  return viewportHeightPx / Math.max(visible, 1e-12)
}
/** Inverse of orthoZoomFor: camera distance for a perspective camera to show what the orthographic one showed. */
export function distanceForZoom(fovDeg: number, zoom: number, viewportHeightPx: number): number {
  return viewportHeightPx / zoom / (2 * Math.tan((fovDeg * Math.PI) / 360))
}

/** Axis-aligned box [xmin, ymin, zmin, xmax, ymax, zmax] around several boxes, or null. */
export function unionBox(boxes: (number[] | undefined | null)[]): number[] | null {
  let out: number[] | null = null
  for (const b of boxes) {
    if (!b || b.length < 6) continue
    out = out ? [Math.min(out[0], b[0]), Math.min(out[1], b[1]), Math.min(out[2], b[2]), Math.max(out[3], b[3]), Math.max(out[4], b[4]), Math.max(out[5], b[5])] : b.slice(0, 6)
  }
  return out
}

interface TopoLike {
  diagonal: number
  bodies: { tag: number; bbox: number[] }[]
  faces: { tag: number; bbox: number[] }[]
  edges: { tag: number; bbox?: number[]; vertex_tags: number[] }[]
  vertices: { tag: number; xyz: number[] }[]
}

/** Box around entities (bodies, faces, edges, vertices), padded so that a single vertex or a straight edge along
 * an axis still frames to a sensible size. Null when none of them is known. */
export function entitiesBox(topo: TopoLike, refs: { dim: number; tag: number }[]): number[] | null {
  const vbox = (tag: number) => { const v = topo.vertices.find((x) => x.tag === tag); return v ? [...v.xyz, ...v.xyz] : null }
  const boxes = refs.map((r) => {
    if (r.dim === 3) return topo.bodies.find((b) => b.tag === r.tag)?.bbox
    if (r.dim === 2) return topo.faces.find((f) => f.tag === r.tag)?.bbox
    if (r.dim === 1) {
      const e = topo.edges.find((x) => x.tag === r.tag)
      return e?.bbox ?? (e ? unionBox(e.vertex_tags.map(vbox)) : null)
    }
    return vbox(r.tag)
  })
  const b = unionBox(boxes)
  if (!b) return null
  const minSize = topo.diagonal * 0.05
  const out = b.slice()
  for (let i = 0; i < 3; i++) {
    const pad = Math.max(0, minSize - (b[i + 3] - b[i])) / 2
    out[i] -= pad
    out[i + 3] += pad
  }
  return out
}

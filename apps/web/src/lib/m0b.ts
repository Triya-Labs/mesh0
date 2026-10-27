/** Parser for the M0B binary container written by services/mesher/mesh0_mesher/worker/binary.py */

export type TypedArray = Float32Array | Uint32Array | Int32Array | Uint16Array | Uint8Array

interface BufferDesc { name: string; dtype: 'f32' | 'u32' | 'i32' | 'u16' | 'u8'; shape: number[]; byteOffset: number; byteLength: number }

export interface M0B<M = Record<string, unknown>> {
  meta: M
  buffers: Record<string, TypedArray>
  shapes: Record<string, number[]>
}

const CTORS = { f32: Float32Array, u32: Uint32Array, i32: Int32Array, u16: Uint16Array, u8: Uint8Array } as const

export function parseM0B<M = Record<string, unknown>>(data: ArrayBuffer): M0B<M> {
  const magic = new TextDecoder().decode(new Uint8Array(data, 0, 4))
  if (magic !== 'M0B1') throw new Error(`Not an M0B blob (magic ${magic})`)
  const hlen = new DataView(data).getUint32(4, true)
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 8, hlen))) as { meta: M; buffers: BufferDesc[] }
  const base = 8 + hlen
  const buffers: Record<string, TypedArray> = {}
  const shapes: Record<string, number[]> = {}
  for (const d of header.buffers) {
    const Ctor = CTORS[d.dtype]
    // slice to guarantee alignment independent of the header padding
    const start = base + d.byteOffset
    const bytes = data.slice(start, start + d.byteLength)
    buffers[d.name] = new Ctor(bytes)
    shapes[d.name] = d.shape
  }
  return { meta: header.meta, buffers, shapes }
}

export interface TessellationMeta {
  kind: 'tessellation'
  faces: { tag: number; start: number; count: number }[]
  edges: { tag: number; start: number; count: number }[]
  triangles: number
  bbox: number[]
}

export interface MeshTypeMeta { gmsh_type: number; ccx: string; count: number; corners: number; nodes_per_element: number; offset: number; buffer: string; dim: number }

export interface MeshMeta {
  kind: 'mesh'
  dim: number
  order: number
  types: MeshTypeMeta[]
  num_nodes: number
  num_elements: number
  bbox: number[]
  bodies: { tag: number; name: string; elements: number }[]
  skin_triangles: number
}

export type Tessellation = M0B<TessellationMeta>
export type MeshBuffers = M0B<MeshMeta>

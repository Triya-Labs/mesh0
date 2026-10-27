/** M0B writer, the twin of services/mesher/mesh0_mesher/worker/binary.py (parsed by lib/m0b.ts). */
import type { TypedArray } from '../lib/m0b.ts'

export interface PackBuffer { data: TypedArray; shape: number[] }

const DTYPE = (a: TypedArray): string => {
  if (a instanceof Float32Array) return 'f32'
  if (a instanceof Uint32Array) return 'u32'
  if (a instanceof Int32Array) return 'i32'
  if (a instanceof Uint16Array) return 'u16'
  if (a instanceof Uint8Array) return 'u8'
  throw new TypeError('unsupported buffer type')
}

const pad4 = (n: number) => (n + 3) & ~3

export function pack(buffers: Record<string, PackBuffer>, meta: Record<string, unknown>): ArrayBuffer {
  const descs: { name: string; dtype: string; shape: number[]; byteOffset: number; byteLength: number }[] = []
  let offset = 0
  for (const [name, b] of Object.entries(buffers)) {
    descs.push({ name, dtype: DTYPE(b.data), shape: b.shape, byteOffset: offset, byteLength: b.data.byteLength })
    offset += pad4(b.data.byteLength)
  }
  let header = new TextEncoder().encode(JSON.stringify({ meta, buffers: descs }))
  const hlen = pad4(header.byteLength)
  if (hlen !== header.byteLength) {
    const padded = new Uint8Array(hlen).fill(0x20)
    padded.set(header)
    header = padded
  }
  const out = new Uint8Array(8 + hlen + offset)
  out.set([0x4d, 0x30, 0x42, 0x31]) // "M0B1"
  new DataView(out.buffer).setUint32(4, hlen, true)
  out.set(header, 8)
  const base = 8 + hlen
  for (const [i, b] of Object.values(buffers).entries()) {
    out.set(new Uint8Array(b.data.buffer, b.data.byteOffset, b.data.byteLength), base + descs[i].byteOffset)
  }
  return out.buffer
}

/** Palette quantiser for the Help screenshots: RGB pixels -> 8-bit indexed PNG (colour type 3) with at most 256
 * colours, by median cut on a 5-bit-per-channel histogram and nearest-colour mapping. No dithering: the screenshots
 * are flat UI colours and smooth shading, which stay clean without it. No dependencies (node:zlib only). */
import { deflateSync } from 'node:zlib'

export interface Rgb { width: number; height: number; at(x: number, y: number): [number, number, number] }

interface Box { keys: number[]; count: number }

const key15 = (r: number, g: number, b: number) => ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3)

/** Median cut over the histogram's 15-bit colour keys; returns the palette as [r, g, b] (count-weighted means). */
function medianCut(hist: Uint32Array, colors: number): [number, number, number][] {
  const keys: number[] = []
  for (let k = 0; k < hist.length; k++) if (hist[k]) keys.push(k)
  const ch = (k: number, c: number) => (k >> (10 - 5 * c)) & 31
  const boxes: Box[] = [{ keys, count: keys.reduce((a, k) => a + hist[k], 0) }]
  while (boxes.length < colors) {
    // split the box with the most pixels times its widest channel range
    let best = -1, bestScore = 0, bestCh = 0
    boxes.forEach((b, i) => {
      if (b.keys.length < 2) return
      for (let c = 0; c < 3; c++) {
        let lo = 31, hi = 0
        for (const k of b.keys) { const v = ch(k, c); if (v < lo) lo = v; if (v > hi) hi = v }
        const score = (hi - lo) * Math.sqrt(b.count)
        if (score > bestScore) { bestScore = score; best = i; bestCh = c }
      }
    })
    if (best < 0) break
    const b = boxes[best]
    b.keys.sort((x, y) => ch(x, bestCh) - ch(y, bestCh))
    let acc = 0, cut = 0
    for (; cut < b.keys.length - 1; cut++) { acc += hist[b.keys[cut]]; if (acc >= b.count / 2) break }
    const left = b.keys.slice(0, cut + 1), right = b.keys.slice(cut + 1)
    const sum = (ks: number[]) => ks.reduce((a, k) => a + hist[k], 0)
    boxes.splice(best, 1, { keys: left, count: sum(left) }, { keys: right, count: sum(right) })
  }
  return boxes.map((b) => {
    let r = 0, g = 0, bl = 0
    for (const k of b.keys) { const n = hist[k]; r += (ch(k, 0) * 8 + 4) * n; g += (ch(k, 1) * 8 + 4) * n; bl += (ch(k, 2) * 8 + 4) * n }
    return [Math.round(r / b.count), Math.round(g / b.count), Math.round(bl / b.count)]
  })
}

const CRC_TABLE = (() => {
  const t = new Uint32Array(256)
  for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0 }
  return t
})()
function crc32(buf: Buffer): number {
  let c = 0xffffffff
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 255] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}
function chunk(type: string, data: Buffer): Buffer {
  const len = Buffer.alloc(4); len.writeUInt32BE(data.length)
  const td = Buffer.concat([Buffer.from(type, 'ascii'), data])
  const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(td))
  return Buffer.concat([len, td, crc])
}

/** Indexed PNG of the pixels with at most `colors` palette entries. */
export function quantizeToPng(px: Rgb, colors = 256): Buffer {
  const { width, height } = px
  const rgb = new Uint8Array(width * height * 3)
  const hist = new Uint32Array(1 << 15)
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const [r, g, b] = px.at(x, y)
    const i = (y * width + x) * 3
    rgb[i] = r; rgb[i + 1] = g; rgb[i + 2] = b
    hist[key15(r, g, b)]++
  }
  const palette = medianCut(hist, colors)
  const nearest = new Int16Array(1 << 15).fill(-1)
  const lookup = (r: number, g: number, b: number) => {
    const k = key15(r, g, b)
    if (nearest[k] >= 0) return nearest[k]
    let best = 0, bd = Infinity
    for (let p = 0; p < palette.length; p++) {
      const [pr, pg, pb] = palette[p]
      const d = (pr - r) ** 2 + (pg - g) ** 2 + (pb - b) ** 2
      if (d < bd) { bd = d; best = p }
    }
    nearest[k] = best
    return best
  }
  const raw = Buffer.alloc(height * (width + 1))
  for (let y = 0; y < height; y++) {
    raw[y * (width + 1)] = 0 // filter: none (best for indexed images)
    for (let x = 0; x < width; x++) { const i = (y * width + x) * 3; raw[y * (width + 1) + 1 + x] = lookup(rgb[i], rgb[i + 1], rgb[i + 2]) }
  }
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(width, 0); ihdr.writeUInt32BE(height, 4)
  ihdr[8] = 8; ihdr[9] = 3; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    chunk('PLTE', Buffer.from(palette.flat())),
    chunk('IDAT', deflateSync(raw, { level: 9 })),
    chunk('IEND', Buffer.alloc(0)),
  ])
}

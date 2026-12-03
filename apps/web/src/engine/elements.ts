/** Element type tables: gmsh ids, CalculiX/Abaqus names, node permutations and face numbering
 * (twin of services/mesher/mesh0_mesher/worker/elements.py). */

// gmsh type -> [ccx name, dim, nodes, corner nodes, permutation gmsh->abaqus (null = identity)]
export const GMSH_TYPES: Record<number, [string, number, number, number, number[] | null]> = {
  1: ['T3D2', 1, 2, 2, null],
  8: ['T3D3', 1, 3, 2, null],
  2: ['S3', 2, 3, 3, null],
  9: ['S6', 2, 6, 3, null],
  3: ['S4', 2, 4, 4, null],
  16: ['S8', 2, 8, 4, null],
  10: ['S8', 2, 9, 4, [0, 1, 2, 3, 4, 5, 6, 7]], // drop centre node of quad9
  4: ['C3D4', 3, 4, 4, null],
  11: ['C3D10', 3, 10, 4, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]],
  5: ['C3D8', 3, 8, 8, null],
  17: ['C3D20', 3, 20, 8, [0, 1, 2, 3, 4, 5, 6, 7, 8, 11, 13, 9, 16, 18, 19, 17, 10, 12, 14, 15]],
  12: ['C3D20', 3, 27, 8, [0, 1, 2, 3, 4, 5, 6, 7, 8, 11, 13, 9, 16, 18, 19, 17, 10, 12, 14, 15]], // hex27 -> drop face/centre nodes
  6: ['C3D6', 3, 6, 6, null],
  18: ['C3D15', 3, 15, 6, [0, 1, 2, 3, 4, 5, 6, 9, 7, 12, 14, 13, 8, 10, 11]],
  13: ['C3D15', 3, 18, 6, [0, 1, 2, 3, 4, 5, 6, 9, 7, 12, 14, 13, 8, 10, 11]],
  7: ['PYR5', 3, 5, 5, null], // not supported by CalculiX
  19: ['PYR13', 3, 13, 5, null], // not supported by CalculiX
  14: ['PYR13', 3, 14, 5, null],
}

export type Family = 'tet' | 'hex' | 'wedge' | 'pyr'

// CalculiX local face numbering (0-based corner positions in Abaqus node order)
export const FACES: Record<Family, number[][]> = {
  tet: [[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]],
  hex: [[0, 1, 2, 3], [4, 7, 6, 5], [0, 4, 5, 1], [1, 5, 6, 2], [2, 6, 7, 3], [3, 7, 4, 0]],
  wedge: [[0, 1, 2], [3, 4, 5], [0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]],
  pyr: [[0, 1, 2, 3], [0, 4, 1], [1, 4, 2], [2, 4, 3], [3, 4, 0]],
}
export const FAMILY: Record<number, Family> = { 4: 'tet', 11: 'tet', 5: 'hex', 17: 'hex', 12: 'hex', 6: 'wedge', 18: 'wedge', 13: 'wedge', 7: 'pyr', 19: 'pyr', 14: 'pyr' }
export const CCX_SUPPORTED = new Set(['C3D4', 'C3D10', 'C3D8', 'C3D8I', 'C3D8R', 'C3D20', 'C3D20R', 'C3D6', 'C3D15', 'S3', 'S4', 'S6', 'S8', 'T3D2', 'T3D3'])

export const PYRAMID_TYPES = new Set([7, 19, 14]) // gmsh PYR5 / PYR13 / PYR14

/** Split row-major (E, 5) linear pyramids (gmsh order: base 0-3, apex 4) into (2E, 4) positively oriented tets
 * (twin of elements.split_pyramids). CalculiX has no pyramid element, so pyramids from inflation layers are written as
 * two tets each. The base is cut along the diagonal through its smallest node id, so two pyramids sharing a base pick
 * the same diagonal. Element i becomes rows 2i and 2i + 1. */
export function splitPyramids(conn: ArrayLike<number>): number[] {
  const E = conn.length / 5
  const out: number[] = new Array(E * 8)
  for (let e = 0; e < E; e++) {
    const s = e * 5
    let m = 0
    for (let k = 1; k < 4; k++) if (conn[s + k] < conn[s + m]) m = k
    const r = m === 0 || m === 2 ? 0 : 1 // diagonal 0-2 or 1-3
    const b = [0, 1, 2, 3].map((k) => conn[s + ((r + k) % 4)])
    const apex = conn[s + 4]
    out.splice(e * 8, 8, b[0], b[1], b[2], apex, b[0], b[2], b[3], apex)
  }
  return out
}

/** Element names CalculiX cannot read (they would be left out of the deck), sorted and unique. */
export function unsupportedTypes(names: Iterable<string>): string[] {
  return [...new Set([...names].filter((n) => !CCX_SUPPORTED.has(n)))].sort()
}

export type HexFormulation = 'default' | 'reduced' | 'full' | 'incompatible'

/** Hex integration / formulation -> CalculiX element name. "default" is C3D20R for quadratic hexes (reduced
 * integration, no locking) and C3D8I for linear hexes (incompatible modes, no shear locking in bending).
 * "incompatible" has no 20-node variant, so it falls back to C3D20R. Wedges (C3D6 / C3D15) and tets have a
 * single full-integration formulation in CalculiX and are unchanged. */
export const HEX_FORMULATIONS: Record<string, Record<HexFormulation, string>> = {
  C3D8: { default: 'C3D8I', incompatible: 'C3D8I', full: 'C3D8', reduced: 'C3D8R' },
  C3D20: { default: 'C3D20R', reduced: 'C3D20R', incompatible: 'C3D20R', full: 'C3D20' },
}

/** CalculiX element name for a base element name under the chosen hex formulation. */
export function solverType(ccx: string, hexFormulation: HexFormulation = 'default'): string {
  const table = HEX_FORMULATIONS[ccx]
  return table ? (table[hexFormulation] ?? table.default) : ccx
}

/** Reorder row-major (E, n) gmsh connectivity into Abaqus/CalculiX node order; returns (E, perm.length). */
export function toAbaqus(conn: Int32Array, nodesPerElement: number, gmshType: number): { conn: Int32Array; width: number } {
  const perm = GMSH_TYPES[gmshType][4]
  if (!perm) return { conn, width: nodesPerElement }
  const E = conn.length / nodesPerElement
  const out = new Int32Array(E * perm.length)
  for (let e = 0; e < E; e++) {
    const s = e * nodesPerElement
    const d = e * perm.length
    for (let k = 0; k < perm.length; k++) out[d + k] = conn[s + perm[k]]
  }
  return { conn: out, width: perm.length }
}

/**
 * Exact hash table of element faces keyed by their sorted corner node ids (up to 4, 0-padded).
 * Replaces the numpy sort + 64-bit hash of the Python worker without collision risk: keys are compared in full.
 */
export class FaceTable {
  private cap: number
  private keys: Int32Array
  readonly count: Int32Array
  readonly first: Int32Array // index of the first face inserted with this key
  private used: Uint8Array

  constructor(expected: number) {
    let cap = 16
    while (cap < expected * 2) cap *= 2
    this.cap = cap
    this.keys = new Int32Array(cap * 4)
    this.count = new Int32Array(cap)
    this.first = new Int32Array(cap)
    this.used = new Uint8Array(cap)
  }

  private slot(a: number, b: number, c: number, d: number): number {
    let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b)
    h = Math.imul(h ^ b ^ (h >>> 13), 0xc2b2ae35)
    h = Math.imul(h ^ c ^ (h >>> 16), 0x27d4eb2f)
    h = Math.imul(h ^ d ^ (h >>> 15), 0x165667b1)
    h ^= h >>> 16
    const mask = this.cap - 1
    let s = h & mask
    const k = this.keys
    while (this.used[s]) {
      const o = s * 4
      if (k[o] === a && k[o + 1] === b && k[o + 2] === c && k[o + 3] === d) return s
      s = (s + 1) & mask
    }
    return s
  }

  /** Insert a key (sorted, 0-padded at the front like the Python worker) and return its slot. */
  add(a: number, b: number, c: number, d: number, index: number): number {
    const s = this.slot(a, b, c, d)
    if (!this.used[s]) {
      this.used[s] = 1
      const o = s * 4
      this.keys[o] = a; this.keys[o + 1] = b; this.keys[o + 2] = c; this.keys[o + 3] = d
      this.first[s] = index
    }
    this.count[s]++
    return s
  }

  /** Slot of a key, or -1 when absent. */
  find(a: number, b: number, c: number, d: number): number {
    const s = this.slot(a, b, c, d)
    return this.used[s] ? s : -1
  }
}

/** Sort up to 4 ids ascending and left-pad with 0 to 4 entries (mirrors elements.face_keys). */
export function sortedKey(ids: number[]): [number, number, number, number] {
  const s = ids.slice().sort((x, y) => x - y)
  while (s.length < 4) s.unshift(0)
  return [s[0], s[1], s[2], s[3]]
}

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

/** Split row-major (E, 5) linear gmsh pyramids (base 0-3, apex 4) into (4E, 4) positively oriented tets around a node
 * on the base centre (twin of elements.split_pyramids_centre): rows 4i..4i+3 are (b_k, b_k+1, centre, apex). Unlike a
 * cut along one diagonal, this passes the constant-strain patch test against a prism's bilinear quad face once the
 * centre is tied to the mean of the 4 corners (bilinearCentreEquation). */
export function splitPyramidsCentre(conn: ArrayLike<number>, centre: ArrayLike<number>): number[] {
  const out: number[] = []
  for (let e = 0; e * 5 < conn.length; e++) {
    const s = e * 5
    for (let k = 0; k < 4; k++) out.push(conn[s + k], conn[s + ((k + 1) % 4)], centre[e], conn[s + 4])
  }
  return out
}

/** Linear constraint tying `dep` to the centre value of a 4-node (bilinear) quad face: u_dep = 1/4 sum(corners). */
export function bilinearCentreEquation(dep: number, base: ArrayLike<number>): [number, number][] {
  return [[dep, 1.0], ...Array.from(base, (n) => [n, -0.25] as [number, number])]
}

/** 0 to cut a pyramid base along 0-2, 1 along 1-3: the diagonal through the smallest node id, so two pyramids sharing
 * a base cut it the same way (twin of elements.diagonal_rotation). `s` is the element's offset in `conn`. */
export function diagonalRotation(conn: ArrayLike<number>, s = 0): number {
  let m = 0
  for (let k = 1; k < 4; k++) if (conn[s + k] < conn[s + m]) m = k
  return m === 0 || m === 2 ? 0 : 1
}

/** gmsh PYR13 / PYR14 mid-edge node positions (corners 0-3 base, 4 apex); PYR14 adds the base centre as node 13. */
export const PYR_EDGE_MID: Record<string, number> = { '0,1': 5, '0,3': 6, '0,4': 7, '1,2': 8, '1,4': 9, '2,3': 10, '2,4': 11, '3,4': 12 }
export const WEDGE_QUADS = [[0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]]

/** Split row-major (E, nn >= 13) quadratic gmsh pyramids into (2E, 10) gmsh-ordered tet10s, cutting the base like
 * diagonalRotation (twin of elements.split_pyramids_quadratic). diag[e] is the node to use as the cut diagonal's mid-node.
 * Returns the tets plus, per pyramid, the base corners b0..b3 (cut along b0-b2) and the mid-nodes of b0b1, b1b2, b2b3, b3b0. */
export function splitPyramidsQuadratic(conn: ArrayLike<number>, nn: number, diag: ArrayLike<number>): { tets: number[]; base: number[][]; mids: number[][] } {
  const E = conn.length / nn
  const tets: number[] = []
  const base: number[][] = []
  const mids: number[][] = []
  for (let e = 0; e < E; e++) {
    const s = e * nn
    const r = diagonalRotation(conn, s)
    const c = [0, 1, 2, 3].map((k) => (r + k) % 4)
    const mid = (i: number, j: number) => conn[s + PYR_EDGE_MID[`${Math.min(i, j)},${Math.max(i, j)}`]]
    const b = c.map((ci) => conn[s + ci])
    const apex = conn[s + 4]
    const m01 = mid(c[0], c[1]), m12 = mid(c[1], c[2]), m23 = mid(c[2], c[3]), m30 = mid(c[3], c[0])
    const ma = c.map((ci) => mid(ci, 4))
    const d = diag[e]
    // gmsh tet10: corners 0-3, then edges 01, 12, 02, 03, 23, 13
    tets.push(b[0], b[1], b[2], apex, m01, m12, d, ma[0], ma[2], ma[1])
    tets.push(b[0], b[2], b[3], apex, d, m23, m30, ma[0], ma[3], ma[2])
    base.push(b)
    mids.push([m01, m12, m23, m30])
  }
  return { tets, base, mids }
}

/** Linear constraint tying `dep` to the centre value of an 8-node (serendipity) quad face (twin of
 * elements.face_centre_equation): u_dep = -1/4 sum(corners) + 1/2 sum(edge mid-nodes). */
export function faceCentreEquation(dep: number, base: number[], mids: number[]): [number, number][] {
  return [[dep, 1.0], ...base.map((n) => [n, 0.25] as [number, number]), ...mids.map((n) => [n, -0.5] as [number, number])]
}

/** Element names CalculiX cannot read (they would be left out of the deck), sorted and unique. */
export function unsupportedTypes(names: Iterable<string>): string[] {
  return [...new Set([...names].filter((n) => !CCX_SUPPORTED.has(n)))].sort()
}

export type HexFormulation = 'default' | 'reduced' | 'full' | 'incompatible'

/** Hex integration / formulation -> CalculiX element name. "default" is C3D20R for quadratic hexes (reduced
 * integration, no locking) and C3D8 for linear hexes. mesh0's linear hexes come from subdividing tets, and
 * incompatible modes (C3D8I) are 8-11 % too flexible on their distorted corners and do not converge with refinement
 * (F-3), so C3D8I is written only when asked for explicitly. "incompatible" has no 20-node variant, so it falls back
 * to C3D20R. Wedges (C3D6 / C3D15) and tets have a single full-integration formulation in CalculiX. Twin of elements.py. */
export const HEX_FORMULATIONS: Record<string, Record<HexFormulation, string>> = {
  C3D8: { default: 'C3D8', incompatible: 'C3D8I', full: 'C3D8', reduced: 'C3D8R' },
  C3D20: { default: 'C3D20R', reduced: 'C3D20R', incompatible: 'C3D20R', full: 'C3D20' },
}

/** CalculiX element name for a base element name under the chosen hex formulation. */
export function solverType(ccx: string, hexFormulation: HexFormulation = 'default'): string {
  const table = HEX_FORMULATIONS[ccx]
  return table ? (table[hexFormulation] ?? table.default) : ccx
}

export const LINEAR_HEX_DEFAULT_WARNING = 'Linear hexes are written as C3D8 (full integration). Hexes made by subdividing tets are '
  + 'distorted and stiff in bending; quadratic hexes (C3D20R) are recommended.'
export const LINEAR_HEX_INCOMPATIBLE_WARNING = 'C3D8I (incompatible modes) on hexes made by subdividing tets is 8-11 % too flexible '
  + 'in bending and does not converge with refinement; use quadratic hexes (C3D20R).'

/** Warning for the linear-hex formulation actually written, given the base (gmsh-derived) element names. */
export function hexFormulationWarning(baseTypes: Iterable<string>, hexFormulation: HexFormulation = 'default'): string | null {
  if (!new Set(baseTypes).has('C3D8')) return null
  if (solverType('C3D8', hexFormulation) === 'C3D8I') return LINEAR_HEX_INCOMPATIBLE_WARNING
  if (hexFormulation === 'default') return LINEAR_HEX_DEFAULT_WARNING
  return null
}

/** Corner scaled Jacobian stencils: (corner, three neighbours in right-handed order) of a positively oriented gmsh hex. */
export const HEX_CORNER_STENCIL: [number, number, number, number][] = [[0, 1, 3, 4], [1, 2, 0, 5], [2, 3, 1, 6], [3, 0, 2, 7], [4, 7, 5, 0], [5, 4, 6, 1], [6, 5, 7, 2], [7, 6, 4, 3]]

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

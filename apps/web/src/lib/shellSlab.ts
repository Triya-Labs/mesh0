/** Triangles that show the thickness of a shell mesh (Wave D PR-D3): for every skin triangle of a shell element its
 * copy at +t/2 and at -t/2 along the triangle's normal (t: the wall of its element), and for every edge that only one
 * triangle uses (a free edge of the shell) the two triangles of the rim between the copies. Pure, no three.js. */

/** positions (9 numbers per triangle). nodes: xyz per node; tris: 3 node indices per skin triangle; elem: the element
 * of each skin triangle (0xffffffff: none); thickness: per element. Triangles of elements without a positive
 * thickness are left out. */
export function shellSlab(nodes: ArrayLike<number>, tris: ArrayLike<number>, elem: ArrayLike<number>, thickness: ArrayLike<number>): Float32Array {
  const T = elem.length
  const half = new Float32Array(T)
  const normal = new Float32Array(T * 3)
  let kept = 0
  for (let s = 0; s < T; s++) {
    const e = elem[s]
    const t = e === 0xffffffff ? 0 : Number(thickness[e])
    if (!(t > 0)) continue
    const a = tris[s * 3] * 3, b = tris[s * 3 + 1] * 3, c = tris[s * 3 + 2] * 3
    const ux = nodes[b] - nodes[a], uy = nodes[b + 1] - nodes[a + 1], uz = nodes[b + 2] - nodes[a + 2]
    const vx = nodes[c] - nodes[a], vy = nodes[c + 1] - nodes[a + 1], vz = nodes[c + 2] - nodes[a + 2]
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx
    const len = Math.hypot(nx, ny, nz)
    if (!(len > 0)) continue
    half[s] = t / 2
    normal[s * 3] = nx / len; normal[s * 3 + 1] = ny / len; normal[s * 3 + 2] = nz / len
    kept++
  }
  // edges used by one kept triangle only: the free edges of the shell (a quad's diagonal is used by its two triangles)
  const uses = new Map<number, number>()
  const N = nodes.length / 3 + 1
  const key = (i: number, j: number) => (i < j ? i * N + j : j * N + i)
  for (let s = 0; s < T; s++) {
    if (!half[s]) continue
    for (let k = 0; k < 3; k++) {
      const q = key(tris[s * 3 + k], tris[s * 3 + (k + 1) % 3])
      uses.set(q, (uses.get(q) ?? 0) + 1)
    }
  }
  let rims = 0
  for (const n of uses.values()) if (n === 1) rims++
  const out = new Float32Array((kept * 2 + rims * 2) * 9)
  let o = 0
  const put = (node: number, s: number, sign: number) => {
    out[o++] = nodes[node * 3] + sign * half[s] * normal[s * 3]
    out[o++] = nodes[node * 3 + 1] + sign * half[s] * normal[s * 3 + 1]
    out[o++] = nodes[node * 3 + 2] + sign * half[s] * normal[s * 3 + 2]
  }
  for (let s = 0; s < T; s++) {
    if (!half[s]) continue
    for (const sign of [1, -1]) for (let k = 0; k < 3; k++) put(tris[s * 3 + k], s, sign)
    for (let k = 0; k < 3; k++) {
      const i = tris[s * 3 + k], j = tris[s * 3 + (k + 1) % 3]
      if (uses.get(key(i, j)) !== 1) continue
      put(i, s, 1); put(j, s, 1); put(j, s, -1)
      put(i, s, 1); put(j, s, -1); put(i, s, -1)
    }
  }
  return out
}

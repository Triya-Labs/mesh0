/** Mesh node picking helpers (node id = row index + 1, as in the .inp deck). */

export interface PickedNode { id: number; xyz: [number, number, number] }

/** Nearest node to a point, among the candidate node indices (0-based) or among all nodes when there are none. */
export function nearestNode(nodes: ArrayLike<number>, point: ArrayLike<number>, candidates?: ArrayLike<number> | null): PickedNode | null {
  let best = -1
  let bestD = Infinity
  const test = (i: number) => {
    const dx = nodes[i * 3] - point[0], dy = nodes[i * 3 + 1] - point[1], dz = nodes[i * 3 + 2] - point[2]
    const d = dx * dx + dy * dy + dz * dz
    if (d < bestD) { bestD = d; best = i }
  }
  if (candidates && candidates.length) for (let k = 0; k < candidates.length; k++) test(candidates[k])
  else for (let i = 0; i < nodes.length / 3; i++) test(i)
  if (best < 0) return null
  return { id: best + 1, xyz: [nodes[best * 3], nodes[best * 3 + 1], nodes[best * 3 + 2]] }
}

/** Toggle a node in the picked list (additive) or make it the only one. */
export function togglePicked(list: PickedNode[], n: PickedNode, additive: boolean): PickedNode[] {
  const has = list.some((x) => x.id === n.id)
  if (additive) return has ? list.filter((x) => x.id !== n.id) : [...list, n]
  return has && list.length === 1 ? [] : [n]
}

/** Distance between the first two picked nodes, or null. */
export function pickedDistance(list: PickedNode[]): number | null {
  if (list.length !== 2) return null
  const [a, b] = list
  return Math.hypot(a.xyz[0] - b.xyz[0], a.xyz[1] - b.xyz[1], a.xyz[2] - b.xyz[2])
}

/** Ray-hit helpers for node picking on the mesh skin soup (F-33). */

/** The three vertices of a ray hit's triangle (three.js `Intersection.face`). */
export interface HitFace { a: number; b: number; c: number }

/**
 * Vertex indices (into the soup's position attribute) of the hit triangle.
 *
 * three-mesh-bvh's computeBoundsTree() adds an index buffer to the non-indexed soup and re-sorts it, so
 * `hit.faceIndex` addresses that sorted index and no longer the soup's own triangle order. `hit.face.a/b/c` are read
 * through the index and so always name the right vertices.
 */
export function hitCorners(face: HitFace): [number, number, number] {
  return [face.a, face.b, face.c]
}

/**
 * Skin node indices (0-based) of the hit triangle when the soup is the full skin, built in skin triangle order with
 * three soup vertices per skin triangle: soup vertex v is corner v % 3 of skin triangle floor(v / 3), i.e. skinTris[v].
 */
export function hitSkinNodes(face: HitFace, skinTris: ArrayLike<number>): [number, number, number] {
  return [skinTris[face.a], skinTris[face.b], skinTris[face.c]]
}

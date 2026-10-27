/** Node-ordering self check (port of services/mesher/tests/test_elements.py): our Abaqus permutations must agree
 * with gmsh's own .inp writer, here the one compiled into gmsh-wasm. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { FaceTable, GMSH_TYPES, sortedKey, toAbaqus } from '../src/engine/elements.ts'
import { flatten } from '../src/engine/gmsh.ts'
import { newGmsh } from './helpers.ts'

const NN: Record<string, number> = { C3D10: 10, C3D20: 20, C3D15: 15, C3D4: 4, C3D8: 8, C3D6: 6 }

function parseInp(text: string): Record<string, Map<number, number[]>> {
  const blocks: Record<string, Map<number, number[]>> = {}
  let current: string | null = null
  let buf: number[] = []
  for (const line of text.split('\n')) {
    if (line.startsWith('*ELEMENT')) {
      current = /type=(\w+)/i.exec(line)![1]
      blocks[current] ??= new Map()
      buf = []
    } else if (line.startsWith('*')) {
      current = null
    } else if (current) {
      buf.push(...line.replace(/,/g, ' ').split(/\s+/).filter(Boolean).map(Number))
      // gmsh wraps long element lines; element complete when count reached
      const nn = NN[current]
      if (nn && buf.length >= nn + 1) {
        blocks[current].set(buf[0], buf.slice(1, nn + 1))
        buf = buf.slice(nn + 1)
      }
    }
  }
  return blocks
}

async function check(mode: 'tet' | 'hex' | 'prism', gmshType: number, ccx: string) {
  const { gmsh } = await newGmsh()
  gmsh.initialize()
  gmsh.option.setNumber('General.Terminal', 0)
  gmsh.model.add('t')
  gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
  gmsh.model.occ.synchronize()
  gmsh.option.setNumber('Mesh.MeshSizeMax', 0.6)
  gmsh.option.setNumber('Mesh.ElementOrder', 2)
  gmsh.option.setNumber('Mesh.SecondOrderIncomplete', 1)
  if (mode === 'hex') {
    gmsh.option.setNumber('Mesh.SubdivisionAlgorithm', 2)
    gmsh.option.setNumber('Mesh.Algorithm3D', 1)
  }
  gmsh.model.mesh.generate(3)
  if (mode === 'prism') {
    // extrude a quad surface to get prisms
    gmsh.model.remove()
    gmsh.model.add('p')
    const s = gmsh.model.occ.addRectangle(0, 0, 0, 1, 1)
    gmsh.model.occ.synchronize()
    gmsh.model.occ.extrude(flatten([[2, s]]), 0, 0, 1, [2], [], true)
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber('Mesh.Algorithm', 6)
    gmsh.model.mesh.generate(3)
  }
  const els = gmsh.model.mesh.getElements(3)
  const k = els.elementTypes.indexOf(gmshType)
  assert.ok(k >= 0, `no type ${gmshType} in ${els.elementTypes}`)
  const tags = els.elementTags[k]
  const nn = els.nodeTags[k].length / tags.length
  gmsh.write('/t.inp')
  const theirs = parseInp(gmsh.FS.readFile('/t.inp', { encoding: 'utf8' }) as string)[ccx]
  const { conn, width } = toAbaqus(Int32Array.from(els.nodeTags[k]), nn, gmshType)
  for (let e = 0; e < 5; e++) {
    assert.deepEqual(Array.from(conn.subarray(e * width, (e + 1) * width)), theirs.get(tags[e]), `${ccx} element ${tags[e]}`)
  }
  gmsh.finalize()
}

test('C3D10 node order matches gmsh writer', () => check('tet', 11, 'C3D10'))
test('C3D20 node order matches gmsh writer', () => check('hex', 17, 'C3D20'))
test('C3D15 node order matches gmsh writer', () => check('prism', 18, 'C3D15'))

test('type table consistent', () => {
  for (const [, [, , nn, nc, perm]] of Object.entries(GMSH_TYPES)) {
    if (!perm) continue
    assert.ok(perm.length <= nn && new Set(perm).size === perm.length)
    assert.deepEqual(perm.slice(0, nc), [...Array(nc).keys()], 'corner nodes keep their order')
  }
})

test('face table counts shared faces exactly', () => {
  const t = new FaceTable(4)
  const a = sortedKey([5, 2, 9])
  const s1 = t.add(...a, 0)
  const s2 = t.add(...sortedKey([9, 5, 2]), 1)
  const s3 = t.add(...sortedKey([2, 5, 9, 11]), 2)
  assert.equal(s1, s2)
  assert.notEqual(s1, s3)
  assert.equal(t.count[s1], 2)
  assert.equal(t.first[s1], 0)
  assert.equal(t.find(...sortedKey([1, 2, 3])), -1)
  // many keys: no collisions lose information
  const big = new FaceTable(100_000)
  for (let i = 1; i <= 100_000; i++) big.add(0, i, i + 1, i + 2, i)
  for (let i = 1; i <= 100_000; i++) assert.equal(big.count[big.find(0, i, i + 1, i + 2)], 1)
})

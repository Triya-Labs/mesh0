// Replays a gmsh call trace recorded from the native mesh0 workers (record_trace.py) against gmsh-wasm
// and compares every result. Runtime-agnostic: used by run-node.mjs and by the browser page.

const PATH_PARAMS = new Set(['fileName'])

function flatten(v, out) {
  if (v === null || v === undefined) return out
  if (typeof v === 'string') out.push(v)
  else if (typeof v === 'number' || typeof v === 'bigint') out.push(Number(v))
  else if (typeof v === 'boolean') out.push(v ? 1 : 0)
  else if (Array.isArray(v) || ArrayBuffer.isView(v)) for (const x of v) flatten(x, out)
  else if (typeof v === 'object') for (const x of Object.values(v)) flatten(x, out)
  return out
}

function fsum(xs) {
  // Neumaier summation, close enough to Python's math.fsum for fingerprints
  let s = 0, c = 0
  for (const x of xs) {
    const t = s + x
    c += Math.abs(s) >= Math.abs(x) ? (s - t) + x : (x - t) + s
    s = t
  }
  return s + c
}

function fingerprint(v) {
  const flat = flatten(v, [])
  const nums = flat.filter((x) => typeof x === 'number')
  const strs = flat.filter((x) => typeof x === 'string')
  const fp = { n: nums.length, sum: fsum(nums), abs: fsum(nums.map(Math.abs)) }
  if (strs.length) fp.str = strs
  return fp
}

function compare(native, wasm) {
  if (!native) return 'n/a'
  if (native.n !== wasm.n) return 'differs'
  if (JSON.stringify(native.str ?? []) !== JSON.stringify(wasm.str ?? [])) return 'differs'
  const tol = (a, b) => Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a), Math.abs(b))
  if (tol(native.sum, wasm.sum) && tol(native.abs, wasm.abs)) return 'same'
  const close = (a, b) => Math.abs(a - b) <= 1e-4 * Math.max(1, Math.abs(a), Math.abs(b))
  return close(native.sum, wasm.sum) && close(native.abs, wasm.abs) ? 'close' : 'differs'
}

// every measure mesh0's quality.py asks gmsh for
const QUALITIES = ['minSICN', 'gamma', 'volume', 'minEdge', 'maxEdge', 'minSJ', 'outerRadius', 'minDetJac', 'maxDetJac']

/** Same as mesh_summary() in record_trace.py: values from the mesh gmsh-wasm itself produced. */
export function meshSummary(gmsh) {
  const { elementTypes, elementTags } = gmsh.model.mesh.getElements(3)
  const tags = elementTags.flat()
  if (!tags.length) return {}
  const { nodeTags, coord } = gmsh.model.mesh.getNodes()
  const bb = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity]
  for (let i = 0; i < coord.length; i++) {
    bb[i % 3] = Math.min(bb[i % 3], coord[i])
    bb[3 + (i % 3)] = Math.max(bb[3 + (i % 3)], coord[i])
  }
  const s = {
    elements3d: tags.length,
    byType: Object.fromEntries(elementTypes.map((t, i) => [gmsh.model.mesh.getElementProperties(t).elementName, elementTags[i].length])),
    nodes: nodeTags.length,
    nodeBBox: bb,
    cadVolume: fsum(pairs(gmsh.model.occ.getEntities(3).dimTags).map(([, v]) => gmsh.model.occ.getMass(3, v).mass)),
  }
  for (const q of QUALITIES) {
    // per element type, like quality.py, with the tags of this mesh
    const v = elementTags.flatMap((g) => gmsh.model.mesh.getElementQualities(g, q).elementsQuality)
    s[q] = { min: v.reduce((a, b) => Math.min(a, b), Infinity), mean: fsum(v) / v.length, sum: fsum(v), below01: v.filter((x) => x < 0.1).length }
  }
  return s
}

function pairs(flat) {
  const out = []
  for (let i = 0; i < flat.length; i += 2) out.push([flat[i], flat[i + 1]])
  return out
}

// calls whose result legitimately depends on the mesher/version; everything after them is compared by value
const MESHING = new Set(['model.mesh.generate', 'model.mesh.classifySurfaces'])

function index(descriptor) {
  const m = new Map()
  for (const fn of descriptor.functions) m.set([...fn.path, fn.js].join('.'), fn)
  return m
}

function resolve(api, path) {
  return path.split('.').reduce((o, k) => o?.[k], api)
}

function mkdirs(FS, file) {
  const dir = file.slice(0, file.lastIndexOf('/'))
  if (dir) FS.mkdirTree(dir)
}

/**
 * @param gmsh      the object returned by `await initialize()` from @loumalouomega/gmsh-wasm
 * @param descriptor gmsh-descriptor default export (argument names and kinds)
 * @param trace     parsed trace.json
 * @param files     map of host path -> Uint8Array for every file the trace reads
 * @param opts.threads override General.NumThreads / Mesh.MaxNumThreads* (null keeps the recorded value)
 * @param opts.options  {optionName: value} overrides applied to the recorded option.setNumber calls
 */
export function replay(gmsh, descriptor, trace, files, opts = {}) {
  const fns = index(descriptor)
  const tally = { same: 0, close: 0, differs: 0, 'n/a': 0 }
  const diffs = []
  const timings = new Map()
  const outputs = {}
  let summary = {}
  let meshed = false
  let prev = null // { call, res } of the previous call, for the one data-dependent argument below
  const t0 = performance.now()

  for (const [i, call] of trace.calls.entries()) {
    const fn = fns.get(call.fn)
    const impl = resolve(gmsh, call.fn)
    if (!fn || !impl) throw new Error(`#${i} ${call.fn}: not available in gmsh-wasm`)

    const args = []
    for (const a of fn.args) {
      if (a.output || a.kind === 'iargcargv') continue
      let v = call.args[a.name]
      if (a.kind === 'ivectorpair' && Array.isArray(v)) v = v.flat()
      if (opts.options && call.fn === 'option.setNumber' && a.name === 'value' && call.args.name in opts.options) v = opts.options[call.args.name]
      if (opts.threads != null && call.fn === 'option.setNumber' && /^(General\.NumThreads|Mesh\.MaxNumThreads[123]D)$/.test(call.args.name) && a.name === 'value') v = opts.threads
      args.push(v)
    }
    // geometry_io.load_geometry (STL branch) builds the volume from the classified surfaces it just listed:
    // addSurfaceLoop([t for _, t in getEntities(2)]). Classification of a discrete mesh can legitimately differ,
    // so feed this run's own list forward instead of the native tags.
    if (call.fn === 'model.geo.addSurfaceLoop' && prev?.call.fn === 'model.getEntities' && prev.call.args.dim === 2 && prev.res
        && call.args.surfaceTags.length * 2 === prev.call.result.n) {
      args[0] = pairs(prev.res.dimTags).map(([, t]) => t)
    }
    for (const a of fn.args) {
      if (!PATH_PARAMS.has(a.name) || a.output) continue
      const p = call.args[a.name]
      mkdirs(gmsh.FS, p)
      if (call.fn !== 'write' && files[p]) gmsh.FS.writeFile(p, files[p])
    }

    if (call.fn === 'finalize' && !Object.keys(summary).length) summary = meshSummary(gmsh)

    const t = performance.now()
    let res, err = null
    try {
      res = impl(...args)
    } catch (e) {
      err = String(e?.message ?? e)
    }
    const dt = (performance.now() - t) / 1000
    const agg = timings.get(call.fn) ?? { calls: 0, wasm: 0, native: 0 }
    agg.calls++; agg.wasm += dt; agg.native += call.t
    timings.set(call.fn, agg)

    prev = { call, res: err === null ? res : null }

    if (call.error !== undefined || err !== null) {
      // the native worker may have caught and handled an exception; the replay must fail the same way
      const ok = call.error !== undefined && err !== null
      const verdict = ok ? 'same' : meshed ? 'mesh-dependent' : 'differs'
      tally[verdict] = (tally[verdict] ?? 0) + 1
      if (MESHING.has(call.fn)) meshed = true
      if (!ok) diffs.push({ i, fn: call.fn, args: summarizeArgs(call.args), verdict, native: call.error ?? 'ok', wasm: err ?? 'ok' })
      continue
    }
    const fp = fingerprint(res)
    let verdict = compare(call.result, fp)
    // after generate() the mesh itself may legitimately differ (gmsh versions), and later getters
    // receive the native mesh's element tags, so they are compared through meshSummary() instead
    if (meshed && verdict === 'differs') verdict = 'mesh-dependent'
    if (MESHING.has(call.fn)) meshed = true
    tally[verdict] = (tally[verdict] ?? 0) + 1
    if (verdict !== 'same') diffs.push({ i, fn: call.fn, args: summarizeArgs(call.args), verdict, native: call.result, wasm: fp })
    if (call.fn === 'write') {
      const p = call.args.fileName
      outputs[p] = gmsh.FS.readFile(p).byteLength
    }
  }

  const byFn = [...timings.entries()].map(([fn, v]) => ({ fn, ...v })).sort((a, b) => b.wasm - a.wasm)
  return {
    worker: trace.worker, step: trace.step, calls: trace.calls.length,
    nativeGmsh: trace.gmsh, nativeGmshSeconds: trace.gmsh_seconds,
    wasmGmshSeconds: byFn.reduce((s, x) => s + x.wasm, 0), wasmWallSeconds: (performance.now() - t0) / 1000,
    tally, diffs, byFn, outputs, nativeSummary: trace.summary, wasmSummary: summary,
  }
}

function summarizeArgs(args) {
  const s = JSON.stringify(args)
  return s.length > 160 ? s.slice(0, 157) + '...' : s
}

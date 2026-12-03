# Root cause: frontend and PWA (lane 3B)

Analysed commit: **`03b08b9`** (integration branch `claude/project-thread-car9xq` after Gate 2). All `file:line`
pointers refer to that commit. Application code was not modified; hypotheses were checked with throw-away scripts
(Node on the same gmsh-wasm package the PWA ships, and Chromium through the lane 1C harness). The probe snippets are
quoted inline so each conclusion can be re-checked.

Scope: PWA-only failures and Server vs PWA divergences (F-17, F-24/F-31, F-26, F-30, F-33, F-34, F-35, F-36, F-38–F-41,
the PWA side of F-37), harness gap H-1, and testability gaps. Engine logic shared by both modes (F-37 thresholds, the
STL hang, F-42) is lane 3A's; where a divergence has a shared root it is cross-referenced, not repeated.

## Summary

| Group | Findings | Root cause (one line) | Both modes? | Severity (§7) | Effort | Status |
| --- | --- | --- | --- | --- | --- | --- |
| G1 | **F-30** | HXT in gmsh-wasm traps ("memory access out of bounds") on E02 with the PWA's forced `threads: 1`; in Chromium the trap takes down the whole renderer, so the existing HXT→Delaunay retry never runs | PWA only | **P0** | M | confirmed (cause of the trap inside HXT: unconfirmed) |
| G2 | **F-33** (+ hover marker) | Node mode indexes the un-indexed skin soup with `faceIndex`, but `computeBoundsTree()` has added and re-sorted an index, so `faceIndex` points at an unrelated triangle | both (UI code) | P1 | S | confirmed |
| G3 | **F-41** | The `.m0b` viewer buffer (≈ 77 B/element) is stored in IndexedDB as one `ArrayBuffer`; Chromium caps one serialized value at 127 MiB. `.inp` already goes in as a `Blob` and is fine | PWA only | P1 | S | confirmed |
| G4 | **F-24 / F-31** | The user-facing `.msh` is gmsh-wasm's binary master: wasm32 `size_t` = 4, so 64-bit gmsh rejects it | PWA only | P1 | S | confirmed |
| G5 | **F-34** | Opening the right-click menu moves the pointer off the canvas; R3F fires `pointerout`, which clears `pickStack` before "Select other" runs | both (UI code) | P2 | S | confirmed (code + lane evidence) |
| G6 | **F-36** | Per-body colour/opacity live only in `display.bodyStyles`; `openProject` resets `display`, and nothing persists it | both (UI code) | P2 | S–M | confirmed |
| G7 | **F-35** | Histogram counts are binned on float64 values; isolation filters the float32 `q_*` buffer, so values just below a bin edge round onto it | both (shared engine + UI) | P3 | S | confirmed |
| G8 | **F-17, F-38, F-39**, PWA side of F-40 | STL topology comes from `classifySurfaces` with identical arguments in both twins; gmsh 4.15.2 (server) and gmsh-wasm 5.0 classify the same STL differently | divergence (version) | P2 | M | confirmed for D01 |
| G9 | **F-37** (PWA side), **F-26** | PWA always meshes with 1 thread and a different gmsh version, so meshes differ from the server's; verdicts sitting on a gate threshold flip. F-26 is within this noise | divergence | P2 / P3 | – | contributing factor; thresholds are 3A |
| H-1 | harness | `Driver.exportText` decodes every format as UTF-8 text in both drivers, so binary `.msh` is corrupted | harness only | – (not a product bug) | S | confirmed |
| N-1 | new, side finding | gmsh-wasm with `threads: 4` in the browser stalls in 1D meshing (pthreads); not reachable today because `localApi` forces 1 thread | PWA only | P3 | – | observed once |

Out of scope but checked: offline / service worker behaviour has no defect (2E: all 7 offline-core geometries match the
online preview exactly, no network requests, survive an offline reload); `sw.js` and `vite.config.ts` precache and
isolation logic read correctly. Out-of-date marks, diagnostics card, shortcuts and views passed in 2D and need no root
cause.

---

## G1 — F-30: PWA tab crashes meshing E02 v1 at default settings (P0)

**What the tests saw.** `quality_export/sweep/E02/pwa` and `pwa_parity/scenario/E02-v1/pwa`: import succeeds, the
mesh step dies with `page.evaluate: Target crashed` (4/4 fresh contexts). Server meshes the same part in 0.8 s.

**Reproduction and evidence (this lane).**

1. Chromium via the harness (`pwaDriver`, E02 v1 STEP, project defaults): crash 1.3 s after the mesh job starts.
   * Page JS heap sampled every 250 ms over CDP `Performance.getMetrics`: flat at **13–14 MB used / 22 MB total** up to the
     crash. The main thread is not out of memory.
   * Worker lifecycle: the engine worker starts, gmsh-wasm spawns its 4 pthread workers (`gmsh-core.mjs`), all five close
     within 2 ms, then the page `crash` event fires.
   * gmsh log relayed from the worker (patched `window.Worker` to echo `{type:'gmsh'}` messages to the console) ends with:
     ```
     Info    : 3D Meshing 3 volumes with 3 connected components
     Info    : Delaunay of        588 points on   1 threads - mesh.nvert: 4
     ...
     Info    : Improving        129 tet. on   1 thrd (S & ER)
     ...
     Info    : Improving          1 tet. on   1 thrd (S & ER)
     <renderer gone>
     ```
2. Node, same gmsh-wasm package and the same settings (`runMesh` from `apps/web/src/engine/mesh.ts`), `threads: 1`:
   HXT throws at exactly the same point, and the engine retries with Delaunay and succeeds (5,414 elements). The
   retry warning names the error:
   `HXT could not mesh this geometry (memory access out of bounds); retrying with the Delaunay algorithm.`
   With `threads: 4` in Node, HXT meshes the three volumes one by one (`on 4 thrd`) and succeeds without a retry.
3. Bisection in Chromium (engine worker created directly in the dev page, one fresh context per variant):

   | Variant (global_settings) | Result |
   | --- | --- |
   | `hxt`, `threads: 1` (what `localApi` sends) | **renderer crash** after 2.0 s |
   | `hxt`, `threads: 1`, `element_order: 1` | **renderer crash** after 1.9 s (not the high-order step) |
   | `delaunay`, `threads: 1` | succeeds, 5,414 elements, 2.5 s |
   | `hxt`, `threads: 4` | no crash, but stalls in 1D meshing until the 90 s probe timeout (N-1) |

**Root cause.**

* `apps/web/src/local/localApi.ts:160-161` forces `threads: 1` for every browser job. With one thread, gmsh's HXT
  path meshes all volumes in one pass ("3 volumes with 3 connected components") and its optimisation pass ("Improving …
  (S & ER)") performs an out-of-bounds wasm memory access on this geometry.
* `apps/web/src/engine/mesh.ts:488-493` and `:674-690` are built to absorb exactly this: the trap surfaces as a JS
  `RuntimeError`, becomes `VolumeMeshError`, and the job is retried with Delaunay. That works in Node. In Chromium the
  trap is not delivered as a catchable exception; the renderer process (which hosts the dedicated worker and its
  pthread workers) is killed, so the retry never runs and the whole tab is lost, including unsaved UI state.
* Why the trap is fatal in Chromium but catchable in Node is **unconfirmed** (likely the pthreads build's shared memory
  plus Chromium's handling of a trap in a worker). It does not matter for the fix: any HXT trap in the browser is a tab crash.

**Server vs PWA.** PWA only. The Python worker runs native HXT with 4 threads by default (`services/mesher/mesh0_mesher/worker/mesh_worker.py`)
and the twin retry logic is never needed here.

**Fix direction.**
1. Short term (S): in the PWA, do not run HXT when it can trap. Either default `algorithm_3d` to `delaunay` in
   `meshRequest` (`localApi.ts:158-167`) for multi-volume models, or always in the browser. Delaunay meshed E02 in
   2.5 s on one thread. HXT on one wasm thread has little speed advantage (the comment at `localApi.ts:160` already
   says OpenMP threads do not help).
2. Medium term (M): rebuild or upgrade gmsh-wasm with `-sASSERTIONS`/`SAFE_HEAP` to locate the HXT out-of-bounds access, and
   report it upstream. Keep the Delaunay fallback for HXT failures that are catchable.
3. Keep a regression row: the existing sweep row is enough.

**Acceptance test.** `MESH0_QA_MODES=pwa tests/agentic/run.sh quality_export --grep 'sweep/E02/'` and
`tests/agentic/run.sh pwa_parity --grep "parity E02-v1"` pass (no `Target crashed`, element count within 10 % of server).

**Severity.** P0 confirmed (crash, whole tab).

---

## G2 — F-33: Node mode picks the wrong node (P1)

**What the tests saw.** Clicking A01's front face (y = 0) at (37, 0, 61) returns node 820 at (0, 91.5, 32.3), 103 mm
away; the id and coordinates match the deck's `*NODE` line, so the panel looks right while naming the wrong node. Same
in perspective, orthographic and server mode (`ui/view/node-mode/A01`, `ui/view/node-mode-ortho/A01`,
`ui/server/node-mode/A01`).

**Root cause.** `apps/web/src/components/viewport/MeshSkin.tsx`

* `:94-99` builds the skin as a **non-indexed** triangle soup (vertex `3t+k` is corner `k` of triangle `t`).
* `:136-139` calls `geometry.computeBoundsTree()` when node mode is on. three-mesh-bvh 0.9.16 adds an index to a
  non-indexed geometry (`ensureIndex`) and **re-sorts that index** while building the tree
  (`node_modules/three-mesh-bvh/src/core/build/geometryUtils.js:30`, `MeshBVH.js:156-192`, `setIndex: true` by
  default). Raycasts then report `faceIndex` as the triangle's position in the sorted index.
* `:150-153` (`nearestCorner`) reads corners at `faceIndex*3 … faceIndex*3+2` of the position array, and `:172-174`
  maps the same `faceIndex` into `skinTris`. Both assume the original order, so both pick a triangle elsewhere on the
  model. The hover marker (`:159`) is wrong for the same reason.
* The cut / isolate path (`candidates = null`) searches all nodes but around the wrong corner, so it fails the same way.
* Contrast: CAD face picking in `CadModel.tsx:196` reads `index.getX(hit.faceIndex * 3)`, which is correct after the BVH
  re-sort. That is why face selection works and node selection does not.

**Proof (Node, three 0.186 + three-mesh-bvh 0.9.16).** A 20 × 20 grid soup, ray at (3.3, 15.6):
```
before BVH: faceIndex 151  soup corner [3, 15]
after  BVH: index set? true  faceIndex 278  soup corner (MeshSkin assumption) [6, 19]  face.a corner [3, 15]
```

**Server vs PWA.** Both: viewer code, independent of the backend.

**Fix direction (S).** Use `hit.face.a / b / c` (indices into the position attribute, valid with or without an index) for
the corner search, and map soup vertex → skin triangle with `Math.floor(vertex / 3)` instead of `faceIndex`. Or build the
BVH with `computeBoundsTree({ indirect: true })` so the geometry keeps its order. Add a unit test that picks a node on a
BVH'd soup.

**Acceptance test.** `tests/agentic/run.sh ui --grep "standard|node-mode"` and `tests/agentic/run.sh ui --grep "ui/server"`
(picked node within one element size of the click).

**Severity.** P1 confirmed. A user reading node ids for boundary conditions gets a wrong id that looks valid, so it is close to P0
("wrong result silently presented as valid"). Recommend P1 with priority in the first fix wave.

---

## G3 — F-41: PWA cannot store ~2 M-element meshes (P1)

**What the tests saw.** `pwa_parity/perf/F03/x0.15/pwa`: meshing runs for 157 s, then `Post-processing failed: The
serialized keys and/or value are too large (size=151914214 bytes, max=133169152 bytes)`. The server writes the same mesh
(1.97 M elements, 2.8 M nodes) in 86 s.

**Root cause.**

* `apps/web/src/local/localApi.ts:299` stores `result.buffer` (the `.m0b` viewer buffer) with
  `db.put('blobs', …, ArrayBuffer)` (`local/db.ts:36`). Chromium serializes an `ArrayBuffer` value inline and rejects any
  value over 133,169,152 bytes (127 MiB, its IndexedDB IPC limit).
* The `.m0b` size follows from `engine/mesh.ts:631-648`: nodes 12 B/node; per element `conn` 16 B + nine `q_*` float32
  metrics 36 B + `q_gate` 4 B + `elemBody` 4 B = 60 B/element, plus the skin. For F03 × 0.15: 2.80 M × 12 + 1.97 M × 60
  ≈ 151.5 MB, matching the reported 151,914,214 bytes. The ceiling is therefore about **1.9 M linear-tet elements**
  (fewer for meshes with more nodes per element).
* `.inp` is not affected: `engine/worker.ts:71` already wraps it in a `Blob`, which Chromium stores out of line with no
  such cap, and `exportBlob` (`localApi.ts:380-385`) already reads both `Blob` and `ArrayBuffer` values back. The
  `.msh` master (`localApi.ts:301`) is stored as an `ArrayBuffer` too and will hit the same cap on larger meshes.
* The failure comes after the full meshing time, so the user loses 2–3 minutes of work. The error is shown, so it is not silent.

**Server vs PWA.** PWA only (the server writes files).

**Fix direction (S).** Store `.m0b` and `.msh` as `new Blob([buffer])` like `.inp`, and read them back with
`await blob.arrayBuffer()` wherever `mesh.m0b` is loaded. Optionally (M) drop recomputable `q_*` buffers or quantise
them to cut the ~36 B/element. Also check the estimate before meshing: refuse up front when the estimated `.m0b`
exceeds the browser's storage quota.

**Acceptance test.** `tests/agentic/run.sh pwa_parity --grep "perf F03"`: the x0.15 rung succeeds in the PWA. Add a
`db.put` round trip of a 150 MB Blob to the engine tests.

**Severity.** P1 confirmed (capacity ceiling with a clear error).

---

## G4 — F-24 / F-31: PWA `.msh` unreadable by 64-bit gmsh (P1)

**What the tests saw.** `mesh_controls/msh_export/A06/native_gmsh_reads/pwa` and `quality_export/sweep/A01_step/pwa`:
`Binary file has sizeof(size_t) = 4, not matching machine sizeof(size_t) = 8`.

**Root cause.** `apps/web/src/engine/mesh.ts:617-624` writes the master `.msh` with `Mesh.Binary = 1`, MSH 4.1. Binary
MSH 4.1 records the writer's `sizeof(size_t)`, which is 4 in the wasm32 build. `localApi.ts:301` stores this file and
`exportBlob` (`localApi.ts:380-385`) returns it as the user's `.msh` download, unchanged. Desktop gmsh, the gmsh
Python API and meshio (all 64-bit) refuse it. Reproduced in Node:
```
$MeshFormat
4.1 1 4          <- gmsh-wasm, binary, size_t = 4
python3 gmsh 4.15.2: Error: Binary file has sizeof(size_t) = 4, not matching machine sizeof(size_t) = 8
```
The derived vtk/unv/bdf exports are fine: `exportMesh` (`mesh.ts:703-716`) reads the master back inside the same wasm
build and writes ASCII.

**Server vs PWA.** PWA only. The Python twin (`mesh_worker.py:627`) writes the same options natively, with size_t = 8.

**Fix direction (S).** Keep the binary master internal. Serve `.msh` downloads through `exportMesh` with
`Mesh.Binary = 0` (ASCII 4.1), or write the master as MSH 2.2 binary, which has no `size_t` fields. Add `msh` to the formats
derived on demand in `exportBlob`.

**Acceptance test.** `tests/agentic/run.sh mesh_controls --grep "msh_export/A06"` and
`tests/agentic/run.sh quality_export --grep "sweep/A01_step/"` (`export.msh` row `source: msh`).

**Severity.** P1 confirmed.

---

## G5 — F-34: right-click "Select other" does nothing (P2)

**What the tests saw.** `ui/select/behind/B05`: the stack under the cursor is `[2, 5]` when the menu opens, the item is
enabled, after the click the stack is `[]` and the selection is unchanged. The N key works.

**Root cause.**

* `components/viewport/Viewport.tsx:174-188, 202`: the menu is an absolutely positioned DOM sibling of the `<Canvas>`.
  Moving the pointer onto it leaves the canvas, and R3F fires `onPointerOut` on the face mesh.
* `components/viewport/CadModel.tsx:226` (`onOut`, wired as `onPointerOut` at `:252`, `:257`, `:262`) calls `setPickStack([])`.
* `components/viewport/SelectionMenu.tsx:35` then runs `selectOther` (`store/workspace.ts:400-405`), which reads the
  now-empty `pickStack`; `lib/selectionTools.ts:294-295` returns `null`. A "Nothing else under the cursor" toast is the
  only effect. The `disabled` flag at `SelectionMenu.tsx:35` was computed from the stack at render time, so the item looked enabled.
* The N shortcut (`pages/Workspace.tsx:142`) works because the pointer is still over the canvas.

**Server vs PWA.** Both (UI code).

**Fix direction (S).** Snapshot `pickStack` when the context menu opens (in `useSelectionMenu` or `SelectionMenu` on mount)
and pass it to `selectOther`, or have `onOut` keep the stack while a menu is open.

**Acceptance test.** `tests/agentic/run.sh ui --grep "ui/select/behind"`.

**Severity.** P2 confirmed.

---

## G6 — F-36: per-body colour and transparency lost on reload (P2)

**Root cause.** `store/workspace.ts:52` keeps `bodyStyles` inside `DisplayState`. `setBodyStyle` (`:425-433`) writes only
the store. `openProject` (`:260-267`) resets `display: { ...defaultDisplay }` (`:205`), and neither the `Project` model
(`lib/types.ts:354-365`) nor `localStorage` holds the styles. Hidden bodies (`hiddenBodies`) are lost the same way,
which may be intended.

**Server vs PWA.** Both. The style was never sent to either backend.

**Fix direction (S–M).** Decide which display state belongs to the project. Persist `bodyStyles`, keyed by body
fingerprint rather than tag so they survive re-heal and replace, as a `display` field on the project (both backends: a
schema field in `services/mesher` and its local twin), or per-project in `localStorage` like `mesh0.density`
(`components/workspace/Inspector.tsx:361-372`) if it should stay per-device.

**Acceptance test.** `tests/agentic/run.sh ui --grep "body-colour"`.

**Severity.** P2 (lost user state, cosmetic). Unchanged.

---

## G7 — F-35: histogram bin isolates 3 more elements than its label (P3)

**Root cause.** The bin counts are computed on float64 values: TS `engine/quality.ts:218-219`
`floor((clamp(v) − lo) / w)`, Python `worker/quality.py:198-199` `np.histogram`. The viewer isolates by filtering the
float32 buffer `q_<metric>` (`engine/mesh.ts:640`, `mesh_worker.py:644`) with `lib/gates.ts:17-25`
`binRange`/`inRange`. Reproduced on A01 in Node:
```
min_angle bin 9  [40.5, 45)  label 4334  isolated 4331   f32 values at the edge: 45, 45.0000916, 45, 45 ...
min_angle bin 10 [45, 49.5)  label 4770  isolated 4773
```
Three tets whose float64 min angle is just below 45° round to exactly 45.0 in float32 and move one bin up. Same numbers
as the lane saw.

Code-reading note (unconfirmed, not observed): `NaN` metrics are written as `0` into `q_*` but excluded from the counts,
so isolating the first bin could also include degenerate elements the label does not count.

**Server vs PWA.** Both (shared design, twins in `quality.py` / `quality.ts` and `mesh_worker.py` / `mesh.ts`).

**Fix direction (S).** Compute the counts from the same float32-rounded values (`Math.fround` / `astype(np.float32)`
before binning), or store a per-element bin index buffer and isolate by index.

**Acceptance test.** `tests/agentic/run.sh ui --grep "histogram"`.

**Severity.** P3 confirmed.

---

## G8 — F-17, F-38, F-39 (and PWA side of F-40): STL topology and mesh divergence (P2)

**Root cause.** Both twins reconstruct STL topology with the same call and the same arguments:
`engine/geometryIo.ts:146-149` and `worker/geometry_io.py:154-157`, `classifySurfaces(40°, true, true, π)` then
`createGeometry()`. The difference is the gmsh version. Reproduced on `D01_bar_format_parity.stl` (24,022 triangles):

| Build | faces / edges / vertices |
| --- | --- |
| native gmsh 4.15.2 (server) | 32 / 76 / 46 |
| gmsh-wasm 5.0 (PWA) | 18 / 44 / 29 |
| manifest (CAD truth) | 7 / 15 / 10 |

Neither matches the CAD truth. Faceting noise makes the 40° classification over-split curved regions, and the two
versions split them differently. F-39 (D05 closed: 357 k vs 252 k elements) follows: different discrete faces give
different boundary sizes. F-38 (D01 STL server mesh timeout) and F-40 (leaky STL: server hang, PWA "1 face / 2
elements" without an error) share the engine path; the hang and the missing "not closed" warning are lane 3A's
(see F-16 / F-8 there).

**Fix direction (M).** Pin one gmsh version for both modes (the version gap also feeds G9), or make parity on mesh
input explicit: run the same classification with the same version server-side for STL. Separately (3A) handle open
shells and report the classified face count against the input's sharp-edge count.

**Acceptance test.** `tests/agentic/run.sh pwa_parity --grep "parity D01-stl"`, `--grep "parity D05"`, and
`tests/agentic/run.sh import_healing --grep "stl"`.

**Severity.** P2 (parity). F-40's PWA "no error" half is P1 and belongs with 3A's STL group.

---

## G9 — F-37 (PWA side) and F-26: meshes differ between modes by construction

**Root cause (contributing).** The PWA always meshes with one thread (`localApi.ts:160-161`), on gmsh-wasm 5.0. The
server uses the project's `threads` (default 4) on gmsh 4.15.2. HXT's output depends on both, and in the PWA HXT is
sometimes replaced by Delaunay after a caught failure (G1 mechanism) or the sliver check (`mesh.ts:515`). So the two modes never
produce the same mesh, and a gate verdict that sits on a threshold flips between modes and between runs. The
threshold sensitivity itself (why B01, B05, C02 … land on a gate edge) is lane 3A's F-37 analysis.

F-26 (PWA region median 1.42 h against a 1.4 h band) is within this noise. On the same box region the server's median
is 2.79 and the PWA's 2.76; on the sphere region 2.76 vs 2.83. Not a product defect: **reclassify as oracle tolerance (P3)** and
widen the band to the server/PWA spread, or grade both modes against the same band.

**Fix direction.** Make the verdict robust (3A). For parity, record `threads`, algorithm actually used and gmsh version in
the mesh summary so a divergence can be explained from the result alone.

**Acceptance test.** `tests/agentic/run.sh pwa_parity --grep "parity"` (verdict rows), `tests/agentic/run.sh mesh_controls --grep "regions/A01"`.

---

## H-1 — `Driver.exportText` corrupts binary `.msh` (harness bug, not product)

`tests/agentic/harness/drivers.ts:40` types `exportText(…, fmt: 'inp' | 'msh' | 'vtk'): Promise<string>`. The server
driver (`:176`) uses `res.text()` and the PWA driver (`:316-334`) `blob.text()`. Both UTF-8 decode the bytes, which
replaces invalid sequences in binary `.msh` and changes its length. The product's downloads are byte-exact (`exportBlob`
returns the stored Blob). Lanes 2B/2C worked around it by fetching bytes themselves.

**Classification:** harness bug. **Fix (S, lane 1C ownership):** add `exportBytes(pid, mid, fmt): Promise<Uint8Array>`
(server `arrayBuffer()`, PWA `blob.arrayBuffer()` returned as base64) and restrict `exportText` to text formats.
Acceptance: `tests/agentic/run.sh harness`.

## N-1 — gmsh-wasm with `threads > 1` stalls in the browser (side finding, P3)

In the G1 bisection, `threads: 4` in a Chromium worker stalled in 1D meshing for 90 s (Node completes the same job with 4
threads in 2.3 s). Today `localApi.ts:161` forces one thread, so users cannot reach this. Recorded so nobody removes that
override without testing. Observed once, not investigated further.

---

## Testability gaps (P3)

The app exposes three `data-testid`s (`active-mesh-stale`, `mesh-out-of-date`, `diagnostics-card`). Lane 2D reached
everything else through visible text, aria labels or projected canvas clicks (`tests/agentic/suites/ui/README.md`,
`ui_lib.ts` `MISSING_SELECTORS`). The ones that cost the most and would make the suites robust:

| Gap | Where | Suggested hook |
| --- | --- | --- |
| Histogram bins are anonymous SVG `<rect>`s | quality metric card (Dock) | `data-testid="hist-bin"` + `data-metric`, `data-bin`, `data-count` |
| Metric cards found by label text | quality panel | `data-testid="metric-card" data-metric="<name>"` |
| Body rows in the outline found by name | outline tree | `data-body-tag` |
| Body colour / transparency controls (slider is unlabeled) | Inspector body panel | `aria-label="Body transparency"`, `data-testid` on both |
| Mass properties parsed from text | Inspector mass rows | `data-testid="mass-<field>"` with a raw `data-value` |
| Physics presets, expand / invert tools, retry menu items | Inspector, context menu | `data-action="<id>"` matching `lib/shortcuts.ts` action ids |
| Mesh list rows have no stale marker | mesh list | `data-mesh-id`, `data-stale` |
| Canvas entities have no DOM | viewport | a dev/QA-only `window.__mesh0QA.pick(dim, tag)` → screen point (or expose `viewBridge` there), and the `pickStack` / `pickedNodes` already in the store |
| PWA `.m0b`, `.msh` only through `download()` | localApi | `__mesh0QA` already exposes `api`; add `exportBytes` (see H-1) |

`window.__mesh0QA` currently exists only in the harness's own build (`tests/agentic/harness/build_pwa.ts`). Shipping a
guarded equivalent in the app (enabled by a query flag) would let the UI lane drop its `import('/src/store/workspace.ts')`
reads, which only work on the Vite dev server.

## Probe snippets used

* F-30 browser bisection: engine worker created directly in the dev page,
  `new Worker(new URL('/src/engine/worker.ts', location.origin), { type: 'module' })`, posted
  `{ kind: 'mesh', filename, source, settings, bodyNames: {}, meshName, units: 'mm' }` with the project's default settings
  and the overrides in the G1 table; `page.on('crash')` and CDP `Performance.getMetrics` sampled every 250 ms.
* F-30 Node: `runMesh(await newGmsh(), { …E02 v1…, settings: withDefaults(projectSettings) }, emit)` with
  `threads` 1 and 4 (`apps/web/tests/helpers.ts`).
* F-33: three-mesh-bvh raycast on a 20 × 20 soup before and after `computeBoundsTree()` (output above).
* F-35: `runMesh` on A01 defaults, compare `summary.quality[].counts` with `inRange` over `parseM0B(buffer).buffers.q_*`.
* F-24: gmsh-wasm `Mesh.Binary=1`, MSH 4.1 on a unit box, opened with native `gmsh.open()`.
* F-17: `merge` + `classifySurfaces(40°, true, true, π)` + `createGeometry` on D01 STL in both builds.

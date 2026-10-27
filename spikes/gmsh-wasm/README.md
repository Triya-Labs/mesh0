# Spike: the mesh0 pipeline on gmsh-wasm (backend-free / PWA feasibility)

Question: can the gmsh + OpenCASCADE work that `services/mesher` does run in the browser, with no backend?

Method: instead of porting the workers first, the **real** workers are run on native gmsh with every gmsh API
call recorded (`record_trace.py`), and the identical call sequence is replayed against
[`@loumalouomega/gmsh-wasm`](https://github.com/loumalouomega/GMSH-JS) 0.4.0 (`replay.mjs`), in Node and in
headless Chromium inside a module Web Worker on a cross-origin-isolated page with a service worker. Every result
is fingerprinted (count + sum of all returned numbers, strings verbatim) and compared. Because gmsh's meshers
are not bit-reproducible across versions or thread counts, the final meshes are compared by value
(`mesh_summary` / `meshSummary`: element and node counts, CAD volume, summed element volume, SICN and gamma).

## Run it

```bash
pip install -r ../../services/mesher/requirements.txt   # native gmsh 4.15.2 (Linux needs libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1)
npm install
S=../../services/mesher/samples
python3 record_trace.py geometry $S/bracket.step out/native-geometry 1
python3 record_trace.py mesh     $S/bracket.step out/native-mesh 1
python3 record_trace.py mesh     $S/flange.step  out/native-flange-1mm 4 '{"element_order":1,"size_mode":"manual","max_size":1.0}'
# inflation layers (same settings as tests/test_pipeline.py), see "Inflation layers" below
python3 record_trace.py mesh $S/bracket.step out/native-prism-linear 1 '{"global_settings":{"element_order":1,"fineness":0.3},"inflation_controls":[{"scope":"body","entities":[{"dim":3,"tag":1}],"first_layer_thickness":0.4,"growth_rate":1.3,"num_layers":3}]}'
python3 record_trace.py mesh $S/bracket.step out/native-prism-quadratic 1 '{"global_settings":{"element_order":2,"fineness":0.3},"inflation_controls":[{"scope":"body","entities":[{"dim":3,"tag":1}],"first_layer_thickness":0.3,"growth_rate":1.2,"num_layers":2}]}'
python3 record_trace.py mesh $S/bracket.step out/native-graded-faces 1 '{"global_settings":{"element_order":1,"fineness":0.3},"inflation_controls":[{"scope":"faces","entities":[{"dim":2,"tag":1},{"dim":2,"tag":2}],"first_layer_thickness":0.2,"growth_rate":1.2,"num_layers":5}]}'
node run-node.mjs out/native-mesh/trace.json         # replay in Node, prints the report
GMSH_OPTIONS='{"Mesh.Algorithm3D":1}' node run-node.mjs out/native-graded-faces/trace.json   # override a recorded option
OUT=out/wasm-browser-inflation.json node run-browser.mjs native-prism-linear:1 native-prism-quadratic:1 native-graded-faces:1 native-prism-linear:4
node run-browser.mjs                                 # replay in headless Chromium (+ offline rerun), writes out/wasm-browser.json
node serve.mjs                                       # or open http://127.0.0.1:8123/spikes/gmsh-wasm/browser/index.html?trace=native-mesh
```

## Results (bracket.step, defaults: C3D10, fineness 50 %, HXT; 4-core container, Chromium headless)

### Correctness

| Worker | gmsh calls | Identical | Within 1e-4 | Different before meshing | Notes |
| --- | --- | --- | --- | --- | --- |
| geometry (import → heal → topology → small features → display tessellation) | 450 | 421 | 0 | **1** (`getEntityName`) | every topology, area, volume, bbox, normal, adjacency query matches exactly; 28 calls read the display mesh |
| mesh (import → heal → options → physical groups → `generate(3)` → qualities → `.msh` write) | 172 | 144 | 6 | 0 | 22 calls read the generated mesh, compared below |

Final mesh, native gmsh 4.15.2 vs gmsh-wasm (gmsh 5.0.0 dev):

| | native | wasm (browser) | Δ |
| --- | --- | --- | --- |
| C3D10 elements | 12 899 | 12 966 | +0.5 % |
| nodes | 22 512 | 22 587 | +0.3 % |
| CAD volume (OCC) | 94 675.507 | 94 675.507 | identical |
| Σ element volume | 95 022.8 | 95 027.3 | +0.005 % |
| min / mean SICN | 0.099 / 0.778 | 0.241 / 0.779 | |
| min / mean gamma | 0.247 / 0.748 | 0.323 / 0.749 | |

The ±0.5 % spread is the same as native gmsh against itself at different thread counts (12 899 / 12 955 /
12 893 elements at 1 / 2 / 4 threads), so it reflects HXT non-determinism and the 4.15 → 5.0 version gap,
not a WASM defect. Same picture for the 668 k-element flange (667 734 vs 669 616 elements, Σ volume equal to
6 significant figures).

The one real difference: **`getEntityName` returns `""`** in WASM where native returns the STEP/XCAF label
(also all 4 bodies of `housing.step`). mesh0 already falls back to `Body N` for these translator labels, but
it means body names stored in a STEP file would probably be lost: check with a named STEP before relying on it.

### Performance (gmsh time only; the NumPy parts of the workers are not part of the spike)

| Case | Step | native | wasm (Chromium) |
| --- | --- | --- | --- |
| bracket, 1 thread | whole gmsh time of the mesh worker | 0.56 s | 1.92 s |
| | `generate(3)` | 0.38 s | 0.94 s |
| | STEP import + heal | 0.08 s | 0.59 s |
| | 9 × `getElementQualities` | 0.07 s | 0.22 s |
| bracket, geometry worker | whole gmsh time | 1.25 s | 2.72 s |
| flange 1 mm (668 k tets) | `generate(3)`, 1 thread | 5.61 s | 8.06 s |
| | `generate(3)`, 4 threads | **2.14 s** | **7.90 s** |
| | `getElements` (19 calls) | 0.27 s | 1.73–2.40 s |
| module instantiate (41 MB wasm, warm cache) | | – | 0.2–0.9 s |
| wasm heap | bracket / flange | – | 64 MB / 133–198 MB |

* Single-threaded WASM is about **1.4–2.5× slower** than native: fine for the bracket, workable for the flange.
* **Threads do not help in this build.** Native HXT speeds up 2.6× from 1 to 4 threads; WASM does not
  (Node: 2D+3D 5.8 s / 6.9 s / 7.7 s at 1 / 2 / 4 threads). The page is cross-origin isolated and
  `SharedArrayBuffer` is available, so the cause is the build's OpenMP runtime. Until it is fixed, large
  meshes are 3–4× slower than on a 4-core server.
* `getElements` / `getNodes` return plain JS `Array`s copied element by element. That costs 6–9× native on
  large meshes and doubles peak memory. A runtime returning typed-array views/copies of the WASM heap would remove it.

### Inflation layers (bracket.step, Chromium; Node gives the same numbers)

Three cases cover all three inflation paths in `mesh_worker.py`: whole-body prism layers, which go through
`geo.extrudeBoundaryLayer` inward, then `removeEntities`, `addSurfaceLoop` and `addVolume` to rebuild the core,
then a surface mesh and a volume mesh; the same with quadratic elements, which use straight mid-side nodes; and
layers on a subset of faces, which fall back to graded refinement through `Distance`/`Threshold`/`Min` size fields.

| Case | Calls: identical / within 1e-4 / different before meshing | Elements, native → wasm | Σ element volume (CAD 94 675.5) | Node bbox | min gamma, native → wasm | gmsh time, native → wasm |
| --- | --- | --- | --- | --- | --- | --- |
| prism layers, linear, 3 layers | 170 / 1 / 0 | 6 287 C3D4 + 11 766 C3D6 → 6 288 + 11 760 | 95 129.56 → 95 129.55 | 0..120 × 0..70 × 0..32 in both (layers grow inward) | 0.0058 → 0.0058 | 0.80 → 3.24 s |
| prism layers, quadratic, 2 layers | 172 / 1 / 0 | 7 494 C3D10 + 7 844 C3D15 → 7 482 + 7 840 | 95 129.56 → 95 129.55 | identical | 0.192 → 0.192 | 1.62 → 3.93 s |
| graded refinement (faces 1, 2) | 165 / 0 / 0 | 8 410 C3D4 → 8 504 | 95 129.56 → 95 129.55 | identical | **0.201 → 0.000** | 0.33 → 1.41 s |

* **Prism layers work in WASM.** Element counts are within 0.15 %. All nine quality measures `quality.py`
  reads (SICN, gamma, minSJ, edges, outer radius, det J, volume) match closely, down to the number of thin
  layer cells below SICN 0.1 (469 native, 470 WASM). Layer tops and the rebuilt core come out with the same
  entity tags (all 170 geometry calls before meshing match), so body-scoped controls and named selections
  still map onto the layer and core volumes.
* **Graded refinement shows a WASM-only defect in HXT.** WASM produces 5–8 near-zero-volume sliver tets
  (gamma < 0.1, smallest volume 0.0013 vs 0.38 native) on every run at 1, 2 and 4 threads, while native
  gmsh 4.15.2 never does at any thread count. It is not the surface mesh: the same replay with
  `Mesh.Algorithm3D` = Delaunay (min gamma 0.300, 8 798 elements; native Delaunay gives 0.300, 8 855) or
  Frontal (0.121) has no slivers, and turning on the Netgen optimiser does not remove them. Either HXT
  behaves differently in this gmsh 5.0 dev build or it differs when compiled to WASM. The mesh worker only
  retries with Delaunay when HXT *fails*, so a port must also check quality after HXT (or default to
  Delaunay) and the issue should be reported upstream with this trace.
* Errors seen in the first replay (`getElementQualities: Unknown element type`) were replay artefacts: after
  meshing, the trace passes the native mesh's element tags, and some of them do not exist in the WASM mesh.
  `meshSummary` therefore re-queries every measure with the WASM mesh's own tags.
* Timing: with layers, gmsh time is 2.4–4× native, the same range as without layers.

### PWA / backend-free

* Runs in a **module Web Worker**, one gmsh instance per job, and `worker.terminate()` after the job: the
  exact equivalent of today's process-per-job isolation, including clearing gmsh's global lock.
* gmsh's terminal log (`Info : Meshing 3D...`) arrives through Emscripten's `print` callback, so the
  existing phase/percent parsing in `jobs.py` can move to the browser unchanged.
* Files go through MEMFS (`FS.writeFile` / `readFile`); `gmsh.write` of the binary `.msh` (1.3 MB) works.
* With the service worker precaching the app, the 41 MB wasm, the sample and the trace, **the bracket mesh
  was regenerated with the network switched off** (`context.setOffline(true)`), with identical results.
* Requires `Cross-Origin-Opener-Policy: same-origin` + `Cross-Origin-Embedder-Policy: require-corp` from the
  host (see `serve.mjs`); cached responses keep them when served by the service worker.

## Not covered

* The NumPy half of the workers (quality metrics beyond gmsh's, skin extraction, `.inp` writer, M0B packing)
  needs porting to TypeScript; the spike only proves the gmsh/OCC half.
* Virtual topology (`setCompound`), sphere/box regions, edge divisions, STL classification, hex
  subdivision and multi-body (housing) inflation with excluded interface faces were not exercised. They are in
  the binding (342 functions) but untested.
* Safari / Firefox, mobile memory limits, and meshes above ~1 M elements.
* Licensing: the package is GPL-2.0-or-later because gmsh is statically linked (see the study).

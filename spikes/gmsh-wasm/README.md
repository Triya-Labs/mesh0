# Spike: the mesh0 pipeline on gmsh-wasm (backend-free / PWA feasibility)

Question: can the gmsh + OpenCASCADE work that `services/mesher` does run in the browser, with no backend?

Method: instead of porting the workers first, the **real** workers are run on native gmsh with every gmsh API
call recorded (`record_trace.py`), and the identical call sequence is replayed against
[`@loumalouomega/gmsh-wasm`](https://github.com/loumalouomega/GMSH-JS) 0.4.0 (`replay.mjs`), in Node and in
headless Chromium inside a module Web Worker on a cross-origin-isolated page with a service worker. Every result
is fingerprinted (count + sum of all returned numbers, strings verbatim) and compared. Because gmsh's meshers
are not bit-reproducible across versions or thread counts, the final meshes are compared by value
(`mesh_summary` / `meshSummary`: element counts by type, node count and bounding box, CAD volume, and the
nine quality measures `quality.py` reads, including summed element volume, SICN and gamma).

## Run it

```bash
pip install -r ../../services/mesher/requirements.txt   # native gmsh 4.15.2 (Linux needs libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1)
npm install
python3 cases.py                                     # record every native trace listed in cases.py (writes out/bracket.stl first)
python3 cases.py hex-linear stl-mesh                 # or just some cases
node run-node.mjs out/native-mesh/trace.json         # replay one trace in Node, prints the report
GMSH_OPTIONS='{"Mesh.Algorithm3D":1}' node run-node.mjs out/native-graded-faces/trace.json   # override a recorded option
node run-browser.mjs                                 # default cases in headless Chromium (+ offline rerun) -> out/wasm-browser.json
OUT=out/wasm-browser-inflation.json node run-browser.mjs native-prism-linear:1 native-prism-quadratic:1 native-graded-faces:1 native-prism-linear:4
OUT=out/wasm-browser-features.json node run-browser.mjs vt-compound:1 vt-compound-delaunay:1 vt-side-faces:1 regions:1 edge-divisions:1 hex-linear:1 hex-quadratic:4 stl-mesh:1 housing-geometry:1 housing-inflation:1 housing-inflation-delaunay:1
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

### Virtual topology, refinement regions, edge divisions, hex, STL, multi-body (Chromium; Node agrees)

Case settings are in `cases.py`. Quality is min gamma for tets and min SICN for hexes (gamma is undefined for
hexes). "Calls" counts gmsh calls whose result is identical / within 1e-4 / different *before* meshing.

| Case | gmsh features exercised | Calls | Elements, native → wasm | Σ element volume | min quality, native → wasm | gmsh time, native → wasm |
| --- | --- | --- | --- | --- | --- | --- |
| `vt-compound` (fillet face 2 + cylinder face 11), HXT | `setCompound` | 140 / 0 / 0 | **fails in both**: HXT "PLC Error: a segment and a facet intersect" | – | – | 1.11 → 1.92 s |
| `vt-side-faces` (faces 3+4, edges 2+3), HXT | `setCompound` dim 1 and 2 | 139 / 0 / 0 | **fails in both**, same HXT error | – | – | 0.35 → 1.27 s |
| `vt-compound-delaunay` | `setCompound` + Delaunay | 149 / 0 / 0 | 7 586 → 7 631 C3D4 | 95 062.4 → 95 055.7 | 0.300 → 0.301 | 0.51 → 1.81 s |
| `regions` (sphere r 15 @ boss, box 20×20×10) | `Ball`, `Box` fields, `Min` | 165 / 0 / 0 | 116 978 → 116 830 | 94 833.3 → 94 833.1 | 0.180 → **0.099** (1 element < 0.1) | 1.51 → 2.90 s |
| `edge-divisions` (35 on edges 2, 13; 0.8 mm on edge 11) | `setTransfiniteCurve`, `Distance`/`Threshold` on curves | 169 / 0 / 0 | 26 366 → 26 243 | 94 944.7 → 94 944.6 | 0.254 → 0.261 | 1.13 → 3.73 s |
| `hex-linear` | `SubdivisionAlgorithm 2` on Delaunay | 151 / 0 / 0 | 32 544 → 32 676 C3D8 | 95 096.1 → 95 094.2 | SICN 0.061 → 0.182 | 1.80 → 3.58 s |
| `hex-quadratic` (4 threads) | subdivision + 20-node serendipity | 150 / 0 / 0 | 30 984 → 30 936 C3D20 | 95 070.6 → 95 066.6 | SICN 0.145 → 0.179 | 8.09 → 20.03 s |
| `stl-mesh` (bracket STL, 25 688 triangles) | `merge`, `classifySurfaces`, `createGeometry`, geo volume | 64 / 0 / 0 | 153 490 → **125 746** | 94 794.1 → 94 804.1 | 0.102 → **0.025** (2 < 0.1) | 5.05 → 7.68 s |
| `housing-geometry` (4 bodies) | `fragment` (conformal assembly) | 622 / 4 / 4 | – | – | – | 0.72 → 1.66 s |
| `housing-inflation` (body 2), HXT | interface-face exclusion → graded refinement on a conformal assembly | 213 / 0 / 0 | 5 408 → 5 393 | 51 969.0 → 51 969.0 (CAD 52 004.2) | 0.310 → 0.311 | 0.55 → 1.56 s |
| `housing-inflation-delaunay` | same with Delaunay | 214 / 1 / 0 | 5 295 → 5 301 | 51 969.0 → 51 969.0 | 0.302 → 0.272 | 0.49 → 1.66 s |

* **Everything the app uses works in WASM.** Compounds, Ball/Box fields, transfinite curves, hex
  subdivision, STL reconstruction and the conformal multi-body assembly all run, with every gmsh call before
  meshing returning the native result. The only exceptions are the known `getEntityName` labels (the 4
  housing differences) and the STL classification below. Element counts are within 1 % of native except for
  STL, volumes match to 4–6 significant figures, and all four housing bodies are meshed (1 601 / 3 392 / 83 / 332
  elements natively).
* **The two virtual-topology cases fail in WASM exactly as they do natively.** The failure itself is a native
  mesh0 problem, not a WASM one (see "Found in the app" below).
* **STL classification differs.** On the same STL, `classifySurfaces(40°)` + `createGeometry` gives
  **75 surfaces / 200 curves natively and 63 / 170 in WASM**, deterministically. Both are valid patchings
  (the CAD has 14 faces), but they produce different meshes: 18 % fewer elements and 2 elements below gamma
  0.1 in WASM. STL is fragile in both builds: with Delaunay, native has 7 slivers (min gamma 0.002) and WASM
  9. To compare the STL mesh, the replay passes WASM's own surface list to `addSurfaceLoop`, which is what
  `load_geometry` does. Every later topology call of `stl-geometry` then refers to the native patch tags, so
  that worker can only be compared up to the classification.
* **HXT quality is again slightly worse in WASM** for `regions`: 1 element at gamma 0.099 vs a native minimum
  of 0.180, while WASM Delaunay on the same replay gives 0.300 (native Delaunay 0.212). It is milder than the
  graded-refinement slivers, but the same pattern: HXT in this build occasionally leaves poor tets that native
  4.15.2 does not.
* Timing stays at 1.5–3.5× native per case.

### Found in the app (native, not WASM)

`mesh_worker.main` is meant to retry with Delaunay when HXT fails (`ARCHITECTURE.md`: "when HXT fails the worker
finalises gmsh ... and retries once with Delaunay"), but it only catches `VolumeMeshError`, and nothing ever
raises it. gmsh raises a plain `Exception("HXT 3D mesh failed")`, so both virtual-topology jobs simply fail.
With Delaunay the same compound meshes cleanly (`vt-compound-delaunay`). **Fixed** in `services/mesher`: a
failed volume `generate()` now raises `VolumeMeshError`, so the job retries with Delaunay (covered by
`test_hxt_failure_retries_with_delaunay`). The `vt-compound` / `vt-side-faces` traces above were recorded
before the fix; re-recording them now shows the failed HXT attempt followed by a Delaunay run.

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
* Vertex sizing, body sizing, body subsets (`settings.bodies`), quad surface meshes, the estimate mode, IGES/BREP
  input and the export worker (`.vtk`/`.unv`/`.bdf` writers) were not exercised.
* Safari / Firefox, mobile memory limits, and meshes above ~1 M elements.
* Licensing: the package is GPL-2.0-or-later because gmsh is statically linked (see the study).

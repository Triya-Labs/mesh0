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
node run-node.mjs out/native-mesh/trace.json         # replay in Node, prints the report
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
* Inflation layers (`extrudeBoundaryLayer`), size fields, virtual topology, STL classification and hex
  subdivision were not exercised by the default settings. They are in the binding (342 functions) but untested.
* Safari / Firefox, mobile memory limits, and meshes above ~1 M elements.
* Licensing: the package is GPL-2.0-or-later because gmsh is statically linked (see the study).

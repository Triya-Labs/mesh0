# Wave A implementation plan: OCP geometry core, instancing, automatic defeaturing, virtual topology 2.0

Status: **approved by Shubham 2026-12-06** with decisions D1 to D3 as recommended (plan-first gate of the commercial-parity
program, 3/4/6/5 to 7/8/8/8).
Baseline `main` = `402d62f` (pilot sprint closed at 7/8, PRs 65 to 70). No production code is changed by this PR.

Scope stays server-first: `services/mesher/`, `tests/`, and `apps/web/` outside the frozen folders.
`apps/web/src/engine/` and `apps/web/src/local/` stay frozen at `a2251b8`; no WASM work, no `pwa_parity`.

Read before writing this: `CAPABILITY_REVIEW.md` (baseline 3/4/6/5), `REPORT.md`, `MILESTONE_1-3_RESULTS.md`, the
pilot re-run `PILOT_REPORT.md` (2026-12-05), and the code under `services/mesher/mesh0_mesher/`.

## 1. What Wave A must deliver

| # | Deliverable (mission text, shortened) | Hard gate |
|---|---|---|
| 1 | `cadquery-ocp` in Docker and CI behind a clean `geometry_kernel` module | existing CI green |
| 2 | STEPCAF assembly reader with geometric instance deduplication; unique prototypes meshed once and instanced | `krc_actuator` import **< 45 s** (6.3 min in the pilot report); repeated fasteners reported as instances |
| 3 | Automated defeaturing (OCCT `BRepAlgoAPI_Defeaturing`, fallback `gmsh.model.occ.defeature`), Named Selections kept through `BRepTools_History`, exact volume / mass delta | Impeller verdict FAIL to PASS/WARN: **0 elements at or below the SICN fail line**, volume change **< 0.5 %** |
| 4 | Virtual topology 2.0: sliver-face merging and short-edge suppression before surface meshing | same impeller gate |
| all | | zero regression on the synthetic corpus and the server tests |

## 2. How the numbers were taken

* Cloud container, 4 vCPU, 15 GB, Python 3.13, gmsh 4.15.2 (bundles OCCT 7.8.1), ccx 2.21, `main` = `402d62f`.
* `cadquery-ocp-novtk` 8.0.1.1.0 (OCCT 8.0.1) installed into a separate folder; nothing in the repo was touched.
* The real worker code ran for the baselines (`geometry_worker`, `mesh_worker`, default settings: C3D10,
  fineness 0.5, automatic sizes, 4 threads, HXT). OCP was exercised by throwaway scripts kept with their logs in the
  project files (`wave-a/spikes/`). They are evidence for this plan, not product code.
* MIT pilot files at their pinned sha256 (`fetch_mit_corpus.py`): `krc_actuator.step` 36.82 MB,
  `impeller_gmn50.step` 2.33 MB.

## 3. Findings

### 3.1 Dependency footprint of `cadquery-ocp`

| item | measured | note |
|---|---|---|
| Latest release | 8.0.1.1.0 (2026-10-05), OCCT 8.0.1, Apache-2.0 wrapper over LGPL-2.1 OCCT | wheels for CPython 3.11 to 3.14, manylinux_2_28 x86_64 and aarch64, macOS, Windows |
| `cadquery-ocp` wheel | 67.2 MB, and it **requires `vtk==9.6.2`** (146 MB wheel) | VTK is not needed on a server |
| `cadquery-ocp-novtk` wheel | **66.8 MB download, 380 MB installed** (OCP 150 MB + bundled OCCT libs 230 MB) | same bindings without VTK; recommended |
| Install time | 6.8 s (`pip install`, warm network) | CI already caches pip by the lock file |
| New apt packages | **none**: needs `libGL.so.1`, `libX11`, `libexpat`, all already in the Dockerfile and `setup_env.sh` for gmsh | |
| Lock file | `uv pip compile --universal --python-version 3.11 --generate-hashes` resolves in 1.2 s; adds 2 packages (`cadquery-ocp-novtk`, `cadquery-ocp-proxy`) and 21 hashes | the "lock is up to date" CI step keeps working |
| Import cost | 0.6 to 1.0 s and **+232 MB RSS** in a process that imports the STEPCAF, boolean, mesh and healing modules | import only inside the workers that need it, never in the FastAPI process |
| Same process as gmsh | works: OCP 8.0.1 and gmsh 4.15.2 (OCCT 7.8.1, statically linked) loaded together, shapes built, defeatured and meshed in one process | no symbol clash seen |
| Shape exchange OCP to gmsh | BREP written by OCCT 8.0.1 (format versions 1, 2, 3 and default) is read by gmsh's OCCT 7.8.1 with identical volume | `importShapesNativePointer` is not safe across the two OCCT builds and will not be used |
| Entity numbering | gmsh face tag = OCP face-map index for **13,866 of 13,866 faces** (area and centroid compared) on the 308 unique `krc` bodies | makes a kernel-to-mesher tag map possible; kept as a permanent test |
| Docker image | not built here (no Docker daemon in the cloud session). Expected growth is about **+380 MB** on an image whose largest parts today are gmsh (89 MB library) and the Python stack | exact size is measured in PR-A1 and reported in its description |
| API stability | OCP 8 renamed parts of the API that older examples use (`TopoDS.Face` not `TopoDS.Face_s`, typed collections under `OCP.collections`, no `Bnd_Box.Get`) | all OCP calls go through one compat module; the version is pinned exactly |

`mmgpy` (Wave C) for reference: 0.18.0, 9.8 MB wheel, needs numpy 2.1+, scipy and rich. Not added in Wave A.

### 3.2 `krc_actuator`: where the import time goes today

Baseline, one `geometry_worker` job on `402d62f`: **441 s** on this machine (the pilot report measured 377 s = 6.3 min
on `9fac8b0`; a second job ran beside this one for part of the time). 1,607 bodies, 27,798 faces, 2.80 M display
triangles, total volume 533,011.29 mm3, area 294,704.07 mm2.

| stage | today | with the OCP path (measured in the spike unless marked) |
|---|---|---|
| read STEP | 73.5 s (`importShapes`) | 22.1 s (STEPCAF `ReadFile` 3.5 s + `Transfer` 18.6 s), assembly tree, names and colours included |
| find repeated bodies | not done | 3.6 s (signature of 1,487 prototype solids) |
| hand the unique bodies to gmsh | | 3.0 s (BREP write 0.5 s, `importShapes` 0.8 s, `synchronize` 1.7 s) |
| heal (light, large-assembly mode) | 7.0 s on 1,607 bodies | about 2 s on 308 bodies (projected by body count) |
| body-pair interface checks | 94.0 s (60 s budget plus cleanup; 521 of 17,217 pairs) | **moved off the blocking path** (decision D1) |
| topology report | 31.4 s | about 8 s (projected: properties come from the signature pass, rows are expanded per instance) |
| display tessellation | 231.5 s (gmsh 2D mesher, 27.8k faces) | 11.1 s (`BRepMesh_IncrementalMesh`, 308 bodies, 0.05 mm, 556k triangles), then copied per instance by transform |
| BRepCheck of the unique bodies | not done | 14.5 s (1 invalid of 308); runs after "geometry ready" under a budget |
| **total to "geometry ready"** | **441 s** | **about 40 to 50 s projected** |

What the STEP file contains (STEPCAF): 33 sub-assemblies, 181 references, 149 leaf instances of 60 prototype
labels. Instancing written in the file itself removes only 120 of the 1,607 solids (1,487 left). **Geometric
deduplication finds 308 unique bodies** (volume, area, principal inertia, face and edge counts to 6 digits): 595
copies of the via body (`ボード (4)`), 48 and 24 chip packages, 46 copper pads, 42 magnets, 36 coils, 32 bushes, and
so on. The 308 unique bodies carry 13,866 faces, half the model.

Reading: the 45 s gate is reachable but tight. The floor is the 18.6 s STEPCAF transfer. It is only reachable if the
interface checks stop blocking the import (D1).

### 3.3 Impeller: what actually fails

Baseline default mesh on `402d62f`: verdict **FAIL, 114 elements with 0 < SICN <= 0.01**, 10,372 warned, 42.8k C3D10,
32.7 s (the pilot report has 115).

| step tried | faces | small faces | failed | warned | mesh time | volume change |
|---|---|---|---|---|---|---|
| as imported | 739 | 598 | 114 | 10,372 | 32.7 s | 0 |
| OCP defeaturing of the engraved text (43 glyphs, 625 faces, one call, 63.4 s) | 114 | 14 | 114 | 2,875 | 9.9 s | **+0.0092 %**, result valid |
| plus `BRepAlgoAPI_Defeaturing` on the 6 strip faces (also with fuzzy 0.005 and 0.02) | 114 | 14 | 114 | | | no-op: OCCT reports done and removes nothing |
| plus gmsh healing at tolerance 0.005 or 0.02 | | | worker **segfault** | | | |
| plus OCP `ShapeFix_FixSmallFace` (0.01), or delete the strips and sew (0.01) | 109 / 108 | | 3D mesh fails: "PLC Error: a segment and a facet intersect" | | | -0.0010 % |
| plus compound face (strip + neighbouring plane), today's 30 degree crease limit lifted | 114 | | **64** | 1,708 | 8.8 s | 0 |
| plus compound curves for the 2 micron edges, or `Mesh.ToleranceEdgeLength` 0.01 | | | 1D mesh "not forming a closed loop", or no change (114) | | | |

What this shows:

1. 598 of the 739 faces are **engraved text**: 55 clusters of faces 0.1 mm tall on the flat disc face. 43 clusters
   are clean glyphs and OCCT removes them all with a 0.009 % volume change. That cuts warnings by 72 % and mesh time
   by 70 %, but **does not remove a single failing element**.
2. The 114 failing elements all sit at the six blade roots (radius about 20 mm), on **six strip faces 2 micron wide
   and 17.3 mm long** and twelve 2 micron edges. A first attempt at defeaturing clusters blindly also filled real
   features (+2.06 % volume, invalid solid), so feature recognition has to be strict.
3. None of the off-the-shelf calls collapses those strips into something gmsh meshes cleanly. The best quick result
   is 114 down to 64. **The impeller gate is not yet demonstrated.** It depends on virtual topology 2.0 (PR-A5), which
   is the main technical risk of Wave A (section 7, R1).

### 3.4 Repository facts that shape the design

* Geometry and mesh jobs each run `load_geometry` in a fresh process and rely on both getting the same gmsh tags.
  A mesh job on `krc` therefore pays the 73.5 s STEP read again.
* References already survive geometry changes through `Fingerprint` (type, centroid, size, bbox) and `remap.py`;
  split operations are already replayed after every import (`worker/operations.py`). The Prep Recipe extends this,
  it does not replace it.
* Large-assembly mode (more than 250 bodies or 10,000 faces) already meshes bodies independently, with no conformal
  fragment. Instancing fits that mode; it cannot be combined with a conformal fragment, because each copy is then
  imprinted differently by its neighbours.
* `VT_MAX_ANGLE` = 30 degrees rejects any compound across a sharp edge, which is exactly the strip-face case.
* Server tests today: 336 pytest tests in `services/mesher`; the nightly server audit stood at 567 pass, 3 known
  fail, 0 error in Milestone 3; the corpus manifest lists 31 entries.

## 4. Architecture

```
services/mesher/mesh0_mesher/geometry_kernel/      KERNEL_API = 1 (versioned; only plain data crosses it)
  _ocp.py            the only module that imports OCP; hides the OCP 8 naming; lazy import
  shapes.py          read STEP / IGES / BREP, write BREP, bbox, mass properties
  assembly.py        STEPCAF reader: tree, transforms, product names, colours, face names
  signature.py       topology signatures for bodies, faces, edges (centroid, normal, area, adjacency hash)
  instancing.py      prototypes + rigid transforms, verified copy by copy
  check.py           BRepCheck_Analyzer report per body
  tessellate.py      display triangles from BRepMesh, in the existing M0B layout
  features.py        recognise holes, fillets, chamfers, text/logo clusters under a threshold
  defeature.py       BRepAlgoAPI_Defeaturing + history; gmsh.model.occ.defeature fallback; delta report
  virtual_topology.py  strip-face collapse, sliver merge, short-edge suppression
  handoff.py         BREP to gmsh with a verified kernel-index to gmsh-tag map
  recipe.py          Prep Recipe v1: declarative, replayable JSON
```

Rules:

* **Three engines, one direction.** The kernel prepares geometry, gmsh meshes it, MMG (Wave C) repairs it. gmsh is
  never asked to do CAD surgery in new code; the existing gmsh healing stays as it is in Wave A.
* **Prepared geometry is a cached artefact.** The geometry job writes `prepared.brep` (unique, healed, defeatured
  bodies) plus the instance table next to `topology.json`, keyed by the existing `geometry_hash`. Mesh jobs import
  that file (about 3 s for `krc` instead of 73.5 s) and get identical tags. If the cache is gone the kernel
  rebuilds it deterministically.
* **Opt-in first, default later.** In Wave A the kernel path is used when (a) large-assembly mode is on, (b) the
  recipe holds a defeature or virtual-topology step, or (c) `healing.kernel = "ocp"`. All other imports keep today's
  gmsh path, bit for bit. A parity test compares both paths on every corpus STEP; flipping the default is a separate
  later decision. The path used is recorded in the topology report and shown in the UI. It is never a silent
  fallback.
* **Prep Recipe v1.** An ordered list in the project settings: `split` (exists today), `defeature`, `merge_faces`,
  `collapse_edges`, `instancing`. Every entity is referenced by a signature, never by tag alone. Each step records
  its outcome (applied / partly applied / not found, with numbers). Replaying the recipe on Rev B CAD reuses
  `remap.py` matching; a step whose target is gone is reported, not skipped silently.
* **Named Selections through history.** Defeaturing returns, for every old face, kept / modified into / removed.
  Named selections, sizing and inflation controls and virtual topology follow that map exactly. Entities removed by
  defeaturing appear in the existing mapping dialog.

## 5. PR split

Order: **PR-A1**, then **PR-A2, PR-A4, PR-A5 in parallel**, then **PR-A3**, then **PR-A6**. Merge order inside the
parallel group: A2, A4, A5 (they all touch `models.py`). One project thread per PR.

### PR-A1: kernel foundation and dependency (size M)

* Add `cadquery-ocp-novtk==8.0.1.1.0`; `make lock`; Dockerfile installs from `requirements.lock` with hashes (open
  follow-up from the pre-beta sprint); report the image size before and after.
* `geometry_kernel` package: `_ocp.py`, `shapes.py`, `signature.py`, `check.py`, `handoff.py`, `recipe.py` (schema and
  validation only).
* `HealingSettings.kernel` (`auto` / `gmsh` / `ocp`), kernel versions in the topology report, BRepCheck summary as a
  warning when the kernel path runs.
* Files: `services/mesher/requirements.txt`, `requirements.lock`, `pyproject.toml`, `Dockerfile`,
  `mesh0_mesher/geometry_kernel/*` (new), `mesh0_mesher/models.py`, `worker/geometry_io.py`,
  `worker/geometry_worker.py`, `apps/web/src/lib/types.ts`, `tests/agentic/setup_env.sh`, `docs/ARCHITECTURE.md`,
  `docs/DECISIONS.md`.
* Tests (`services/mesher/tests/test_wa1_kernel.py`):
  1. OCP and gmsh import and run in one process; versions reported.
  2. FastAPI process never imports OCP (`sys.modules` check after app start-up).
  3. BREP round trip OCP to gmsh on every corpus STEP: body, face, edge counts equal; volume and area within 1e-9
     relative.
  4. Tag map: for every corpus STEP, gmsh face tag `k` has the area and centroid of kernel face `k` (1e-9 relative).
  5. Kernel-path topology equals gmsh-path topology on every corpus STEP (counts, volume, area, inertia).
  6. Signatures are invariant under a rigid transform and change under a mirror and under a 1e-3 scale.
  7. BRepCheck flags `F01_self_intersecting.step` and passes A01 to A06.
  8. Recipe schema: round trip, unknown step kinds rejected, schema version checked.
* CI: no new job. Expected cost on the PR gate: about +1 min cold, under +30 s with the pip cache.

### PR-A2: STEPCAF assembly reader and instanced import (size L)

* `assembly.py`, `instancing.py`, `tessellate.py`. Deduplication = signature bucket, then a rigid transform from
  principal axes, then verification (every face centroid of the copy within 1e-6 of the model diagonal of the
  transformed prototype, same chirality). Mirrored or nearly equal parts stay unique.
* Large-assembly import goes through the kernel: read, deduplicate, heal and tessellate the prototypes only, expand
  topology rows and display buffers per instance.
* Interface checks become a follow-on stage after "geometry ready" (D1), streaming into the report.
* `BodyInfo` gains `prototype`, `transform`, `color`; the topology report gains an instance summary; face-level `NS_`
  names and colours from the STEP file become CAD named selections (closes the old PR-24b item).
* UI: the outline groups copies ("M3_8mm x 24"), the inspector shows prototype and count, the Interfaces panel shows
  "checking" until the follow-on stage ends.
* Files: `geometry_kernel/{assembly,instancing,tessellate}.py` (new), `worker/geometry_io.py`,
  `worker/geometry_worker.py`, `jobs.py`, `routers/projects.py`, `models.py`, `remap.py`,
  `apps/web/src/components/workspace/{OutlineTree,Inspector,Interfaces}.tsx`, `apps/web/src/store/workspace.ts`,
  `apps/web/src/lib/types.ts`, `tests/corpus/generate_corpus.py` (new part G01, added last), `tests/agentic/pilot/`.
* Tests (`test_wa2_assembly_instancing.py`, corpus **G01** = plate, 12 identical bolts as STEP instances, 4 identical
  blocks as separate solids, one mirrored bracket pair, named and coloured faces):
  1. G01: 12 bolts are one prototype with 12 instances; the 4 blocks are one prototype; the mirrored pair is two.
  2. Expanding every instance reproduces the gmsh-path model: per-body volume and centroid within 1e-9 relative.
  3. Total volume, area and inertia of G01 equal the gmsh path (mathematical invariant).
  4. Product names, colours and face names of G01 arrive in the topology report; `NS_` face names become selections.
  5. Display buffers: triangle count = sum over instances; every vertex of an instance lies within the tessellation
     deflection of the CAD face it claims.
  6. "Geometry ready" does not wait for interface checks; the interface result arrives afterwards and equals today's
     result on C01 to C05.
  7. A near-copy (one hole moved 0.05 mm) is not reported as an instance.
  8. UI lane (server): outline shows the grouped instances for G01.

### PR-A3: mesh prototypes once, instance the mesh (size L)

* In large-assembly mode the mesh job meshes each prototype once and writes every instance by transforming nodes.
  Element sets and surfaces exist per instance (`*ELSET` names keep today's body names). Controls set on one
  instance apply to its prototype; "make unique" detaches one copy. The part cap is checked per prototype and the
  totals count all instances.
* Files: `worker/mesh_worker.py`, `worker/instancing.py` (new), `worker/inp_writer.py`, `worker/part_cap.py`,
  `worker/quality.py`, `worker/export_worker.py`, `worker/binary.py`, `models.py`, `routers/meshes.py`,
  `apps/web/src/components/workspace/{GenerateCard,Inspector}.tsx`.
* Tests (`test_wa3_instanced_mesh.py`):
  1. G01 instanced deck: element and node counts = sum over instances; sum of element volumes = CAD volume within
     the usual mesh tolerance; 27 `inp_validate` checks pass.
  2. **CalculiX oracle:** two instances of one cantilever (one rotated 90 degrees and moved) each clamped and
     tip-loaded: both tip deflections equal the single-bar result within 1e-6 relative and beam theory within the
     existing A06 tolerance.
  3. Rotated instances keep positive Jacobians (no mirrored connectivity); quality arrays are identical per instance.
  4. "Make unique" on one bolt gives that bolt its own mesh and leaves 11 instances.
  5. Part cap message counts instances; existing `test_pilot_p3_part_cap.py` and
     `test_pilot_part_cap_precheck.py` stay green.

### PR-A4: automated defeaturing (size L)

* `features.py`: holes (closed cylindrical or conical loops, diameter under threshold), fillets and rounds
  (constant-radius blend faces tangent to both neighbours, radius under threshold), chamfers (narrow planar or
  conical strips between two faces), text / logo (connected clusters of small faces whose only other neighbours are
  one base face and their own caps). Thresholds: automatic from the small-feature fraction, or set by the user per
  kind.
* `defeature.py`: `BRepAlgoAPI_Defeaturing` per feature group with history; each group is checked (valid solid,
  volume change within the per-feature bound) and kept or rolled back on its own; `gmsh.model.occ.defeature` is
  tried when OCCT fails; the report says which engine did what. **Every run reports volume before and after, the
  percent change (mass change is the same percentage at uniform density), area change and centroid shift.**
* A `defeature` step in the recipe, a preview endpoint that lists candidates without applying them, history-based
  remap of all references.
* UI: a Defeature panel (kinds, thresholds, candidate list with locate, apply, delta report); the mapping dialog
  lists entities that defeaturing removed; a help chapter.
* Files: `geometry_kernel/{features,defeature}.py` (new), `worker/operations.py`, `worker/geometry_io.py`,
  `worker/geometry_worker.py`, `models.py`, `remap.py`, `routers/projects.py`,
  `apps/web/src/components/workspace/Defeature.tsx` (new), `Inspector.tsx`, `OutlineTree.tsx`, `MappingDialog.tsx`,
  `apps/web/src/components/help/*`, `tests/corpus/generate_corpus.py` (G02, added last).
* Tests (`test_wa4_defeature.py`, corpus **G02** = block with 2 small holes, 1 large hole, small fillets, a small
  chamfer, engraved text, and named faces):
  1. Each kind is recognised with the right count; the large hole is not a candidate.
  2. Removing the 2 small holes changes the volume by exactly their analytic volume (1e-6 relative); the report
     states it.
  3. Fillet and chamfer removal restores the sharp-block volume within 1e-6 relative.
  4. Text removal leaves a valid solid; volume change equals the engraved volume.
  5. Named selection on a face that survives still points to that face (by history); one on a removed face is
     reported as removed, not silently dropped; one on a modified face follows it.
  6. A feature OCCT cannot remove is reported per feature with the reason; the rest are still applied.
  7. The gmsh fallback gives the same volume on the hole case; the report names the engine.
  8. Recipe replay on `E01` v2 (hole moved) finds the moved hole by signature.
  9. Thresholds: a hole just above the threshold is kept.
  10. **CalculiX oracle:** G02 defeatured and meshed solves; tip deflection within 2 % of the undefeatured part
      (small features, small effect) and the deck passes `inp_validate`.
  11. UI lane (server): panel lists candidates, apply shows the delta, screenshot before and after.

### PR-A5: virtual topology 2.0 (size L, highest risk)

* Starts with a **time-boxed method spike** on corpus part G03 and the impeller, comparing: (1) geometric strip
  collapse in the kernel (re-trim the two neighbours to their intersection, rebuild pcurves, tight tolerances),
  (2) width-aware compounds in gmsh (a strip narrower than a fraction of the local element size may merge across any
  angle) with compound curves repaired, (3) both. The method that reaches zero failing elements on both parts is
  built; the spike result is posted before the build continues.
* Automatic suggestions from the small-feature report: strip faces, sliver faces, short edges, each with the
  neighbour it merges into; accepted suggestions become `merge_faces` / `collapse_edges` recipe steps. Manual
  virtual topology keeps working.
* Files: `geometry_kernel/virtual_topology.py` (new), `worker/mesh_worker.py` (`_apply_virtual_topology` and
  helpers), `worker/geometry_worker.py`, `models.py`, `remap.py`, `apps/web/src/components/workspace/Inspector.tsx`
  and the virtual-topology editor, `tests/corpus/generate_corpus.py` (G03, added last).
* Tests (`test_wa5_virtual_topology.py`, corpus **G03** = block carrying a 2 micron by 15 mm strip face between two
  perpendicular planes, 2 micron edges, and a sliver face between two tangent faces):
  1. G03 default mesh before: at least one element at or below SICN 0.01 (the test proves the pathology exists).
  2. G03 after the automatic steps: **0 failing elements**, verdict PASS or WARN, volume change under 0.01 %.
  3. Mesh nodes on a merged patch lie on the original CAD faces within 1e-6 of the diagonal.
  4. Short-edge suppression: no mesh edge shorter than the suppression threshold on the merged boundary.
  5. Tangent sliver merge keeps curved mid-side nodes on the CAD (existing 1e-13 check).
  6. `SICN_FAIL`, `JACOBIAN_FAIL` and the other gate constants are unchanged (a test pins the table).
  7. `test_m1_pr05_virtual_topology.py` stays green (sharp-edge compounds wider than the strip rule are still
     refused).
  8. **CalculiX oracle:** G03 after merging solves and its tip deflection is within 1 % of the same block without
     the strip.

### PR-A6: gate run, results and scorecard (size S)

* `tests/agentic/pilot/bench_wave_a.py` (added in A2, extended in A4/A5) run on `main`; full pilot re-run with
  screenshots; `docs/qa-audit/WAVE_A_RESULTS.md` with the gate table and the Scorecard Delta Table (each score
  change tied to a passing test or oracle). No production code except fixes the gate run finds.

## 6. Exact benchmarks

Machine for both: the cloud container used for every pilot so far (4 vCPU, 15 GB), nothing else running.

### B-KRC (deliverable 2)

* Input: `krc_actuator.step`, sha256 `85ad9c97aecfdece…`, default healing, 4 threads, one `geometry_worker` job.
* Protocol: 3 cold runs, the median counts. Metric: `seconds` in the job result, from job start to "geometry
  ready" (bodies, names, instance table, topology report, display buffers written).
* Baseline: 441 s on `402d62f` (377 s in the pilot report).

| gate | pass when |
|---|---|
| import time | median **< 45 s**, stage table published |
| instances | every repeated family is one prototype: unique prototypes **<= 330** for 1,607 bodies (308 by signature in the spike; verification may split a few) |
| nothing lost | 1,607 bodies and 27,798 faces in the report; total volume 533,011.29 mm3 and area 294,704.07 mm2 within 1e-6 relative |
| copies are real | every instance verified against its STEP body (volume 1e-6 relative, face centroids within 1e-6 of the diagonal) |
| memory | peak RSS of the geometry worker reported (target under 1.5 GB) |

Also reported, not gated: time for the interface follow-on stage, mesh-job import time (expected under 10 s from
the prepared file), and the default mesh result with instancing.

### B-IMP (deliverables 3 and 4)

* Input: `impeller_gmn50.step`, sha256 `108a9c32124e4558…`. Default mesh: C3D10, fineness 0.5, automatic sizes.
* Protocol: the automatic recipe (defeature text under threshold, virtual topology suggestions accepted), then 5
  HXT runs on 4 threads and 1 deterministic run, because HXT is not repeatable run to run.
* Baseline: FAIL, 114 failing elements, 10,372 warned, 32.7 s.

| gate | pass when |
|---|---|
| verdict | PASS or WARN in **all 6 runs**: `sicn_fail` = 0, `inverted` = 0, `jacobian_fail` = 0, `non_finite` = 0 |
| volume | absolute change **< 0.5 %**, reported to 4 digits (text removal alone: +0.0092 %) |
| thresholds | gate constants identical to `402d62f` |
| deck | 27 `inp_validate` checks pass; `ccx` quick check passes |
| selections | a named selection placed on a blade face before defeaturing still resolves after it |

### Regression gate

* `services/mesher`: all 336 existing pytest tests pass, plus the new files.
* Server audit lanes (`MESH0_QA_MODES=server`, nightly set): no row that passes on `402d62f` fails; the 3 known
  failing rows may not grow.
* Corpus: all 31 manifest entries keep their expected values on the default (gmsh) path; the kernel path matches
  them in the parity tests.
* The 7 other pilot models: no verdict gets worse.

## 7. Risks

| # | risk | likelihood | what we do |
|---|---|---|---|
| R1 | **Strip-face collapse is unproven**; the impeller gate depends on it | medium-high | Method spike first in PR-A5, result posted before the build. If no method reaches 0 failing elements, we stop and report; the thresholds are not touched. Your options then: pull a narrow `mmgpy` sliver repair forward from Wave C, or carry the impeller gate into Wave C. |
| R2 | The 45 s gate is tight (40 to 50 s projected, 18.6 s is the STEPCAF floor) | medium | Stage budget table in A2; BRepCheck and interface checks off the blocking path; STEPCAF read options trimmed. A miss is reported as measured. |
| R3 | Two OCCT versions (OCP 8.0.1, gmsh 7.8.1) disagree on some file | low-medium | BREP exchange and tag order verified in the spike and pinned by tests on every corpus part; kernel path is opt-in in Wave A, so today's default path cannot regress. |
| R4 | OCP 8 API churn, fewer examples | medium | One compat module, exact pin. Fallback pin `7.9.3.1.1` if 8.0.1 blocks us (D2). |
| R5 | Footprint: +380 MB image, +232 MB RSS per worker that loads OCP | certain | Lazy import in workers only; the API process stays lean; RSS reported in the benchmarks. |
| R6 | False instance matches (mirrored or nearly equal parts) | medium | Transform verification with chirality check per copy; failures stay unique; dedicated tests. |
| R7 | Defeaturing fills a real feature (seen in the spike: +2.06 % when clusters were removed blindly) | medium | Strict recognition, per-feature validity and volume bounds with rollback, mandatory delta report, preview before apply. |
| R8 | One-call defeaturing is slow (63 s for 625 faces) | medium | Per-group calls, progress and budget, result cached in `prepared.brep`. |
| R9 | Instancing versus conformal assemblies | certain | Instancing only where bodies are not fragmented (D3). |
| R10 | Shared types with the frozen PWA | low | New fields optional; new panels hidden when the backend is local; frozen folders untouched. |
| R11 | CI minutes (private repo, 2 vCPU runners) | low | New pytest files budgeted at under 90 s in total; the two benchmarks run in the cloud session and nightly, not on the PR gate. |
| R12 | Corpus byte stability | low | New parts G01 to G03 are generated last in `GEOMETRIES` (OCC numbers STEP products per session). |

## 8. Decisions (all three taken as recommended, 2026-12-06)

| # | question | decision |
|---|---|---|
| D1 | What does "import < 45 s" cover? Interface checks alone take 94 s today. | Time to "geometry ready" (bodies, names, instances, topology, display). Interface checks run right after as a visible follow-on stage and are reported separately. |
| D2 | Which OCP build? | `cadquery-ocp-novtk==8.0.1.1.0` (current, no VTK, all spikes ran on it). Alternative: `7.8.1.1.post1`, the same OCCT as gmsh, but older, no aarch64 wheels, Python 3.13 at most. |
| D3 | Where does instancing apply in Wave A? | Large-assembly mode and bodies that are not in a share-topology group. Conformal (fragmented) assemblies keep one mesh per body. |

## 9. What this plan does not claim

* The Docker image size is an estimate until PR-A1 builds it.
* "About 40 to 50 s" for `krc` is a projection from measured stages, not a measured end-to-end run.
* The impeller has not been brought to zero failing elements by any experiment so far.
* No score in the 3/4/6/5 table moves until `WAVE_A_RESULTS.md` shows the passing tests and oracle runs behind it.

# Wave B implementation plan: true hex engine (sweep, stacked sweep, revolve, MultiZone-lite)

Status: **approved by Shubham 2026-12-07** with decisions D1 to D3 as recommended, including the hex audit row
changes listed in section 6 (plan-first gate of the commercial-parity program, 3/4/6/5 to 7/8/8/8; the scorecard
stands at 4 / 4.5 / 6.5 / 5.5 after Wave A).
Baseline `main` = `b3ddc3d` (Wave A closed at 10 of 11 gate rows, PRs 71 to 79). This PR changes documents only.

Scope stays server-first: `services/mesher/`, `tests/`, and `apps/web/` outside the frozen folders.
`apps/web/src/engine/` and `apps/web/src/local/` stay frozen at `a2251b8`; no WASM work, no `pwa_parity`.

Carried out of Wave A and **not** part of Wave B: the impeller verdict row (PASS or WARN in all 6 runs of the whole
recipe, `bench_wave_a.py imp --defeature`) is a gate of Wave C's repair loop, as decided on 2026-12-06. The audit rows
over the part cap are handled in their own thread.

Read before writing this: the mission text, `CAPABILITY_REVIEW.md`, `WAVE_A_PLAN.md`, `WAVE_A_RESULTS.md` (open items
A6-1 to A6-9), `rootcause/capability.md` section 5 (hex, grade D), the Milestone 4 readiness brief in
`MILESTONE_3_RESULTS.md`, and the code under `services/mesher/mesh0_mesher/`.

## 1. What Wave B must deliver

| # | Deliverable (mission text, shortened) | Hard gate |
|---|---|---|
| 1 | Subdivision hex leaves every recommended hex path; it stays only as an explicit legacy / debug choice | existing CI green |
| 2 | Sweep topology analyser in the OCP kernel: one-to-one sweepable, many-to-one sweepable and revolve bodies, with source / target faces, linking edges and side faces | corpus sweepable parts are found |
| 3 | Swept C3D20R / C3D8R mesher: quad source face, layers swept or revolved conformally, quadratic mid-side nodes on the exact CAD surfaces, Jacobian guard | Corpus sweepable parts (A06, stepped shaft, flange, bracket and the others): **100 % hex**, corner scaled Jacobian **median >= 0.85, min >= 0.35, zero negative Jacobians** |
| 4 | MultiZone-lite: cuts at concave edges on common mechanical shapes, OCP boolean partition into conformally connected sweepable blocks | same gate on the bracket parts |
| oracle | | CalculiX cantilever and tube, C3D20R: within **1.5 %** of beam theory |
| all | | zero regression on the corpus and the server tests; CalculiX oracle and the new Wave B tests pass before each merge |

## 2. How the numbers were taken

* Cloud container, 4 vCPU, 15 GB, Python 3.13, gmsh 4.15.2 (OCCT 7.8.1), cadquery-ocp-novtk 8.0.1.1 (OCCT 8.0.1),
  ccx 2.21, `main` = `b3ddc3d`. Nothing in the repository was changed.
* Eight throwaway spikes, kept with their raw results in the project files (`wave-b/spikes/`, README inside). They
  are evidence for this plan, not product code. The spike sweeper is about 200 lines of numpy: it takes a quadratic
  all-quad source mesh from gmsh's 2D mesher and builds C3D20 hexahedra by exact translation or rotation.
* Solver numbers come from the repository's own oracle (`tests/agentic/oracles/ccx_check.py`): clamped face, uniform
  traction on the end face, mean deflection of the loaded face against Timoshenko beam theory (the same reference
  values the audit uses: bar 0.95967 mm, tube 0.07658 mm with Cowper's k = 0.541).
* Corner scaled Jacobian is computed with the stencil the product uses (`worker/elements.HEX_CORNER_STENCIL`).
* MIT pilot files at their pinned sha256 (`fetch_mit_corpus.py`).

## 3. Findings

### 3.1 Where hex stands today

* Every hex mesh is a Delaunay tet mesh split into hexes (`worker/sizing.py`: `Mesh.SubdivisionAlgorithm = 2`, straight
  mid-side nodes). Measured in the audit: corner scaled Jacobian median 0.50 to 0.54, min 0.12 to 0.14 on clean parts,
  3.6 to 4.5 times the tet count, boundary nodes up to 0.74 mm off the CAD on the torus, torus volume -4.9 %.
  Every `--try-hex` run of the pilot was graded FAIL. Grade D.
* There is no sweep, map or MultiZone code. `setTransfiniteCurve` is used once, for edge-division controls.
* The deck side is ready: `elements.py` writes C3D8 / C3D8R / C3D8I / C3D20 / C3D20R, the quality gates know hexes
  (corner scaled Jacobian, exact Grandy volume), and the A06 solver rows exist.
* The corpus has **no stepped shaft, no flange and no bracket with holes in both legs**. The manifest marks only A01
  and A06 `hex_sweepable`. The gate parts the mission names have to be added (section 6, decision D1).
* Two known failing audit rows are hex rows: `element_types/A05/hex2` (subdivided quadratic hexes do not follow the
  torus) and the `A06 C3D8I` tracker row.

### 3.2 Most real bodies are sweepable (spike S3)

A first analyser on OCP asks, per candidate axis, whether every face of a body is a cap (plane normal to the axis)
or a wall (surface normal everywhere perpendicular to the axis), and whether every face is a surface of revolution
about one axis.

| model set | bodies | one-to-one sweep | stacked (many-to-one) | revolve only | not sweepable as one body |
|---|---|---|---|---|---|
| corpus, 31 STEP files with solids (second revisions of the E parts left out) | 65 | 44 | 18 | 1 (A05 torus) | 2 (A03 sphere, F01 self-intersecting) |
| chess_clock | 2 | 0 | 2 | 0 | 0 |
| foxtrot_abstract_pca, foxtrot_cube_hole, gt2_pulley_20t, heatsink_w50_l100 | 19 | 19 | 0 | 0 | 0 |
| impeller_gmn50, knight | 2 | 0 | 0 | 0 | 2 |
| **krc_actuator** | **1,607** | **1,369** | **17** | **12** | **209** |

87 % of the krc bodies are prisms or stacks of prisms. The analyser took 47.8 s on krc without instancing (313
prototypes would take about 10 s) and under 0.3 s on any corpus file. "Sweepable" here is the analyser's verdict
only; section 3.3 shows that a clean hex mesh also needs a good source mesh.

### 3.3 The source quad mesh decides the Jacobian gate (spikes S1, S1b, S8)

Seven typical source faces (rectangle, disc, annulus, concentric rings of a stepped shaft, flange face with eight bolt
holes, L profile, plate with two holes), six ways to get quads in gmsh 4.15.2:

| quad strategy | all quads | min corner scaled Jacobian over the 7 faces | median | note |
|---|---|---|---|---|
| Blossom recombination (what `surface_quad` uses today) | no (4 to 6 triangles left on 2 faces) | **0.10 to 0.20** on 4 of the 5 faces with curved edges | 0.91 to 1.00 | fails the 0.35 gate |
| Blossom, full-quad | yes | 0.10 to 0.20 on the same 4 faces | 0.88 to 1.00 | fails |
| simple recombination, full-quad | yes | 0.20 to 1.00 | 0.94 to 1.00 | fails on two faces (disc 0.20, shaft rings 0.31) |
| **Algorithm 11, quasi-structured** | yes | **0.47 to 1.00** | **0.98 to 1.00** | passes on all seven |
| packing of parallelograms | yes | 0.10 to 1.00 | 0.88 to 1.00 | fails on three faces |
| triangles split into quads | yes | 0.46 to 0.63 | **0.75 to 0.83** | fails the median gate on every face |

Algorithm 11 is the only general mesher that clears the gate, and it has four measured problems:

1. **It hangs with more than one thread** (0 % CPU until a 90 s timeout on all 5 faces with curved edges, 4 threads).
2. **It is not repeatable**: node coordinates differ run to run on 4 of 7 faces, even on one thread.
3. **It ignores prescribed divisions**: it doubles the divisions of a transfinite curve and remeshes a transfinite
   face, so it cannot be used on a face that must match a neighbouring block (section 3.5).
4. **It can run very long**: the 100-hole face of corpus F03 did not finish in 240 s. On small faces it also returns
   a finer mesh than asked for unless `Mesh.QuadqsSizemapMethod = 0` is set.

The same sweep run naively on the 17 single-body sweepable STEP files (16 corpus, 1 pilot; default size; the better
of Algorithm 11 and simple full-quad):

| result | parts |
|---|---|
| pass (100 % hex, min >= 0.35, median >= 0.85, all elements valid) | A01, A02, A06, B01, B03 (min 0.38), B05, D01, D02, D03, F04, foxtrot_cube_hole: **11 of 17** |
| corner numbers pass, quadratic elements do not | **G02** as imported (min 0.38, median 0.99, but 32 quadratic hexes with a non-positive Jacobian before any guard) |
| miss | **A04 tube** min 0.29 in this run (0.76 in another run of the same face: finding 2 above), **B02 shelled box** median 0.71, **B04 pinhole and sliver** min 0.13, **G03 strip faces** min 0.06, **F03 perforated block** no valid source (Algorithm 11 timeout; simple recombination leaves 22 triangles and a minimum of 0.05) |

Reading: an unstructured quad mesher alone does not carry the gate. Regular shapes must get a **structured source
built by rule**: a mapped polar mesh on the tube gives 280 hexes with scaled Jacobian 0.975 instead of 0.29 to 0.76,
and a rectilinear grid on the ribbed plate gives 1.00 where Algorithm 11 gives 0.33. B04, G02 and G03 carry small
features on purpose (pinhole, sliver, engraved text, 2 micron strips): they belong behind their Wave A recipe
(defeature, strip collapse) before a hex gate is fair. F03 is an open risk (section 7, R1).

### 3.4 The sweep itself is exact and accurate (spikes S2, S2b, S4, S7)

| part | method | hexes (C3D20R) | scaled Jacobian min / median | volume error | boundary nodes off the CAD | CalculiX |
|---|---|---|---|---|---|---|
| A06 bar (STEP) | one-to-one, mapped source | 550 | 1.00 / 1.00 | 0 | 0 | **0.9923** of beam theory (gate 1.5 %) |
| A04 tube (STEP) | one-to-one, Algorithm 11 source | 1,800 | 0.76 / 0.92 | -0.00002 % | 2e-14 mm | **0.9973** |
| A04 tube | one-to-one, mapped polar source | 280 | 0.975 / 0.975 | -0.008 % | 4e-15 mm | **0.9971** |
| stepped shaft, 3 diameters | stacked, one conformal mesh | 7,638 | 0.50 / 0.99 | -0.00008 % | 2e-14 mm | 0.9973 of a 67,788-element C3D10 reference |
| flange: disc, 8 bolt holes, hub, bore | stacked | 7,311 | 0.50 / 0.98 | +0.0003 % | 6e-14 mm | not run |
| plate with two ribs and a cross rib | stacked, grid source | 1,065 | 1.00 / 1.00 | 0 | 0 | not run |
| A05 torus (STEP) | revolve of the meridian section | 12,978 | 0.85 / 0.99 | -0.0007 % | 2e-14 mm | not run |

* For comparison, today's subdivision hexes: A04 needs 19,468 C3D20R for 1.008; the torus is 0.74 mm and 4.9 % off.
* "Stacked" is the many-to-one case: every cap face is projected onto one plane, the projections are intersected into
  one planar arrangement, that arrangement is quad-meshed once, and each of its faces is extruded through the
  intervals in which it lies inside the solid. The mesh is conformal by construction (every face used once or twice,
  mid-side nodes identical on both sides, in every run).
* Because the layers are exact translations or rotations of nodes that already lie on the CAD curves, **mid-side
  nodes land on the exact surface** with no projection step. Projection onto OCCT surfaces is only needed for sides
  that are not exactly ruled; the kernel verifies every boundary node against its face either way.
* Linear elements on the same bar mesh: C3D8 0.909 (shear locking), **C3D8R 1.028**, **C3D8I 0.987**. The tube:
  C3D8R 1.003, C3D8 0.979. This feeds decision D3.
* No negative corner Jacobian in any run. One part (G02 as imported, engraved text) had 32 quadratic hexes with a
  non-positive Jacobian from curved mid-side nodes: the existing straightening pass (`high_order.straighten_invalid`)
  is the guard for that and has to run on swept meshes too.

### 3.5 MultiZone-lite: the cut can be found and the blocks can be made conformal (spikes S5, S6)

* **Cut search on OCP** (concave straight edges between planar faces, the two planes through each as cut
  candidates, `BRepAlgoAPI_Splitter`, the analyser on every piece): L-bracket with holes in both legs: 1 concave
  edge, 1 cut, 2 blocks sweepable along different axes, one 4-sided interface, volume kept to 1e-11. T-bracket with
  holes in flange and web: the same. L-bracket with a gusset: 2 cuts, 3 sweepable blocks. Under 0.3 s each.
* **Conformal two-block mesh** of that L-bracket: the interface is a wall of one block and part of a cap of the
  other, so the second block's source carries the first block's edge divisions and layer count on the interface
  rectangle (a mapped patch). Result: 934 C3D20R, all hex, scaled Jacobian 0.64 / 0.995, no free face inside the
  interface, **0.9906 of an 88,578-element C3D10 reference** (0.9974 at half the size).
* With Algorithm 11 on those faces the same model has 204 free faces in the interface (finding 3 of section 3.3).
* **Not handled**: a boss on a side wall (plate with a side boss: the concave edge is a circle, no cut found; cutting
  there would put a round imprint on a swept wall, which a sweep cannot carry). Pipe-on-vessel nozzles are the same
  class. They stay "not sweepable" with the reason shown. A boss or hub along the sweep axis (the flange above) needs
  no cut at all: it is a stacked sweep.

### 3.6 What is proven and what is not

| gate or capability | evidence | status |
|---|---|---|
| C3D20R cantilever within 1.5 % | 0.9923 on the real A06 STEP file | **shown in a spike** |
| C3D20R tube within 1.5 % | 0.9973 and 0.9971 on the real A04 STEP file | **shown in a spike** |
| 100 % hex and the Jacobian gate: A06 | 1.00 / 1.00 | **shown** |
| the same: stepped shaft, flange | 0.50 / 0.99 and 0.50 / 0.98 on parts built for the spike (not yet corpus files) | **shown**, margin over 0.35 is moderate |
| the same: bracket with holes in both legs | cut found automatically; two-block conformal mesh 0.64 / 0.995. The two steps were run separately: the block source faces of the mesh spike were built by hand | **shown in pieces, not end to end** |
| T-bracket, bracket with gusset (3 blocks, imprinted interfaces) | cuts found; no mesh was made | **not shown** |
| every sweepable corpus part | 11 of 17 single-body files with a naive source ladder; A04 varies run to run, B02, B04, G03, F03 miss, G02 needs the quadratic guard | **not shown**; needs structured sources and the Wave A recipe on three parts |
| zero negative Jacobians | 0 at the corners in every run; quadratic guard needed on G02 | **shown for corners** |
| torus and other revolve bodies | A05 0.85 / 0.99 | **shown** for a section that does not touch the axis |
| the mesh inside the product (sets, surfaces, named selections, deck, viewer, part cap, estimate) | not spiked; Wave A's instanced meshing writes external meshes into the model the same way | **not shown** |
| krc_actuator in hex | analyser only | **not shown** |

### 3.7 Repository facts that shape the design

* Everything after meshing (quality, sets, surfaces, deck, `.msh`, viewer buffers) reads the gmsh model. PR-A3
  already writes meshes that gmsh did not generate onto model entities (`instancing.copy_meshes`, one merged MSH
  file), with the bodies hidden from gmsh while it meshes the rest. Swept meshes can enter the same way.
* The sweep analyser and the arrangement need OCP, so a hex job runs on the kernel path (as defeature steps do) and
  reuses the prepared-geometry cache. IGES is not on the kernel path (PR-A1 deviation) and STL has no B-Rep: both
  keep tets, with the reason shown.
* Sizing fields, sphere and box regions and prism inflation act on gmsh's own meshers. On a swept body only what maps
  onto the source face and the layers can be honoured; the rest must be reported per control, never dropped silently.
* The part cap and the pre-run estimate assume 4 hexes per tet (`part_cap.HEX_PER_TET`, `mesh_worker._estimate`).
  A swept mesh is source quads times layers and is known exactly before any 3D work.
* Server tests today: 532 pytest tests. Wave A's own test files take 114 s against a 90 s budget (open item A6-2).

## 4. Architecture

```
services/mesher/mesh0_mesher/geometry_kernel/        KERNEL_API 1 -> 2 (new plain-data reports)
  sweep.py           sweep topology analyser: class per body (one_to_one, stacked, revolve, blocks, none), axis,
                     source / target faces, linking edges, side faces, cap levels, and the reason when "none"
  arrangement.py     projected planar arrangement of the caps (2D boolean in OCP), face-to-cap and edge-to-wall maps,
                     solid-or-void per arrangement face and interval; meridian section for revolve bodies
  decompose.py       MultiZone-lite: cut candidates at concave edges, partition, block graph, shared interface faces
  recipe.py          Prep Recipe: new step kinds `partition` and `hex_method`, referenced by signature
services/mesher/mesh0_mesher/worker/
  quad_source.py     source mesh ladder (below); Algorithm 11 only in a child process, one thread, time budget
  intervals.py       one division count per edge class: opposite edges of mapped faces and linking edges are tied
  hex_sweep.py       the sweeper: layers by exact translation / rotation, C3D8 or C3D20, classification of every
                     boundary element onto its CAD face and edge, kernel verification, Jacobian guard
  mesh_worker.py     per-body method dispatch; swept bodies are hidden from gmsh and written into the model
```

Rules:

* **Three engines, one direction** (unchanged): the kernel analyses and partitions, gmsh meshes 2D source faces and
  everything that is not swept, the sweeper is deterministic array code. gmsh is not asked to extrude or to rebuild
  CAD (`occ.extrude` with layers creates new geometry and loses face identity: considered and rejected).
* **Source ladder, structured first.** (1) Sources built by rule: 4-sided faces mapped, rectilinear arrangements
  completed into a grid, rings and discs as polar meshes with a block core. (2) Algorithm 11 in a child process on one
  thread under a time budget, never on a face with prescribed divisions. (3) Simple full-quad recombination with even
  boundary counts. The first rung whose source is all quads and clears a source quality bar is used; the report names
  the rung and the measured minimum. If none clears it, the body is not hex-meshed and the reason is shown.
* **Hex is a per-body result, never a mixed body.** A body is all hex or it is not hex. A body whose partition leaves
  one non-sweepable block is meshed as a whole by the fallback (decision D2). No pyramids, no hex-dominant body:
  CalculiX has no pyramid element. The mission's "> 95 % hex-dominant" branch is therefore not used in Wave B.
* **Determinism.** The sweeper is exact array code. Run-to-run variation can only come from Algorithm 11; the
  structured rungs and the fallback rung are repeatable, and `deterministic: true` skips Algorithm 11.
* **Bodies that touch.** A swept body next to another body is connected by `*TIE` (existing machinery). A
  share-topology group whose bodies are all sweepable and whose shared faces can be mapped is treated like a
  partition of one body and meshed conformally (PR-B4); any other group keeps tets, with the reason shown.
* **Quadratic.** C3D20 by construction (serendipity only), mid-side nodes on the CAD by exact motion and verified by
  the kernel; invalid quadratic elements are straightened by the existing pass and counted in the report.
* **Subdivision hex** stays in the code as `hex_method: "subdivision"`, reachable from the API and an "Advanced"
  switch labelled legacy, with its existing warnings. Nothing recommends it.
* **Recipe.** `partition` (cut plane, body and concave-edge signatures) and `hex_method` (body signature, method,
  source face signature, layers) are recorded with their outcome and replayed on a changed CAD through `remap.py`,
  like `split` and `defeature`. Wave A recipes must still parse.
* **Never hide.** Thresholds in `worker/quality.py` stay as they are. Every body reports its method, its hex
  fraction, the source rung, min and median scaled Jacobian, and a partition reports the volume before and after.

## 5. PR split

Order: **PR-B1**, then **PR-B2**, then **PR-B3 and PR-B5 in parallel** (merge order B3, B5), then **PR-B4**, then
**PR-B6**. One project thread per PR. New corpus parts are appended last in `GEOMETRIES` (H01 in B1, the rest with
the PR that needs them).

### PR-B1: sweep topology analyser and reporting (size M)

* `geometry_kernel/sweep.py` with exact tests on elementary surfaces (planes, cylinders, cones, tori) and sampled
  normals on free-form faces; classes one_to_one, stacked, revolve, none; the reason for "none" (first offending
  face, by signature).
* Topology report gains `sweep` per body; `KERNEL_API` 2; recipe schema gains the two step kinds (schema and
  validation only). The outline and the inspector show "sweepable: one-to-one along Z" or the reason. No mesh change.
* New corpus parts **H01** stepped shaft, **H02** flange (bolt holes, hub, bore), **H03** L-bracket with holes in both
  legs, **H04** T-bracket, **H05** ribbed plate, **H06** revolved part whose section does not touch the axis,
  **H07** plate with a side boss (expected: not sweepable). Manifest `hex_sweepable` and a new `sweep_class` are
  filled for all 41 parts.
* `tests/agentic/pilot/bench_wave_b.py` (through the job manager, open item A6-8).
* Files: `geometry_kernel/sweep.py` (new), `geometry_kernel/recipe.py`, `geometry_kernel/__init__.py`,
  `worker/geometry_worker.py`, `models.py`, `apps/web/src/components/workspace/{OutlineTree,Inspector}.tsx`,
  `apps/web/src/lib/types.ts`, `tests/corpus/generate_corpus.py`, `tests/corpus/manifest.json`, docs.
* Tests (`test_wb1_sweep_analyser.py`):
  1. Every corpus body gets the class in the manifest (65 bodies in the spike plus the second revisions and the H
     parts).
  2. A06: axis X, 2 caps, 4 walls, 4 linking edges; H01: stacked, 4 cap levels; A05: revolve about Z.
  3. The class is invariant under a rigid transform and under the unit variants D02 / D03.
  4. A body with one blended (non-ruled) side face is "none" and names that face.
  5. A thin rim face (B02) and a face with 100 holes (F03) are classified without sampling errors.
  6. Analyser time: every corpus file under 1 s; the FastAPI process still never imports OCP.
  7. Recipe: `partition` and `hex_method` steps round-trip; every Wave A recipe fixture still parses.
  8. UI lane (server): the inspector shows the class and the reason on A06, H01 and H07.

### PR-B2: one-to-one swept hex in the product (size L)

* `quad_source.py` (ladder, rules for mapped, grid and polar sources), `hex_sweep.py`, the dispatch in
  `mesh_worker.py`, writing the swept mesh into the model with every boundary element on its CAD face and edge.
* `GlobalMeshSettings.hex_method`: `"auto"` (sweep what is sweepable, default) or `"subdivision"` (legacy). UI: "Hex"
  means swept; the legacy switch sits under Advanced. Help page and `DECISIONS.md` updated.
* Layers from the size along the axis; an edge-division control on a linking edge sets the layer count; face and edge
  sizing on the source face are honoured; region sizing and inflation on a swept body are reported as not applied.
* Estimate, part cap and price from source quads times layers; `MeshSummary` gains method, hex fraction, source rung
  and scaled Jacobian per body.
* Files: `worker/{quad_source,hex_sweep}.py` (new), `worker/{mesh_worker,sizing,part_cap,quality,high_order}.py`,
  `geometry_kernel/arrangement.py` (new, one cap only here), `models.py`, `jobs.py`, `pricing.py`,
  `apps/web/src/components/workspace/{Inspector,GenerateCard}.tsx`, `components/help/*`, `lib/types.ts`,
  `tests/agentic/suites/{mesh_controls,quality_export}` (hex rows, section 6).
* Tests (`test_wb2_sweep_one_to_one.py`):
  1. A06, A01, D01: 100 % hex, min >= 0.35, median >= 0.85, no negative Jacobian, C3D8 and C3D20.
  2. A04: the polar rule is used, min >= 0.9. A02: the disc rule (block core and rings), min >= 0.6. Both are
     identical in 3 runs.
  3. Element volumes sum to the CAD volume within 1e-9 relative on flat-sided parts and 0.05 % on A04 (quadratic).
  4. Every boundary node lies on its CAD face within 1e-9 of the diagonal (kernel projection); mid-side nodes included.
  5. Every boundary quad is on exactly one CAD face; named selections, element surfaces and node sets of A06 match
     the tet mesh's sets face for face (same faces, areas within 1e-9).
  6. **CalculiX oracle:** A06 C3D20R within 1.5 % of beam theory; A04 C3D20R within 1.5 %.
  7. Linear formulations on A06 are reported as measured (C3D8, C3D8R, C3D8I) and the default follows decision D3.
  8. A curved-source part with deliberately coarse arcs: invalid quadratic elements are straightened and counted.
  9. A non-sweepable body (A03) follows decision D2, with the reason in the summary; `hex_method: "subdivision"`
     still produces today's mesh bit for bit (existing `test_m1_pr09`, `test_m2_pr15` stay green).
  10. Sizing: an edge-division control on a linking edge gives exactly that many layers; a sphere region on a swept
      body produces the "not applied" warning.
  11. Estimate equals the meshed element count exactly; the part cap message counts hexes.
  12. Algorithm 11 never runs in the worker process or on more than one thread; a source that exceeds its budget
      falls to the next rung and the report says so.
  13. UI lane (server): hex on A06, method shown, screenshot; legacy switch visible only under Advanced.

### PR-B3: stacked (many-to-one) sweep and revolve (size L)

* `arrangement.py` in full: projection of all caps, 2D boolean, solid-or-void classification per face and interval,
  maps back to the CAD faces; meridian section for revolve bodies; full turn and sector.
* Rectilinear arrangements are completed into a grid; concentric arrangements get polar rings.
* Revolve: sections that do not touch the axis. A section that touches the axis is swept as a stack when the body is
  also a stack (shafts, discs); otherwise it is "none" with the reason (a sphere stays tets).
* Tests (`test_wb3_stacked_revolve.py`):
  1. H01, H02, H05, B02, B05: 100 % hex, the Jacobian gate, one conformal mesh (every interior face used twice, same
     mid-side nodes on both sides).
  2. Volume equals the CAD volume (1e-9 relative on flat-sided parts, 0.05 % on curved ones).
  3. Blind pockets and bosses: the arrangement face under a pocket is void exactly in the pocket's interval (H02 hub,
     G02 pockets).
  4. A05 and H06 by revolve: gate passed; boundary nodes on the CAD within 1e-9 of the diagonal; A05 volume within
     0.05 % (today -4.9 %); the known failing row `element_types/A05/hex2` passes.
  5. A sector (90 degree) revolve body closes on its two planar ends.
  6. **CalculiX oracle:** H01 tip deflection within 2 % of a converged C3D10 mesh of the same part.
  7. B04, G02, G03 after their Wave A recipe pass the gate; as imported they are reported, with the minimum shown.
  8. F03 (100 holes): reported as measured; gate or documented miss (risk R1).

### PR-B4: MultiZone-lite decomposition (size L, highest risk)

* Starts with a **time-boxed method spike** on H03, H04 and the gusset bracket, end to end (cut, partition with
  shared faces, interval assignment, mapped interfaces, one conformal mesh). The result is posted before the build
  continues; if H03 does not come out conformal and inside the gate, the thread stops and reports.
* `decompose.py`: cut candidates from concave edges with a planar neighbour, scored by "every piece sweepable" and
  interface area; partition by OCP with shared faces; block graph; depth limit and time budget.
* `intervals.py`: one division count per edge class; interface faces mapped; Algorithm 11 excluded on constrained
  faces. A `partition` recipe step; a preview endpoint and a UI overlay that shows the blocks before meshing.
* Share-topology groups of sweepable bodies go through the same block machinery.
* Tests (`test_wb4_multizone.py`):
  1. H03: one cut found, two blocks, one mapped interface; H04: the same; the gusset bracket: three blocks.
  2. H03, H04: 100 % hex, the Jacobian gate, **no free face inside any interface**, node sets continuous across it.
  3. Partition keeps the volume within 1e-9 relative and every original face maps to its pieces (named selections on
     a cut face select all its pieces).
  4. **CalculiX oracle:** H03 tip deflection within 2 % of a converged C3D10 mesh of the same part; no `*TIE` in
     the deck.
  5. H07 (side boss): no partition is applied; the body follows decision D2 and the reason names the round imprint.
  6. C04-style group of sweepable boxes: one conformal hex mesh; a group with a non-sweepable body keeps tets.
  7. Recipe replay on a changed bracket (hole moved) finds the cut again by signature.
  8. UI lane (server): block preview, apply, mesh, screenshots.

### PR-B5: hex in assemblies: instancing, ties, controls (size M)

* Swept prototypes are meshed once and copied by PR-A3's instanced meshing; "make unique" keeps working.
* Mixed assemblies: swept bodies and tet bodies in one job, `*TIE` between touching bodies, hex and tet ties valid.
* Per-body method override (hex or tet for selected bodies), stored as a `hex_method` recipe step.
* Files: `worker/{mesh_worker,instancing,groups,inp_writer}.py`, `models.py`, `Inspector.tsx`, pilot runner
  (`--try-hex` graded per body).
* Tests (`test_wb5_hex_assemblies.py`):
  1. G01: bolts and blocks are swept once per prototype; counts equal the sum over instances; rotated copies keep
     positive Jacobians.
  2. C01 and D06: every body all hex; ties between bodies; `inp_validate` passes; ccx solves.
  3. **CalculiX oracle:** the two-cantilever instance oracle of PR-A3 with swept C3D20R, both within 1.5 %.
  4. A model with one sweepable and one non-sweepable body: per-body methods as chosen, hex fraction reported.
  5. Per-body override to tets on a sweepable body is honoured and survives a geometry change.
  6. Pilot models heatsink, foxtrot (2), gt2 pulley, chess clock in hex: reported per body (gate in B6).

### PR-B6: gate run, results and scorecard (size S)

* `bench_wave_b.py` on `main`, the full pilot with `--try-hex` and screenshots, krc in hex (reported),
  `docs/qa-audit/WAVE_B_RESULTS.md` with the gate table and the Scorecard Delta Table. No production code except fixes
  the gate run finds. Stop for review before any Wave C planning.

## 6. Exact benchmarks and gates

Machine: the cloud container used for every pilot so far (4 vCPU, 15 GB), nothing else running. Every job goes
through the job manager with default settings (fineness 0.5, automatic sizes, 4 threads) unless stated.

### B-HEX (deliverables 2 to 4)

* Parts (decision D1, taken): every single-body corpus part the analyser classifies as sweepable. As imported: A01, A02,
  A04, A05, A06, B01, B02, B03, B05, D01, D02, D03, F03, F04, H01, H02, H03, H04, H05, H06. After their Wave A recipe
  (they exist to carry small features that Wave A removes): B04, G02, G03.
* Protocol: `element_type: hexahedral`, `hex_method: auto`, quadratic and linear; 5 normal runs and 1 deterministic
  run per part, because Algorithm 11 is not repeatable.

| gate | pass when, for every part and all 6 runs |
|---|---|
| hex fraction | 100 % of the elements are hexahedra (no tet fallback, no pyramid, no wedge) |
| scaled Jacobian | corner scaled Jacobian (the product's own metric) **median >= 0.85, min >= 0.35**, none <= 0 |
| quadratic validity | 0 inverted or non-positive-Jacobian elements after the guard; the number straightened is reported |
| on the CAD | every boundary node within 1e-9 of the diagonal of its CAD face; volume within 0.05 % (quadratic) |
| conformal | every interior face used exactly twice, also across block interfaces; no `*TIE` inside a body |
| verdict | PASS or WARN with the gate constants of `b3ddc3d` (a test pins the table) |
| deck | all `inp_validate` checks pass; `ccx` quick check passes |
| analyser | manifest class reproduced for every corpus body |

Reported, not gated: element counts against today's subdivision hexes and against C3D10, time per stage, the source
rung used per part, H07 (expected not sweepable), multi-body corpus files body by body.

### B-ORACLE

| gate | pass when |
|---|---|
| cantilever | A06 swept C3D20R: mean tip deflection within **1.5 %** of Timoshenko theory (0.95967 mm at 1 kN). Spike: -0.77 % |
| tube | A04 swept C3D20R: within **1.5 %** of 0.07658 mm at 1 kN. Spike: -0.27 % |
| stepped shaft, bracket (new Wave B tests) | H01 and H03 swept C3D20R: within 2 % of a converged C3D10 mesh of the same part. Spike: -0.27 % and -0.94 % |
| instances | PR-A3's two-cantilever oracle with swept hexes: both within 1.5 %, equal to each other within 1e-6 relative |

### Regression gate

* `services/mesher`: all 532 existing pytest tests pass, plus the new files. New Wave B test files: at most 120 s in
  total on 4 vCPU; anything slower (F03, krc) lives in the benchmark and the nightly, not on the PR gate. Wave A's
  114 s is accepted as measured (A6-2); the pytest job stays inside its 20 minute limit.
* Server audit lanes (`MESH0_QA_MODES=server`): no row that passes on `b3ddc3d` fails, **except the hex rows whose
  meaning this plan changes, listed here for approval with the plan**:
  * `mesh_controls/element_types/*/hex1` and `hex2`, `quality_export` hex rows (`sweep.test.ts`, `tie_solver.test.ts`):
    they keep their names and now grade the swept mesher (`hex_method: auto`). On sweepable parts they must pass the
    stricter B-HEX numbers. On non-sweepable parts they grade the D2 behaviour.
  * A copy of each of these rows is kept with `hex_method: subdivision` (suffix `_legacy`), so the old path keeps
    its coverage and its two known failures stay visible there.
  * No other row, oracle spec or threshold is touched.
* Corpus: the 34 existing geometries stay byte for byte (`generate_corpus.py --check`); H parts are generated last.
* Pilot: default (tet) verdicts of the 8 models no worse; `--try-hex` results reported per body.
* Frozen folders and gate constants: no difference to `b3ddc3d`.

## 7. Risks

| # | risk | likelihood | what we do |
|---|---|---|---|
| R1 | **Source quad quality is the gate.** Naive ladder: 11 of 17 parts; F03 has no valid source today; margin over 0.35 is moderate on shaft and flange (0.50) | high | Structured sources by rule first (tube and ribbed plate reach 0.975 and 1.00 that way); ladder with a measured quality bar; B04, G02, G03 behind their Wave A recipe. If F03 or any gate part still misses, it is reported as measured and you decide: accept, or carry it to Wave C's repair loop (MMGS can improve quad-source triangles before recombination). |
| R2 | **MultiZone-lite beyond two blocks is unproven** (imprinted interfaces, interval assignment across 3 blocks) | medium-high | Method spike first in PR-B4, posted before the build; scope is planar cuts at concave edges only; anything else is "not sweepable" with the reason. If H03 fails end to end the thread stops and reports. |
| R3 | Algorithm 11: hangs with threads, not repeatable, ignores prescribed divisions, unbounded time | certain | Child process, one thread, time budget, never on constrained faces; deterministic mode skips it; 6-run protocol in the gate. |
| R4 | Wrong classification of swept elements onto CAD faces would corrupt sets, surfaces and named selections silently | medium | Classification by construction plus a kernel distance check on every boundary element; a test compares sets with the tet mesh face for face. |
| R5 | Controls that a sweep cannot honour (region sizing, inflation, proximity) | certain | Reported per control as not applied on that body; per-body override back to tets. |
| R6 | Hex needs the kernel path: +232 MB per worker, IGES and STL excluded | certain | Same lazy import and cache as defeature; the reason is shown for IGES / STL. |
| R7 | Arrangement built in OCCT 8.0.1, meshed in gmsh (OCCT 7.8.1) | low-medium | BREP hand-off with the verified tag map of PR-A1; planar faces only. |
| R8 | Curved mid-side nodes on tapered elements (32 invalid on G02 as imported) | medium | Existing straightening pass on swept meshes, counted in the report; a dedicated test. |
| R9 | Side bosses and nozzles are common and stay tets | certain | Stated limit of Wave B; the report names the blocking imprint; candidates for a later wave. |
| R10 | Thin plates get one layer through the thickness at the default size | medium | Minimum layers through the sweep: 1 for C3D20R, 3 for linear hexes, reported; a control to raise it. |
| R11 | Existing hex rows change meaning | certain | Listed in section 6 for approval; legacy copies keep the old coverage. |
| R12 | CI minutes and test time | low | 120 s budget for new tests; benchmarks run in the cloud session and nightly. |
| R13 | Corpus byte stability; shared types with the frozen PWA | low | H parts last; new fields optional; hex method hidden when the backend is local. |

## 8. Decisions (all three taken as recommended, 2026-12-07)

| # | question | decision | alternative not taken |
|---|---|---|---|
| D1 | Which parts form the "corpus sweepable parts" gate? The corpus has no stepped shaft, flange or two-axis bracket today. | Add H01 to H07 and gate **every** single-body corpus part the analyser calls sweepable (23 parts, section 6); B04, G02, G03 are gated after their Wave A recipe, because they exist to carry features that Wave A removes. | Gate only the clean parts (A01, A02, A04, A05, A06, D01 to D03, H01 to H06) and report the rest. |
| D2 | What does "Hex" do with a body that is not sweepable? | **Tets for that body, reported per body** (method, reason, hex fraction in the summary and the UI), as Ansys "Automatic" does. Subdivision is never used as a fallback. | Fail the job and name the body, as Ansys "Sweep" does. |
| D3 | Default formulation for **linear** swept hexes. The mission says C3D8R. Measured on the swept A06 bar: C3D8R +2.8 %, C3D8I -1.3 %, C3D8 -9.1 %. | **C3D8I** as the linear default on swept hexes (its 8 to 11 % error was a property of subdivision hexes), C3D8R selectable; quadratic stays C3D20R. | C3D8R as the mission words it, with a warning below 3 layers through the thickness. |

## 9. What this plan does not claim

* Nothing here ran inside the product: every number comes from spike scripts on the real STEP files or on parts
  built for the spike.
* The stepped shaft, the flange and the brackets are not corpus parts yet; their corpus versions may differ in
  detail from the spike parts.
* The bracket gate was shown in two separate steps, not end to end; T-bracket and gusset meshes were not made.
* Six of the 17 single-body sweepable files do not pass the gate with the naive source ladder; F03 has no valid
  source mesh at all today.
* krc_actuator in hex, the pilot in hex, and any time or memory number for the product path are not measured.
* The impeller row carried from Wave A is not addressed here.
* No score in the 4 / 4.5 / 6.5 / 5.5 table moves until `WAVE_B_RESULTS.md` shows the passing tests and oracle runs.

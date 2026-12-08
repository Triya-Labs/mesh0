# Wave C implementation plan: closed-loop quality repair, watertight wrap, 30+ model pilot

Status: **approved by Shubham on 2026-12-08 04:35 UTC** ("Approve as recommended": decisions D1 to D4 of section 8
as recommended, the row changes of section 6 with them). Plan-first gate of the commercial-parity program, 3/4/6/5 to
7/8/8/8; the scorecard stands at 5 / 4.5 / 7 / 6.5 after Wave B.
Baseline `main` = `b0ada79` (Wave B closed at 12 of 14 gate rows, PRs 81 to 87). The plan PR (88) changed documents only.

Scope stays server-first: `services/mesher/`, `tests/`, and `apps/web/` outside the frozen folders.
`apps/web/src/engine/` and `apps/web/src/local/` stay frozen at `a2251b8`; no WASM work, no `pwa_parity`.

Carried into Wave C as **gates**, as decided on 2026-12-06 and 2026-12-08:

| carried item | finding | what the gate asks |
|---|---|---|
| Impeller verdict row | A6-1 | PASS or WARN in all 6 runs of the whole Wave A recipe (`bench_wave_a.py imp --defeature`) |
| B03 keeps tetrahedra | B6-1 | 100 % hexahedra inside the B-HEX gate, 12 of 12 runs |
| G03 after its recipe keeps tetrahedra | B6-2 | the same |
| B04 after its recipe fails the solver check | B6-3 | the deck row of B-HEX passes, 12 of 12 runs |
| krc_actuator in hex crashes the mesher | B6-4 | the hex job ends without a crash, every body meshed or named with its reason |

Read before writing this: the mission text, `CAPABILITY_REVIEW.md`, `WAVE_A_PLAN.md`, `WAVE_A_RESULTS.md` (A6-1 to
A6-9), `WAVE_B_PLAN.md`, `WAVE_B_RESULTS.md` (B6-1 to B6-8), and the code under `services/mesher/mesh0_mesher/`.

## 1. What Wave C must deliver

| # | Deliverable (mission text, shortened) | Hard gate |
|---|---|---|
| 1 | `mmgpy` (MMG3D + MMGS) in a goal-driven repair loop with a "Mesh-to-Spec" contract: target minimum SICN, maximum aspect ratio, element cap | existing CI green |
| 2 | When the gmsh mesh has FAIL or WARN elements: take the failing elements and their 2-ring, try (a) a local, CAD-aware size change, (b) MMG local optimisation or remesh with required triangles on interfaces, (c) Jacobian-guarded projection of quadratic mid-side nodes | **the loop rescues at least 3 failing or sliver-heavy geometries with no manual step** |
| 3 | An explicit watertight wrap fallback for corrupt or non-manifold STEP and STL files, with a clear UI warning and a volume delta report | wrap tests of section 6 |
| 4 | The real-world pilot grows from 8 to 30+ open-licensed models (castings, sheet metal, brackets, impellers, bolted assemblies, pressure components) with an automated benchmark report: import %, PASS / WARN / FAIL %, CalculiX solve %, runtime | **at least 90 % of the models give a valid deck that CalculiX solves, and at most 5 % end with verdict FAIL** (reading in decision D2) |
| carried | the five rows above | as stated above |
| all | | zero regression on the corpus and the server tests; CalculiX oracle and the new Wave C tests pass before each merge |

## 2. How the numbers were taken

* Cloud container, 4 vCPU, 15 GB, Python 3.13, gmsh 4.15.2 (OCCT 7.8.1), cadquery-ocp-novtk 8.0.1.1, ccx 2.21,
  `main` = `b0ada79`. Nothing in the repository was changed.
* `mmgpy` 0.18.0 was installed into a separate folder. Thirteen throwaway spikes (`c0` to `c13`), kept with their raw
  results in the project files (`wave-c/spikes/`, README inside). They are evidence for this plan, not product code.
* Every mesh in the spikes comes from the product's real workers (`geometry_worker`, `mesh_worker`, default settings:
  C3D10, fineness 0.5, automatic sizes, 4 threads). The repair spikes read the exported `mesh.msh`, work on its
  corner (straight-sided) tetrahedra, and measure with gmsh's own `minSICN`, the metric the product's verdict uses.
  They do **not** write the repaired mesh back into the product.
* Deck checks are the pilot's own (`inp_validate`, `ccx_quick` of `run_pilot.py`: gravity load, 300 s limit).
* Pilot files at their pinned sha256 (`fetch_mit_corpus.py`). Candidate files for the larger pilot were read from
  their repositories at the commits named in section 3.6.

## 3. Findings

### 3.1 Dependency footprint of `mmgpy`

| item | measured | note |
|---|---|---|
| Release | `mmgpy` 0.18.0, MIT bindings; bundles MMG 5.8.0 (MMG itself is LGPL) | wheels for CPython 3.11 to 3.14, manylinux x86_64 |
| Wheel | 9.8 MB; about 22 MB installed | |
| Requires | numpy >= 2.1 (the lock has 2.4.6 and 2.5.5), **scipy >= 1.13 (new: 35 MB wheel, 111 MB installed)**, rich, patchelf (Linux) | about **+135 MB** installed in all |
| Lock file | `uv pip compile --universal --generate-hashes` resolves in 1.0 s; 6 new entries (mmgpy, scipy for the two Python ranges, rich, markdown-it-py, mdurl, patchelf), 156 new hashes | the "lock is up to date" CI step keeps working |
| Import cost | 0.19 s and 38 MB RSS for `import mmgpy` | import only in the repair code, never in the FastAPI process |
| Three engines in one process | OCP 8.0.1.1, gmsh 4.15.2 and MMG 5.8.0 loaded together, a gmsh mesh remeshed by MMG: works, 642 MB RSS (OCP is most of it) | no symbol clash seen |
| API | `MmgMesh3D` / `MmgMeshS`: required triangles, edges and vertices, references kept per triangle and edge, local parameters, size maps, level-set discretisation (`remesh_levelset`) | everything the mission names is there |
| New apt packages | none | |
| Docker image | not built here (no Docker daemon); expected growth about +135 MB | measured in PR-C1 |

### 3.2 Why the impeller row fails (finding A6-1; spikes C1, C3)

Nine runs of the whole recipe (text defeature, then the suggested strip limit) with the raw mesh worker:

| result | runs | detail |
|---|---|---|
| WARN | 4 | worst SICN 0.0114 |
| **FAIL** | **2** | 2 elements (worst 0.0093) and 1 element (worst 0.0084), the same place as in the Wave A gate run |
| worker ended with signal 11 after 4 s | 3 | another job was running on the machine at the time; two later runs alone did not crash. Not looked into further (see 3.7 and PR-C7) |

What the failing meshes look like:

* **Straight-sided, no element fails.** The corner tetrahedra of all three meshes looked at have minimum SICN 0.0129.
  The failing elements appear only when the edges are curved: the quadratic SICN of those elements drops to 0.0084 to
  0.0093. The same is true of one new pilot candidate (ODRI foot structure, section 3.5): 24 failing elements, none
  of them failing with straight sides. Four other new candidates fail with straight sides already (section 3.5).
* **Every low element has one very short edge on the boundary.** Of the 36 tetrahedra below SICN 0.03, all 36 have a
  shortest edge far below a seventh of their longest (median 0.031 mm against 5.2 mm), with both ends on the
  boundary, and 33 have all four nodes on the boundary. They are the tetrahedra standing on the 0.03 to 0.07 mm
  blade-edge strips that Wave A named.

### 3.3 Three repair operators, tried on the same meshes (spikes C2, C4, C5)

| operator | part | failing elements before | after | minimum SICN before / after | cost |
|---|---|---|---|---|---|
| **MMG3D on the 2-ring patch, surface frozen**, interface triangles required | impeller, recipe (1,371 tetrahedra in the patch, 363 interface triangles) | 0 straight-sided | 0 | 0.0129 / **0.0111 (worse)** | 0.9 s |
| **MMG3D on the patch, surface free** within a Hausdorff bound (five settings) | the same | 0 | **3 to 81 new failing elements**, or MMG stops with an error | 0.0129 / 0.0002 to 0.0015 | 0.8 to 7 s, up to 227,000 tetrahedra in the patch |
| MMG3D optimisation of the whole mesh | the same | | did not return in 5 minutes; stopped | | |
| **Collapse of short boundary edges** (array code, spike) | impeller, recipe | 0 straight-sided; 101 below 0.05 | 12 below 0.05 | 0.0129 / **0.038** | 44 collapses, largest node move 0.126 mm, volume -0.0006 %, 0.14 s |
| the same | **impeller as imported (no recipe)** | **118** | **0** | 0.00058 / **0.024** | 121 collapses, 0.131 mm, volume +0.0001 %, 0.3 s |
| the same | **G03 as imported** | **106** | **0** | 0.0020 / **0.349** | 39 collapses, 0.004 mm, volume -0.0001 %, 0.1 s |
| the same | **ODRI foot structure** (new pilot candidate) | 0 straight-sided; 194 below 0.05 | 0 below 0.05 | 0.0199 / **0.158** | 48 collapses, 0.020 mm, volume +0.00002 %, 0.6 s |
| **SICN guard on curved edges** (an element that fails only when curved gets straight edges) | impeller, recipe, the two failing runs | 2 and 1 (quadratic) | **0 and 0** | 0.0093 / 0.0114 and 0.0084 / 0.0114 | 3 and 2 elements straightened; 8 and 5 mid-side nodes moved, at most 0.119 mm |
| the same | ODRI foot structure | 24 (quadratic) | **0** | 0.0045 / 0.0199 | 24 elements straightened, 72 mid-side nodes moved, at most 0.002 mm |

The same operators on the four other failing parts of the new baseline (section 3.5; spikes C4, C2, C11, C12, C13).
All four fail with straight sides, so the guard changes nothing on them:

| part | failing today | collapse, spike settings | collapse, wider (edge under 0.3 of the element, CAD vertices may merge, node move at most 0.2 mm) | MMG3D on the 2-ring patch | face sizing at half the local size on the faces that carry the failing elements | Wave A's suggested virtual topology |
|---|---|---|---|---|---|---|
| SO-ARM motor holder base | 6 | 2 | **0** (min SICN 0.018, 11 collapses, 0.148 mm, volume +0.0001 %) | not run | 12 (329,008 elements); a quarter: over the part cap | 6 |
| SO-ARM wrist roll pitch | 24 | 19 | 1 (min 0.0096); **0** with moves up to 0.5 mm allowed (largest 0.32 mm, volume -0.004 %) | not run | 21; a quarter: 24 | 23 |
| **SO-ARM base** | 19 (worst SICN 0.000003) | 13 | **17**; 11 with moves up to 0.5 mm | surface frozen: **41**; surface free: **94** | **33**; a quarter: 65 | 19 |
| **SO-ARM 4040 base mount** | 32 | 16 | **16** | surface frozen: 32 with 1 ring, 31 with 2 | **43**; a quarter: over the part cap | none suggested |

Where their failing elements sit (spike C13): on the first three parts every failing tetrahedron has all four nodes
on the boundary, on three or more CAD faces, three of them on CAD edges: features smaller than the element. On the
4040 base mount 30 of the 32 have three boundary nodes and one node inside, 22 of them over a short boundary edge.

Reading:

* **MMG as a black box does not rescue these parts.** Where the surface mesh itself makes the sliver (a 0.03 mm
  edge under a 5 mm element), a frozen surface leaves nothing to improve, and a free surface made the patch worse in
  every setting tried. In all runs the required interface triangles stayed where they were to 1e-14 mm, so the
  mechanism the mission asks for (local remesh, interfaces locked) works; what is missing is a setting that helps on
  thin strips.
* **A collapse of the short edge is the operator that works here.** It is a mesh-space version of Wave A's strip
  collapse: two boundary nodes closer than a small fraction of the element size become one. The mesh stays conformal
  and closed in every run (every interior face used twice, every skin edge used twice, no inverted element), and the
  cost in geometry is the node move, which is known exactly and reported.
* **The elements that fail the gate runs are made by curving.** A guard that refuses to curve an element below the
  fail line clears them. The existing guard (`high_order.straighten_invalid`) looks at the scaled Jacobian only.
* The two together answer the impeller row: the guard removes the failing elements of both failing runs, and the
  collapse lifts the straight-sided minimum from 0.013 to 0.038, so the row no longer sits on the line.
* **Two of the five new failing parts are cleared by nothing tried here** (SO-ARM base, SO-ARM 4040 base mount):
  not by the collapse, not by MMG with the surface frozen or free, not by a finer local size (which made every one of
  the four parts worse or sent it over the part cap), not by Wave A's suggestion. Their cause is not traced; it is
  the first task of PR-C2. A third (wrist roll pitch) is cleared only with node moves up to 0.32 mm.
* MMG has not improved a single patch in these spikes. What is left untested is a sliver **inside** the body (a
  failing element with at most two boundary nodes), which none of these parts has in number. PR-C2 starts with that
  spike, and MMG stays the engine of the wrap either way.

### 3.4 Watertight wrap by level set (spike C7)

The wrap stays inside the three engines: gmsh makes a tetrahedral background mesh of the bounding box, the
generalised winding number of the source triangles (robust to holes, flipped and self-intersecting triangles) gives
inside and outside at its nodes, MMG refines the background mesh towards the surface and then discretises the zero
level set (`remesh_levelset`). The inside tetrahedra are the wrapped body.

| source | what is wrong with it | wrap | volume | distance from the source surface | quality | time |
|---|---|---|---|---|---|---|
| D05 leaky STL (sphere r 40, 19,019 triangles) | 3 open edges; today "no volume to fill" | closed, manifold, 192,152 tetrahedra | **-0.18 %** against the exact sphere | max 0.54 mm (0.39 % of the diagonal), mean 0.22 mm | min SICN 0.43, 0 failing | 76 s |
| F01 self-intersecting STEP | a corner pulled through the bottom face; today the volume mesher stops with a PLC error | closed, manifold, 118,974 tetrahedra | 246.4 mm3 (the part has no defined volume) | max 0.13 mm (0.8 % of the diagonal) at the sharp edges | min SICN 0.022, 0 failing | 46 s |

* It works on both failure classes the mission names. Sharp edges come out rounded at about the element size, and the
  CAD faces are gone: selections can only be carried over by nearest source face.
* The spike's winding number is the exact formula by brute force (9,646 points against 19,019 triangles: 8.8 s on 4
  processes). The product needs a tree for it.
* Both wraps are far finer than a default mesh of the same part; size control is part of PR-C4.

### 3.5 The repair loop sees more than the pilot showed: real parts that fail today

Default pipeline (geometry job, mesh job, `inp_validate`, quick CalculiX check) on 42 candidate files for the larger
pilot (section 3.6), none of them seen before (spike C6):

| group | files | meshed | PASS | WARN | FAIL | no mesh | deck valid | solved in 300 s |
|---|---|---|---|---|---|---|---|---|
| `step.parts` "simple" parts (3 to 18 faces; placeholders, see 3.6) | 21 | 21 | 20 | 1 | 0 | 0 | 21 | 21 |
| pilot repositories: foxtrot cuboid, chess bishop, king, pawn, rook | 5 | 4 | 1 | 3 | 0 | 1 | 4 | 4 |
| ODRI actuator hardware: 2 pulleys, foot structure, 2 lower-leg parts | 5 | 5 | 1 | 3 | 1 | 0 | 5 | 4 |
| SO-ARM100: 11 printed arm parts (34 to 572 faces) | 11 | 9 | 1 | 4 | 4 | 2 | 9 | 9 |
| **all 42** (every file imports) | 42 | 39 | 23 | 11 | 5 | 3 | 39 | **38 (90 %)** |
| **the 21 real parts** (without the placeholders) | 21 | 18 | 3 | 10 | **5 (24 %)** | **3** | 18 | **17 (81 %)** |

The eight parts that do not get through today:

| part | today | what the spikes did with it |
|---|---|---|
| ODRI foot structure (237 faces, 101,207 elements) | FAIL, 24 elements, all made by curving | guard: 0 failing (section 3.3) |
| SO-ARM motor holder base (204 faces) | FAIL, 6 | wider collapse: 0 failing, largest move 0.148 mm |
| SO-ARM wrist roll pitch (291 faces) | FAIL, 24 | 1 left at moves up to 0.2 mm; 0 at up to 0.32 mm |
| SO-ARM base (572 faces) | FAIL, 19, worst SICN 0.000003 | **not cleared by anything tried** |
| SO-ARM 4040 base mount (178 faces, 131,460 elements) | FAIL, 32 | **not cleared by anything tried** |
| chess bishop | no mesh: "overlapping facets on surface 8 surface 17" | a case for the wrap; not run |
| SO-ARM handle | no mesh: "PLC Error: a segment and a facet intersect" | a case for the wrap; not run |
| SO-ARM moving jaw (189 faces) | **the mesh worker ends with signal 11 after 4 s, in 2 of 2 runs with nothing else running** | a small, repeatable crash for PR-C7 |

* On real parts the default pipeline is at **81 % solved and 24 % FAIL**, against a gate of 90 % and 5 %. The
  placeholders would lift both numbers and prove nothing; the suite rule of PR-C5 keeps them out.
* One more deck did not solve: ODRI pulley centre (103,518 elements, verdict WARN) ran into the 300 s limit of the
  direct solver. This is the effect of decision D4 (b) on a tetrahedral deck.
* The corpus parts made to be dirty behave as known: G03 as imported FAIL with 106 elements, D04 (open shell) 1
  failing element, F01 no volume mesh (PLC error), D05 leaky refused ("not closed, 3 open edges").

### 3.6 Where 30+ open-licensed models can come from

| repository (commit read) | licence | STEP files | usable | categories |
|---|---|---|---|---|
| the five repositories of today's pilot | MIT, MIT / Apache-2.0 | | the 8 pilot models, plus chess bishop, king, pawn, rook and foxtrot cuboid | impeller, bolted assembly (krc), free-form parts, extrusions |
| `TheRobotStudio/SO-ARM100` (`141aea7`) | Apache-2.0 | 36 | about 25 printed arm parts and 2 assemblies (the servo model is a vendor part: excluded) | housings and moulded-style parts, brackets, plates, assemblies |
| `open-dynamic-robot-initiative/open_robot_actuator_hardware` (`66af152`) | BSD-3-Clause | 7 | foot and leg structures, 2 pulleys, a 26 MB biped assembly (the motor is a vendor part: excluded) | machined structures, bolted assembly |
| `earthtojake/step.parts` (`c611332`) | MIT, project-original parts only | 16,847 | few: every "simple" part tried (gears, couplings, hubs, knobs) is a 4-face tube, a placeholder. The heatsink and pulley families already in the pilot are real | extrusions |
| `FreeCAD/FreeCAD-library` (`abe9eaf`) | **CC-BY 3.0** (assets) | 2,592 | HVAC ducts and transitions (8), pneumatic cylinders, fixings and a valve manifold (18), pillow blocks, corner brackets and joining plates (18), blowers and fans (3), a vacuum pump | **sheet metal, pressure components, castings, brackets** |
| `nasa-jpl/open-source-rover`, `ODriveRobotics/ODriveHardware` | Apache-2.0, MIT | 23, 5 | none: electronic vendor models and boards | |
| `AngelLM/Thor`, `prusa3d/Original-Prusa-i3`, `VoronDesign/Voron-2` | CC-BY-SA 4.0, GPL-2, GPL-3 | 72, 22, 3 | not proposed (share-alike and copyleft) | |

The permissive repositories give enough models (about 45), but **no sheet metal and no pressure component**, and one
impeller. Those categories exist with an open licence only in the FreeCAD library, which is CC-BY 3.0. This is
decision D3. Files are fetched at a pinned commit and sha256 and never committed, as today.

### 3.7 The four hex rows carried from Wave B (spikes C8, C9)

* **B03.** The product's deterministic rung (simple full-quad recombination) reports a minimum of 0.21 on B03's
  source face. The same rung on the same face with a plain size of 2.5 mm, with and without 12 to 24 divisions per
  turn, gives **0.79 to 0.93, median 1.00** (409 to 526 quads). So the rung can mesh the face; the miss comes from
  the sizes the product hands to it. Not traced further: that is the first task of PR-C6.
* **G03 after its recipe.** With the sweep's two geometric tolerances widened to the recipe's own limit (0.00439 mm
  instead of 1e-7 of the diagonal), the refusal "edge 9 is not straight along the sweep" is gone, and the body is
  refused one step later: no source rule applies, because the source's edges are tolerant too ("neither straight
  nor part of a round hole"). The recipe's stated deviation has to be carried through the analyser, the source rules
  and the on-the-CAD check together. **Not shown.**
* **B04 after its recipe.** Nothing new measured. Wave B's gate run showed the cause (50,842 hexahedra from 0.02 mm
  levels, the direct solver out of memory at 13.5 GB) and that the same deck passes with CalculiX's iterative solver
  (reactions balance to 0.01 %). The new baseline has the same effect on a tetrahedral deck: the direct solver did
  not finish a 103,518-element part in 300 s (section 3.5). This is decision D4.
* **krc_actuator in hex (B6-4).** Not narrowed down here: one run costs 10 to 12 minutes. Two facts for the design:
  the tetrahedral control was repeated here in deterministic mode and holds (job succeeded in 583 s, 1,488,501
  C3D10, 929 failing elements, as in Wave B's gate run), so the crash belongs to the hex path; and the raw mesh
  worker ended with signal 11 on the single-body impeller in 4 of 11 runs when a second job was running on the
  machine, and on the SO-ARM moving jaw in 2 of 2 runs with nothing else running (section 3.5). Crashes of the
  meshing engine are not rare, and today only some stages are relaunched.

### 3.8 What is proven and what is not

| gate or capability | evidence | status |
|---|---|---|
| mmgpy beside gmsh and OCP, lock file, footprint | section 3.1 | **shown** |
| rescue of 3 failing geometries with no manual step | impeller as imported 118 to 0, G03 as imported 106 to 0, ODRI foot structure 24 to 0, SO-ARM motor holder base 6 to 0 | **shown in a spike on the exported mesh**, not written back into the product |
| every failing part of the new baseline rescued | 2 of 5 cleared, 1 only with moves up to 0.32 mm, **2 cleared by nothing tried** | **not shown** |
| impeller verdict row, 6 of 6 | guard clears both failing runs; collapse lifts the margin to 0.038 | **shown on 2 failing runs**, not as a 6-run gate |
| interface triangles survive a local MMG remesh | 363 required triangles unchanged to 1e-14 mm | **shown** |
| MMG improves a patch | worse or unchanged on every patch tried (impeller strips, SO-ARM base, 4040 base mount); slivers inside the body not tried | **not shown** |
| the repaired mesh inside the product (classification on CAD faces, sets, named selections, instances, ties, quadratic nodes back on the CAD, deck) | not spiked; PR-A3 and Wave B already write meshes gmsh did not make | **not shown** |
| local size change as a repair step | Wave A: impeller, 4.6 times the elements and still a failing run. Here: four parts, each with more failing elements than before or over the part cap | **shown not to help as tried**; kept as the last operator, under the element cap, taken only when it is better |
| wrap of a leaky STL and of a self-intersecting STEP | closed and manifold, -0.18 % volume on the sphere, 0 failing elements | **shown in a spike**; size control, speed, selections and thin walls not shown |
| 30+ models with open licences | about 45 permissive candidates read; two categories only under CC-BY | **shown**, pending D3 |
| 90 % solvable, at most 5 % FAIL on the larger pilot | baseline of 42 candidates in section 3.5: the 21 real parts are at 81 % and 24 % today; with every spike result counted, 2 of 21 would still end FAIL (10 %) | **not shown**; the suite is not fixed yet and the gate is not in reach with what was tried |
| B03 in hex | the rung reaches 0.79 to 0.93 outside the product | **shown in a spike**, cause in the product not traced |
| G03 after its recipe in hex | one refusal removed, the next one found | **not shown** |
| B04 after its recipe, deck row | passes with the iterative solver (Wave B gate run) | **shown**, pending D4 |
| krc_actuator in hex without a crash | the tetrahedral control holds; nothing on the crash itself | **not shown** |

### 3.9 Repository facts that shape the design

* The mesh job makes the linear mesh first and the quadratic nodes in a separate, explicit step
  (`high_order.make_quadratic`, PR-P2). The repair loop fits between the two, and the curve guard at the end of the
  second.
* Everything after meshing (quality, sets, surfaces, deck, `.msh`, viewer buffers) reads the gmsh model. PR-A3
  (`instancing.copy_meshes`) and Wave B (`hex_sweep.write`) already write meshes that gmsh did not generate onto
  model entities, with every boundary element on its CAD face. The repaired patch goes back the same way.
* The job manager relaunches a worker that died on a signal only inside an announced stage with a fallback
  (`jobs._stage_relaunch`: high-order optimisation, Blossom recombination). A crash anywhere else fails the job.
* G03 is in the corpus to fail as imported (`mesh_expect`: "by design ... verdict FAIL"), and Wave A's tests and one
  UI row assert that. An automatic repair changes what those rows see: section 6 lists them (decision D1).
* The STL path refuses an open surface with a clear message and never guesses; F01's failure card offers retries.
  The wrap is one more offer on those cards, never a silent step.
* Server tests today: 726 pytest tests in 449 s; Wave A's files take 114 s and Wave B's 95 to 133 s.

## 4. Architecture

```
services/mesher/mesh0_mesher/repair/                 REPAIR_API 1 (the third engine, plain data in and out)
  spec.py        Mesh-to-Spec contract: target minimum SICN, maximum edge ratio, element cap, allowed deviation
                 from the CAD; the defaults are the gate constants of worker/quality.py, never looser
  metrics.py     the product's tet metrics on arrays (checked against gmsh's minSICN)
  patch.py       failing elements and their 2-ring; the patch skin split into interface triangles (required) and
                 CAD triangles (reference = face tag); cause per failing element
  collapse.py    short-edge collapse on the boundary: CAD vertex before curve before face, deviation accounting
  mmg.py         the only module that imports mmgpy: local MMG3D / MMGS in a child process under a time budget
  loop.py        measure, pick the next operator for the cause, apply, measure again, keep only what is better
  wrap.py        watertight wrap: winding number (tree), background mesh, MMG3D level set, nearest-face labels
services/mesher/mesh0_mesher/worker/
  mesh_worker.py   repair stage after the linear mesh; the repaired patch is written into the model
  high_order.py    curve guard: an element is never curved below the fail line; touched edges get their
                   mid-side nodes on the CAD again, under the same guard
  wrap_worker.py   the wrap job
services/mesher/mesh0_mesher/geometry_kernel/recipe.py    step kinds `repair` and `wrap`, with their outcome
```

Rules:

* **Three engines, one direction** (unchanged): the kernel prepares geometry, gmsh meshes it, the repair engine
  works on the finished mesh. MMG is never asked to mesh a clean part and gmsh is never asked to repair.
* **The loop only keeps improvements.** Each operator works on a copy of the patch; the result is taken only when
  it has fewer failing elements (then fewer warned ones) by the product's own metrics, stays conformal, inverts
  nothing and stays inside the contract's deviation and element cap. A part with no failing element is not touched:
  its deck is bit for bit the deck of `repair: off`.
* **Operator order by cause**: short boundary edge: collapse. Sliver inside the body: MMG with the surface frozen.
  Anything left: one local size change under the element cap. Elements that fail only when curved: the guard.
  The report names, per operator, the elements touched, the largest node move and the volume before and after.
* **Interfaces are locked.** Triangles shared with another body (shared topology, ties, instance prototypes and
  their copies) are required: they are in every patch as they are, and a test compares them bit for bit.
* **Nothing is hidden and no threshold moves.** `worker/quality.py` stays as it is. The verdict is computed after
  the repair with the same rules, the summary keeps the counts from before the repair beside those after it, and a
  CAD face that loses all its triangles to a collapse is reported like a face removed by defeaturing, with every
  selection that named it.
* **MMG runs in a child process under a time budget**, on a patch, never on the whole mesh (the whole-mesh call did
  not return in the spike). A budget overrun or a crash costs that operator, not the job.
* **The wrap is explicit.** It runs only when the user asks for it (a button on the failure card, `wrap: true` in the
  API, a `wrap` recipe step). The result carries a permanent banner with the volume delta and the largest distance
  from the source, and the deck header says the geometry was wrapped.
* **Recipe.** `repair` (the contract and what was done) and `wrap` (size and outcome) are recorded and replayed on a
  changed CAD like `defeature`. Wave A and B recipes must still parse.
* **Determinism.** Collapse and guard are array code and repeatable; MMG runs on one thread on a fixed patch.
  `deterministic: true` stays repeatable end to end.

## 5. PR split

Order: **PR-C1, PR-C5 and PR-C6 in parallel** (merge order C1, C5, C6), then **PR-C2, PR-C3, PR-C4 and PR-C7 in
parallel** (merge order C3, C2, C4, C7), then **PR-C8**. One project thread per PR. PR-C5 and PR-C6 need nothing
from PR-C1; PR-C7 starts with its diagnosis and rebases onto PR-C2 before it merges. New corpus parts are appended
last in `GEOMETRIES`.

### PR-C1: repair engine foundation (size M)

* `mmgpy==0.18.0` in `requirements.txt`, the lock, the Dockerfile, CI and `setup_env.sh`; image size reported.
* `repair/spec.py`, `metrics.py`, `patch.py`, `mmg.py` (child process, time budget), the report format.
* `GlobalMeshSettings.repair` (`"auto"` or `"off"`) and the contract fields; recipe step kind `repair` (schema and
  validation). In this PR the stage **measures only**: the summary lists the failing elements by cause (short
  boundary edge, interior sliver, curved only, other). No mesh changes yet.
* `tests/agentic/pilot/bench_wave_c.py` (sub-commands `repair`, `wrap`, `hex`; through the job manager).
* Files: `repair/*` (new), `requirements.txt`, `requirements.lock`, `Dockerfile`, `tests/agentic/setup_env.sh`,
  `worker/mesh_worker.py`, `models.py`, `geometry_kernel/recipe.py`, `apps/web/src/lib/types.ts`, docs.
* Tests (`test_wc1_repair_foundation.py`):
  1. gmsh, OCP and mmgpy load in one worker process; the FastAPI process imports none of mmgpy, scipy, OCP.
  2. The array SICN equals gmsh's `minSICN` within 1e-12 on every tetrahedron of A03 and of G03 as imported.
  3. Patch of G03 as imported: failing elements plus 2 rings; skin split into interface and CAD triangles; every CAD
     triangle carries its face tag; putting the patch back unchanged gives the same mesh bit for bit.
  4. MMG on that patch with every skin triangle required: skin nodes unchanged to 1e-12; a budget overrun kills
     the child and returns "no change".
  5. Causes: G03 as imported 106 failing, all "short boundary edge"; a planted interior sliver is "interior".
  6. Contract validation (a target below the gate constants is refused); `repair` recipe step round-trips; every
     Wave A and B recipe fixture still parses.
  7. With `repair: "auto"` in this PR every deck of A06, G03 and C04 is bit for bit the deck of `main`.

### PR-C2: sliver repair in the product (size L)

* Starts with a **time-boxed spike, posted before the build continues**, in two parts. (1) The cause of the failing
  elements of SO-ARM base and SO-ARM 4040 base mount, which nothing in section 3.3 clears, and the operator that
  answers it (candidates: collapse across a small CAD face, a swap of the flat element, a bounded move of a boundary
  node along its face). (2) MMG on a mesh with planted interior slivers, surface frozen, and one more search for
  settings that improve a thin-strip patch. An operator enters the loop only where the spike shows an improvement.
  If the two parts stay uncleared, the thread stops and reports before building further.
* `collapse.py`, `loop.py`; the stage in `mesh_worker.py` after the linear mesh; the patch written back with every
  boundary triangle on its CAD face and every curve edge on its CAD edge; instanced prototypes repaired once.
* The contract in the UI ("Mesh to spec": target minimum SICN, maximum edge ratio, element cap, allowed deviation)
  and the repair report in the quality panel (before and after, operators, largest move, volume change), with the
  repaired region highlighted in the viewer.
* Local size change as the last operator: one re-mesh of the body with a size field around the remaining failing
  elements, kept only if fewer elements fail and the element cap holds.
* New corpus part **I01**: block with a knife edge rounded at 0.03 mm (the impeller's blade-edge strip in a part
  that meshes in a second).
* Files: `repair/{collapse,loop}.py` (new), `worker/{mesh_worker,instancing,groups,quality}.py`, `models.py`,
  `apps/web/src/components/workspace/{Inspector,GenerateCard,Diagnostics}.tsx`, `components/help/*`,
  `tests/corpus/generate_corpus.py`, `tests/agentic/suites/{quality_export,ui}`.
* Tests (`test_wc2_sliver_repair.py`):
  1. G03 as imported: verdict FAIL to PASS or WARN, 0 failing elements, largest node move at most the suggested
     strip limit (0.0044 mm), volume within 0.001 %; three normal runs and a deterministic one.
  2. I01: the same, and the report names "short boundary edge" and the face that was absorbed.
  3. After every repair: each interior face used twice, the skin closed, no unused node, no inverted element; the
     nodes and elements outside the patches are bit for bit those of `repair: off`.
  4. Every named selection, element surface and node set resolves, or is reported as absorbed with the face that
     lost its triangles; surface areas change by no more than the reported moves allow.
  5. C04 (shared topology), C01 (ties) and G01 (instances): interface triangles bit for bit; every instance copy
     equals its repaired prototype; the tie oracle still passes.
  6. Never worse: on every corpus part the failing and the warned counts after the loop are at most those before;
     parts without a failing element are bit for bit unchanged.
  7. Contract: a target of 0.05 on G03 is reached or the report lists what is left; allowed deviation 0 makes no
     collapse and says so; the element cap is never exceeded.
  8. MMG operator (if the spike keeps it): the planted interior sliver is removed, the surface is bit for bit.
  9. **CalculiX oracle:** A06 with a planted 0.01 mm edge step, repaired: tip deflection within 1.5 % of beam
     theory; G03 repaired: `inp_validate` and the quick solver check pass.
  10. `repair` recipe step: recorded with its outcome, replayed on E04 (fillet added) without error.
  11. UI lane (server): G03 with the repair report and the highlighted region, screenshot.

### PR-C3: curve guard and mid-side nodes of repaired edges (size S to M)

* `high_order.py`: after the quadratic step, an element whose curved SICN is at or below the fail line while its
  straight-sided SICN is above it gets straight edges, repeated until none is left; counted and reported with the
  largest mid-side node move, beside the existing Jacobian guard. Mid-side nodes of edges a repair touched are put on
  the CAD again and pass the same guard.
* Tests (`test_wc3_curve_guard.py`):
  1. A fixture whose elements fail only when curved (thin curved rim): quadratic failing elements to 0, every
     straightened element reported, largest move reported and below the element's own edge length.
  2. Elements that are not straightened keep their nodes bit for bit; A05 torus and A02 cylinder: nothing is
     straightened and the volume gates of `main` hold.
  3. An element that fails with straight sides too is left to the verdict (the guard hides nothing).
  4. Swept hexahedra and inflation layers are not touched.
  5. The count appears in the summary, the UI warning and the deck comment; the run is repeatable.
  6. Benchmark rows (not on the PR gate): impeller recipe 6 runs, ODRI foot structure.

### PR-C4: watertight wrap fallback (size L)

* `repair/wrap.py`: source triangles (the STL, or the kernel's tessellation of every face of a B-Rep), winding number
  with a tree, background mesh, adaptation, level set, the inside region, labels by nearest source face, size from
  the job's sizes, thin-wall warning (walls thinner than two elements are named before the wrap runs).
* `wrap_worker.py`, the endpoint, the button "Wrap and mesh" on the failure cards (open or non-manifold STL, failed
  volume mesh of a B-Rep), the permanent banner with volume delta and largest distance, the `wrap` recipe step.
* New corpus parts **I02** (STEP whose faces overlap, as `chess_bishop` does) and **I03** (STL with holes, flipped
  triangles and a duplicated patch).
* Tests (`test_wc4_wrap.py`):
  1. D05 leaky: closed and manifold, volume within 1 % of the sphere, verdict PASS or WARN, deck valid, ccx passes.
  2. F01, I02, I03: the same checks; the report gives the largest and mean distance from the source.
  3. D05 closed (a clean STL): wrap volume within 0.5 % of the direct mesh's volume.
  4. The tree winding number equals the exact formula within 1e-6 on 1,000 points of I03.
  5. Labels: a selection on F01's bottom face and on two faces of I02 resolves on the wrap.
  6. B01 thin plate at a coarse size: the thin-wall warning names the wall; the volume delta is reported.
  7. The wrap never runs unless asked: every failing job of `main` fails the same way without the flag.
  8. Time: D05 under 60 s at the default size; MMG in a child under a budget.
  9. UI lane (server): F01 failure card, wrap, banner with the volume delta, screenshots before and after.

### PR-C5: pilot suite of 30+ models and the automated benchmark (size M)

* `fetch_mit_corpus.py` becomes `fetch_pilot_corpus.py` (the 8 ids and the old command keep working): licence table
  per repository, pinned commit and sha256 per file, category per model, the vendor-part rule, `SOURCES.md`.
* The suite is **fixed in this PR before any repair code runs on it**, by a written rule: every usable file of the
  sources of section 3.6 up to a cap per source, at least 3 models in each of the six categories. A model is left
  out only for licence, vendor origin or size (over 64 MB), never for failing.
* `run_pilot.py`: resumable per model, a batch mode without the browser for the benchmark (the browser session and
  screenshots stay for the first 8), solver choice per decision D4.
* `report.py`: the benchmark table (import %, PASS / WARN / FAIL %, deck valid %, solve %, runtime, per category),
  a "rescued by repair" column, JSON for the trend. The nightly workflow runs it; the PR gate runs two tiny models.
* The baseline of the fixed suite on `main` is committed (`docs/qa-audit/raw/pilot_baseline.json`).
* Tests: fetch rules (licence text, pin, vendor rule), report arithmetic, resume after a killed model.

### PR-C6: the hex rows carried from Wave B (size M to L)

* **B03:** trace why the product's full-quad rung reports 0.21 where the plain rung reaches 0.79 to 0.93, and fix
  the sizes given to sources with profiles far smaller than the element size. Both the normal and the
  deterministic run must sweep.
* **G03 after its recipe:** a body that carries a tolerant recipe step is analysed, sourced, swept and checked
  within that step's stated deviation (decision D4); the report shows the deviation used.
* **B04 after its recipe:** the solver check of the oracle and of the pilot chooses the equation solver by deck
  size (decision D4); the per-body report warns when a swept mesh has many times the elements of the tetrahedral
  estimate and names the thin levels that cause it.
* B6-5: the part cap is checked before the slow source rung. B6-8: the tie continuity check interpolates on the
  master face.
* Tests (`test_wc6_hex_carry.py`): B03 all hex inside the gate in a normal and a deterministic run; G03 after its
  recipe all hex, boundary nodes within the stated deviation, volume within 0.05 %; B04 after its recipe: the deck
  row passes; G02 as imported is refused for the cap in under 5 s; the hex-on-hex tie reads its true jump.
  `bench_wave_b.py hex` rows B03, G03+recipe, B04+recipe: 12 of 12 (run in the benchmark, not on the PR gate).

### PR-C7: crash containment and krc_actuator in hex (size M to L)

* Starts with the **diagnosis of B6-4**, posted before the build: which body and stage, whether it needs the swept
  bodies beside it, whether it repeats. The SO-ARM moving jaw (signal 11 after 4 s, every run) is the small case to
  start on.
* Every stage that calls into gmsh's meshers is announced with a fallback, so a signal never ends a job without a
  second attempt (one thread, then another algorithm, then no optimisation). In large-assembly mode a prototype
  that still crashes is meshed alone in a child process and, if that fails too, is reported unmeshed by name while
  the rest of the assembly is delivered. The verdict of such a job is FAIL and says why.
* Tests (`test_wc7_crash_containment.py`): a planted crash in each stage is relaunched once and the summary says so;
  a planted crash in one prototype of G01 leaves the other bodies meshed and names the body; no relaunch loop
  (at most the announced attempts); the stress row of the benchmark: 10 impeller recipe jobs with two jobs at a
  time, 10 of 10 end with a mesh; the SO-ARM moving jaw ends with a mesh or a named reason, never a bare signal.
* Benchmark (not on the PR gate): krc_actuator in hex at the Wave A sizes, normal and deterministic, 3 runs each.

### PR-C8: gate run, results and scorecard (size S)

* `bench_wave_c.py` on `main`, the benchmark of the fixed suite, the 8-model pilot with screenshots,
  `docs/qa-audit/WAVE_C_RESULTS.md` with the gate table and the Scorecard Delta Table. No production code except
  fixes the gate run finds. Stop for review before any Wave D planning.

## 6. Exact benchmarks and gates

Machine: the cloud container used for every pilot so far (4 vCPU, 15 GB), one job at a time unless stated. Every
job goes through the job manager with default settings and `repair: "auto"` unless stated.

### C-REPAIR (deliverables 1 and 2, carried row A6-1)

| gate | pass when |
|---|---|
| rescue | verdict FAIL without repair, PASS or WARN with it, no user step, in 5 normal runs and 1 deterministic run each, on **G03 as imported**, **the impeller as imported** and **at least one model of the fixed pilot suite that fails on `main`** (today's candidates: ODRI foot structure, SO-ARM motor holder base) |
| impeller row (A6-1) | the whole Wave A recipe: PASS or WARN in 6 of 6 runs of `bench_wave_a.py imp --defeature` |
| contract | after the loop no element at or below the target (default: the fail line), element count inside the cap, every node move inside the allowed deviation, volume change under 0.5 % |
| conformal | every interior face used twice, skin closed, interface triangles bit for bit |
| selections | every named selection resolves or is reported absorbed |
| never worse | on every corpus part and pilot model, failing and warned counts with repair are at most those without |
| deck | `inp_validate` passes; the quick solver check passes |
| thresholds | `worker/quality.py` has no difference to `b0ada79` (a test pins the table) |

Reported, not gated: krc_actuator's tetrahedral mesh (929 failing elements at the Wave A sizes) with repair; the
operators used per part; time added per job.

### C-WRAP (deliverable 3)

| gate | pass when |
|---|---|
| leaky STL | D05 leaky: closed mesh, volume within 1 % of the sphere, deck valid and solved |
| corrupt B-Rep | F01 and I02: mesh with verdict PASS or WARN, deck valid and solved, distance from the source reported |
| honesty | the banner and the summary carry the volume delta and the largest distance; the wrap never runs unasked |

### C-PILOT (deliverable 4)

| gate | pass when |
|---|---|
| suite | at least 30 models, at least 3 in each of the six categories, licence and source recorded per file, fixed in PR-C5 |
| report | the benchmark table is produced by one command and by the nightly workflow |
| solvable | **at least 90 % of the models** import, mesh, export a deck that passes `inp_validate` and that CalculiX solves |
| FAIL rate | **at most 5 % of the models** end with verdict FAIL (decision D2) |

Reported beside the gate: the same two numbers without repair and without wrap, so the wave's own effect is visible.

### C-HEX (carried rows B6-1 to B6-4)

| gate | pass when |
|---|---|
| B03, G03 after its recipe | every B-HEX gate of `WAVE_B_PLAN.md` section 6, 12 of 12 runs each; for G03 the on-the-CAD row per decision D4 |
| B04 after its recipe | the B-HEX deck row, 12 of 12 runs |
| krc_actuator in hex | at the Wave A sizes the job ends without a crash in 3 of 3 normal and 3 of 3 deterministic runs; every body is meshed or named with its reason; the tetrahedral control still gives 1,488,501 C3D10 |

### Regression gate

* `services/mesher`: all 726 existing pytest tests pass, plus the new files. New Wave C test files: at most 120 s in
  total on 4 vCPU; anything slower lives in the benchmark and the nightly. The pytest job stays inside 20 minutes.
* Server audit lanes (`MESH0_QA_MODES=server`): no row that passes on `b0ada79` fails, **except the rows whose
  meaning decision D1 changes, listed here for approval with the plan**:
  * rows and tests that assert the unrepaired failure of G03 as imported (`test_wa5_virtual_topology.py`,
    `test_wa4_defeature.py`, `test_wb3_stacked_revolve.py`, the G03 row of `ui/server_smoke`, the manifest's
    `mesh_expect` of G03) are pinned to `repair: "off"` and keep their meaning; a new row beside each grades the
    repaired result;
  * the pilot's "impeller as imported" row is kept without repair and gains a row with it.
  No other row, oracle spec or threshold is touched.
* Corpus: the 41 existing geometries stay byte for byte; I01 to I03 are generated last.
* Pilot: default verdicts of the 8 models no worse.
* Frozen folders and gate constants: no difference to `b0ada79`.

## 7. Risks

| # | risk | likelihood | what we do |
|---|---|---|---|
| R1 | **MMG does not improve the patches tried** (worse or unchanged on thin strips and on two SO-ARM parts) | certain for what was tried, open for slivers inside the body | The loop's first operator is the collapse, which clears the failing elements of three parts in the spikes and lifts the margin on two more. MMG gets a posted spike at the start of PR-C2 and enters the loop only where it improves a mesh; it is still the engine of the wrap. If no setting helps, the results say so and you decide whether that meets the mission's wording. |
| R1b | **Two real parts fail in a way no operator tried clears** (SO-ARM base, 4040 base mount), and the 5 % FAIL gate allows 1 failing model in 30 | high | First task of PR-C2, posted before the build. The suite is fixed before that, so the parts cannot be dropped. If they stay FAIL the gate run reports the FAIL rate as measured. |
| R2 | **Writing the repaired mesh back** (classification, sets, selections, instances, ties) is not spiked | medium | Same path as PR-A3 and Wave B; test 3 to 5 of PR-C2 compare everything outside the patch bit for bit. |
| R3 | A collapse moves boundary nodes off the CAD (0.004 to 0.13 mm in the spikes) | certain | Bounded by the contract's allowed deviation (decision D1), reported per job with the volume change; 0 turns it off. |
| R4 | The curve guard leaves straight edges on a curved face (moves up to 0.12 mm) | certain | Same as today's Jacobian guard: counted, reported, only on elements that would otherwise fail. |
| R5 | **The 90 % gate is unknown until the suite is fixed**: real candidates are at 81 % solved today (3 of 21 with no mesh, 1 over the solver's time limit) | medium-high | Suite fixed by rule before repair runs on it; baseline committed; the gate run reports with and without repair and wrap. If the gate misses, it is reported as measured. |
| R6 | Wrap: no sharp edges, no CAD faces, thin walls vanish below two elements, cost of the winding number | certain | Explicit use only, banner, thin-wall warning, distance and volume in the report, a tree for the winding number. |
| R7 | Licences of the new models; vendor parts inside open repositories | medium | Licence text checked at the pinned commit by the fetch script; vendor rule as today; decision D3. |
| R8 | krc hex crash is not understood; engine crashes under load (4 of 11 raw impeller runs, the SO-ARM moving jaw every run) | high | Diagnosis first in PR-C7; containment is designed to hold whatever the cause is. If the cause is in gmsh itself, the gate can only be met by the fallback path, and the results will say which path ran. |
| R9 | B03 and G03 after its recipe are not shown; G03 needs the tolerance in three places | medium-high | PR-C6 traces first and posts what it finds; a miss is reported as measured. |
| R10 | scipy and mmgpy add about 135 MB to the image and seconds to CI installs | certain | Measured in PR-C1; imports stay inside the repair code. |
| R11 | Rows that expect a failing mesh change meaning under automatic repair | certain | Listed in section 6; pinned copies keep the old coverage. |
| R12 | MMG can run without end (whole mesh, 5 minutes) | medium | Child process, patch only, time budget, "no change" on overrun. |
| R13 | Test time: three waves of tests against a 20 minute CI job | low-medium | 120 s budget for Wave C; benchmarks stay in the nightly. |

## 8. Decisions needed

| # | question | recommendation | alternative |
|---|---|---|---|
| D1 | When does the repair loop run, and how far may it move the surface? | **Automatically whenever a mesh has failing elements** (`repair: "auto"`, the default), always reported with counts before and after; warned elements only when the user sets a target above the fail line. Allowed node move by default: **at most a fifth of the local element size and 0.5 % of the body's diagonal**, reported, 0 switches collapses off. Tests that assert an unrepaired failure are pinned to `repair: "off"` (section 6). | Opt-in: the loop runs only from a "Repair" button or a recipe step; nothing changes by default and the pilot's FAIL rows stay FAIL until someone clicks. |
| D2 | How to read the pilot gate, and do wrapped models count? | "At least 90 % of the models give a deck that passes `inp_validate` and solves in CalculiX; at most 5 % of the models end with verdict FAIL." **A wrapped model counts as solved only when its volume delta is under 1 %**, and the report always shows the numbers with and without wrap. | Wrapped models never count towards the 90 %. |
| D3 | Licences for the larger pilot. | **MIT, Apache-2.0 and BSD first; CC-BY 3.0 (FreeCAD library) only for sheet metal, pressure components and castings**, which no permissive repository offers. Files fetched at a pinned commit, never committed, attribution in `SOURCES.md`. No share-alike or GPL sources. | Permissive only: 30+ models are still reachable, but the suite has no sheet metal and no pressure component, and the category part of the gate is dropped. |
| D4 | The two open choices of Wave B's results. (a) G03 after its recipe: its edges are up to 0.004 mm off the surfaces by the recipe's own doing. (b) B04 after its recipe: the direct solver runs out of memory, the iterative one passes. | (a) **For a body with a tolerant recipe step, the on-the-CAD row is checked against that step's stated deviation** (0.00439 mm for G03) instead of 1e-9 of the diagonal, and the report shows it. (b) **The solver check uses CalculiX's iterative solver above 150,000 nodes**, the direct solver below; the checks themselves do not change. | (a) keep 1e-9 and accept G03 after its recipe as tetrahedra; (b) keep the direct solver only and gate B04 on a recipe that also removes its notch and step. |

## 9. What this plan does not claim

* No repaired mesh went back into the product: the repair numbers are from the straight-sided skeleton of exported
  meshes, measured with gmsh's SICN. Classification, selections, instances and quadratic nodes on the CAD are not
  shown.
* MMG improved nothing in the patches tried. Its use on slivers inside the body is untested.
* Two of the five failing parts of the new baseline (SO-ARM base, SO-ARM 4040 base mount) were cleared by nothing
  tried, and their cause is not traced. A local size change made all four parts it was tried on worse.
* The impeller row was cleared on two failing runs, not in a 6-run gate.
* The wrap was run on two parts at one size; size control, thin walls, selections and speed are not shown.
* The pilot suite is not fixed. On the real candidates measured, today's numbers are 81 % solved and 24 % FAIL, and
  the spikes do not bring the FAIL rate under 5 %.
* B03 was meshed outside the product only; G03 after its recipe and krc_actuator in hex are not shown at all.
* The Docker image was not built.
* No score in the 5 / 4.5 / 7 / 6.5 table moves until `WAVE_C_RESULTS.md` shows the passing tests and oracle runs.

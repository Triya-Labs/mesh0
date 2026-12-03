# Wave 3A: backend and shared-engine root causes

Lane 3A of the QA audit. Scope: every finding that fails in server mode, or in both modes because the Python worker
(`services/mesher/mesh0_mesher/`) and its TypeScript twin (`apps/web/src/engine/`) share the logic.

* Commit analysed: integration branch `claude/project-thread-car9xq` at **`03b08b9`** (Gate 2). All `file:line`
  pointers below are on that commit.
* Method: code reading, then a reproduction for every finding with the real workers (`python -m
  mesh0_mesher.worker.geometry_worker|mesh_worker <job_dir>`, native gmsh 4.15.2) or plain gmsh scripts. No
  application code was changed. Scratch scripts are not committed; the commands in each section are enough to repeat.
* "Twin" names the TypeScript function that carries the same logic and needs the same fix. Unless a section says
  otherwise, the twin is a line-for-line port and the PWA fails for the same reason.
* Effort: S (under a day, local change), M (a few days, touches two or three modules or needs a new check), L
  (design work or upstream gmsh behaviour).
* Severity uses EXECUTION_PLAN §7. Where it differs from the provisional severity in FINDINGS_LOG.md the change and
  the reason are given.

## Summary

| Group | Findings | Root cause in one line | Both modes | Severity | Effort |
| --- | --- | --- | --- | --- | --- |
| G1 STEP unit detection | F-5, F-11, F-12 | `detect_step_units` returns the first pattern that matches anywhere, and `SI_UNIT(.MILLI.,.METRE.)` inside the INCH conversion unit matches first | yes | P0 (F-12), P1 | S |
| G2 healing breaks periodic faces | F-4 | Any OCC ShapeFix pass removes the sphere's degenerate pole edges; gmsh then cannot mesh the periodic face, and the display tessellation failure aborts the whole import | yes | P0 | M |
| G3 IGES edge cases | F-6, F-7 | Bad unit flag: OCC transfers nothing and the import-time `OCCFixSmallFaces` option dereferences the empty shape (SIGSEGV). Surface IGES: sewing uses the 1e-8 healing tolerance, the file needs ~1e-5 | yes | P0, P1 | S |
| G4 duplicate removal ignores the user's switches | F-14, F-15 | `removeAllDuplicates` runs whenever `remove_duplicates` is on, also with healing off or conformal assembly off, so it shares faces and merges edges anyway | yes | P1, P2 | S |
| G5 coplanar tie detection | F-13 | `groups._common_area` uses `occ.intersect` of two faces; for coplanar faces gmsh 4.15 returns nothing, so no tie and no `*TIE` | yes | P0 | S |
| G6 verdict counts intended or harmless nodes | F-1, N-1, N-2 | `node_checks` counts tie-surface duplicates, prism-layer seams and virtual-topology leftovers as FAIL | yes | P1 | S–M |
| G7 empty volume accepted | F-27 | Frontal 3D returns without raising and with no tets; `_collect_mesh` falls back to the 2D shells and the job succeeds with verdict PASS | yes | P0 | S |
| G8 virtual topology | F-18, F-19, F-42 | `setCompound` with gmsh's default `Mesh.CompoundClassify=1` (documented as incompatible with high-order) stalls the quadratic optimiser; with 4 threads the 2D compound mesher segfaults on a 90° pair. **F-42 is this**: removing VT alone makes every E-pair v2 mesh in ≈1 s | yes (PWA hangs, server crashes or hangs) | P0 | M |
| G9 prism inflation | F-20, F-21, C-3, C-5 | Surface mesh generated before size fields exist; recombined layers leave pyramids that the deck drops; the self-intersection guard is global (bbox), not local | yes | P0 (C-3), P1 | S–L |
| G10 STL pipeline | F-8, F-16, F-38, F-39, F-40 (F-17) | Mesh sources report volume 0 by construction; open shells get a volume anyway; display and volume meshing re-mesh the classified surfaces with curvature sizing, which explodes or hangs on faceted input | yes | P0 (hang), P1 | M |
| G11 size floor and curvature defaults | F-22, F-25, F-28, F-32 | The defeaturing floor clamps proximity sizes and is the only thing the "raise defeature threshold" retry changes (no geometry is removed); curvature sizing at 36° dominates element count | yes | P1, P2 | S–M |
| G12 nondeterministic meshes | F-37 | `threads=4` (server default) makes HXT/2D meshing nondeterministic; one warned element flips the verdict; PWA runs single-threaded | server vs PWA | P2 | S |
| G13 API ignores named selections | F-23 | `SizingControl.named_selection` is resolved only in `lib/scopedControls.ts` | yes | P1 | S |
| G14 diagnostics without entities | F-29 | gmsh 4.15's tetgen stops at "A segment and a facet intersect at point" without printing the facet/segment lines `diagnostics.py` parses | yes | P2 | M |
| G15 contacts reported without area | F-10, F-14 (area) | Unfragmented contacts are listed with `area: 0`; edge-only contacts produce no entry by design | yes | P2 | S |
| G16 suppressed body vs stale reference (C-8) | C-8 | Not a remap bug: "B top" is on body B, which the canonical E02 settings suppress; removing suppressed bodies deletes its faces and the stale-reference warning fires | yes | P2 | S |

N-1 and N-2 are new findings from this lane (below, G6). Cross-references: F-2/F-3 (hex subdivision) and F-9 (torus
bbox) belong to 3C/oracles; F-24/F-31/F-30/F-41/F-33 to 3B.

---

## G1 STEP unit detection: F-5, F-11, F-12 (confirmed)

**Root cause.** `geometry_io.py:268-287` (`_UNIT_PATTERNS`, `detect_step_units`) tests the patterns in a fixed order and
returns the first that matches anywhere in the file. An inch STEP declares its unit as a conversion-based unit whose
definition refers to millimetres:

```
#346 = ( CONVERSION_BASED_UNIT('INCH',#351) LENGTH_UNIT() NAMED_UNIT(#353) );
#351 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#352);
#352 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
```

The MILLI pattern is first in the list, so D02 is reported as `mm` (F-5). `resolve_scale` (`geometry_io.py:54-64`) then
takes OCC's already-converted millimetres as the "native" unit:

* `source_unit=auto`: scale 1, geometry right (101.6 mm), report wrong.
* `source_unit=mm` (read the numbers as mm, expected 4 mm): scale = mm/mm = 1, no effect (F-11).
* `source_unit=in`: scale = 25.4/1, inches converted twice, 2580.64 mm edge (F-12). Silent wrong geometry.

Reproduced: `D02 auto → 101.6 mm, mm → 101.6 mm, in → 2580.64 mm`; `detect_step_units(D02) == "mm"`.

With the declared unit detected as `in`, all three cases come out right (1, 1/25.4, 1). F-12 is the same bug, not a
second one.

**Fix direction.** Resolve the unit that the `GLOBAL_UNIT_ASSIGNED_CONTEXT` points at (parse the `#id` list, follow
the LENGTH_UNIT entity), or at least test CONVERSION_BASED_UNIT patterns before SI patterns. Also refuse a
`source_unit` override whose scale differs from OCC's conversion by exactly the declared factor without a warning.
**Twin:** `geometryIo.ts:255-268` (`detectStepUnits`, same pattern order), `resolveScale` `geometryIo.ts:53`.
**Acceptance:** `tests/agentic/run.sh import_healing --grep "units D02"`. **Effort:** S. **Severity:** F-12 P0, F-5/F-11 P1 (unchanged).

## G2 Healing removes the sphere's pole edges: F-4 (confirmed)

**Root cause.** A03's sphere has one periodic face, one seam edge and two degenerate pole edges. Any
`occ.healShapes` call (`geometry_io.py:95-102`), with any one of fixDegenerated / fixSmallEdges / fixSmallFaces on,
drops the two degenerate edges (topology 1/3/2 → 1/1/2). gmsh cannot mesh the result: "Impossible to mesh periodic
surface 1", whatever the 2D algorithm or size.

The error surfaces in `geometry_worker.tessellate` (`geometry_worker.py:303`, called at :426): the display
tessellation is not guarded, so the whole geometry import fails, although the topology report was already built. The
volume mesher would fail on the same face.

Reproduced with plain gmsh: no heal → meshes; heal with all fixes off → meshes; heal with only one fix on (each of the
three) → fails.

**Fix direction.** (1) After healing, compare each face's edge count with the unhealed import; where ShapeFix removed
degenerated edges of a periodic face, keep the unhealed face (or re-import unhealed for that body) and log it. A
simpler first step: if the post-heal probe tessellation fails on a face, re-import with healing off and warn. (2)
Make `tessellate` per face fault tolerant so a display problem never fails an import.
**Twin:** `geometryIo.ts:98` (healShapes), `geometry.ts:252-260` (tessellate). Gate 2 shows A03 failing in every mode.
**Acceptance:** `tests/agentic/run.sh import_healing --grep A03` and `run.sh mesh_controls --grep A03`. **Effort:** M. **Severity:** P0.

## G3 IGES: bad units crash, surface IGES not sewn: F-6, F-7 (confirmed)

**F-6 root cause.** F05's IGES declares units flag 99 / `BOGUS`. OCC's IGES reader loads the 49 entities but
transfers **no shape** (0 entities after synchronize). `apply_healing_options` (`geometry_io.py:36-47`) sets the
import-time options `Geometry.OCCFix*`; with `Geometry.OCCFixSmallFaces=1` gmsh runs ShapeFix on the empty result inside
`importShapes` (`geometry_io.py:86`) and dereferences a null shape: SIGSEGV (exit -11/139), before any Python error
handling. Reproduced: plain `importShapes` → 0 entities, no crash; the same with `OCCFixSmallFaces=1` → segfault;
the other two flags alone do not crash. The PWA's "null function" error is the WASM form of the same trap.

The service survives, but the job error is only "Worker exited with code -11" (`jobs.py:251`).

**Fix direction.** Before import, read the IGES global section (parameter 14, units flag 1–11) and either reject it with
a clear message or treat it as mm with a warning; do not set the `OCCFix*` import options (healing already runs
explicitly through `healShapes`); raise a clean error when the import yields no entities; and map a negative return code
to "the geometry kernel crashed while reading the file" in `jobs.py`.

**F-7 root cause.** D01's IGES is 28 trimmed faces, no solid. Healing sews only when the file has no solids
(`geometry_io.py:94-101`, right), but with `tolerance=healing.tolerance` = 1e-8. Sweep: 1e-8, 1e-7, 1e-6 leave 12
faces and no volume; 1e-5 and above give one solid of 78 429.2 mm³ (truth 78 429.2). The deck then has the right
volume.

**Fix direction.** For surface-only input sew with `max(healing.tolerance, 1e-7 × diagonal)` (2e-5 here), or a
tolerance ladder (1e-7·d, 1e-6·d, 1e-5·d) that stops at the first closed solid, and report the tolerance used.
**Twin:** `geometryIo.ts:28-37` (options), `:90` (import), `:98` (heal). **Acceptance:** `run.sh import_healing --grep
"F05|D01"`, `run.sh quality_export --grep D01`. **Effort:** S each. **Severity:** F-6 P0, F-7 P1 (unchanged).

## G4 Duplicate removal ignores healing off / conformal off: F-14, F-15 (confirmed)

**Root cause.** `geometry_io.py:111-116` runs `occ.removeAllDuplicates()` whenever `healing.remove_duplicates` is on
and no body groups are active. It is not gated on `healing.enabled` or `conformal_assembly`, and it fragments
everything, so:

* F-14: C01 with `conformal_assembly=false` still gets one shared face. With `remove_duplicates=false` too, no face
  is shared (0), as intended.
* F-15: D04 with healing off: 5/13/9 faces/edges/vertices; with `remove_duplicates=false` as well: 5/20/20, exactly
  the manifest's "as written" counts. The manifest is right; the importer merges.

The interface area of 0 in F-14 is G15.

**Fix direction.** Treat conformal off as "never fragment": skip `removeAllDuplicates` (or run it per body) when
`conformal_assembly` is off, and make healing off mean no topology changes (gate duplicate removal on `enabled`, or
show it as a separate, visible step in the UI). **Twin:** `geometryIo.ts:108-112`. **Acceptance:** `run.sh
import_healing --grep "conformal C01|healing D04"`. **Effort:** S. **Severity:** F-14 P1 (unchanged); F-15 from
triage to **P2** (misleading switch, geometry not wrong).

## G5 Coplanar faces give no tie: F-13 (confirmed)

**Root cause.** `groups.find_ties` (`groups.py:104-144`) keeps a face pair when `_common_area` (`groups.py:85-101`) is
above `1e-10·d²`. `_common_area` calls `occ.intersect([(2, fa)], [(2, fb)])`. On C04 the block bottom (face 11, 400
mm²) lies inside the base top (face 6, 6000 mm²): `getDistance` is 0, but `intersect` returns `[]` in both argument
orders. `occ.fragment` of the same pair works and shows the common region: the output map lists face 11 under both
inputs (common area 400 mm², remainder 5600 mm²). So no tie is found, `notes["ties"]` is empty, no `*SURFACE`/`*TIE` is
written, and ccx sees the blocks floating, as lane 2C reported. The housing-with-lid sample ties because its faces do not
have this face-inside-face configuration.

**Fix direction.** Compute the common area with `occ.fragment([(2, fa)], [(2, fb)], removeObject=False,
removeTool=False)`: the pieces that appear in both output maps are the common region; remove the fragment results
afterwards as `_common_area` does now. Also skip face pairs whose normals are not antiparallel before the boolean (saves
the side-face pairs C04 currently tests). **Twin:** `groups.ts:81-95` (`commonArea`). **Acceptance:** `run.sh
import_healing --grep "conformal C04"` and `run.sh quality_export --grep C04` (ccx reaction). **Effort:** S. **Severity:** P0 (unchanged).

## G6 The verdict counts nodes that are fine: F-1, N-1, N-2 (confirmed)

**Root cause.** `quality.node_checks` (`quality.py:267-281`) counts every coincident node pair (`duplicate_nodes`) and
every node no element uses (`free_nodes`) as a FAIL rule, and `gate_summary` (`:284-289`) fails the mesh if either is
non-zero. It runs at `mesh_worker.py:544`, before `_tie_surfaces` (:605), and knows nothing about ties, layers or
compounds.

* **F-1:** tied bodies keep separate coincident nodes on purpose: every tied assembly is FAIL.
* **N-1 (new):** body prism layers leave seams: A06 with 3 layers has `duplicate_nodes 8, free_nodes 8`; A01 and B05
  also give FAIL with 0 failed elements. Every body-inflation mesh gets a FAIL verdict.
* **N-2 (new):** virtual topology leaves the original curve nodes in the node list unused: B05 with a VT pair has
  `free_nodes 22` (FAIL with 0 failed elements), E03 v1 canonical `free_nodes 5`. Free nodes are also written to the deck.

**Fix direction.** Pass the tie face sets to `node_checks` and exclude nodes on tie surfaces from the duplicate count
(report them as an info row, "tied interface nodes"); for layers and VT, find out why gmsh leaves unused or doubled
nodes (layers: the boundary-layer top surface and the core loop at body edges; VT: original curve meshes) and drop
unused nodes before writing the deck. Also note the duplicate check snaps coordinates to a grid (`floor(x/tol+0.5)`), so
two nodes straddling a cell edge are not counted; use a KD-tree if the rule stays.
**Twin:** `quality.ts:312-328` (`nodeChecks`), `mesh.ts:535`. **Acceptance:** `run.sh quality_export --grep housing`,
`run.sh mesh_controls --grep "inflation/A06|sizing/B05"`. **Effort:** S (F-1), M (N-1, N-2). **Severity:** P1.

## G7 Frontal "success" with no volume elements: F-27 (confirmed)

**Root cause.** On F01 (self-intersecting), HXT and Delaunay raise a PLC error; Frontal (`algorithm_3d=frontal`) returns
from `generate(3)` without raising and without tets. `_collect_mesh` (`mesh_worker.py:248`) then picks `dim = 2`
because there are no 3D elements, the loop at `:529-533` only appends a warning ("Volume 1 produced no elements"),
and the job writes 2020 S6 shells with verdict PASS. Reproduced exactly (`{'S6': 2020}`, dim 2, pass).

**Fix direction.** When a volume mesh was requested (`want_volume`), any volume with no elements is a `VolumeMeshError`
(which also feeds the retry and the diagnostics card). Never fall back to dim 2 silently. **Twin:** `mesh.ts:500-503`.
**Acceptance:** `run.sh quality_export --grep failure/F01`. **Effort:** S. **Severity:** P0 (unchanged).

## G8 Virtual topology: F-18, F-19, F-42 (confirmed, F-42 bisected)

**Root cause.** `mesh_worker.py:436-440` calls `gmsh.model.mesh.setCompound(vt.dim, vt.tags)` and nothing else. gmsh's
default `Mesh.CompoundClassify=1` reclassifies the compound mesh onto the original faces, which gmsh documents as
incompatible with high-order meshing. Three effects, all reproduced on B05 (face 6 side, face 3 tangent fillet, face 5
bottom):

| Case | Result |
| --- | --- |
| 90° pair (6+5), linear or quadratic, `threads=4` (server default) | worker segfault, exit -11, in `generate` (`:512`) |
| same, `threads=1` or `2` | meshes; verdict FAIL from 22 free nodes (N-2) |
| tangent pair (6+3), quadratic, `CompoundClassify=1` | hangs in high-order optimisation (> 60 s; plain gmsh, too) |
| same with `Mesh.CompoundClassify=0` | meshes in under a second |
| tangent pair, linear | meshes; the internal curve 31 keeps its 5 line elements, as without VT (lane 2B's "no effect") |

The 90° crash is a race in the multithreaded 2D mesher on the compound; the PWA (single-threaded WASM) does not crash
but runs into the quadratic hang, which is why lane 2B saw "PWA times out".

**F-42 bisection.** Every E pair's canonical settings carry a VT on two perpendicular faces plus quadratic tets. I
resolved the canonical locators directly on v1 and on v2 (no remap involved) and meshed with the server worker, 90 s
budget:

| Pair | v1 canonical | v2 canonical | v2 without VT | v2 without HO optimisation |
| --- | --- | --- | --- | --- |
| E01 | timeout | timeout | (v1: 1.7 s, 8 265 el) | (v1: 1.8 s, 210 failed el) |
| E02 | timeout | timeout | 0.6 s, 4 730 el, pass | 0.6 s, 686 failed el |
| E03 | 67 s (66.7 s in generate) | abort, exit -6 "Failed to reach critical value … ScaledJac" | 1.3 s, 6 712 el, pass | 1.6 s, 265 failed el |
| E04 | timeout | timeout | 1.3 s, 19 062 el | 1.1 s, 1 627 failed el |

E01 v1 also: linear order 1.6 s; VT only (all other controls removed) 57 s. So **F-42 is F-19**: the virtual topology
alone makes the quadratic mesh stall (or abort) in the high-order optimiser; without optimisation it produces inverted
quadratic elements at the compound crease. v1 hangs exactly like v2, so remapping is not involved, and the E-pair
mapping reports remain valid (3C grade B stands).

**Fix direction.** (1) Set `Mesh.CompoundClassify=0` when `element_order == 2` (or always) and map the new discrete
compound entity back to its original face tags for skin, named selections and ties; (2) refuse or warn on compounds
whose faces meet at more than a set angle (a 90° compound is not a useful virtual face), (3) force
`Mesh.MaxNumThreads2D=1` while compounds exist until the crash is reported upstream, (4) give the high-order optimiser a
time/pass limit (`Mesh.HighOrderMaxIter`/`HighOrderPassMax`) so a stall becomes a warning. **Twin:** `mesh.ts:415-419`.
**Acceptance:** `run.sh mesh_controls --grep sizing/B05`; `run.sh pwa_parity --grep "E0"` (remap rows mesh v2).
**Effort:** M. **Severity:** P0 (unchanged; F-42 P0 confirmed).

## G9 Prism inflation: F-20, F-21, C-3, C-5

**F-20 (confirmed).** When any `prism_layers` control is enabled, `mesh_worker.py:489` runs `generate(2)` before the
layer step, and the size fields are built only afterwards (`:504`). gmsh does not remesh surfaces that are already
meshed, so every surface keeps the field-less mesh. When a control falls back to graded refinement (face scope,
`_prism_layers` `:85-91`), its refinement field exists but never touches the surfaces. In addition `apply_global`
already ran (`:442`), and `smallest_local_size` (`sizing.py:33-37`) counts only controls that were `graded_refinement`
from the start, so `Mesh.MeshSizeMin` stays at the floor. A06 face 1, 3 layers: prism control → 2 243 elements
(identical to no control), the same control as `graded_refinement` → 56 216. The same pre-mesh also ignores ordinary
face/edge sizing controls on every surface when a body prism control is present.

**Fix direction.** Decide fallbacks before any meshing (face scope always falls back today), convert them, then call
`apply_global` and `build_fields`, then the surface pre-mesh. Simplest: build the fields before `generate(2)` and
rebuild them after the layer step. **Twin:** `mesh.ts:457-483`. **Acceptance:** `run.sh mesh_controls --grep
inflation/A06`. **Effort:** S. **Severity:** P1 (silent no-op).

**F-21 (partly reproduced).** A06 with body layers (3 × 0.1 mm) plus a face sizing of 1 mm meshed here (15 211
elements, FAIL from N-1), so the PLC needs lane 2B's exact parameters. The mechanism is shared with F-20 and C-5: the
outer surfaces are meshed without fields, the layer tops inherit that mesh, and the core is meshed with fields, so a fine
face control meets a coarse layer stack. Rerun with `run.sh mesh_controls --grep inflation/A06` after the F-20 fix;
mark `unconfirmed` until then.

**C-3 (confirmed).** A01, body layers with default settings (5 × 0.2 mm, growth 1.2), linear: `C3D4 26 874, C3D6
25 520, PYR5 40`; the worker writes the deck without the 40 pyramids and only warns (`mesh_worker.py:623-624`,
`CCX_SUPPORTED` in `elements.py:36` has no pyramid). The pyramids come from `extrudeBoundaryLayer(...,
recombine=whole)` (`mesh_worker.py:104`) fanning quads at convex edges, which the tet core then closes with pyramids.
Fix: fail the job when `skipped_types` is non-empty (a deck with holes must never be "succeeded"), then split each
pyramid into two tets (C3D4/C3D10) before writing. **Twin:** `mesh.ts:616`, `elements.ts:21-23`. **Effort:** S.
**Severity:** P0.

**C-5 (confirmed on B03).** B03 with body layers (3 layers, 0.05 mm first) fails with "PLC Error: A segment and a
facet intersect" after the Delaunay retry. The only guard is `mesh_worker.py:93-101`: total thickness under 8 % of the
body's smallest bbox extent, a global measure. B03's 0.2 mm fillet is far smaller than the 0.18 mm stack allows
locally, so offset surfaces collide. Fix: limit the stack per face by the local feature size (minimum curvature radius
of concave faces, proximity distance from `find_proximity`) and skip or thin layers there, or catch the PLC and retry
the body without layers with a warning. **Effort:** L (proper collision-aware growth), S (retry without layers).
**Severity:** P1.

## G10 STL pipeline: F-8, F-16, F-38, F-39, F-40, F-17

**F-8 (confirmed, by construction).** `geometry_worker.analyze_topology` sets `"volume": _mass(3, t) if is_cad else
0.0` (`geometry_worker.py:93`), likewise area, centroid and inertia. Mesh sources never get mass properties. Fix:
compute volume, area, centroid and inertia from the surface triangles (divergence theorem), when the shell is closed.
**Twin:** `geometry.ts:64-68`. **Effort:** S. **Severity:** P1.

**F-16 / F-40 (confirmed).** For mesh input, `geometry_io.py:150-165` classifies the triangles, calls
`createGeometry()` and adds a surface loop and volume through the `geo` kernel. `geo.addVolume` does not check closure,
so the leaky STL gets a volume and no warning. `tessellate` then runs `generate(2)` on the reparametrised discrete
surface (`geometry_worker.py:303`) and does not return within 45 s (server timeout; job limit is 1 800 s). The PWA's
gmsh 5.0 returns quickly with one face / 2 elements and no warning (F-40), so the meshing behaviour differs by gmsh
version but the missing closure check is shared.

Fix: (1) check closure on the input triangles (every edge used exactly twice) before creating a volume and warn "not
closed" (and skip the volume); (2) `tessellate` for mesh sources should display the input triangles as they are
(classified per face), not re-mesh them.

**F-38 / F-39 (confirmed on D01, F-39 by mechanism).** D01's STL import takes 20.7 s and produces 320 k display
triangles from a 310-facet STL; meshing times out at 60 s with defaults but finishes in 11.9 s (4 039 tets) with
`capture_curvature=false`. Curvature sizing (`sizing.py:61-63`, `MeshSizeFromCurvature`) on discrete, faceted
surfaces sees large curvature at every facet crease inside a classified face and drives the size to the floor. The
357 k vs 252 k element gap on D05 (F-39) is the same amplification of small classification differences between gmsh
4.15 and 5.0.
Fix: turn curvature sizing off (or cap it by the facet size) when `source_kind == "mesh"`, and use the input triangles
for display. **Twin:** `geometryIo.ts:140-160`, `geometry.ts:252-260`, `sizing.ts:61`. **Effort:** M for the group.
**Severity:** F-16/F-40 **P0** (hang; up from P1, the job limit is 30 min), F-8 P1, F-38/F-39 P2.

**F-17 (unconfirmed).** The classification code is identical in both twins (angle 40°, `classifySurfaces(…, true,
true, π)`), so 32/76/46 vs 18/44/29 comes from gmsh 4.15.2 vs gmsh-wasm 5.0. I did not run the WASM build in this
lane. Fix the parity by pinning both to the same gmsh version, or classify in our own code (dihedral angle on the input
triangles), which is also what the display fix above needs.

## G11 Size floor and curvature defaults: F-22, F-25, F-28, F-32

**F-28 (confirmed).** The "Raise the defeature threshold" retry (`apps/web/src/components/workspace/Diagnostics.tsx:76-81`,
0.4 % → 1 %) changes only `healing.small_feature_fraction`. That fraction removes nothing from the geometry: it
feeds the small-feature report and the size floor (`sizing.py:40-51`). B04: default meshes (15 125 el, floor
0.358); fraction 0.01 → floor 0.896 → "Invalid boundary mesh (overlapping facets) on surface 13" after the
Delaunay retry; fraction 0.01 with the floor off → meshes (19 426 el). The coarser floor makes elements larger than
the pin hole and sliver, so their faces overlap.
Fix: either make the threshold really defeature (remove faces/edges below it, e.g. OCC `ShapeUpgrade_RemoveInternalWires`
/ small-face removal, which gmsh does not expose), or relabel and stop offering it as a cure for overlapping facets; the
diagnostic for this category should suggest a local size instead. **Effort:** S (relabel/retry list), L (real
defeaturing). **Severity:** P1 (retry makes things worse).

**F-22 (confirmed by code).** Proximity sizes are `max(gap / cells_across, hmin)` (`sizing.py:198`), and `hmin` is
the floored minimum (`apply_global` :49-51); `Mesh.MeshSizeMin` (`:54-57`) is lowered only for explicit controls, not
for proximity. B01's 1 mm plate needs 0.33 mm, the floor is 0.537, so ~1.9 cells across. With the floor off the
target is reached in principle, but a 120 × 60 mm plate at 0.33 mm is millions of quadratic tets, so the 30 s budget
runs out: expected cost, not a hang. Fix: count proximity sizes as local controls in `smallest_local_size` (or
document that the floor wins and warn "proximity limited by the size floor to N cells"). **Twin:** `sizing.ts:41-55,
206`. **Effort:** S. **Severity:** P1.

**F-25 (confirmed by arithmetic).** Default `curvature_normal_angle` 36° = 10 segments per 2π. A linear chord polygon
with n = 10 loses about (2π/n)²/6 ≈ 6.6 % of a circular section's area; the torus minor section gives the measured
−4.9 %. Quadratic elements recover most of it. Fix: default 18° (20 per 2π, ≈1.6 %) for linear elements, or scale the
angle with fineness. **Effort:** S. **Severity:** P2.

**F-32 (triaged: design gap).** F03 (many small holes) is dominated by curvature sizing: estimate at fineness 0.2 /
0.8 gives 98 k / 102 k surface triangles with curvature on, 33.5 k / 42.5 k with it off; `hmin` (floor 0.852) is the
same in all four. The fineness slider only moves `hmax` (`sizing.py:19-30`), which barely matters here. Fix: let
fineness also scale the curvature angle and the minimum size, as Ansys' resolution does. **Severity:** P2 → **P3**
(enhancement, the mesh is not wrong).

## G12 Verdict nondeterminism: F-37 (confirmed)

B05 with defaults on the server, three runs: 26 823 / 26 841 / 26 754 elements, verdicts pass / pass / warn (one warned
element). With `threads=1`: 26 607 three times, warn (4) each time. The server default is `threads=4`
(`models.py`, `GlobalMeshSettings.threads`), passed to `Mesh.MaxNumThreads1D/2D/3D` (`sizing.py:80-83`); gmsh's parallel
2D/HXT meshing is not deterministic. The PWA runs single-threaded, so it is deterministic but different. The verdict
turns on one element because `gate_summary` warns on any count > 0.
Fix: a "deterministic" option (threads 1 for 1D/2D, HXT seeded) used by the audit and by parity checks; consider a
small relative threshold for WARN (e.g. > 0.01 % of elements) so the verdict is stable. **Twin:** `sizing.ts:80-83`.
**Acceptance:** `run.sh pwa_parity --grep "parity B05"`. **Effort:** S. **Severity:** P2 (unchanged).

## G13 Named-selection-scoped controls ignored by the API: F-23 (confirmed by code)

`SizingControl.named_selection` and `InflationControl.named_selection` are documented as frontend-only
(`models.py`, "replace `entities` when a job is sent (frontend, lib/scopedControls.ts)"). `sizing.build_fields`
(`sizing.py:241-281`) and `_prism_layers` read only `entities`. Fix: resolve `named_selection` against
`settings.named_selections` in the worker (or in the router before the job is queued), and drop the client-side copy.
**Twin:** `sizing.ts` `buildFields`. **Acceptance:** `run.sh mesh_controls --grep sizing/B05`. **Effort:** S.
**Severity:** P1.

## G14 Diagnostics give no failing face: F-29 (confirmed)

F01 with Delaunay at gmsh verbosity 99 prints only `Error : PLC Error:  A segment and a facet intersect at point`;
gmsh 4.15's tetgen stops before the `Segment: [...] #tag` / `Facet: [...] #tag` lines that `diagnostics.py:15,94-96`
(`FACET`) relies on, and the point coordinates are not printed either in this build. The parser is fine; its input is
missing. Fix: after a PLC failure, find self-intersecting surface triangles in the 2D mesh ourselves (AABB tree over
triangles, report their face tags), which works for any gmsh version. **Twin:** `diagnostics.ts`. **Effort:** M.
**Severity:** P2.

## G15 Contacts without area, edge contacts: F-10, F-14 (area)

`build_interfaces` (`geometry_worker.py:264-267`) lists touching bodies that were not fragmented with `area: 0.0`
and no faces (C01 conformal off: `contact, 0.0, []`), so the topology report understates contact. Fix: compute the
common area with the same fragment-map method as G5. F-10: edge-only contacts (F02) are excluded by design in
`find_ties` and never reported; add a "line contact" warning (non-manifold edge) to the topology report.
**Twin:** `geometry.ts:209`. **Effort:** S. **Severity:** P2 (unchanged).

## G16 C-8: "B top" has no valid faces at mesh time (confirmed, not a remap bug)

Resolving E02's canonical settings directly on v2 (no remap) gives the same warnings: "Sizing 'B top' refers to
entities that no longer exist" and "no valid faces". "B top" is a face of body B; the canonical `bodies` list (bodies
to mesh) is A, C_left, C_right, so B is suppressed. `mesh_worker.py:427-431` removes suppressed bodies recursively,
which deletes their faces, and the stale-reference check (`:457-460`) then reports the control as stale. Meshing all
bodies removes both warnings. The remap (8 → 14) is correct.
Fix: before the stale check, treat entities that belong to suppressed bodies as "suppressed" and say so ("Sizing 'B
top' applies to a suppressed body"). **Twin:** `mesh.ts` :406-410 (bodies filter) and :436 (stale check). **Effort:** S.
**Severity:** P2 (misleading message), down from the P1 candidate.

---

## Fix order suggested to Wave 4

1. G1, G5, G7, C-3, G3: small, local, each removes a P0 (wrong geometry, missing tie, false PASS, corrupt deck, crash).
2. G8 (virtual topology) and the STL hang in G10: the two P0 hangs; G8 also unblocks the E-pair v2 meshing rows.
3. G2 (sphere import) and G6 (verdict rules): these make the gate verdict trustworthy across the corpus.
4. G9 F-20 ordering, G13, G11 F-22/F-28, G4: correctness of controls.
5. G12, G14, G15, G16, F-25, F-32: parity, messages and defaults.

Each fix lands in both the worker and its TypeScript twin in the same PR; the existing parity tests
(`services/mesher/tests`, `apps/web` engine tests) and the lane reruns above are the acceptance tests.

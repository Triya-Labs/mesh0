# Wave B results: gate run (PR-B6)

Scope, as planned in `WAVE_B_PLAN.md` (approved 2026-12-07, D1 to D3 as recommended): PR-B1 sweep analyser (#82),
PR-B2 one-to-one swept hex (#83), PR-B3 stacked and revolved sweeps (#85), PR-B5 hex in assemblies (#84), PR-B4
MultiZone-lite blocks (#86). Everything below was measured on `main` at `8e90332` (all five merged) in the cloud
container the plan names (4 vCPU, 15 GB, Python 3.13, gmsh 4.15.2, cadquery-ocp-novtk 8.0.1.1, ccx 2.21), one job at
a time, every job through the product's job manager.

**Outcome: 12 of 14 gate rows pass. The hex fraction row and the deck row fail**, on three of the 23 gate parts:

* **B03** (block with a tiny fillet and chamfer) keeps tetrahedra: no quad mesh of its source face reaches the
  quality bar.
* **G03 after its Wave A recipe** keeps tetrahedra: after the recipe a wall edge is no longer straight along the
  sweep, and the sweep rules refuse the body.
* **B04 after its Wave A recipe** is all hexahedra inside every mesh gate, but its quadratic deck (50,842 C3D20R)
  does not pass the solver check: CalculiX's direct solver runs out of memory on it.

The other 20 parts pass every gate in all 12 runs each. All five solver oracle rows pass (0.3 % to 1.0 % under their
references). The regression gate holds: nothing that passed before Wave B fails now, and the pilot's default
verdicts are unchanged. Reported, not gated: the pilot in hex sweeps every body of 2 of the 7 small models and part
of 2 more, and **krc_actuator has no hex mesh yet** (part cap at default sizes, a mesher crash at the sizes that mesh
it as tetrahedra). No gate constant was changed, no failing run was
dropped, and no part was moved out of the gate.

## 1. Gate table

| # | Gate (plan sections 1 and 6) | Pass when | Measured | Result |
|---|---|---|---|---|
| 1 | Subdivision hexes leave every recommended path | existing CI green; legacy path unchanged | "Hex" sweeps on the server (`hex_method: auto`); `hex_method: subdivision` is the only way to the old mesher. `test_m1_pr09_hex_default`, `test_m2_pr15_hex_volume` and the `_legacy` audit rows pass; CI on `main` `8e90332` green | **pass** |
| 2 | B-HEX analyser | the manifest's sweep class is reproduced for every corpus body | 44 of 44 gated corpus files (38 parts, 81 bodies). C02 is reported only: its import gives 3 bodies for the file's 2 | **pass** |
| 3 | B-HEX hex fraction | 100 % hexahedra for every part in all 6 runs per order | 21 of 23 parts. **B03 and G03 after its recipe are 100 % tetrahedra** in all 12 runs (decision D2: reported per body with the reason, no subdivision fallback) | **FAIL** |
| 4 | B-HEX scaled Jacobian | corner scaled Jacobian median >= 0.85, min >= 0.35, none <= 0 | all 21 swept parts, every run: worst minimum 0.49 (B05), worst median 0.89 (F03). The two unswept parts have no hexahedra to measure (row 3) | **pass** on every swept part |
| 5 | B-HEX quadratic validity | 0 inverted elements after the guard; number straightened reported | 0 failing elements in all 276 gated runs; 0 elements needed straightening | **pass** |
| 6 | B-HEX on the CAD | boundary nodes within 1e-9 of the diagonal; quadratic volume within 0.05 % | all 21 swept parts, every run | **pass** on every swept part |
| 7 | B-HEX conformal | every interior face used twice, also across blocks; no `*TIE` inside a body | all 21 swept parts; H03 and H04 (two blocks each) are one mesh with no tie | **pass** on every swept part |
| 8 | B-HEX verdict | PASS or WARN with the gate constants of `b3ddc3d` | every run of every part, also the tetrahedra of B03 and G03; `worker/quality.py` has no difference to `b3ddc3d` | **pass** |
| 9 | B-HEX deck | all `inp_validate` checks pass; `ccx` quick check passes | 20 of 23 parts. `inp_validate` passes on every all-hex deck. **B04 after its recipe: the quadratic deck's solver check fails** (direct solver killed at 13.5 GB); its linear deck passes only with the iterative solver. B03 and G03 after its recipe have no hex deck (row 3) | **FAIL** |
| 10 | B-ORACLE cantilever | A06 swept C3D20R within 1.5 % of Timoshenko theory (0.95967 mm) | 0.95190 mm, **-0.81 %**, 288 elements | **pass** |
| 11 | B-ORACLE tube | A04 swept C3D20R within 1.5 % of 0.07658 mm | 0.07636 mm, **-0.29 %**, 720 elements | **pass** |
| 12 | B-ORACLE stepped shaft and bracket | H01 and H03 swept C3D20R within 2 % of a converged C3D10 mesh of the same part | H01 **-0.53 %** (3,150 hexahedra against 73,177 tetrahedra); H03 **-0.79 %** (1,336 against 88,104, no `*TIE` in the deck). The last refinement moved the references by 0.26 % and 0.15 % | **pass** |
| 13 | B-ORACLE instances | PR-A3's two cantilevers swept: both within 1.5 %, equal within 1e-6 | both 0.950332 mm, **-0.97 %**, relative difference 0 | **pass** |
| R | Regression | section 4 | pytest 726 of 726; Wave B test files 95 s (budget 120 s); web checks and builds green; server audit lanes 698 pass, 3 fail (the 3 long-known failures), **0 rows worse than the stored baseline**; corpus byte for byte; pilot default verdicts unchanged; gate constants and frozen folders identical to `b3ddc3d` | **pass** |

Rows 3 to 9 are `tests/agentic/pilot/bench_wave_b.py hex`: `element_type: hexahedral`, `hex_method: auto`, quadratic
and linear, 5 normal runs and 1 deterministic run per part and order (12 runs per part), graded on the exported deck
with the audit's own oracles. Row 2 is `bench_wave_b.py analyser`, rows 10 to 13 `bench_wave_b.py oracle`.

Two things about how the run was made:

* The benchmark had listed G03 after its recipe as "not built" and skipped it. Decision D1 gates it, so this PR makes
  the benchmark run it as a gated row (the import's own virtual-topology suggestion, accepted, then the hex job). It
  fails as measured. This is the only change to the benchmark's gates.
* B04 was run in a second invocation of the same benchmark (`--only B04`), because its solver check can exhaust the
  container's memory. The two result files are kept side by side.

## 2. B-HEX part by part

Default settings (fineness 0.5, automatic sizes, 4 threads). "Subdivision hexes" and "C3D10" are one job each on the
same part with the same settings, for comparison only.

| part | class | source rung | C3D20R | C3D8I | scaled Jacobian min / median | subdivision hexes | C3D10 | job time (s) | runs inside every gate | result |
|---|---|---|---|---|---|---|---|---|---|---|
| A01 cube | one-to-one | mapped | 6,859 | 6,859 | 1.00 / 1.00 | 127,004 | 28,473 | 0.9 to 1.2 | 12 of 12 | **pass** |
| A02 cylinder | one-to-one | disc | 5,720 | 5,720 | 0.85 / 0.99 | 72,080 | 16,183 | 0.8 to 1.1 | 12 of 12 | **pass** |
| A04 tube | one-to-one | polar | 720 | 720 | 0.99 / 0.99 | 19,468 | 4,862 | 0.8 to 0.9 | 12 of 12 | **pass** |
| A05 torus | revolve | disc | 1,386 | 2,970 | 0.82 / 0.94 | 8,692 | 2,398 | 0.8 to 0.9 | 12 of 12 | **pass** |
| A06 cantilever bar | one-to-one | mapped | 288 | 288 | 1.00 / 1.00 | 8,448 | 2,184 | 0.7 to 0.9 | 12 of 12 | **pass** |
| B01 thin plate with a slot | one-to-one | grid | 456 | 522 | 0.71 / 1.00 | 17,116 | 4,954 | 0.8 to 0.9 | 12 of 12 | **pass** |
| B02 shelled box | stacked | grid | 1,483 | 1,483 | 1.00 / 1.00 | 41,412 | 10,338 | 0.8 to 1.0 | 12 of 12 | **pass** |
| B03 block, tiny fillet and chamfer | one-to-one | none clears the bar | tetrahedra | tetrahedra | no hexahedra | 241,344 | 56,526 | 2.2 to 5.3 | 0 of 12 | **FAIL** |
| B05 selection fixture (plate, fillets, holes, pads) | stacked | grid | 2,355 | 4,296 | 0.49 / 1.00 | 103,680 | 26,717 | 0.9 to 1.0 | 12 of 12 | **pass** |
| D01 bar with a cross hole | one-to-one | grid | 294 | 486 | 0.71 / 1.00 | 10,400 | 2,588 | 0.8 to 0.9 | 12 of 12 | **pass** |
| D02 cube in inches | one-to-one | mapped | 6,859 | 6,859 | 1.00 / 1.00 | 126,820 | 28,532 | 0.8 to 1.3 | 12 of 12 | **pass** |
| D03 cube in metres | one-to-one | mapped | 6,859 | 6,859 | 1.00 / 1.00 | 127,040 | 28,372 | 0.8 to 1.3 | 12 of 12 | **pass** |
| F03 block with 100 holes | one-to-one | grid | 9,164 | 24,717 | 0.71 / 0.89 | over the part cap | over the part cap | 1.7 to 2.0 | 12 of 12 | **pass** |
| F04 needle 1000 to 1 | one-to-one | mapped | 125 | 125 | 1.00 / 1.00 | 876 | 206 | 0.6 to 0.8 | 12 of 12 | **pass** |
| H01 stepped shaft | stacked | rings | 3,150 | 3,150 | 0.85 / 0.99 | 20,408 | 5,057 | 0.8 to 1.1 | 12 of 12 | **pass** |
| H02 flange, hub, 6 bolt holes | stacked | rings | 3,936 | 4,200 | 0.67 / 1.00 | 49,428 | 12,706 | 0.9 to 1.1 | 12 of 12 | **pass** |
| H03 L-bracket, holes in both legs | blocks (2, 1 cut) | grid | 1,336 | 1,336 | 0.71 / 1.00 | 32,316 | 7,999 | 0.9 to 1.1 | 12 of 12 | **pass** |
| H04 T-bracket | blocks (2, 1 cut) | grid | 1,112 | 1,112 | 0.71 / 1.00 | 30,920 | 7,625 | 0.8 to 1.0 | 12 of 12 | **pass** |
| H05 ribbed plate | stacked | grid | 558 | 558 | 1.00 / 1.00 | 20,888 | 5,161 | 0.8 to 0.9 | 12 of 12 | **pass** |
| H06 tapered ring | revolve | mapped | 3,726 | 3,726 | 0.95 / 0.98 | 37,176 | 9,099 | 0.8 to 1.1 | 12 of 12 | **pass** |
| B04 after its recipe (pinhole filled) | stacked | grid | 50,842 | 50,842 | 1.00 / 1.00 | 20,620 | 5,045 | 2.1 to 5.0 | 6 of 12 | **FAIL** |
| G02 after its recipe (holes, fillets, chamfers, text removed) | stacked | Algorithm 11; full-quad when deterministic | 19,368 (4,617 deterministic) | 22,923 (4,698 deterministic) | 0.62 / 1.00 | 74,584 | 17,644 | 1.8 to 3.8 | 12 of 12 | **pass** |
| G03 after its recipe (strip faces merged) | one-to-one | refused before the source | tetrahedra | tetrahedra | no hexahedra | 49,624 | 12,116 | 1.1 to 1.4 | 0 of 12 | **FAIL** |

Every swept part except G02 after its recipe uses a structured source (mapped, grid, polar, rings, disc) and gives
one identical deck per order in all six runs. A swept mesh has 6 to 44 times fewer elements than the subdivision mesh
of the same part (B04 after its recipe is the exception, section 3), and the swept stages themselves take 0.04 to
0.7 s on those parts (source, write, quadratic guard); the rest of a job's second is the kernel's analysis in its
helper process.

**Reported, not gated** (the three recipe parts as imported, and the parts the plan lists for a report):

| part | result |
|---|---|
| B04 as imported | swept, 62,461 C3D20R (0.71 / 1.00), every mesh gate passes; the quadratic deck's solver check fails like the recipe row; the linear deck (65,565 C3D8I) passes with the direct solver |
| G02 as imported | no mesh: 285,985 C3D20R with 1,186,309 nodes is over the per-part node cap (725,000). The 0.1 mm deep text makes a 0.1 mm layer through the whole section. The job waits 30 s for Algorithm 11 first |
| G03 as imported | tetrahedra, verdict fail (the part exists to fail before its recipe): no source clears the bar (Algorithm 11 0.07 to 0.24, full-quad 0.19) |
| H07 plate with a side boss | tetrahedra (10,194 C3D10, verdict pass), as designed: "a round imprint on a wall (face 7); it has no straight concave edge between flat faces to cut at" |
| C01, C04, C05, D06 (2 or 3 bodies each) | every body swept, one conformal mesh per file with no tie where bodies touch: 4,394 / 1,465 / 1,995 / 453 C3D20R, verdict pass, deck valid |
| G01 instanced assembly (19 bodies) | 19 of 19 swept, 14 as copies of 5 meshed bodies, 30,022 C3D20R, verdict pass, deck valid |
| Bracket with a gusset (spike part, not in the corpus) | gusset clear of the hole: 3 blocks, 1,374 C3D20R, 0.60 / 1.00, verdict pass. **The plan's own gusset bracket, whose gusset reaches over a hole of the upright leg, keeps tetrahedra**: the cuts are found (3 blocks, 2 cuts), but block 1 has no rectilinear source |

## 3. The three failing parts

**B03, block with a tiny fillet and a tiny chamfer.** A 50 mm cube with a 0.2 mm fillet, a 0.1 mm chamfer and a
0.05 mm step, all along one direction; the analyser calls it one-to-one. Its source face carries those three profiles,
and no rung of the ladder meshes it inside the bar: Algorithm 11 reaches a
minimum of 0.26, full-quad recombination 0.21 (bar 0.35; both medians are 1.00). The body gets 56,000 to 60,000 tetrahedra with
verdict WARN and the reason in the report, in every run. Tried for information, not as a gate: with the automatic
fillet and chamfer defeature steps in the job, the normal run sweeps (Algorithm 11, 143,792 C3D20R, 0.64 / 1.00) and
the deterministic run still gets tetrahedra (full-quad 0.21), so gating B03 after a recipe would not pass it as the
product stands. It needs a structured source for thin steps and profiles, or a repaired source (plan risk R1).

**G03 after its recipe.** The recipe is the virtual-topology suggestion of the import (merge faces and collapse
edges at 0.00439 mm), which is how PR-A5 closed the part. After it the kernel leaves tolerant edges (PR-B5 measured
them up to 0.004 mm off the surfaces); the sweep takes a wall edge only when it is straight along the sweep, so it
refuses the body
(`wall_split`: "edge 9 is not straight along the sweep") and the part gets 11,900 to 12,500 tetrahedra, verdict PASS.
No Wave B PR owned this row: PR-B3 passed it to PR-B5, whose brief did not hold it. Sweeping it needs a sweep that
works within the recipe's stated deviation, and with that a decision on the 1e-9 on-the-CAD gate for such bodies.

**B04 after its recipe.** The plan names no steps for B04; the benchmark (PR-B3) uses the automatic hole rule, which
fills the 0.3 mm pinhole. The other automatic steps of Wave A change nothing on this part (all four defeature kinds
give the same 50,842 hexahedra, and the import suggests no virtual-topology step). The part keeps its 0.02 mm notch
and step, and in a stacked sweep each is a thin layer through the whole section: 50,842
hexahedra where tetrahedra need 5,045. The mesh passes every mesh gate in all 12 runs (scaled Jacobian 1.00 / 1.00,
verdict WARN on aspect ratio, `inp_validate` clean). The solver check does not pass:

* quadratic deck (227,180 nodes): CalculiX's direct solver (SPOOLES) grows to 13.5 GB and the container's memory
  limit ends it, in each of the two decks it was given (as imported and after the recipe);
* linear deck (58,840 nodes): SPOOLES aborts while ordering the equations (`GPart_makeYCmap`); the same deck passes
  the same checks with CalculiX's iterative solver, and the row records both.

Tried for information: the quadratic deck given to CalculiX's iterative solver by hand passes every check of the
quick solver check (reactions balance to 0.01 %). The benchmark only falls back to the iterative solver when SPOOLES
aborts in its ordering, not when it runs out of memory, so the row stays a fail as the gate is written. The cause is
the element count, not an invalid element; the remedy on the product side is a recipe that also removes the notch and
the step, or a layer rule for features far thinner than the element size.

## 4. Regression

* `services/mesher` pytest: **726 passed** in 449 s on 4 vCPU (546 from before Wave B, 180 new).
* **Wave B test time: 95 s for the five `test_wb*.py` files, inside the 120 s budget** (two runs: 94.6 and 94.8 s;
  `test_wb1` 15 s and 78 tests, `test_wb2` 48 s and 40, `test_wb3` 13 s and 26, `test_wb4` 8 s and 22, `test_wb5`
  11 s and 14). The build threads measured 111 to 133 s for the same files in their sessions, so the margin depends
  on the machine: about 25 s here, none on a slow one. The CI pytest job stays inside its 20 minute limit.
* `apps/web`: `tsc -b` clean, lint warnings only, PR-gate unit tests 221 pass, 49 skipped (frozen parity), 0 fail;
  both builds succeed.
* Server audit lanes (`MESH0_QA_MODES=server`, the nightly set), full run on `8e90332`:

| Lane | Stored baseline | This run (`8e90332`) | New rows | Worse than the baseline |
| --- | --- | --- | --- | --- |
| import_healing | 222 pass (+3 known gap), `3011c19` | **257 pass** (+3 known gap) | 35, all pass | 0 |
| mesh_controls | 91 pass / 2 fail, `af0e449` | **103 pass / 2 fail** | 12: 11 pass, 1 fail | 0 |
| quality_export | 198 pass / 1 fail, `af0e449` | **240 pass / 1 fail** | 42: 41 pass, 1 fail | 0 |
| ui | 86 pass, `3011c19` | **98 pass** | 12, all pass | 0 |
| **Total** | 597 pass / 3 fail | **698 pass / 3 fail** | 101: 99 pass, 2 fail | **0** |

  Lane times on 4 cores: 144 s, 608 s, 836 s and 837 s. The stored baselines are the last full runs before Wave B:
  import_healing and ui from PR #78 (`3011c19`), mesh_controls and quality_export from PR #80 (`af0e449`, which is
  `b3ddc3d` plus the approved audit row changes). Every row that passes there passes here.

  The three failing rows are the three long-known failures, two of them under a new name, exactly as the plan's
  approved row changes say: `element_types/A05/hex2` and `A06 C3D8I solver.ccx` now grade the swept mesher and
  **pass**; their `_legacy` copies (`A05/hex2_legacy`, `A06/C3D8I_legacy solver.ccx`) keep the subdivision failures
  visible; `inflation/A06/prism_body_plus_face_sizing` is unchanged. No other row, oracle spec or threshold is
  touched. The raw files of this run are committed, so the stored baseline now holds the Wave B rows. One row in
  `ui.json` (`retry-raise-the-defeature-threshold/F01`) is left over from an older run: the server UI no longer
  offers that option, so no test writes it.
* Corpus: `generate_corpus.py --check` reproduces all 41 geometries (57 files) byte for byte; against `b3ddc3d` only
  the seven H files are new and no existing geometry file differs; `tests/corpus` 126 passed; oracle self-tests and
  pilot unit tests 48 passed.
* Pilot, default (tetrahedral) verdicts of the 8 models: none is worse (section 5).
* Quality gate constants in `worker/quality.py` and the frozen folders `apps/web/src/engine/`, `apps/web/src/local/`:
  no difference to `b3ddc3d`.

## 5. Pilot re-run (8 MIT STEP models, server)

`run_pilot.py pilot-models/mit-corpus --try-hex --recipe impeller_gmn50` on `8e90332`, 17.1 min in all. Default mesh
(C3D10) first, then the same model with "Hex".

| model | Wave A gate run | default mesh now | deck | hex job: bodies swept | hex job: elements, verdict | why bodies keep tetrahedra |
|---|---|---|---|---|---|---|
| chess_clock | WARN | WARN (0 fail, 764 warn) | valid, ccx pass | 0 of 2 | 10,666 C3D10, warn | one section has spline edges; the other has no source inside the bar (Algorithm 11 0.18) |
| foxtrot_abstract_pca | PASS | PASS | valid, ccx pass | 1 of 2 | 3,445 C3D10 + 32 C3D20R, pass, 1 tie | the contact with the cylinder divides a wall of the block |
| foxtrot_cube_hole | PASS | PASS | valid, ccx pass | **1 of 1** | **4,654 C3D20R** (20,636 as C3D10), pass, 0.71 / 1.00 | |
| gt2_pulley_20t | PASS | PASS | valid, ccx pass | 1 of 3 | 5,696 C3D10 + 3,024 C3D20R, pass, 2 ties | the contacts divide one end face of each of the two outer bodies, so their two ends differ |
| heatsink_w50_l100 | WARN | WARN (0 fail, 2,333 warn) | valid, ccx pass | **25 of 25** | **2,494 C3D20R** (23,504 as C3D10), pass, 1.00 / 1.00, one mesh with no tie | |
| knight | WARN | WARN (0 fail, 694 warn) | valid, ccx pass | 0 of 1 | 29,994 C3D10, warn | free-form faces: no sweep direction |
| impeller_gmn50, as imported | FAIL (114) | FAIL (114 fail, 10,421 warn) | valid, ccx pass | 0 of 1 | 42,937 C3D10, fail | a conical, toroidal or spherical face changes the section: no sweep direction |
| impeller_gmn50, automatic recipe | WARN | WARN (0 fail, 2,847 warn), worst SICN 0.0114 | valid, ccx pass | not run | | |
| krc_actuator | part cap | part cap after 87 s; import 2.4 min | none | none | part cap after 2.8 min | section 6 |

8 of 8 import and 7 of 8 reach a valid deck that runs in ccx, as before; **no default verdict is worse**. In hex, 2
of the 7 small models are all hexahedra inside the bar (the heatsink with a tenth of the elements and verdict PASS
where its tetrahedra are WARN), 2 are mixed with ties, and 3 keep tetrahedra with the reason per body. On the
capability review's pilot every hex run graded FAIL. The one UI friction item is the known one: on krc the "Locate"
button of the part-cap card did not react within 3 s. The impeller recipe row is the single WARN run of the row
carried to Wave C; its 6-run gate was not repeated here.

| H03 swept in two blocks (UI row `ui/server/hex_blocks/H03/mesh`) | C04 with one body sent back to tetrahedra (UI row `ui/server/hex_assemblies/C04/body_method`) |
|---|---|
| ![H03 in two blocks](evidence/wave_b/H03_blocks_mesh.png) | ![C04, two bodies swept as one mesh and one tied](evidence/wave_b/C04_hex_assembly_mesh.png) |

## 6. krc_actuator in hex (1,607 bodies; reported, not gated)

| run | result |
|---|---|
| Import (instanced, large-assembly mode) | 136 to 144 s to job end in four imports, as in Wave A (141 to 147 s). PR-B1 measured the sweep classes of its 1,607 bodies as 1,369 one-to-one, 17 stacked, 7 revolve, 214 not sweepable; not re-measured here |
| Hex job, default sizes | **stops at the per-part cap after 122 s**, the same stop as the default tetrahedral job: the board `ボード (4)` is not sweepable and is estimated at 1.61 M tetrahedra against the 500,000 cap. PR-B5 measured 810 s for this stop; why it is quicker now was not looked into |
| Hex job, sizes of the Wave A full mesh (minimum 0.15, maximum 5.81, "Extend sizes from boundary" off) | **the meshing engine crashes (signal 11)**: after 709 s "during surface meshing, and again after the automatic retry" |
| The same, deterministic (exactly the Wave A variant plus Hex) | **crashes (signal 11) after 590 s**, in gmsh's Netgen optimisation of a tetrahedral body (volume 1404) |
| Control: the same sizes as tetrahedra, deterministic, on this commit | succeeds in 580 s: 1,488,501 C3D10, 3,180,711 nodes, verdict fail with 929 elements, exactly the Wave A numbers |

So no hex mesh of krc_actuator exists yet. The tetrahedral path is unchanged; the crash appears only when bodies of
the assembly are swept and the rest are tet-meshed beside them. It was not narrowed down further in the gate run
(finding B6-4). The job fails with the product's crash message, not a hang, and no partial mesh is written.

## 7. Scorecard delta

Scores after Wave A: 4 / 4.5 / 6.5 / 5.5 (10 = best commercial tool; baseline 3 / 4 / 6 / 5 of 2026-12-05). A score moves
only on evidence that passes in this run; these are proposals for your review, not measurements.

| Category | Before | After | Change | Evidence (passing) | Why not more |
|---|---|---|---|---|---|
| Feature set | 4 | **5** | +1 | True swept hexahedra in the product: one-to-one, stacked and revolved sweeps and automatic cuts into blocks (20 corpus parts all hex in 12 of 12 runs each), hex in assemblies with instancing and shared nodes between touching bodies (C01, C04, C05, D06, G01), per-body method choice and recorded cuts in the recipe (`test_wb1` to `test_wb5`, 180 tests) | side bosses, nozzles, free-form and non-rectilinear blocks keep tetrahedra; still no mid-surface shells, no connections, no mesh editing, one solver target |
| Robustness | 4.5 | **4.5** | 0 | nothing got worse: 726 tests, 698 audit rows, pilot default verdicts unchanged; a body that cannot be swept gets tetrahedra with its reason instead of a failed job | three gate parts miss (B03, G03 and B04 after their recipes); **krc_actuator in hex crashes the mesher** at the sizes that mesh it as tetrahedra; the impeller row carried from Wave A is still open |
| Ease of use | 6.5 | **7** | +0.5 | "Hex" is one switch: each body shows its sweep class, method, source and reason, blocks can be previewed and kept, a body can be sent back to tetrahedra (12 new UI rows `ui/server/sweep`, `swept_hex`, `hex_blocks`, `hex_assemblies`: 12 of 12 pass) | a part with thin features needs its recipe first and nothing proposes it; when a sweep is refused the user gets a reason, not a fix |
| Output quality | 5.5 | **6.5** | +1 | hex was grade D (subdivision, scaled Jacobian median 0.50). Swept hexahedra on 20 gate parts: minimum 0.49 or better, median 0.89 or better, mid-side nodes on the CAD, volume within 0.05 %; five CalculiX oracles 0.3 % to 1.0 % under their references with 6 to 44 times fewer elements than subdivision; the two long-failing hex audit rows pass | only sweepable bodies benefit; shells and the default tetrahedral path are unchanged; B04 shows a swept mesh can be far larger than the tetrahedral one when thin features stay in |

Target of the program: 7 / 8 / 8 / 8.

## 8. Open items handed on

| # | Item | Proposed owner |
|---|---|---|
| B6-1 | **B03 keeps tetrahedra**: no source of a face with 0.05 to 0.2 mm profiles reaches the bar (0.26 / 0.21 against 0.35) | Wave C: repaired or structured source for thin profiles (plan risk R1), or your decision to accept it |
| B6-2 | **G03 after its recipe keeps tetrahedra**: its tolerant wall edges are refused (`wall_split`); no PR owned the row | a sweep within a recipe's stated deviation, with a decision on the 1e-9 on-the-CAD gate for such bodies |
| B6-3 | **B04 after its recipe fails the solver check**: 50,842 hexahedra (tetrahedra: 5,045) because the 0.02 mm notch and step stay (no Wave A step removes them); the direct solver runs out of memory on the quadratic deck and aborts on the linear one; both decks solve with the iterative solver | a recipe that removes notch and step, or a layer rule for features far thinner than the element size; and a decision whether the solver check may use the iterative solver on large decks |
| B6-4 | **krc_actuator in hex crashes the mesher** (signal 11, twice, at the sizes that mesh it as tetrahedra); at default sizes it stops at the part cap like the tetrahedral job | first task of the next hex work on assemblies: find the body, make the job survive it |
| B6-5 | G02 as imported is over the node cap in hex (a 0.1 mm text layer through the whole section) and waits 30 s for Algorithm 11 before it says so | same layer rule as B6-3; check the cap before the slow rung |
| B6-6 | The plan's gusset bracket (gusset over a hole), side bosses and nozzles (H07), spline sections (chess_clock) and contact-divided walls (foxtrot, pulley) keep tetrahedra, each with its reason | stated limits of Wave B (plan R9); candidates for a later wave |
| B6-7 | Wave B tests take 95 s here and up to 133 s in other sessions against the 120 s budget | re-budget or trim in the next plan |
| B6-8 | `ccx_check` tie continuity compares with the nearest master node and reads 0.072 on a hex-on-hex tie whose exact jump is 1e-6 (PR-B5 finding, not re-measured) | oracle: interpolate on the master face |
| A6-1 | Impeller verdict row carried from Wave A (PASS or WARN in all 6 runs of the whole recipe) | **a gate of the Wave C plan**, as decided on 2026-12-06 |

Wave A's other open items (A6-3 to A6-8) are unchanged by Wave B.

## 9. How to reproduce

```bash
tests/agentic/setup_env.sh && python3 -I tests/agentic/pilot/fetch_mit_corpus.py
cd services/mesher && python -m pytest -q --durations=0 && python -m pytest -q tests/test_wb*.py
python3 tests/agentic/pilot/bench_wave_b.py analyser --out <dir>
python3 tests/agentic/pilot/bench_wave_b.py hex --out <dir> --only A01,A02,A04,A05,A06,B01,B02,B03,B05,D01,D02,D03,F03,F04,H01,H02,H03,H04,H05,H06,G02,G03
python3 tests/agentic/pilot/bench_wave_b.py hex --out <dir2> --only B04     # its solver check needs about 14 GB and 10 minutes
python3 tests/agentic/pilot/bench_wave_b.py oracle --out <dir>
python3 tests/agentic/pilot/bench_wave_b.py assemblies --out <dir> pilot-models/mit-corpus/heatsink_w50_l100.step   # and the other pilot files
python3 tests/agentic/pilot/bench_wave_b.py assemblies --out <dir> --no-corpus --large krc_actuator.step pilot-models/mit-corpus/krc_actuator.step
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus --try-hex --recipe impeller_gmn50 --out <dir>
MESH0_QA_MODES=server tests/agentic/run.sh import_healing mesh_controls quality_export ui
```

Pilot files, decks and benchmark outputs are not committed (`pilot-models/` is ignored); the two screenshots under
`evidence/wave_b/` are the exception. The result files of this run are in the project files under `wave-b/b6/`,
with the small scripts used for the runs that are not benchmark sub-commands (krc with the Wave A sizes in hex and as
tetrahedra, H07 and the gusset brackets, B03 with defeature steps, the B04 deck with the iterative solver).

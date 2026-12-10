# Wave D results: gate run (PR-D8)

Scope, as planned in `WAVE_D_PLAN.md` (approved 2026-12-09, D1 to D5 as recommended): PR-D1 wall analysis and
mid-surface foundation (#100), PR-D5 fastener recognition (#98), PR-D7 items carried from Wave C (#99), PR-D3 shell
mesher and deck (#102), PR-D2 general junctions (#101), PR-D6 connection manager and bolt deck (#103), PR-D4 shells
beside solids and in assemblies (#104). Everything below was measured on `main` at `aeccd93` (all seven merged) in
the cloud container the plan names (4 vCPU, 15 GB, Python 3.13, gmsh 4.15.2, cadquery-ocp-novtk 8.0.1.1, mmgpy
0.18.0 with MMG 5.8.0, ccx 2.21), one job at a time, every job through the product's job manager. The only code this
PR adds is pilot tooling (`run_pilot.py --accept-offers`, section 5); the pilot rows carry its commit `032ab36`, which
is `aeccd93` plus that tooling.

**Outcome: 17 of 19 gate rows pass. Two rows miss:**

* **D-SHELL accuracy: J01 and J02 are 2.6 to 4.4 % off the converged solid** (the gate is 2 %), in 0 of 6 runs each;
  J03 is within 1.03 % in 6 of 6. The cause is measured and is the model, not the mesh: a mid-surface has no corner,
  so the error grows with wall / span, and a finer shell moves further away.
* **Pilot, solvable models: 85.5 % against the 90 % gate** (53 of 62) with every offer the product makes accepted
  (shells, fastener idealisation, the wrap and its proposed size); **77.4 % (48) with default settings**. The three
  bolted assemblies still fail in the volume mesher before any connection is written.

What passes:

* **Mid-surfaces with no user step beyond "Shell"**: J01 to J05 come out as one stitched shell with the truth's faces,
  free edges, thickness per face and area in 6 of 6 runs; non-thin parts are refused by name.
* **Shell decks**: mesh and deck rows 18 of 18; nodal thickness on J04 to 1.8e-9 and its cantilever within 0.07 %;
  a shell tied to solids (J06) within 1.49 % of its solid reference in 6 of 6 runs.
* **Bolted flange (J07)**: all 9 joints found, one click writes 9 beam bolts with couplings and pre-tension, and with
  the flanges in contact every bolt carries its preload within 0.01 %, the interface carries the sum, no singular
  matrix, and a load step solves. On the real assemblies 100 % of named screws are found with 0 false groups.
* **Never worse: 60 of 60** comparisons under the D4 wording; **no FAIL on any of the 62 pilot models**; all 62 import.
* Regression: 1,023 tests, Wave D tests 74 s of 120, 787 audit rows with nothing worse, corpus byte for byte.

Three of the passing rows pass on a reading for you to confirm (fastener recall counting screws seated in one body,
G01 as candidates, flange contact through the body-group step); they are in section 9 with four other open
readings. No gate constant was changed, no failing run was dropped, no model was moved out of the suite. This PR adds
the pilot option that accepts the offers (`run_pilot.py --accept-offers`) and fixes one validator check the full
audit run found (section 6); no product code is changed.

## 1. Gate table

| # | Gate (plan section 6) | Pass when | Measured | Result |
|---|---|---|---|---|
| 1 | D-MID extraction | J01, J02, J03 with only "Shell" chosen: one stitched shell, free edges, faces and thickness equal to the truth, 6 of 6 runs | 3 of 3 parts, 6 of 6 runs each, one digest per part | **pass** |
| 2 | D-MID general junctions | J04 and J05 the same; J04's thickness field within 1e-6 of the closed form | 2 of 2 parts, 6 of 6 runs; taper field at every vertex within 1e-6 | **pass** |
| 3 | D-MID honesty | walls, mass delta and unpaired faces reported; not a thin wall = refused by name; no partial shell | every shell body reports them; H03 `thick`, A05 and A06 `no_wall_pair`, nothing built, 6 of 6 | **pass** |
| 4 | D-MID selections | every named selection on J01 and J02 resolves on the shell or is reported | "fixed" and "load" resolve on J01, J02 (and J03) in 7 of 7 jobs each, 0 unresolved (read from the shell benchmark; the `mid` benchmark has no row of its own) | **pass** |
| 5 | **D-SHELL accuracy** | J01, J02, J03 as S8R within 2 % of a converged solid at probes and gauges, 6 of 6 runs | **J03 6 of 6 (worst -1.03 %); J01 0 of 6 (worst +4.35 %); J02 0 of 6 (worst +2.62 %)**; a finer shell is further off; references converged within 0.45 % | **MISS** |
| 6 | D-SHELL mesh | at least 90 % quads, none inverted, PASS or WARN | 18 of 18 (99.1 to 100 % quads) | **pass** |
| 7 | D-SHELL deck | `inp_validate` with the shell checks; CalculiX solves | 18 of 18; deterministic decks repeat | **pass** |
| 8 | D-SHELL thickness | J04: sections and nodal thickness equal the field; deflection within 2 % of the closed form | 747 nodes within 1.8e-9; 1.00068 and 1.00012 | **pass** |
| 9 | D-SHELL shell to solid | J06 within 2 % of its all-solid reference; tie oracle passes | 6 of 6, worst -1.49 % | **pass** |
| 10 | D-SHELL oracle | a shell cantilever within 1.5 % of beam theory | plain strip 0.99996 (the plan named B01, which has a slot and a hole: 1.049 of the plain plate, reported; deviation agreed in PR-D3) | **pass** |
| 11 | D-CONN recognition, corpus | J07 9 of 9 groups with every part, no false group; G01 12 of 12 | J07 9 of 9, 0 false; G01 12 of 12 **candidates, 0 groups** (heads 1 mm above the plate) | **pass** (G01 on reading 2) |
| 12 | D-CONN recognition, real assemblies | so101 and odri: at least 95 % of named screws pre-selected, at most 5 % false | 100 % and 100 %, 0 false; **joints alone 69.9 % and 64.1 %**, the rest are screws seated in one body that hold nothing | **pass** (on reading 1) |
| 13 | D-CONN deck | J07 one click: beams, couplings, pre-tension sections, bodies left out by name, valid | 9 / 18 / 9, 34 left out, 44 validator checks pass | **pass** |
| 14 | D-CONN runs cleanly | preload and load step solve; each bolt within 1 %; interface carries the sum within 1 %; no singular matrix | bolts within 0.0000 %, interface 226,800 of 226,800 N, no singular matrix, load step solves | **pass** (flanges in contact need the body-group step: reading 3) |
| 15 | D-CONN interfaces | C01 and J07 with contact solve; nothing chosen = deck of `main` | both solve; decks pinned bit for bit | **pass** |
| 16 | **Pilot, solvable (C8-5)** | at least 90 % of 62 models, counted per D3 | **85.5 % (53) with the offers accepted; 77.4 % (48) with default settings** | **MISS** |
| 17 | Pilot, FAIL rate | at most 5 % | 0 of 62 in both runs | **pass** |
| 18 | Never worse (C8-10) | D4 wording on the 7 bench parts, every corpus part meshed both ways, the 12 repaired pilot models | 60 of 60 (C02 and fc_blower_50 by the re-mesh exception) | **pass** |
| 19 | Regression | 865 tests + new; Wave D tests at most 120 s; audit rows no worse; corpus byte for byte; first-8 verdicts no worse; frozen folders and gate constants untouched | 1,023 passed; Wave D files 74 s; 787 audit rows pass, 0 worse after one validator fix (D8-10); 51 geometries byte for byte; first 8 no verdict worse; frozen folders and gate constants unchanged | **pass** |

## 2. D-MID: walls and mid-surfaces

`bench_wave_d.py mid` (136 s). Each part imported 6 times; the one user step is setting every body to "Shell"; the
truth is the manifest's closed form (`truth.midsurface`), not the kernel.

| part | what it is | shell (faces / free edges / junction edges) | area | mass delta | runs |
|---|---|---|---|---|---|
| J01 | enclosure, wall 1.5, lip and two holes | 6 / 6 / 0 | 28,977.3628 | -0.0000 % | 6 of 6, one digest |
| J02 | ribbed bracket, wall 3 | 4 / 15 / 8 | 13,245.4292 | +2.3530 % (the closed form: junction volume counted twice) | 6 of 6, one digest |
| J03 | tube r 50, wall 2, welded end plate | 2 / 1 / 0 | 70,371.6754 | -0.0045 % | 6 of 6, one digest |
| J04 | plate 2 then 4 thick, then tapered 4 to 2 (general) | 3 / 8 / 0 | 14,000.8333 | +0.0000 % | 6 of 6, one digest; taper field at every vertex within 1e-6 |
| J05 | hopper: walls at 60 to 120 degrees, round collar, 2 and 3 thick (general) | 6 / 5 / 0 | 58,931.3114 | -0.0070 % | 6 of 6, one digest |

Refusals by name, nothing built, 6 of 6 runs each: H03 `thick` (wall 8 is 6.554 % of the diagonal; limit 3 %), A05
and A06 `no_wall_pair`. Every shell body reports its walls, its unpaired faces and its mass delta (honesty row).

Named selections on the shell: the shell benchmark puts two named selections on each of J01, J02 and J03 ("fixed"
on the held face, "load" on the loaded face). In every one of the 7 jobs per part both resolve on the mid-surface
with 0 unresolved entities (J01: 671 and 1,239 nodes). The `mid` benchmark has no row of its own for this; the
reading here is that row.

Pilot ducts (reported): 8 of 8 import; 27 bodies, 25 classed as sheet, **22 offered as shells** (13 by the 90-degree
rule, 9 by the general one); refused by name: 2 `variable_thickness` (the insulation jackets of
`circular_bend_reduction` and `radius_elbow_transition`, whose wall varies by 2.6 % and 369 %), 1 `open_junction`
(the 25.4 mm frame of `extended_rect_bend`). Wall analysis 0.1 to 12.4 s per file.

## 3. D-SHELL: shell mesher and shell deck

`bench_wave_d.py shell --control --ducts` (605 s). 5 normal runs and 1 deterministic run per part; the reference is
the same part as swept C3D20R at two sizes, counted only when they agree within 0.5 % (decision D1).

| part | reference (two sizes, change) | shell mesh | against the reference (default shell) | finer shell (reported) | accuracy |
|---|---|---|---|---|---|
| J01 | hex 2.0 / 1.5, 0.45 % (converged) | 1,149 S8R + 8 S6, 99.3 % quads, WARN | floor_far **+4.35 %**, floor_centre +3.89 %, floor +3.43 %, floor_side +3.15 %, wall_mid +3.10 %, wall +0.83 % | up to +6.62 % | **0 of 6** |
| J02 | hex 3.0 / 2.0, 0.38 % | 910 S8R + 8 S6, 99.1 %, PASS | upright_top **+2.62 %**, base +2.57 %, upright_side +2.53 %, upright +1.97 % | up to +3.03 % | **0 of 6** |
| J03 | hex 6.0 / 4.0, 0.02 % | 1,471 S8R, 100 %, WARN | -0.07 to -1.03 % | -0.06 to -1.03 % | **6 of 6** |

Mesh row 18 of 18 (at least 90 % quads, none inverted, PASS or WARN); deck row 18 of 18 (`inp_validate` with the
shell checks, CalculiX solves); the deterministic deck repeats bit for bit on all three.

Why J01 and J02 miss, as measured (the same as PR-D3 found): a mid-surface model has no corner. The error goes with
wall / span, and a finer shell does not help. The open-box control at two walls (reported):

| control: open box 120 x 80 x 40 | span / wall | shell against converged solid |
|---|---|---|
| wall 1.5 | 52.3 | +5.18 to +6.04 % |
| wall 0.75 | 105.7 | +2.30 to +2.39 % |

The elements are right where there is no junction: the plate-strip oracle is 0.99996 of beam theory (gate 1.5 %), and
J03, which has no corner in its load path, is within 1.03 %.

Other D-SHELL rows:

| row | measured | result |
|---|---|---|
| oracle | plate strip 100 x 20 x 2 as S8R cantilever: 0.99996 of beam theory (B01 with slot and hole, reported: 1.049 of the plain plate) | pass |
| thickness (J04) | one plain section per constant wall; 747 nodes on `*NODAL THICKNESS`, worst 1.8e-9 from the closed form; cantilever held at either end 1.00068 and 1.00012 of the beam integral (the reaction is not read when held at the taper end: CalculiX 2.21 prints a wrong total there) | pass |
| shell to solid (J06) | plate as shell, frame and boss solid, edge-to-solid and face-to-solid ties; reference C3D20R converged 0.17 %; worst plate_mid -1.49 %, tip -1.00 %, boss_top -1.13 %; 6 of 6 runs, tie oracle passes | pass |

Pilot ducts with the offered bodies set to "Shell" (reported; frames and flanges that are not offered stay solids):
6 of 8 mesh with shells (4 of 8 as they are). `radius_elbow_transition` and `square_round_transition` newly mesh;
`circular_bend_reduction` and `extended_rect_bend` still fail ("overlapping facets": the insulation that overlaps the
sheet stays a solid). Of the six decks, five pass `inp_validate` and CalculiX runs; `square_round_transition` fails
`inp_validate` on `shell_thickness_vs_curvature` (a 2 mm wall on a bend of t / R 1.03; the general junction rule
allows bends to 1.6) and CalculiX still solves it. Ties between a shell and a shell face lying on it
(face-to-face) are not written: 3 or 4 interfaces per duct stay untied (section 9).

## 4. D-CONN: fasteners and connections

`bench_wave_d.py conn --gate` (54 min, most of it the three pilot assemblies).

Recognition:

| row | gate | measured | result |
|---|---|---|---|
| J07 | 9 of 9 groups with every part, no false group | 9 of 9 joints, 0 others, 34 fastener bodies, 0.07 s | pass |
| G01 | 12 of 12 | 12 of 12 bolts are candidates by name and shape; **0 groups** (heads 1 mm above the plate: reason `head_gap`) | pass as built (reading 2, section 8) |
| so101_assembly (266 bodies) | at least 95 % of named screws pre-selected, at most 5 % false | 73 of 73 = 100 % (51 in a joint = 69.9 %, 22 seated in one body and holding nothing); false 0 of 73; analysis 1.2 s | pass when seated screws count (reading 1) |
| odri_biped_6dof (355 bodies) | the same | 145 of 145 = 100 % (93 joints = 64.1 %, 52 seated); false 0 of 145; 2.1 s | pass when seated screws count (reading 1) |
| krc_actuator (1,607 bodies, reported) | | 22 of 22 joints, 0 false, 2.6 s | reported |

With every product name blanked (shape and context alone) the recall and the false rate are the same on all three.

Deck and solver rows:

| row | gate | measured | result |
|---|---|---|---|
| J07 deck, one click | beams, couplings, pre-tension sections, fastener bodies left out by name, `inp_validate` | 9 B31 beams, 18 couplings, 9 pre-tension nodes, 34 bodies left out (55,817 mm³), validator 44 checks pass, recipe step written; 16,180 elements in 2.4 s | pass |
| runs cleanly (J07, flanges in contact) | preload and load step solve, each bolt within 1 %, interface carries the sum within 1 %, no singular matrix | preload: worst bolt 0.0000 % off, interface 226,800 of 226,800 N; locked step 25,200 to 25,201 N; no singular matrix; 30,285 nodes, 200 s. With 20 kN along the axis and 5 kN across: equilibrium 1e-16, bolts 25,175 to 25,287 N, 391 s | pass (needs the body-group step: reading 3) |
| J07 fused (shared nodes, reported) | | bolts 0.0000 % off, locked 25,200 N, 23 s | pass |
| J07 moved bolt (revised CAD) | | 9 of 9 bolts attached again | pass |
| interfaces | C01 and J07 with contact: `*CONTACT PAIR`, valid, solved | C01 friction 0.2 solves (equilibrium 6e-16); J07 as above; J07 on the instanced import: 1 contact pair, validator pass | pass |
| nothing chosen = deck of `main` | | pinned by `test_wd1` (A06, C04, G01 sha256) and `test_wd6`; 38 corpus decks bit for bit in the never-worse sweep | pass |

Pilot assemblies with "Idealise selected" (reported, never gated): no bolt deck. `so101_assembly` "the 1D mesh is not
a closed loop", `odri_biped_6dof` "PLC Error", `krc_actuator` per-part cap (a board body estimated at 1.6 M
tetrahedra). These are mesher failures before any connection is written, the same as with default settings.

## 5. Carried rows: pilot and never worse

### Pilot, solvable models (C8-5) and FAIL rate

Two runs on the 62-model suite, both reported as decision D3 asks.

1. **Default settings, no user step** (`run_pilot.py --suite`, 73 min of model time): all 62 import (61 in Wave C;
   the circular duct no longer crashes the kernel), PASS 11, WARN 37, **FAIL 0**, no mesh 14, **48 of 62 solvable
   = 77.4 %** (Wave C gate run 75.8 %, baseline 77.4 %; `so101_wrist_roll_follower` solves inside the 300 s limit now
   that the quick check tries the direct solver first, decision D5 a).
2. **With the product's offers accepted** (decision D3). The suite's 14 models that are not through went through the
   product again with `run_pilot.py --accept-offers` (new in this PR): after a failed default mesh, each step the
   product offers is taken with one click, in the order it offers them, on the settings of the job before. The steps
   are the Connections panel's "Idealise selected" (when the import pre-selected fastener groups), "Mesh the thin
   bodies as shells" (`diagnostics.shell`, PR-D4), "Wrap and mesh" (`diagnostics.wrap`, PR-C4) and the wrap's own
   "Use <size> for the next mesh" (`wrap.proposal`, PR-D7). A wrapped model counts under 1 % volume delta, a shell
   body under 1 % mass delta. The two runs merged: **53 of 62 solvable = 85.5 %** against the 90 % gate. **FAIL 0 of
   62.**

| | models | PASS | WARN | FAIL | no mesh | solvable |
|---|---|---|---|---|---|---|
| default settings | 62 | 11 | 37 | 0 | 14 | **48 (77.4 %)** |
| with the offers accepted | 62 | 11 | 42 | 0 | 9 | **53 (85.5 %)** |
| Wave C gate run, best reading (wrap at 3 sizes by hand) | 62 | 11 | 43 | 0 | 8 | 54 (87.1 %) |
| baseline `cfd20c9` | 62 | 11 | 25 | 12 | 14 | 48 (77.4 %) |

By category with the offers accepted: castings 3 of 5, sheet metal 4 of 8, brackets 9 of 9, impellers 4 of 4,
**bolted assemblies 0 of 3**, pressure 7 of 7, general 26 of 26.

The five the offers bring through are all wraps, and all now reach 1 % on the product's own proposal with no size
chosen by hand: `chess_bishop` (-1.13 % at the default size, then -0.57 % at the proposed size), `so101_moving_jaw`
(-3.63 %, then +0.72 %), `so101_wrist_roll_leader` (-1.48 %, then -0.21 %), `fc_racor` (-1.56 %, then -0.13 %),
`so101_handle` (-0.13 % at once). Why the best reading is one model lower than Wave C's: `fc_duct_extended_rect_bend`
counted in Wave C with a wrap at +0.18 % volume that was 15.8 mm off the sheet at one point (finding C8-7). PR-D7 now
refuses that wrap (76 % of the volume) and offers shells instead, and the shell job fails (below).

Not through, and what each offered step did:

| model | offered steps, in order | where it ends |
|---|---|---|
| krc_actuator | Idealise selected (22 groups) | per-part cap: one board body is estimated at 1.6 M tetrahedra (cap 500,000) |
| so101_assembly | Idealise (73 groups), shells (1 body), wrap | the volume mesher's "1D mesh is not a closed loop" with and without the bolts; the wrap refused (44 % of the volume) |
| odri_biped_6dof | Idealise (145 groups), shells (18 bodies), wrap | with the bolts idealised "PLC Error" (in the 600 s run the job ran out of the pilot's budget; at 1,800 s it fails on its own); shells: "overlapping facets"; wrap refused (23 % of the volume) |
| fc_duct_circular_bend_reduction | shells (3 bodies), wrap | "overlapping facets" (the insulation, refused as a shell, overlaps the sheet); wrap refused (35 %) |
| fc_duct_extended_rect_bend | shells (3 bodies), wrap | "overlapping facets" (the frame, refused as a shell); wrap refused (76 %) |
| fc_duct_radius_elbow_transition | shells (2 bodies) | **meshes now** (5,018 C3D10 + 796 shells, 4 ties), but one solid tetrahedron is inverted: verdict FAIL and CalculiX stops on "nonpositive jacobian". In the shell benchmark's own run of the same job it solved: the volume mesh differs between runs |
| fc_duct_square_round_transition | shells (4 bodies) | **meshes and CalculiX solves**, but `inp_validate` fails `shell_thickness_vs_curvature`: a bend of t / R 1.03, which the general junction rule (to 1.6) let through (reading 4) |
| fc_kfl08 | shells (14 cage bodies), wrap | shells: "embedded edge node on the seam edge" (the default failure); wrap (in the 600 s run it ran out of the pilot's budget; at 1,800 s): -3.87 % at the default size, -1.66 % at the proposed 0.644 mm (310,638 elements, 465,053 nodes: over the pilot's 400,000-node solver limit); the next proposal, 0.354 mm, is over the part cap |
| fc_kp08 | shells (14 cage bodies), wrap, wrap size | default: no mesh in 600 s; at 1,800 s the surface mesher crashes (signal 11) after 2 retries (23 min). Shells: crash in quad recombination (Blossom and simple). Wrap: -4.44 %, then **-0.71 % at the proposed size**, valid deck, but 615,332 nodes is over the pilot's 400,000-node solver limit, so it is not counted as solved |

The three models whose offered step ran into the pilot's 600 s mesh budget (`odri_biped_6dof`, `fc_kfl08`, `fc_kp08`)
were run again with the product's own 30-minute job limit (`--mesh-budget-s 1800`); the table gives that run. None
comes through: the nearest is `fc_kp08`, whose wrap is inside 1 % but whose deck is too large for the pilot's quick
check.

So the 90 % row misses by 3 models with the best reading this wave allows. The two sheet-metal ducts that now mesh as
shells fail on a quality rule and a validator rule, not on the shell route itself; the three bolted assemblies fail in
the volume mesher before any connection is written.

### Never worse (decision D4 wording)

"With repair, the number of failing elements is never higher, and failing plus warned is never higher except where
the finer re-mesh takes a mesh from FAIL to not FAIL; the verdict is never worse."

| set | meshed both ways (deterministic, repair off and auto) | holds as D4 words it | as first worded (reported) | decks bit for bit |
|---|---|---|---|---|
| 7 benchmark parts (G03, I01, A06, C04, impeller, ODRI foot structure, SO-101 motor holder base) | 7 | **7** | 6 | 2 (A06, C04) |
| corpus (every part that meshes both ways, tier J included) | 41 (F01, F03, I02 do not mesh) | **41** (C02 by the re-mesh exception) | 40 | 38 |
| the 12 repaired pilot models | 12 | **12** (fc_blower_50 by the re-mesh exception) | 8 | 0 (all 12 are repaired) |
| **all** | **60** | **60 of 60** | 54 | |

The rescue row of Wave C still holds: G03, I01, the impeller, the ODRI foot structure (24 -> 0) and the SO-101 motor
holder base (6 -> 0) are FAIL without repair and PASS or WARN with it in 6 of 6 runs each.

## 6. Regression

* `services/mesher` pytest: **1,023 passed** in 816 s (13.6 min) on 4 vCPU (865 after Wave C). The CI pytest job on
  `main` `aeccd93` took **12 min 37 s of its 20 minutes (63 %)**; the PR-D4 head run took 15 min 27 s (77 %). Under
  the 80 % line, so the job is not split.
* **Wave D test time: 74 s for the seven `test_wd*.py` files (137 tests), inside the 120 s budget** (two runs, 73.7
  and 74.0 s; per file by pytest durations: wd1 13.3 of 20, wd2 9.2 of 15, wd3 11.1 of 25, wd4 6.6 of 15, wd5 12.3 of
  15, wd6 9.9 of 20, wd7 10.7 of its 10 s share).
* `apps/web`: `tsc -b` clean, lint warnings only, PR-gate unit tests 266 pass, 49 skipped (frozen parity), 0 fail
  (315); both builds succeed. Pilot unit tests 30 pass; corpus, oracle and harness tests pass.
* Corpus: `generate_corpus.py --check` reproduces all 51 geometries (67 files) byte for byte: the 44 existing ones and
  J01 to J07.
* Server audit lanes: full run on `aeccd93` (`MESH0_QA_MODES=server`, the nightly set), against the rows stored by the
  Wave C gate run (`8023151`):

| Lane | Stored (`8023151`) | This run | New rows | Worse than stored |
| --- | --- | --- | --- | --- |
| import_healing | 266 pass (+1 known gap) | **301 pass** (+1 known gap) | 35, all pass | 0 |
| mesh_controls | 103 pass / 2 fail | **103 pass / 2 fail** | 0 | 0 |
| quality_export | 244 pass / 1 fail | **272 pass / 1 fail** (after the fix below) | 28, all pass | 0 (1 before the fix) |
| ui | 104 pass | **111 pass** | 7, all pass | 0 |
| **Total** | 717 pass / 3 fail | **787 pass / 3 fail** | 70, all pass | **0** |

  Lane times on 4 cores: 173 s, 627 s, 892 s and 919 s. The three failing rows are the three long-known failures
  (`element_types/A05/hex2_legacy`, `inflation/A06/prism_body_plus_face_sizing`, `A06/C3D8I_legacy solver.ccx`).
* **One existing row turned from pass to fail, and the cause is fixed in this PR (finding D8-10).** The row
  `quality_export/D04/server/export.inp` exports a plain surface mesh (S6, as it always has: no section, no
  material). PR-D3's new shell checks in `inp_validate` graded it as a shell deck and failed
  `shell_elements_in_one_section`. The deck had not changed; the validator had. The shell checks now apply only to a
  deck with a `*SHELL SECTION` (every deck the shell job writes has one); a mesh-only surface deck is skipped as
  before Wave D. New oracle test `test_mesh_only_surface_deck_is_not_graded_as_a_shell_deck`; the shell oracle tests
  (7), `test_wd3`, `test_wd4` and `test_wd6` (36) pass; the row passes again. CI could not have seen it: it runs
  the smoke rows; the full lanes run here and nightly. The raw files of this run are committed.
* The new rows cover tier J and the Wave D screens. Two of them:

| J01 as a shell (S8R on the mid-surface, thickness shown) | J07: 9 pre-selected groups idealised, preload per group |
|---|---|
| ![J01 shell mesh](evidence/wave_d/J01_shell_mesh.png) | ![J07 connections](evidence/wave_d/J07_connections_idealised.png) |

* Quality gate constants in `worker/quality.py` and the frozen folders `apps/web/src/engine/`, `apps/web/src/local/`:
  no difference between `a0b9daf` and `aeccd93`.

## 7. Pilot re-run (the first 8 MIT STEP models, server, with the browser)

`run_pilot.py pilot-models/mit-corpus --try-hex --recipe impeller_gmn50` on `aeccd93`, 16.4 min in all. Default mesh
(C3D10, `repair: "auto"`) first, then the same model with "Hex". None of these eight models has a thin wall offered as a
shell or a fastener group, so Wave D changes nothing they are given by default; this is the regression check.

| model | Wave C gate run | default mesh now | deck | hex job |
|---|---|---|---|---|
| chess_clock | WARN (762 warn) | WARN (0 fail, 756 warn) | valid, ccx pass | 10,667 C3D10, warn (0 of 2 swept) |
| foxtrot_abstract_pca | PASS | PASS | valid, ccx pass | 3,445 C3D10 + 32 C3D20R, pass |
| foxtrot_cube_hole | PASS | PASS (3 warn) | valid, ccx pass | **4,654 C3D20R**, pass (swept) |
| gt2_pulley_20t | PASS | PASS | valid, ccx pass | 5,713 C3D10 + 3,024 C3D20R, pass |
| heatsink_w50_l100 | WARN (2,328 warn) | WARN (0 fail, 2,326 warn) | valid, ccx pass | **2,494 C3D20R**, pass (swept) |
| knight | WARN (622 warn) | WARN (0 fail, 804 warn) | valid, ccx pass | 27,315 C3D10, warn |
| impeller_gmn50, as imported | WARN (10,863 warn) | WARN (0 fail, 10,914 warn) | valid, ccx pass | 47,316 C3D10, warn |
| impeller_gmn50, automatic recipe | WARN (1,680 warn) | WARN (0 fail, 1,680 warn) | valid, ccx pass | not run |
| krc_actuator | part cap | part cap (import 152 s) | none | part cap |

8 of 8 import and 7 of 8 reach a valid deck that CalculiX solves, as before. **No default verdict is worse**; the hex
jobs sweep the same bodies into the same hexahedra counts as in Waves B and C. Warned counts move by a few percent
between runs (meshes are not repeatable element for element in normal runs). No console error in any session. The
known friction item is unchanged: the "Locate" button of krc's part-cap card does not react within 3 s.

## 8. Scorecard delta

Scores after Wave C: 5.5 / 5.5 / 7.5 / 7 (10 = best commercial tool; baseline 3 / 4 / 6 / 5 of 2026-12-05). A score moves
only on evidence that passes in this run; these are proposals for your review, not measurements.

| Category | Before | After | Change | Evidence (passing) | Why not more |
|---|---|---|---|---|---|
| Feature set | 5.5 | **6.5** | +1 | Mid-surface shells from the solid with no user step beyond "Shell" (square and general junctions, tapers, several thicknesses), S8R/S4R decks with sections and nodal thickness, shells tied to solids in one model, instanced shells meshed once; fastener recognition on real assemblies (100 % of named screws, 0 false); bolts as beam + coupling + pre-tension in one click; tie and contact per interface (rows 1 to 4, 6 to 15) | shell accuracy at corners (row 5); no bolt deck on a real assembly yet; contact needs a body-group step; no face-to-face shell ties; still one solver target and placeholder materials |
| Robustness | 5.5 | **6** | +0.5 | All 62 pilot models import (the circular duct crashed in 4 of 9 imports); never worse 60 of 60; no FAIL on 62 models in either run; 1,023 tests and every audit row no worse | **the 90 % row misses again (85.5 %)**; default settings unchanged at 77.4 %; the three bolted assemblies still fail in the volume mesher; one mixed duct job gives an inverted tetrahedron in some runs |
| Ease of use | 7.5 | **8** | +0.5 | A failed job on a thin-walled model offers shells by name instead of a wrap; the wrap proposes its own finer size and four models come inside 1 % on that one click; Connections panel with pre-selected groups and one "Idealise selected"; shell thickness shown in the viewer | flange contact needs groups set by hand; a deck that `inp_validate` rejects can still come out of an offered step (square-round duct) |
| Output quality | 7 | **7.5** | +0.5 | Shell decks within 1.03 % (tube) and 1.49 % (shell on solid) of converged solids; J04 nodal thickness to 1e-9; bolts carry preload within 0.01 % with contact and no singular matrix; 5 wrapped pilot models within 0.72 % volume | **J01 and J02 deflect 2.6 to 4.4 % more than the solid** (a mid-surface has no corner); stress in a marked bend is not a shell result |

Target of the program: 7 / 8 / 8 / 8. Proposed after Wave D: **6.5 / 6 / 8 / 7.5**.

## 9. For your review

Wave D closes with 17 of 19 gate rows passing; three of the 17 pass on a reading that is yours to confirm. Your
call on how to record the wave, and on these readings (each is in the PR that made it):

1. **D-SHELL accuracy (row 5, miss).** J01 and J02 are 2.6 to 4.4 % off; the cause is measured (no corner in a
   mid-surface; the error goes with wall / span, 5.5 % at span / wall 52 and 2.3 % at 106). Options from PR-D3:
   (a) read the row only where the span is at least 100 walls, (b) "joint zones" (keep junction strips as faces of
   their own and stiffen them in the deck), (c) record the miss. Recommended: record it and carry the row, with (b)
   as the candidate fix.
2. **Pilot solvable (row 16, miss).** 85.5 % with the offers accepted, 77.4 % by default. Recommended: carry it again.
3. **Fastener recall (row 12).** It passes only when a screw seated in one body that holds nothing counts as
   pre-selected (joints alone 69.9 % and 64.1 %). Recommended: accept; such screws are fasteners and are pre-selected.
4. **G01 (row 11).** 12 of 12 are candidates but form no group (heads 1 mm above the plate). Recommended: accept;
   a bolt that touches nothing is not a joint.
5. **Flange contact (row 14).** It needs the body-group step (each flange with its washers in a group of its own);
   the bolt is a pin-ended beam with a cut node and springs rather than the plain beam of D2, because ccx 2.21 is
   singular otherwise; locking a bolt needs a nonlinear step. Recommended: accept.
6. **Bend limit.** The general junction rule lets bends to t / R 1.6 through (an S8R strip is within 0.6 % of C3D20R
   there), but `inp_validate` fails decks above t / R 1 (the square-round duct). Recommended: raise the validator's
   line to 1.6 with that evidence, in a later PR.
7. **Not tied today:** a shell face lying on another shell (duct insulation on sheet), shells in assemblies outside
   share-topology groups, and connections in jobs that have shells. Recommended: carry as open items.

You asked to pause after Wave D, so nothing further starts after your review.

## 10. Open items handed on

| # | Item | Proposed owner |
|---|---|---|
| D8-1 | Shell accuracy at corners: J01 +4.35 %, J02 +2.62 % (row 5) | next shell work: joint zones (review point 1) |
| D8-2 | Pilot 85.5 % against 90 % (row 16); the nine left are three bolted assemblies, four ducts, two castings | next plan, as a gate if you agree |
| D8-3 | **`so101_assembly` and `odri_biped_6dof` fail in the volume mesher ("1D mesh not a closed loop", "PLC Error") with and without the bolts idealised**, and krc hits the part cap: no real assembly has a bolt deck | large-assembly work |
| D8-4 | `fc_duct_radius_elbow_transition` with shells: one inverted solid tetrahedron in some runs (verdict FAIL, ccx stops), not in others | mixed-job robustness: repair the solid part of mixed jobs |
| D8-5 | `inp_validate` `shell_thickness_vs_curvature` (t / R 1) against the junction rule (1.6): the square-round duct deck solves but is rejected | review point 6 |
| D8-6 | Shell-on-shell faces are not tied (ccx 2.21 gives garbage, PR-D4 spike); shells in instanced imports tie only inside share-topology groups; connections are off in shell and mixed jobs | shell follow-up |
| D8-7 | The wall analysis budget (10 s per import) reaches only part of large assemblies (so101 22 of 266 bodies, odri 217 of 355, krc 1,093 of 1,607) | large-assembly work |
| D8-8 | Offered steps chain on one settings object: on `fc_kfl08` the wrap after the failed shell job keeps the 14 cage bodies set to "Shell" and ran past 600 s | offers follow-up: a failed offer should not carry into the next |
| D8-9 | `test_wd7_carried.py` takes 10.7 s of its 10 s share (all Wave D files 74 s of 120) | none needed now |
| D8-10 | `inp_validate`'s shell checks (PR-D3) failed the plain surface-mesh export of D04 (audit row `quality_export/D04/server/export.inp`) | **fixed in this PR** (validator only; section 6) |
| D8-11 | The pilot gives a mesh job 600 s (`--mesh-budget-s`); the product's own limit is 30 minutes. Three offered steps ran into the 600 s (section 5) | tooling: the gate run re-ran them at 1,800 s |

Earlier open items that Wave D did not touch stay as they were (A6-3 to A6-8; B6-6; C8-6 and C8-7 are closed by
PR-D7's wrap refusal and size proposal, C8-3 by PR-D7's import fix: 62 of 62 import here).

## 11. How to reproduce

```bash
tests/agentic/setup_env.sh
python3 -I tests/agentic/pilot/fetch_pilot_corpus.py && python3 -I tests/agentic/pilot/fetch_mit_corpus.py
cd services/mesher && python -m pytest -q --durations=60 && python -m pytest -q tests/test_wd*.py --durations=0; cd -
MESH0_QA_MODES=server tests/agentic/run.sh import_healing mesh_controls quality_export ui
P=pilot-models/pilot-corpus; D="python3 tests/agentic/pilot/bench_wave_d.py"; C="python3 tests/agentic/pilot/bench_wave_c.py"
$D mid --out <dir> $P/fc_duct_*.step                                    # about 2 min
$D shell --out <dir> --control --ducts $P/fc_duct_*.step               # about 10 min
$D conn --out <dir> --gate                                             # about 55 min (pilot assemblies)
$C repair --out <dir> --gate-files $P/impeller_gmn50.step $P/odri_foot_structure.step $P/so101_motor_holder_base.step
$C repair --all-corpus --runs 0 --out <dir>
$C repair --no-corpus --runs 0 --ccx-max-nodes 1000 --out <dir> $P/<the 12 repaired models>.step
python3 tests/agentic/pilot/run_pilot.py --suite --no-fetch --out <dir>                                  # 62 models, about 73 min
python3 tests/agentic/pilot/run_pilot.py $P --batch --accept-offers --cap-min 45 --only <not through> --out <dir2>
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus --try-hex --recipe impeller_gmn50 --out <dir>
```

Pilot files, decks and benchmark outputs are not committed (`pilot-models/` is ignored). The result files of this run
are in the project files under `wave-d/d8/`, with the queue runner and the merge of the two pilot runs.

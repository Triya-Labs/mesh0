# Wave C results: gate run (PR-C8)

Scope, as planned in `WAVE_C_PLAN.md` (approved 2026-12-08, D1 to D4 as recommended): PR-C1 repair engine foundation
(#89), PR-C5 pilot suite and benchmark (#91), PR-C6 hex rows carried from Wave B (#90), PR-C3 curve guard (#92),
PR-C2 sliver repair (#95), PR-C4 watertight wrap (#94), PR-C7 crash containment and krc_actuator in hex (#93).
Everything below was measured on `main` at `8023151` (all seven merged) in the cloud container the plan names
(4 vCPU, 15 GB, Python 3.13, gmsh 4.15.2, cadquery-ocp-novtk 8.0.1.1, mmgpy 0.18.0 with MMG 5.8.0, ccx 2.21), one
job at a time, every job through the product's job manager.

**Outcome: 17 of 19 gate rows pass. Two rows miss:**

* **Pilot, solvable models: 87.1 % against the 90 % gate** (54 of 62), and that is the best reading, with "Wrap and
  mesh" accepted wherever it is offered. With default settings and no user step it is 75.8 % (47 of 62). Fourteen
  models still reach no mesh by default; the wrap brings back six of them, and none of the three bolted assemblies.
* **"Never worse", as the plan words it**, fails on 1 of 7 benchmark parts, 1 of 34 corpus parts and 4 of the 12
  repaired pilot models. A rescued element becomes a warned one, so the warned count alone can rise while nothing got worse. Failing elements never
  rise and the verdict is never worse in any of the 53 comparisons; the stricter "failing plus warned" reading
  also misses where the loop's last operator, a finer re-mesh, trades warned elements for a FAIL (its stated
  exception).

What passes:

* **No model of the 62 ends with verdict FAIL** (gate: at most 5 %; before Wave C it was 12 models, 19.4 %).
* **All five rows carried from Waves A and B are closed**: the impeller's whole recipe is WARN in 6 of 6 runs; B03,
  G03 after its recipe and B04 after its recipe are all hexahedra inside every gate in 12 of 12 runs each;
  krc_actuator in hex ends without a crash in 3 of 3 normal and 3 of 3 deterministic runs with every body meshed or
  named.
* The repair loop rescues G03, the impeller as imported and the pilot models that failed, with no user step; the
  wrap gates pass 3 of 3; the regression gate holds with 865 tests and 717 audit rows and nothing worse.

No gate constant was changed, no failing run was dropped, and no model was moved out of the suite. Two small fixes
found by this run are in this PR (a wrong expectation in one new audit row, and a wrong setting name in the pilot
tooling's help text); no product code is changed.

## 1. Gate table

| # | Gate (plan section 6) | Pass when | Measured | Result |
|---|---|---|---|---|
| 1 | C-REPAIR rescue | FAIL without repair, PASS or WARN with it, no user step, 5 normal + 1 deterministic run each, on G03 as imported, the impeller as imported and at least one failing pilot model | 5 of 5 parts in 6 of 6 runs: G03 (106 to 108 failing -> 0, PASS), impeller (114 to 118 -> 0, WARN), ODRI foot structure (24 -> 0), SO-ARM motor holder base (6 -> 0), and the corpus part I01 (161 -> 0) | **pass** |
| 2 | C-REPAIR impeller row (A6-1) | the whole Wave A recipe PASS or WARN in 6 of 6 runs | WARN in 6 of 6, 0 failing elements, worst SICN 0.0114, volume +0.0076 %, deck valid and solved | **pass** |
| 3 | C-REPAIR contract | no element at or below the target, element count inside the cap, node moves inside the allowed deviation, volume change under 0.5 % | `test_wc2_sliver_repair.py` test 4 passes; on the benchmark parts the largest node move is 0.05 mm by the loop's operators (0.119 mm for one straightened mid-side node on the impeller) and the largest volume change 0.0004 % | **pass** |
| 4 | C-REPAIR conformal | every interior face used twice, skin closed, interface triangles bit for bit | all 5 repaired parts: no face used more than twice, skin closed | **pass** |
| 5 | C-REPAIR selections | every named selection resolves or is reported absorbed | `test_wc2_sliver_repair.py` test 7 passes | **pass** |
| 6 | C-REPAIR never worse | on every corpus part and pilot model, failing and warned counts with repair are at most those without | as worded: 6 of 7 benchmark parts (ODRI foot structure: failing 24 -> 0, warned 279 -> 303), 33 of 34 corpus parts that mesh both ways (C02: failing 1 -> 0, warned 4 -> 6), 8 of the 12 repaired pilot models. Failing never rises and the verdict is never worse in any of the 53 comparisons. Section 2 has the two readings the loop enforces: "sum" holds on 51 of 53, "verdict" on 53 of 53 | **FAIL** as worded |
| 7 | C-REPAIR deck | `inp_validate` passes; the quick solver check passes | all 5 repaired parts | **pass** |
| 8 | C-REPAIR thresholds | `worker/quality.py` has no difference to `b0ada79` | no difference; `test_wc1` pins the file's hash | **pass** |
| 9 | C-WRAP leaky STL | D05 leaky: closed mesh, volume within 1 % of the sphere, deck valid and solved | closed, -0.06 % of the exact sphere, PASS, deck valid and solved, 13 to 14 s, 3 of 3 runs | **pass** |
| 10 | C-WRAP corrupt B-Rep | F01 and I02: verdict PASS or WARN, deck valid and solved, distance from the source reported | F01 WARN, I02 PASS, decks valid and solved, largest distance 0.31 mm each, 3 of 3 runs each | **pass** |
| 11 | C-WRAP honesty | banner and summary carry the volume delta and the largest distance; the wrap never runs unasked | true on all 8 parts run; every job without the flag fails as before and offers the wrap | **pass** |
| 12 | C-PILOT suite | at least 30 models, at least 3 in each of the six categories, licence and source per file | 62 models, 7 categories with 3 to 26 models each, fixed by rule in PR-C5 | **pass** |
| 13 | C-PILOT report | the benchmark table comes from one command and from the nightly workflow | `run_pilot.py --suite`; the nightly job ran on `8023151` on 2026-12-08 and gave the same picture (0 % FAIL, 77.4 % solvable) | **pass** |
| 14 | C-PILOT solvable | at least 90 % of the models import, mesh, export a valid deck that CalculiX solves; a wrapped model counts only under 1 % volume delta | **87.1 %** (54 of 62) with the wrap; 75.8 % (47 of 62) with default settings; baseline 77.4 % | **FAIL** |
| 15 | C-PILOT FAIL rate | at most 5 % of the models end with verdict FAIL | **0.0 %** (0 of 62); baseline 19.4 % (12) | **pass** |
| 16 | C-HEX B03, G03 after its recipe | every B-HEX gate, 12 of 12 runs each; G03 on the CAD within its recipe's deviation (D4 a) | B03 12 of 12 (25,392 C3D20R); G03 after its recipe 12 of 12 (13,904 C3D20R, nodes 0.0040 mm off the CAD against the recipe's 0.00439 mm) | **pass** |
| 17 | C-HEX B04 after its recipe | the B-HEX deck row, 12 of 12 runs | 12 of 12 (50,842 C3D20R, 227,180 nodes, solved with the iterative solver per D4 b) | **pass** |
| 18 | C-HEX krc_actuator in hex | at the Wave A sizes no crash in 3 of 3 normal and 3 of 3 deterministic runs; every body meshed or named; the tetrahedral control still gives 1,488,501 C3D10 | 6 of 6 runs end without a crash and without a relaunch: 1,603 bodies meshed, 4 set aside by name (crossing surface mesh), 0 unmeshed. Control: with `repair: "off"` 1,488,501 C3D10 and 929 failing elements, exactly the Wave A and B mesh; with the default `repair: "auto"` 1,487,823 C3D10 and 319 failing (the repair loop changes the mesh, as PR-C7 expected) | **pass** (control read with repair off) |
| R | Regression | plan section 6 | pytest 865 of 865 in 12.5 min; Wave C test files 101 s (budget 120 s); web checks and builds green; server audit lanes 717 pass, 3 fail (the 3 long-known failures), **0 rows worse than the stored baseline**; corpus byte for byte; first-8 pilot verdicts no worse (the impeller as imported is better: FAIL to WARN); gate constants and frozen folders identical to `b0ada79` | **pass** |

Rows 1, 4, 6 and 7 are `tests/agentic/pilot/bench_wave_c.py repair`, row 2 `bench_wave_a.py imp --defeature`, rows 9
to 11 `bench_wave_c.py wrap`, rows 12 to 15 `run_pilot.py --suite`, rows 16 to 18 `bench_wave_c.py hex`.

## 2. C-REPAIR: the repair loop

`bench_wave_c.py repair --gate-files` on the four corpus rows and three pilot files: every part meshed with default
settings 5 times normally and once deterministically, with `repair: "off"` and with `repair: "auto"` (the default).
84 jobs, 17 minutes.

| part | without repair (6 runs) | with repair (6 runs) | failing elements | operators kept | largest node move | volume change | repair stage | never worse, as worded |
|---|---|---|---|---|---|---|---|---|
| G03 strips, as imported | FAIL 6 of 6 | **PASS 6 of 6** | 106 to 108 -> 0 | collapse, snap, peel | 0.004 mm | 0.00001 % | 0.2 to 0.3 s | yes |
| I01 knife edge | FAIL 6 of 6 | **PASS 6 of 6** | 161 -> 0 | collapse, snap, peel | 0.031 mm | 0.00002 % | 0.1 to 0.2 s | yes |
| impeller_gmn50, as imported | FAIL 6 of 6 | **WARN 6 of 6** | 114 to 118 -> 0 | collapse, snap, curve guard | 0.002 mm (collapse); 0.119 mm (one mid-side node straightened) | 0.0004 % | 1.0 to 1.3 s | yes |
| ODRI foot structure (pilot) | FAIL 6 of 6 | **WARN 6 of 6** | 24 -> 0 | curve guard only | 0.002 mm | 0 | 0.1 s | **no**: warned 279 -> 303 |
| SO-ARM motor holder base (pilot) | FAIL 6 of 6 | **WARN 6 of 6** | 6 -> 0 | collapse, snap, re-mesh with a finer local size | 0.05 mm | 0.0001 % | 1.1 to 4.0 s | yes |
| A06 cantilever | PASS | PASS | 0 | none | 0 | 0 | under 0.01 s | yes, deck bit for bit |
| C04 three bodies | PASS | PASS | 0 | none | 0 | 0 | 0.01 s | yes, deck bit for bit |

* **Rescue: 5 of 5 parts in 6 of 6 runs each**, with no user step: G03 as imported, the impeller as imported, two
  models of the pilot suite that fail without repair (the plan asks for one), and the corpus part I01. The
  mission's hard gate (the loop rescues at least 3 failing geometries with no manual step) is met several times
  over: in the suite run of section 4 the loop takes 12 of 12 failing models to WARN.
* **Conformal** and **deck**: on every repaired part no element face is used more than twice, the skin is closed,
  `inp_validate` passes and CalculiX solves the deck.
* **Contract** and **selections** are graded where a contract and named selections are set, in
  `test_wc2_sliver_repair.py` (tests 4 and 7), which pass in the pytest run of section 6.
* **Thresholds**: `worker/quality.py` is byte for byte the file of `b0ada79`.
* Time added per job: 0.2 to 4 s on these parts (job times 1 to 29 s).
* **The impeller row carried from Wave A (A6-1)**, `bench_wave_a.py imp --defeature`: the automatic text defeature
  step, then the import's virtual-topology suggestion, then 5 normal runs and 1 deterministic run. **WARN in 6 of
  6**, 0 failing elements, worst SICN 0.0114 (fail line 0.01), volume +0.0076 %, deck valid (22 checks) and solved.
  The curve guard straightened 1 to 3 elements in 4 of the 6 runs (largest move 0.119 mm); those are the runs that
  failed the row in Wave A. PR-C3 measured 18 of 18.

**The "never worse" row.** The plan words it as "failing and warned counts with repair are at most those without".
A rescued element sits just above the fail line, so it is a warned element afterwards: on the ODRI foot structure
failing goes 24 to 0 while warned goes 279 to 303. No element got worse. PR-C3 flagged this, and the benchmark has
carried three readings since PR-C2:

| reading | rule | 7 benchmark parts | whole corpus (34 parts) | 12 repaired pilot models |
|---|---|---|---|---|
| as worded in the plan | failing no higher, and warned no higher | 6 of 7 | 33 of 34 | 8 of 12 |
| sum (what the loop's patch operators enforce) | failing no higher, and failing + warned no higher | **7 of 7** | 33 of 34 | 11 of 12 |
| verdict (the rule of the last operator, the finer re-mesh) | failing no higher and the verdict no worse | **7 of 7** | **34 of 34** | **12 of 12** |

**Failing elements never rise and the verdict is never worse, in all 53 comparisons.** Every comparison is one
deterministic job with `repair: "off"` against one with `repair: "auto"`, so the two jobs start from the same mesh.
What rises is the warned count, in two ways:

* **A rescued element becomes a warned one** (ODRI foot structure, so101_base_motor_holder, so_4040_base_mount): the
  warned count rises by at most the number of rescued elements and the sum does not rise. This is the wording
  problem; nothing got worse.
* **The loop's one stated exception** (PR-C2, `repair_stage.keep_remesh`): its last operator, a re-mesh with a finer
  local size, may bring more warned elements when it takes the mesh from some failing elements to none. That is
  the miss of the sum reading on two parts: the corpus part C02 (two bodies overlapping by 2 mm; failing 1 to 0,
  warned 4 to 6, FAIL to PASS) and the FreeCAD blower (failing 45 to 0, warned 200 to 529, FAIL to WARN). PR-C2's
  own corpus sweep was made before that exception existed; it left C02 at FAIL and read 34 of 34.

The 12 repaired pilot models (`bench_wave_c.py repair --no-corpus --runs 0`, deterministic):

| model | repair off: verdict, failing, warned | repair auto: verdict, failing, warned | operators kept | as worded | sum | verdict |
|---|---|---|---|---|---|---|
| impeller_gmn50 | FAIL, 118, 3,685 | WARN, 0, 3,685 | collapse, snap | yes | yes | yes |
| so101_base | FAIL, 23, 1,041 | WARN, 0, 683 | collapse, snap, peel, finer re-mesh | yes | yes | yes |
| so101_base_motor_holder | FAIL, 3, 189 | WARN, 0, 192 | snap, curve guard | no | yes | yes |
| so101_wrist_roll_follower | FAIL, 66, 564 | WARN, 0, 564 | collapse, snap, peel | yes | yes | yes |
| so101_motor_holder_base | FAIL, 6, 109 | WARN, 0, 108 | collapse, snap | yes | yes | yes |
| so101_motor_holder_wrist | FAIL, 4, 119 | WARN, 0, 117 | collapse | yes | yes | yes |
| so101_wrist_roll_pitch | FAIL, 28, 1,454 | WARN, 0, 1,322 | collapse, snap, finer re-mesh, curve guard | yes | yes | yes |
| so_4040_base_mount | FAIL, 33, 47 | PASS, 0, 62 | collapse, snap | no | yes | yes |
| so_d405_holder | FAIL, 12, 1,030 | WARN, 0, 1,010 | collapse, snap, finer re-mesh | yes | yes | yes |
| so_plug_camera_mount | FAIL, 8, 101 | WARN, 0, 101 | collapse, snap | yes | yes | yes |
| odri_foot_structure | FAIL, 24, 279 | WARN, 0, 303 | curve guard | no | yes | yes |
| fc_blower_50 | FAIL, 45, 200 | WARN, 0, 529 | collapse, snap, finer re-mesh, curve guard | no | no | yes |

The finer re-mesh was kept on four of these models; three of them end better on both counts and the blower is the
one where it trades. (The suite run of section 4 uses normal jobs, which are not repeatable element for element on
some models, so its counts differ a little from this table; its verdicts are the same.)

So the row fails as worded. Under the "sum" reading it holds on 51 of 53 comparisons, and the two misses are the
exception the loop states and reports. The reading that holds everywhere is "failing never higher and the verdict
never worse". Which reading should gate is the first question of section 9.

The gate table counts the row as worded, so it is a miss. Which reading gates is your call (section 9, item 1).

## 3. C-WRAP: watertight wrap ("Wrap and mesh")

`bench_wave_c.py wrap --runs 3`: each part once without the wrap, then three times with `wrap: true` at default
settings (C3D10). The deck is graded with the audit's own code (closed skin, volume, `inp_validate`, CalculiX).

| part | without the wrap | with the wrap (3 of 3 runs) | volume against the source | largest distance from the source | job time | gate |
|---|---|---|---|---|---|---|
| D05 leaky STL sphere | fails cleanly ("not closed, 3 open edges"), offers the wrap | PASS, 44,399 C3D10, deck valid and solved | deck **-0.06 % of the exact sphere** (gate 1 %) | 0.09 mm | 13 to 14 s (limit 60) | **pass** |
| F01 self-intersecting STEP | fails ("a segment and a facet intersect"), offers the wrap | WARN, 15,173 C3D10, deck valid and solved | +3.5 % against the kernel's volume of the crossing body (reported; the file has no true volume) | 0.31 mm | 6 s | **pass** |
| I02 overlapping faces | fails ("overlapping facets"), offers the wrap | PASS, 52,275 C3D10, deck valid and solved | -0.38 % of the 30 x 20 x 10 block | 0.31 mm | 10 s | **pass** |
| I03 damaged STL (holes, flipped and doubled triangles), reported | fails cleanly ("not closed, 41 open edges"), offers the wrap | WARN, 67,875 C3D10, deck valid and solved | +0.59 % against the source triangles | 2.25 mm (the holes are bridged) | 15 to 16 s | reported |

* **Honesty row**: every wrapped job carries the banner "WRAPPED GEOMETRY: this mesh follows a watertight wrap of the
  source, not the source itself" with the volume delta and the largest distance, in the summary and at the head of
  the deck; no job without the flag carried a wrap.
* Four pilot models that do not mesh, same benchmark, default size (reported): `so101_handle` WARN, -0.18 %;
  `chess_bishop` WARN, -1.09 to -1.15 %; `fc_racor` WARN, -1.54 to -1.57 %; `so101_moving_jaw` WARN, -3.63 to
  -3.71 %. All four give a valid deck that CalculiX solves; only the first is inside the 1 % line of decision D2 at
  the default size. Section 4 has all wrap candidates of the suite and the finer sizes.

| "Mesh to spec" report after an automatic repair (UI row `ui/server/repair_report/G03/mesh`) | Wrapped mesh with its banner (UI row `ui/server/wrap/F01/banner`) |
|---|---|
| ![G03 repair report](evidence/wave_c/G03_repair_report.png) | ![F01 wrapped, with the banner](evidence/wave_c/F01_wrap_banner.png) |

## 4. C-PILOT: the 62-model suite

`run_pilot.py --suite` on `8023151`: every model imported with default healing, meshed with default settings
(C3D10, `repair: "auto"`), the deck checked with `inp_validate` and solved with CalculiX. 135 minutes, one job at a
time. This is the first run of the suite as a whole since the repair work merged. The wrap never runs unasked, so
the suite run has none; the models whose failed job offers "Wrap and mesh" were then run again with
`--set global_settings.wrap=true`, and the ones outside the 1 % line again at a finer size.

| run | PASS | WARN | FAIL | no mesh | solvable (gate: at least 90 %) | verdict FAIL (gate: at most 5 %) |
|---|---|---|---|---|---|---|
| Baseline before Wave C (`cfd20c9`: no repair, no wrap) | 11 | 25 | 12 | 14 | 48 of 62, 77.4 % | 12 of 62, 19.4 % |
| `8023151` with `repair: "off"`, no wrap | 11 | 25 | 12 | 14 | 48 of 62, 77.4 % | 12 of 62, 19.4 % |
| **`8023151`, default settings (repair on, no wrap, no user step)** | 11 | 37 | **0** | 14 | 47 of 62, **75.8 %** | **0 of 62, 0.0 %** |
| the same, wrap accepted where offered, default size | 11 | 39 | 0 | 12 | 49 of 62, 79.0 % | 0.0 % |
| **the same, wrap at a finer size where the default is outside 1 %, solver limit 900 s** | 11 | 43 | 0 | 8 | 54 of 62, **87.1 %** | 0.0 % |
| Nightly job on GitHub, `8023151`, default settings (for comparison, another machine) | 11 | 37 | 0 | 14 | 48 of 62, 77.4 % | 0.0 % |

The row with `repair: "off"` is the suite run with its 12 repaired models run again without repair
(`--set global_settings.repair=off`; every row reports repair status "off"): **all 12 are FAIL without repair on the
same commit**, as in the baseline, so the change in the FAIL rate is the repair work and nothing else. Those 12 decks
were solved with the direct solver first to save time (12 of 12 solved in 4 to 260 s, six of them above 150,000
nodes), which is why this row has one more solvable model than the default row.

**The FAIL rate gate passes: no model of the suite ends with verdict FAIL** (12 did). All 12 are now WARN with 0
failing elements. The loop changed 12 meshes (10 through its operators, 2 through the curve guard alone) and left
the other 36 meshed models untouched. No model that got through in the baseline is lost by the mesher; one,
`so101_wrist_roll_follower`, is repaired to WARN but its 214,000-node deck did not solve inside the 300 s limit of
the quick solver check in this run. It solves in 364 s when the limit is 900 s, and it solved inside 300 s in the
nightly run; that is the one-model difference between 75.8 % here and 77.4 % there.

**The solvable gate misses: 87.1 % against 90 %, two models short**, also with the wrap at its best. Model by model:

| model | category | default run | with the wrap | counts |
|---|---|---|---|---|
| `so101_handle` | general | no mesh (crossing facets) | WARN, -0.15 %, default size | yes |
| `fc_duct_extended_rect_bend` | sheet metal | no mesh | WARN, +0.18 %, default size; largest distance from the source 15.8 mm | yes, by the volume rule (see below) |
| `chess_bishop` | general | no mesh (overlapping facets) | -1.20 % at default size; **-0.59 % at fineness 0.75** | yes, at the finer size |
| `so101_wrist_roll_leader` | general | no mesh | -1.55 %; **-0.42 % at fineness 0.75** | yes, at the finer size |
| `fc_racor` (hose fitting) | pressure | no mesh | -1.56 %; **-0.13 % at fineness 0.75** | yes, at the finer size |
| `so101_moving_jaw` | general | no mesh | -3.62 %; -1.41 % at 0.75; **+0.86 % at fineness 1.0** | yes, at the finest size |
| `so101_wrist_roll_follower` | general | WARN (repaired); solver limit reached | not needed: solves with the 900 s limit | yes, with the longer limit |
| `fc_kfl08` (flange bearing) | casting | no mesh (seam edge) | -4.05 % at default size; no result in 600 s at fineness 1.0 | no |
| `so101_assembly` | bolted assembly | no mesh (1D loop not closed) | the wrap keeps 44 % of the volume; deck invalid | no |
| `odri_biped_6dof` | bolted assembly | no mesh (overlapping facets) | the wrap keeps 23 % of the volume; deck invalid | no |
| `fc_duct_radius_elbow_transition` | sheet metal | no mesh | the wrap keeps 41 % of the volume; deck invalid | no |
| `fc_duct_circular_bend_reduction` | sheet metal | no mesh | **the wrapped job crashes (signal 11) in 4 of 4 runs; the import itself crashed in 4 of 9 runs here and in the nightly run** | no (findings C8-3, C8-4) |
| `fc_duct_square_round_transition` | sheet metal | import fails ("Unknown model region with tag 1") | no offer | no |
| `fc_kp08` (pillow block) | casting | no mesh in 600 s | no offer | no |
| `krc_actuator` | bolted assembly | part cap at default sizes (section 5 has its mesh at the Wave A sizes) | no offer | no |

By category (best row): brackets 9 of 9, impellers 4 of 4, pressure components 7 of 7, general parts 26 of 26,
sheet metal 5 of 8, castings 3 of 5, **bolted assemblies 0 of 3**.

What this says:

* The repair loop did what the FAIL gate asked on every model. The solvable gate is a different problem: 14 models
  do not reach a mesh at all, and repair works on a mesh that exists.
* The wrap closes that gap for single solid parts with a few bad faces (6 of the 14). It does not work for
  assemblies or thin sheet-metal ducts, where it loses most of the model. The product shows that through the volume
  delta, and the deck check rejects those decks, so no wrong deck is counted.
* Only 2 of the 6 wrapped models are inside 1 % at the default size. The other 4 need a finer size, which the user
  has to choose; nothing proposes it.
* The 1 % volume rule alone is a weak test for thin parts: `fc_duct_extended_rect_bend` passes it at +0.18 % while
  one point of the wrap is 15.8 mm from the source (mean 1.7 mm; the duct is large, so that is 1.4 % of its diagonal,
  where the other five counted wraps are 0.3 to 1.9 mm off, 0.8 to 1.7 % of theirs). The banner and the summary show
  that distance; the gate as
  decided (D2) counts the model, and this table does too. Without it the best row is 53 of 62 (85.5 %).

**The solver of the quick check (decision D4 b).** D4 b sends decks above 150,000 nodes to CalculiX's iterative
solver. The pilot tooling tries that solver first and the other one when the first gives no answer in 300 s. On the
tetrahedral decks of this run that order was wrong almost every time:

| decks | first choice by D4 b | answered by |
|---|---|---|
| 10 tetrahedral decks of 173,000 to 276,000 nodes | iterative: **0 of 10** inside 300 s | direct: 9 of 10 in 58 to 271 s, up to 10.7 GB; the tenth by the iterative solver in 364 s |
| 1 tetrahedral deck of 149,947 nodes | direct: no answer in 300 s | iterative in 80 s |
| the 12 decks of the run without repair, direct solver first (not D4 b's order) | direct: **12 of 12** in 4 to 260 s | 6 of them have 173,000 to 275,000 nodes: 59 to 260 s |
| B03 swept, 111,601 nodes (C3D20R) | direct: answers, **9.3 GB** | |
| B04 after its recipe, swept, 227,180 nodes (C3D20R) | iterative: answers | (the direct solver ran out of memory on it in Wave B) |

So node count alone does not pick the right solver, the direct solver is close to this machine's 15 GB on decks the
rule still gives it, and each large tetrahedral deck costs 300 s of waiting first. The two-solver fallback makes
the check robust but slow. Nothing was changed here (section 9, item 3).

## 5. C-HEX: the rows carried from Wave B

`bench_wave_c.py hex`: the B-HEX protocol of Wave B (quadratic and linear, 5 normal runs and 1 deterministic run per
order, graded on the exported deck with the audit's own oracles).

| part | Wave B | now | C3D20R | scaled Jacobian min / median | on the CAD | solver check | runs inside every gate |
|---|---|---|---|---|---|---|---|
| B03 block, tiny fillet and chamfer | tetrahedra (no source inside the bar) | swept, graded source | 25,392 | 0.52 / 0.94 | exact | pass, direct solver, 111,601 nodes, 9.3 GB | **12 of 12** |
| G03 after its recipe (strip faces merged) | tetrahedra (wall edge refused) | swept within the recipe's deviation | 13,904 (2,673 deterministic) | 0.85 / 1.00 (0.80 / 1.00) | 0.0040 mm off, inside the recipe's 0.00439 mm (D4 a) | pass | **12 of 12** |
| B04 after its recipe (pinhole filled) | all hexahedra, solver check failed | the same mesh, solved with the iterative solver (D4 b) | 50,842 | 1.00 / 1.00 | exact | pass, 227,180 nodes | **12 of 12** |

Reported: G03 as imported keeps tetrahedra with the reason `thin_quads` (it exists to fail before its recipe); B04
as imported is swept (62,461 C3D20R) and its solver check now passes too.

**krc_actuator in hex (1,607 bodies)**, `bench_wave_c.py hex --krc ... --krc-control`: the instanced import (164 s),
then the hex job at the Wave A sizes (minimum 0.15, maximum 5.81, "Extend sizes from boundary" off), default
`repair: "auto"`.

| run | ended | time | elements | bodies | verdict |
|---|---|---|---|---|---|
| normal 1 | no crash, one attempt | 1,460 s | 1,331,608 C3D10 + 3,968 C3D20R | 1,603 meshed, 4 set aside by name | FAIL, 79 failing |
| normal 2 | no crash, one attempt | 1,186 s | 1,455,338 C3D10 + 3,968 C3D20R | 1,603 meshed, 4 set aside | FAIL, 526 failing |
| normal 3 | no crash, one attempt | 1,294 s | the same | the same | FAIL, 526 failing |
| deterministic 1 to 3 | no crash, one attempt each | 1,091, 1,028 and 1,072 s | 1,455,338 C3D10 + 3,968 C3D20R, three identical meshes | 1,603 meshed, 4 set aside | FAIL, 526 failing |
| control: tetrahedra, deterministic, default (`repair: "auto"`) | no crash | 999 s | 1,487,823 C3D10 | 1,603 meshed, 4 set aside | FAIL, 319 failing (Waves A and B without repair: 929) |
| control: tetrahedra, deterministic, `repair: "off"` | no crash, one attempt | 612 s | 1,488,501 C3D10 (3,180,711 nodes) | 1,603 meshed, 4 set aside | FAIL, 929 failing |

* **The crash of finding B6-4 is gone: 6 of 6 hex runs end with a mesh**, none needed a relaunch of the job. The chip
  body that crashed the mesher in Wave B (`DRV8323RSRGZR (3) (42)`, four flat tetrahedra) is meshed again alone in
  five of the six runs, as PR-C7 built it; the four bodies whose surface mesh crosses itself are left out by name,
  as in Wave A. In two of the three normal runs gmsh's parallel volume mesher failed and the job's own retry with
  the other algorithm made the mesh; the third run is the one with the different element count.
* **The tetrahedral path is unchanged.** With repair off the control gives 1,488,501 C3D10 and 929 failing elements, the same counts as in Waves A and B. The bench's own control row runs with the default `repair: "auto"` and compares with 1,488,501, so it reads "false" (1,487,823) although nothing regressed: the gate was written before the repair loop existed. This report reads the row with repair off (finding C8-11); the bench should pin the control to repair off or state both counts.
* **The verdict stays FAIL** (79 or 526 failing elements of 1.3 to 1.5 million; reported, not gated). The repair
  loop brings the tetrahedral control from 929 to 319 failing elements; the loop keeps faces that
  instanced bodies share bit for bit (PR-C2's rule), and the bench does not keep the repair report of this job, so
  where the 319 lie was not measured.
* **Hex share is small**: 2 bodies swept (3,968 hexahedra, 0.3 % of the elements). The sweep analysis reaches 9 of
  the 313 distinct bodies in the time the job allows it; the other 1,592 instances keep tetrahedra unanalysed
  (PR-C7's open item, unchanged).
* **Time against the job limit**: one attempt takes 17 to 24 minutes (about 3.5 minutes of it the repair loop, by
  PR-C7's measurement). The service's default limit for a whole job is 30 minutes (`MESH0_JOB_TIMEOUT_S` 1800; the
  benchmark raises it to 3600). No run here needed a relaunch, but a job that does would not fit in the default
  (section 9, item 4).
* Stress (`bench_wave_c.py stress`): 10 of 10 impeller recipe jobs, two at a time, end with a mesh (all WARN, 0 failing, 16 to 20 s each); 3 of them crashed in parallel surface meshing (signal 11) and were meshed again deterministically by the relaunch ladder. The moving jaw ends with a named reason in 4 of 4 jobs ("Volume meshing failed: PLC Error: A segment and a facet intersect"), never with a bare signal. Both stress gates pass.

## 6. Regression

* `services/mesher` pytest: **865 passed** in 748 s (12.5 minutes) on 4 vCPU (726 before Wave C). The CI pytest job
  has a 20 minute limit; on this machine the suite now uses 62 % of it.
* **Wave C test time: 101 s for the six `test_wc*.py` files (133 tests), inside the 120 s budget** (two runs: 100.8
  and 100.6 s; `test_wc1` 8 s, `test_wc2` 29 s, `test_wc3` 6 s, `test_wc4` 26 s, `test_wc6` 16 s, `test_wc7` 15 s).
* `apps/web`: `tsc -b` clean, lint warnings only, PR-gate unit tests 239 pass, 49 skipped (frozen parity), 0 fail;
  both builds succeed.
* Server audit lanes (`MESH0_QA_MODES=server`, the nightly set), full run on `8023151`:

| Lane | Stored baseline (`8e90332`, the Wave B gate run) | This run (`8023151`) | New rows | Worse than the baseline |
| --- | --- | --- | --- | --- |
| import_healing | 257 pass (+3 known gap) | **266 pass** (+1 known gap) | 9, all pass (one after a fix of the row, below) | 0 |
| mesh_controls | 103 pass / 2 fail | **103 pass / 2 fail** | 0 | 0 |
| quality_export | 240 pass / 1 fail | **244 pass / 1 fail** | 4, all pass | 0 |
| ui | 98 pass | **104 pass** | 7, all pass | 0 |
| **Total** | 698 pass / 3 fail | **717 pass / 3 fail** | 20, all pass | **0** |

  Lane times on 4 cores: 172 s, 730 s, 965 s and 1,101 s. The three failing rows are the three long-known failures
  (`element_types/A05/hex2_legacy`, `inflation/A06/prism_body_plus_face_sizing`, `A06/C3D8I_legacy solver.ccx`).
  The raw files were deleted before this run, so three rows that no test writes any more are gone from them: two
  "known gap" rows of D01 about STEP names, which only the frozen PWA lane still writes, and the old
  `retry-raise-the-defeature-threshold/F01` UI row. The raw files of this run are committed; the stored rows of
  the frozen browser engine in them are kept as they were.
* **One audit row was wrong and is fixed in this PR (finding C8-1).** The corpus part I03 (damaged STL, added by
  PR-C4) got an import row that expected one body, the rule for a closed STL. I03 is not closed: the import reports
  no body and a clean "not closed" warning, exactly as its manifest says, and its solid is the wrap's. The row now
  expects that and passes. PR-C4 could not have seen it: CI runs the smoke rows, the full lanes run here and
  nightly.
* Corpus: `generate_corpus.py --check` reproduces all 44 geometries (60 files) byte for byte; against `b0ada79` only
  the three I files are new and no existing geometry file differs; `tests/corpus` 134 passed, oracle self-tests 37
  passed, harness tests pass; pilot unit tests 28 passed.
* Quality gate constants in `worker/quality.py` and the frozen folders `apps/web/src/engine/`, `apps/web/src/local/`:
  no difference to `b0ada79`.
* Pilot, default verdicts of the first 8 models: none is worse; the impeller as imported goes from FAIL to WARN (section 7).

## 7. Pilot re-run (the first 8 MIT STEP models, server, with the browser)

`run_pilot.py pilot-models/mit-corpus --try-hex --recipe impeller_gmn50` on `8023151`, 19.4 min in all. Default mesh
(C3D10, `repair: "auto"`) first, then the same model with "Hex".

| model | Wave B gate run | default mesh now | deck | hex job: bodies swept | hex job: elements, verdict |
|---|---|---|---|---|---|
| chess_clock | WARN | WARN (0 fail, 762 warn) | valid, ccx pass | 0 of 2 | 10,687 C3D10, warn |
| foxtrot_abstract_pca | PASS | PASS | valid, ccx pass | 1 of 2 | 3,445 C3D10 + 32 C3D20R, pass, ties |
| foxtrot_cube_hole | PASS | PASS | valid, ccx pass | **1 of 1** | **4,654 C3D20R**, pass, 0.71 / 1.00 |
| gt2_pulley_20t | PASS | PASS | valid, ccx pass | 1 of 3 | 5,697 C3D10 + 3,024 C3D20R, pass, ties |
| heatsink_w50_l100 | WARN | WARN (0 fail, 2,328 warn) | valid, ccx pass | **25 of 25** | **2,494 C3D20R**, pass, 1.00 / 1.00, one mesh with no tie |
| knight | WARN | WARN (0 fail, 622 warn) | valid, ccx pass | 0 of 1 | 29,728 C3D10, warn |
| **impeller_gmn50, as imported** | **FAIL (114)** | **WARN (0 fail, 10,863 warn)**, worst SICN 0.0114; the mesh card reads "Mesh repair 114 -> 0, 2 operators" | valid, ccx pass | 0 of 1 | 42,837 C3D10, **warn** (was fail) |
| impeller_gmn50, automatic recipe | WARN | WARN (0 fail, 1,680 warn), worst SICN 0.0114; one surface-meshing crash, meshed again deterministically (containment) | valid, ccx pass | not run | |
| krc_actuator | part cap | part cap after 75 s; import 2.7 min | none | none | part cap |

8 of 8 import and 7 of 8 reach a valid deck that runs in ccx, as before. **No default verdict is worse, and one is
better: the impeller as imported goes from FAIL to WARN with no user step**, which also takes its hex job (all
tetrahedra, the body has no sweep direction) from FAIL to WARN. The other hex jobs sweep the same bodies into the same
hexahedra counts as in Wave B. No console error in any session. The one UI friction item is the known one: on krc the "Locate" button of
the part-cap card did not react within 3 s.

| impeller as imported, default settings: quality tab with the repair report |
|---|
| ![impeller as imported, repaired](evidence/wave_c/impeller_as_imported_repaired.png) |

## 8. Scorecard delta

Scores after Wave B: 5 / 4.5 / 7 / 6.5 (10 = best commercial tool; baseline 3 / 4 / 6 / 5 of 2026-12-05). A score moves
only on evidence that passes in this run; these are proposals for your review, not measurements.

| Category | Before | After | Change | Evidence (passing) | Why not more |
|---|---|---|---|---|---|
| Feature set | 5 | **5.5** | +0.5 | A third engine in the product: an automatic repair loop with a "Mesh to spec" contract (collapse, snap, peel, MMG, finer local re-mesh, curve guard), a watertight wrap for files that cannot be meshed, crash containment with relaunch and per-body isolation, a 62-model benchmark with one command and a nightly job (`test_wc1` to `test_wc7`, 133 tests) | the wrap works on single solids only, not on assemblies or thin sheet metal; still no mid-surface shells, no connections, no mesh editing, one solver target |
| Robustness | 4.5 | **5.5** | +1 | On 62 real models no mesh ends with verdict FAIL (12 did); all five rows carried from Waves A and B pass (impeller recipe 6 of 6; B03, G03 and B04 after their recipes 12 of 12 each; krc_actuator in hex 6 of 6 without a crash); under load 10 of 10 impeller jobs end with a mesh; 865 tests and 717 audit rows with nothing worse | **the 90 % solvable gate is missed**: 14 of 62 models still get no mesh by default (76 % solvable, 87 % with the wrap), bolted assemblies 0 of 3; one file crashes the import in 4 of 9 runs and its wrapped job every time; krc_actuator still ends FAIL and one attempt uses up to 80 % of the job's time limit |
| Ease of use | 7 | **7.5** | +0.5 | The repair needs no step from the user and reports what it did (report card, regions in the viewer, recipe step); a failed job offers "Wrap and mesh" and the result carries a banner with the volume delta and distance; a contained crash names what was left out (7 new UI rows, all pass) | 4 of 6 wrapped models need a finer size before they are inside 1 % and nothing proposes it; 8 models still end with a mesher or kernel error message and no next step |
| Output quality | 6.5 | **7** | +0.5 | Every one of the 48 meshed pilot models has 0 failing elements (12 had some), with node moves of at most 0.05 mm on the rescue parts and volume changes under 0.001 %; quadratic elements that fail only when curved are straightened one by one; rescued decks validate and solve | PASS stays at 11 models and WARN rose from 25 to 37 (a rescued element sits just above the fail line); krc_actuator still has 79 to 526 failing elements; a wrap is a different shape (0.3 to 1.9 mm off on five of the counted pilot parts, 15.8 mm at one point of the large duct) |

Target of the program: 7 / 8 / 8 / 8.

## 9. For your review

Four points need your word; the first two decide how the wave is recorded.

1. **Which reading of "never worse" gates.** Recommended: the sum reading plus the verdict rule, which is what the
   loop enforces (failing never rises; failing + warned never rises, except that the last operator may trade warned
   elements for taking a mesh from FAIL to not FAIL). As worded, the row fails by construction on any part where a
   rescue leaves the element in the warning band.
2. **The solvable gate (87.1 % against 90 %).** Recommended: record the miss and carry the row to the next plan as
   a gate, as was done for the open rows of Waves A and B. The eight models left are three bolted assemblies, three
   sheet-metal ducts and two castings (section 4).
3. **The solver rule of D4 b.** It holds for the swept decks it was made for and is wrong on most large
   tetrahedral decks (section 4). Recommended: keep D4 b for the oracle as decided and let a later PR make the
   pilot's quick check try the direct solver first on tetrahedral decks while memory allows.
4. **The job time limit on large assemblies.** krc_actuator needs 17 to 24 of the default 30 minutes for one
   attempt, so a relaunch would not fit. Recommended: a later PR lets the limit follow the size of the assembly.

## 10. Open items handed on

| # | Item | Proposed owner |
|---|---|---|
| C8-1 | The import row of I03 expected a body for a damaged STL | **fixed in this PR** (audit row only) |
| C8-2 | The pilot tooling's help text named `--set repair=off`, which changes nothing; the setting is `global_settings.repair` | **fixed in this PR** (text only) |
| C8-3 | **`fc_duct_circular_bend_reduction` crashes the geometry kernel at import (signal 11) in 4 of 9 runs here and in the nightly run.** The job fails with the product's message, not a hang, and the next import works | next robustness work: find the cause; today it is a coin toss |
| C8-4 | **The wrapped job of the same file ends with a bare "meshing engine crashed (signal 11)" in 4 of 4 runs.** The wrap stage is outside PR-C7's containment ladder | the same |
| C8-5 | **Solvable gate missed** (row 14): `krc_actuator` (part cap), `so101_assembly`, `odri_biped_6dof`, three FreeCAD ducts, `fc_kfl08`, `fc_kp08` | the next plan, as a gate if you agree (section 9, item 2) |
| C8-6 | The wrap on an assembly or a thin duct keeps 23 % to 44 % of the volume and still writes a mesh and a deck (the deck check rejects it). It should refuse, or say so before meshing | wrap follow-up |
| C8-7 | 4 of 6 wrapped pilot models need a finer size to come inside 1 %, and nothing proposes one; the 1 % volume rule passes a duct whose wrap is 15.8 mm off at one point | wrap follow-up: propose a size from the thin-wall report; add a distance line to the rule |
| C8-8 | The solver choice by node count alone (section 4): 300 s lost on most large tetrahedral decks, 9.3 to 10.7 GB for the direct solver | section 9, item 3 |
| C8-9 | krc_actuator: verdict FAIL (79 to 526 failing elements), one attempt takes 17 to 24 minutes against a 30 minute job limit, the sweep analysis reaches 9 of 313 distinct bodies, the parallel volume mesher fails in 2 of 3 normal runs (the retry succeeds) | large-assembly work; section 9, item 4 |
| C8-10 | "Never worse" wording (row 6) | section 9, item 1 |
| C8-11 | The krc bench's control row compares the default job (`repair: "auto"`, 1,487,823 C3D10) with the count measured before the repair loop (1,488,501), so the bench exits "failed" although the tetrahedral path is unchanged | bench follow-up: pin the control to `repair: "off"` or state both counts |

Earlier open items that Wave C did not touch stay as they were (A6-3 to A6-8; B6-6 stated limits of the sweep;
B6-7 is met again, the Wave B test files are unchanged).

## 11. How to reproduce

```bash
tests/agentic/setup_env.sh
python3 -I tests/agentic/pilot/fetch_pilot_corpus.py && python3 -I tests/agentic/pilot/fetch_mit_corpus.py
cd services/mesher && python -m pytest -q --durations=40 && python -m pytest -q tests/test_wc*.py
MESH0_QA_MODES=server tests/agentic/run.sh import_healing mesh_controls quality_export ui
P=pilot-models/pilot-corpus; B="python3 tests/agentic/pilot/bench_wave_c.py"
$B repair --out <dir> --gate-files $P/impeller_gmn50.step $P/odri_foot_structure.step $P/so101_motor_holder_base.step
$B repair --all-corpus --runs 0 --out <dir>
python3 tests/agentic/pilot/bench_wave_a.py imp --defeature pilot-models/mit-corpus/impeller_gmn50.step --out <dir>
$B wrap --runs 3 --out <dir> $P/chess_bishop.step $P/so101_handle.step $P/so101_moving_jaw.step $P/fc_racor.step
$B hex --out <dir> --only B03,G03
$B hex --out <dir2> --only B04
$B hex --out <dir> --only "" --krc $P/krc_actuator.step --krc-control      # 7 jobs, about 2.5 hours
$B stress --out <dir> --impeller $P/impeller_gmn50.step --jaw $P/so101_moving_jaw.step
python3 tests/agentic/pilot/run_pilot.py --suite --out <dir>                # 62 models, about 2.3 hours
python3 tests/agentic/pilot/run_pilot.py --suite --no-fetch --only <ids> --set global_settings.wrap=true --out <dir>
python3 tests/agentic/pilot/run_pilot.py --suite --no-fetch --only <ids> --set global_settings.wrap=true --set global_settings.fineness=0.75 --out <dir>
python3 tests/agentic/pilot/run_pilot.py --suite --no-fetch --only <ids> --set global_settings.repair=off --ccx-timeout-s 600 --ccx-iterative-above 400000 --out <dir>
$B repair --no-corpus --runs 0 --ccx-max-nodes 1000 --out <dir> $P/<the 12 repaired models>.step
python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus --try-hex --recipe impeller_gmn50 --out <dir>
```

Mesh settings given with `--set` live under `global_settings`; a key without that prefix changes nothing (the tooling
text said `--set repair=off`; corrected in this PR, finding C8-2). Pilot files, decks and benchmark outputs are not
committed (`pilot-models/` is ignored). The result files of this run are in the project files under `wave-c/c8/`,
with the small scripts for the steps that are not benchmark sub-commands (the queue runner, the krc control with
repair off, the merge of the suite run with its wrap re-runs, the solver memory monitor).

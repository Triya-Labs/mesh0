# Pilot suite (Wave C, PR-C5)

62 open-licensed STEP models from 8 repositories. This file is written by
`python3 -I tests/agentic/pilot/fetch_pilot_corpus.py --write-doc` from `tests/agentic/pilot/pilot_suite.json`;
a unit test holds the two together. Gate C-PILOT of `WAVE_C_PLAN.md` section 6 is measured on this suite.

## The rule

The suite is fixed by this rule, written on 2026-12-08 before any repair code of Wave C ran on a model.

1. **Sources.** The repositories of `WAVE_C_PLAN.md` section 3.6, each at one pinned commit. No other source.
2. **Licences.** The licence text of a repository is checked at its pinned commit by the fetch script.
   Tier 1: MIT, Apache-2.0, BSD-3-Clause, for every category. Tier 2: the FreeCAD library (CC-BY 3.0), only for sheet
   metal, pressure components and castings, which no permissive source offers (decision D3), and for impellers, of
   which the permissive sources hold one (extension of D3, decided by Shubham on 2026-12-08). No share-alike, no GPL.
3. **What is taken.** Every STEP file of a tier 1 repository at its pinned commit. From the tier 2 repository every
   STEP file of the folders listed per category below.
4. **What is left out, and only for these reasons.**
   * *Licence*: a tier 2 file outside the listed folders.
   * *Vendor origin*: a model of a bought-in component of a named manufacturer (servo, motor, valve, catalogue part
     number), whatever the licence of the repository around it; a tier 2 file whose STEP header does not name FreeCAD
     as the originating system; a folder that carries a manufacturer's own licence file.
   * *Size*: a file over 64 MB.
   * *Cap per source*: 20 files per tier 1 repository, 8 files per category from
     the tier 2 repository, in path order. A repository with two generations of one design gives its current
     generation first. `step.parts` is a generated catalogue of 16,847 files whose "simple" parts are 4-face
     placeholder tubes whatever their name: its cap is 2, the two families fixed in the first
     pilot on 2026-12-05.
   * **Never for failing.** The eight parts that do not get through on `main` today (plan section 3.5) are in the
     suite.
5. **Categories.** One per model, from what the part is (its name and folder in the source), assigned before the
   model was run: the mission's six (castings, sheet metal, brackets, impellers, bolted assemblies, pressure
   components), each with at least 3 models, and "general parts" for everything else.
6. **Files.** Fetched at the pinned commit, checked against a pinned sha256, never committed. Attribution is written
   to `SOURCES.md` beside the files.
7. **Changes.** A model enters or leaves the suite only by a change of this rule, in a pull request that says so.

## Sources

| repository | pinned commit | licence | tier | models |
|---|---|---|---|---|
| [rickb3n/EM_GMN50_3D_Models](https://github.com/rickb3n/EM_GMN50_3D_Models/tree/e44f4a7edb18d41307e1d87795cdb859f52480b8) | `e44f4a7edb18` | MIT | 1 | 1 |
| [KoshiroRobot/KRC-Actuator](https://github.com/KoshiroRobot/KRC-Actuator/tree/5abb8482171ed2bd76223d1bfe3baabb3d0889c9) | `5abb8482171e` | MIT | 1 | 1 |
| [KoalbyMQP/Hardware-Parts](https://github.com/KoalbyMQP/Hardware-Parts/tree/168224b00089b72e359ddeb55ecad32c48786bf7) | `168224b00089` | MIT | 1 | 6 |
| [Formlabs/foxtrot](https://github.com/Formlabs/foxtrot/tree/69fb37688892246e670fc08eb60b7d3a92d70d3f) | `69fb37688892` | MIT OR Apache-2.0 | 1 | 3 |
| [earthtojake/step.parts](https://github.com/earthtojake/step.parts/tree/c6113328a5695b976a010a203a90fe86191769bf) | `c6113328a569` | MIT (project-original part) | 1 | 2 |
| [TheRobotStudio/SO-ARM100](https://github.com/TheRobotStudio/SO-ARM100/tree/141aea7bcac2744d92998e30268c413202a56f96) | `141aea7bcac2` | Apache-2.0 | 1 | 20 |
| [open-dynamic-robot-initiative/open_robot_actuator_hardware](https://github.com/open-dynamic-robot-initiative/open_robot_actuator_hardware/tree/66af1522b4fba0ec4a1d7790e66f5e4652208d30) | `66af1522b4fb` | BSD-3-Clause | 1 | 6 |
| [FreeCAD/FreeCAD-library](https://github.com/FreeCAD/FreeCAD-library/tree/abe9eaf5243196137c68b25dda740b30dae6a423) | `abe9eaf52431` | CC-BY-3.0 | 2 | 23 |

## Categories

| category | models | from |
|---|---|---|
| Castings | 5 | FreeCAD-library |
| Sheet metal | 8 | FreeCAD-library |
| Brackets | 9 | SO-ARM100 |
| Impellers | 4 | EM_GMN50_3D_Models, FreeCAD-library |
| Bolted assemblies | 3 | KRC-Actuator, SO-ARM100, open_robot_actuator_hardware |
| Pressure components | 7 | FreeCAD-library |
| General parts (printed, machined, free-form, extruded) | 26 | Hardware-Parts, SO-ARM100, foxtrot, open_robot_actuator_hardware, step.parts |

Folders of the CC-BY source, per category: Sheet metal: `HVAC/`; Pressure components: `Pipes and tubes/`, `Mechanical Parts/Racor/`; Castings: `Mechanical Parts/Mountings/Corner/`, `Mechanical Parts/Mountings/KFL08/`, `Mechanical Parts/Mountings/KP08/`, `Mechanical Parts/Mountings/SHF08/`, `Mechanical Parts/Mountings/SK08/`; Impellers: `Electrical Parts/fans/`.

## Models

| # | id | category | repository | path | licence | size | sha256 | what it is |
|---|---|---|---|---|---|---|---|---|
| 1 | `impeller_gmn50` (first pilot) | Impellers | EM_GMN50_3D_Models | `Girante_GMN50_v2.step` | MIT | 2.33 MB | `108a9c32124e` | circulator pump impeller: curved blades, NURBS |
| 2 | `krc_actuator` (first pilot) | Bolted assemblies | KRC-Actuator | `cad/KRC_Actuator.zip -> KRC_Actuator.step` | MIT | 36.82 MB | `85ad9c97aecf` | large multi-body actuator assembly: tight clearances, *TIE |
| 3 | `chess_clock` (first pilot) | General parts (printed, machined, free-form, extruded) | Hardware-Parts | `Chess/Chess clock/CLOCK.step` | MIT | 217 KB | `73f2ee1b8719` | small multi-part assembly, STEP product names |
| 4 | `knight` (first pilot) | General parts (printed, machined, free-form, extruded) | Hardware-Parts | `Chess/Pieces/Knight/Knight.step` | MIT | 696 KB | `f4b9f346801b` | organic free-form surfaces |
| 5 | `foxtrot_abstract_pca` (first pilot) | General parts (printed, machined, free-form, extruded) | foxtrot | `examples/abstract_pca.step` | MIT OR Apache-2.0 | 19 KB | `ce657edd78ef` | trimmed-NURBS test fixture |
| 6 | `foxtrot_cube_hole` (first pilot) | General parts (printed, machined, free-form, extruded) | foxtrot | `examples/cube_hole.step` | MIT OR Apache-2.0 | 9 KB | `e94a62c2551e` | minimal trimmed hole |
| 7 | `heatsink_w50_l100` (first pilot) | General parts (printed, machined, free-form, extruded) | step.parts | `catalog/step/extruded_heatsink_profile_w50_l0100.step` | MIT (project-original part) | 215 KB | `081f54b5a1cf` | extruded heatsink: thin fins, proximity |
| 8 | `gt2_pulley_20t` (first pilot) | General parts (printed, machined, free-form, extruded) | step.parts | `catalog/step/gt2_pulley_20t_bore5_w6.step` | MIT (project-original part) | 24 KB | `93ca4c8cffe3` | GT2 pulley: teeth, flanges, small features |
| 9 | `chess_bishop` | General parts (printed, machined, free-form, extruded) | Hardware-Parts | `Chess/Pieces/Bishop/Bishop.step` | MIT | 714 KB | `0d7089b9a0ca` | free-form chess piece |
| 10 | `chess_king` | General parts (printed, machined, free-form, extruded) | Hardware-Parts | `Chess/Pieces/King/King - Part 2.step` | MIT | 207 KB | `293bd66c3c8e` | turned chess piece with a cross |
| 11 | `chess_pawn` | General parts (printed, machined, free-form, extruded) | Hardware-Parts | `Chess/Pieces/Pawn/Pawn.step` | MIT | 543 KB | `7ba4bc40909c` | turned chess piece |
| 12 | `chess_rook` | General parts (printed, machined, free-form, extruded) | Hardware-Parts | `Chess/Pieces/Rook/Rook Version 2.step` | MIT | 160 KB | `66d0f4d87a16` | chess piece with crenellations |
| 13 | `foxtrot_cuboid` | General parts (printed, machined, free-form, extruded) | foxtrot | `examples/cuboid.step` | MIT OR Apache-2.0 | 8 KB | `e387e33aae18` | plain block (test fixture) |
| 14 | `so101_base` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Base_SO101.step` | Apache-2.0 | 1.09 MB | `95209ec6a3ca` | printed arm base, 572 faces |
| 15 | `so101_base_motor_holder` | Brackets | SO-ARM100 | `STEP/SO101/Base_motor_holder_SO101.step` | Apache-2.0 | 300 KB | `f13462eea875` | printed servo holder of the base |
| 16 | `so101_moving_jaw` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Follower_Specific/Moving_Jaw_SO101.step` | Apache-2.0 | 621 KB | `dff53ace0724` | printed gripper jaw |
| 17 | `so101_wrist_roll_follower` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Follower_Specific/Wrist_Roll_Follower_SO101.step` | Apache-2.0 | 870 KB | `b7f9d59f7991` | printed wrist housing with fixed jaw |
| 18 | `so101_handle` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Leader_Specific/Handle_SO101.step` | Apache-2.0 | 374 KB | `c90c3a9ff0cf` | printed free-form handle |
| 19 | `so101_trigger` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Leader_Specific/Trigger_SO101.step` | Apache-2.0 | 255 KB | `e5f63da60517` | printed trigger lever |
| 20 | `so101_wrist_roll_leader` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Leader_Specific/Wrist_Roll_SO101.step` | Apache-2.0 | 375 KB | `6456ef0daa25` | printed wrist housing |
| 21 | `so101_motor_holder_base` | Brackets | SO-ARM100 | `STEP/SO101/Motor_holder_SO101_Base.step` | Apache-2.0 | 352 KB | `fb2ef4603324` | printed servo holder |
| 22 | `so101_motor_holder_wrist` | Brackets | SO-ARM100 | `STEP/SO101/Motor_holder_SO101_Wrist.step` | Apache-2.0 | 346 KB | `e58d86502535` | printed servo holder |
| 23 | `so101_rotation_pitch` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Rotation_Pitch_SO101.step` | Apache-2.0 | 371 KB | `a392681efb05` | printed shoulder housing |
| 24 | `so101_assembly` | Bolted assemblies | SO-ARM100 | `STEP/SO101/SO101 Assembly.step` | Apache-2.0 | 20.50 MB | `f754be357083` | whole arm: printed parts, servos, board, screws |
| 25 | `so101_seeed_plate` | Brackets | SO-ARM100 | `STEP/SO101/Seeedstudio_Mounting_Plate_SO101.step` | Apache-2.0 | 45 KB | `7410dc0e5f53` | printed mounting plate for a controller board |
| 26 | `so101_under_arm` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Under_arm_SO101.step` | Apache-2.0 | 626 KB | `677a1a57efed` | printed arm link |
| 27 | `so101_upper_arm` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Upper_arm_SO101.step` | Apache-2.0 | 551 KB | `efa19a6dd2cc` | printed arm link |
| 28 | `so101_waveshare_plate` | Brackets | SO-ARM100 | `STEP/SO101/WaveShare_Mounting_Plate_SO101.step` | Apache-2.0 | 49 KB | `16510f5aedf0` | printed mounting plate for a controller board |
| 29 | `so101_wrist_roll_pitch` | General parts (printed, machined, free-form, extruded) | SO-ARM100 | `STEP/SO101/Wrist_Roll_Pitch_SO101.step` | Apache-2.0 | 1.20 MB | `39c5e78647d4` | printed wrist link |
| 30 | `so_4040_base_mount` | Brackets | SO-ARM100 | `Optional/4040_Base_Mount/step/4040_base_mount.step` | Apache-2.0 | 308 KB | `f38348121edb` | printed mount of the base on a 4040 extrusion |
| 31 | `so_camera_wrist_mount` | Brackets | SO-ARM100 | `Optional/SO101_Wrist_Cam_Hex-Nut_Mount_32x32_UVC_Module/stl/SO-ARM101_camera_wrist_mount.step` | Apache-2.0 | 84 KB | `abba98321af2` | printed camera mount |
| 32 | `so_d405_holder` | Brackets | SO-ARM100 | `Optional/Wrist_Cam_Mount_RealSense_D405/Wrist_Roll_D405_Holder.step` | Apache-2.0 | 818 KB | `37377fc44f26` | printed wrist housing with a camera holder |
| 33 | `so_plug_camera_mount` | Brackets | SO-ARM100 | `Optional/Wrist_Cam_Plug_Mount_32x32_UVC_Module/stl/SO-ARM100 Plug camera.step` | Apache-2.0 | 201 KB | `681f65b33e8b` | printed plug-in camera mount |
| 34 | `odri_pulley_center` | General parts (printed, machined, free-form, extruded) | open_robot_actuator_hardware | `mechanics/actuator_module_v1/step_files/transmission_pulley_at3_t10_center.STEP` | BSD-3-Clause | 173 KB | `2713dd8cc22d` | machined double timing pulley |
| 35 | `odri_pulley_motor` | General parts (printed, machined, free-form, extruded) | open_robot_actuator_hardware | `mechanics/actuator_module_v1/step_files/transmission_pulley_at3_t10_motor.STEP` | BSD-3-Clause | 158 KB | `da8c5bccfcbc` | machined timing pulley |
| 36 | `odri_biped_6dof` | Bolted assemblies | open_robot_actuator_hardware | `mechanics/biped_6dof_v1/cad_files/STEP/biped_6dof_v1.STEP` | BSD-3-Clause | 26.55 MB | `b5018637f72d` | bolted biped robot: structures, actuator modules, fasteners |
| 37 | `odri_foot_structure` | General parts (printed, machined, free-form, extruded) | open_robot_actuator_hardware | `mechanics/foot_contact_switch_v1/step_files/foot_structure.STEP` | BSD-3-Clause | 649 KB | `0a8abaa62780` | printed foot structure, 237 faces |
| 38 | `odri_lower_leg_base` | General parts (printed, machined, free-form, extruded) | open_robot_actuator_hardware | `mechanics/foot_contact_switch_v1/step_files/lower_leg_structure_base.STEP` | BSD-3-Clause | 1.04 MB | `47a20c48fa14` | printed leg structure, 329 faces |
| 39 | `odri_lower_leg_fork` | General parts (printed, machined, free-form, extruded) | open_robot_actuator_hardware | `mechanics/foot_contact_switch_v1/step_files/lower_leg_structure_fork.STEP` | BSD-3-Clause | 368 KB | `8a2c115de859` | printed leg fork |
| 40 | `fc_duct_circular_reduction` | Sheet metal | FreeCAD-library | `HVAC/Ducts/Circular/Circular_duct_reduction.step` | CC-BY-3.0 | 50 KB | `f8f88f487e13` | round duct reducer with insulation |
| 41 | `fc_duct_circular_bend_reduction` | Sheet metal | FreeCAD-library | `HVAC/Ducts/Circular/Conections/Circular_bend_reduction.step` | CC-BY-3.0 | 52 KB | `2a6e3c1128ac` | round duct bend with reducer |
| 42 | `fc_duct_chamfered_rect_bend` | Sheet metal | FreeCAD-library | `HVAC/Ducts/Rectangular/Conections/Chamfered_rectangular_bend.step` | CC-BY-3.0 | 178 KB | `d96ae9f30769` | rectangular duct bend with flanges |
| 43 | `fc_duct_extended_rect_bend` | Sheet metal | FreeCAD-library | `HVAC/Ducts/Rectangular/Conections/Extended_retangular_bend.step` | CC-BY-3.0 | 259 KB | `e42f03482aef` | rectangular duct bend with flanges |
| 44 | `fc_duct_radius_elbow_transition` | Sheet metal | FreeCAD-library | `HVAC/Ducts/Rectangular/Conections/Radius_elbow_transition.step` | CC-BY-3.0 | 1.97 MB | `8252b798fa45` | radius elbow with a section change |
| 45 | `fc_duct_rect_reduction` | Sheet metal | FreeCAD-library | `HVAC/Ducts/Rectangular/Rectangular_duct_reduction.step` | CC-BY-3.0 | 162 KB | `ae310490cf77` | rectangular duct reducer with flanges |
| 46 | `fc_duct_rect_circular_bend` | Sheet metal | FreeCAD-library | `HVAC/Ducts/Rectangular_circular/Rectangular_circular_bend.step` | CC-BY-3.0 | 213 KB | `963ef2aa4f55` | bend from a rectangular to a round section |
| 47 | `fc_duct_square_round_transition` | Sheet metal | FreeCAD-library | `HVAC/Ducts/Rectangular_circular/Square_round_transition_duct.step` | CC-BY-3.0 | 2.15 MB | `4f3f33d7e383` | square-to-round transition |
| 48 | `fc_flange_dn15_fig130` | Pressure components | FreeCAD-library | `Pipes and tubes/DN15_FIG_130.step` | CC-BY-3.0 | 117 KB | `7d875129ea1f` | DN15 pipe fitting |
| 49 | `fc_flange_dn15_stamped` | Pressure components | FreeCAD-library | `Pipes and tubes/DN15_Stamped_Flange.step` | CC-BY-3.0 | 87 KB | `f19ee0e81d9d` | DN15 stamped flange |
| 50 | `fc_pvc_elbow_32` | Pressure components | FreeCAD-library | `Pipes and tubes/PVC 90d Elbow 32mm.step` | CC-BY-3.0 | 66 KB | `3bd297829ca3` | PVC pipe elbow |
| 51 | `fc_pvc_tee_32` | Pressure components | FreeCAD-library | `Pipes and tubes/PVC Tee 32mm.step` | CC-BY-3.0 | 133 KB | `e7c19ecc17d0` | PVC pipe tee |
| 52 | `fc_water_tank_500l_flat` | Pressure components | FreeCAD-library | `Pipes and tubes/Water tank 500L flat.step` | CC-BY-3.0 | 99 KB | `755ea120c52d` | 500 l tank shell |
| 53 | `fc_water_tank_500l` | Pressure components | FreeCAD-library | `Pipes and tubes/Water tank 500L.step` | CC-BY-3.0 | 34 KB | `525aabb85254` | 500 l tank shell |
| 54 | `fc_racor` | Pressure components | FreeCAD-library | `Mechanical Parts/Racor/Racor.step` | CC-BY-3.0 | 1.70 MB | `1cfb174853ea` | threaded hose fitting |
| 55 | `fc_corner_bracket_2020` | Castings | FreeCAD-library | `Mechanical Parts/Mountings/Corner/2020_corner_bracket-Corner.step` | CC-BY-3.0 | 133 KB | `25e3fbc171f1` | die-cast corner bracket for 2020 extrusions |
| 56 | `fc_kfl08` | Castings | FreeCAD-library | `Mechanical Parts/Mountings/KFL08/KFL08.step` | CC-BY-3.0 | 1.19 MB | `938d5e7e596d` | cast flange bearing unit (housing, bearing, balls) |
| 57 | `fc_kp08` | Castings | FreeCAD-library | `Mechanical Parts/Mountings/KP08/KP08.step` | CC-BY-3.0 | 1.23 MB | `36db30999125` | cast pillow block bearing unit (housing, bearing, balls) |
| 58 | `fc_shf08` | Castings | FreeCAD-library | `Mechanical Parts/Mountings/SHF08/SHF08.step` | CC-BY-3.0 | 123 KB | `1f23fb4d766f` | cast flange shaft support |
| 59 | `fc_sk08` | Castings | FreeCAD-library | `Mechanical Parts/Mountings/SK08/SK08-SK08.step` | CC-BY-3.0 | 81 KB | `bb89218f5cd9` | cast shaft support |
| 60 | `fc_blower_50` | Impellers | FreeCAD-library | `Electrical Parts/fans/blower-50x50mm.step` | CC-BY-3.0 | 714 KB | `e1e496b7e0a2` | radial blower: housing and bladed wheel |
| 61 | `fc_fan_40` | Impellers | FreeCAD-library | `Electrical Parts/fans/fan-40x40mm.step` | CC-BY-3.0 | 1.38 MB | `b3ac546897c4` | axial fan: frame and bladed rotor |
| 62 | `fc_fan_50` | Impellers | FreeCAD-library | `Electrical Parts/fans/fan-50x50mm.step` | CC-BY-3.0 | 902 KB | `b7f373f7c012` | axial fan: frame and bladed rotor |

## Files of the sources that are not in the suite

Every STEP file of the tier 1 repositories at their pinned commits, and of the tier 2 folders looked at, is either a
model above or in this table.

| repository | file or folder | reason | detail |
|---|---|---|---|
| SO-ARM100 | `STEP/SO100/STS3215_03a.step` | vendor | model of a bought-in servo (Feetech STS3215) |
| SO-ARM100 | `STEP/SO100/` (15 files) | cap | cap of 20 files per source: the previous arm (SO100) comes after the current arm (STEP/SO101) and Optional, which fill the cap |
| open_robot_actuator_hardware | `mechanics/actuator_module_v1/step_files/motor_antigravity_4004_custom_shaft.STEP` | vendor | named after a bought-in motor (T-Motor Antigravity 4004); left out as in the approved plan, although the file holds only its custom shaft (15 faces) |
| Hardware-Parts | `mechanical/cad/parts/custom/structural/arms/Finley Shoulder Pulley/3421-0014-0060/3421-0014-0060 assembly.STEP` | vendor | vendor part number (SolidWorks 2016 export) |
| FreeCAD-library | `Electro-pneumatic/` (18 files) | vendor | pneumatic cylinders, fixings and a FESTO valve: manufacturer models; the folder carries a Guss & Roch licence file that allows use only for designing machines with their components |
| FreeCAD-library | `HVAC/Pipes/` (2 files) | cap | cap of 8 files per category from the CC-BY source: the 8 files of HVAC/Ducts come first in path order |
| FreeCAD-library | `Mechanical Parts/Mountings/` (13 files) | licence | CC-BY 3.0 is used only for sheet metal, pressure components, castings and impellers (decision D3 and its extension): the other files of this folder are extrusions, plates, nuts, screws and machined blocks |
| FreeCAD-library | everything else | licence | CC-BY 3.0 is used only for the folders listed in the rule; every other folder of the library is outside the suite |
| step.parts | everything else | cap | generated catalogue of 16,847 files: cap of 2, the two families fixed in the first pilot (2026-12-05). Every 'simple' part tried is a 4-face placeholder tube, whatever its name |

Sources looked at and not used at all:

- UCSDMorimotoLab/unified-actuation-hardware: all STEP files are vendor catalog models (Maxon, Nanotec)
- KoalbyMQP/Hardware-Parts 3421-0014-0060 assembly.STEP: vendor part number (SolidWorks 2016 export)
- archimedes-market/parametric-bracket-library: no STEP committed; generating needs CadQuery/OCP
- MIT-Senseable-City-Lab/octopus-fabrication: STL only, no STEP
- FabriCAD, Faze4, occt-import-js: not MIT
- nasa-jpl/open-source-rover, ODriveRobotics/ODriveHardware: electronic vendor models and boards only
- AngelLM/Thor, prusa3d/Original-Prusa-i3, VoronDesign/Voron-2: share-alike or GPL (CC-BY-SA 4.0, GPL-2, GPL-3)

## Notes

* `so101_assembly` and `odri_biped_6dof` are their projects' own assembly files and contain bought-in components
  (servos, motors, bearings, boards, fasteners) as bodies. The stand-alone models of such components stay out.
* The plan named the pneumatic cylinders and the valve manifold of the FreeCAD library as pressure components. They
  are manufacturer models under a manufacturer's own terms (`Electro-pneumatic/Cylinders/Guss&Roch/LICENCIA.MD`) and
  are left out by the vendor rule. The pressure category is flanges, fittings and tanks.
* CC-BY 3.0 asks for attribution: `SOURCES.md`, written beside the fetched files, links every FreeCAD-library part to
  the history that names its author.
* The suite was not chosen by result. Of the 62 models, 29 had been run before the rule was written: the 8 of the
  first pilot and all 21 real candidates of the plan's baseline, which include the eight that do not get through
  today. The other 33 had not been run.

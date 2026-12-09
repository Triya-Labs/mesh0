# Synthetic CAD corpus (QA audit lane 1A)

50 deterministic geometries in ten tiers (plan: `docs/qa-audit/EXECUTION_PLAN.md` §2; tier G: `docs/qa-audit/WAVE_A_PLAN.md`;
tier H: `docs/qa-audit/WAVE_B_PLAN.md`; tier I: `docs/qa-audit/WAVE_C_PLAN.md`; tier J: `docs/qa-audit/WAVE_D_PLAN.md`), 66 files, 5.9 MB, with
analytic ground truth in `manifest.json` (schema `manifest.schema.json`, conventions in `tests/agentic/README.md`).

```bash
python3 tests/corpus/generate_corpus.py           # rewrite A/ … J/ and manifest.json
python3 tests/corpus/generate_corpus.py --check   # regenerate in a temp dir: every file must match its sha256
python3 -m pytest -q tests/corpus                 # integrity tests (about 90 s), or tests/agentic/run.sh corpus
```

| Tier | Geometries |
| --- | --- |
| A analytic primitives | A01 cube (STEP, BREP), A02 cylinder, A03 sphere, A04 tube, A05 torus, A06 cantilever (ccx tip deflection) |
| B thin walls / defeaturing | B01 1 mm plate + 0.6 mm slot, B02 1.5 mm shelled box, B03 tiny fillet / chamfer / 0.05 mm step, B04 pin hole + 0.02 mm notch and step, B05 selection fixture |
| C multi-body / contacts | C01 touching stack, C02 2 mm overlap, C03 0.05 and 0.5 mm gaps, C04 base + 2 blocks (groups, `*TIE`, ccx), C05 pin in hole (0.08 mm) + block at 30° |
| D dirty CAD / formats | D01 bar in STEP / IGES / BREP / STL, D02 inch STEP, D03 metre STEP, D04 open shell, D05 closed and leaky STL, D06 three parts with named STEP products (one `NS_` tag) |
| E replace / remap pairs | E01 hole moved, E02 bodies reordered, E03 mm vs inch, E04 fillet added; each with `E0x.settings.json` |
| F failure / stress | F01 self-intersecting, F02 edge-only contact, F03 100 holes, F04 1000:1 needle, F05 corrupt inputs |
| G commercial-parity Wave A | G01 plate with 12 bolts placed by the file (two of them turned over), 4 identical blocks written as separate solids (one at 37°), a mirrored bracket pair that must not be instanced, face names (`NS_fixed`, `NS_bolt_tips`, `NS_pad`, `datum_A`) and colours; G03 block with three strip faces 2 to 4 micron wide (step, chamfer, tangent sliver): fails the default mesh as imported, passes after virtual topology 2.0; G02 defeaturing fixture: two 1 mm holes (through, blind), a 12 mm hole, two 0.5 mm fillets, a 0.4 mm chamfer and three engraved glyphs, each with its closed-form volume in `truth.defeature` |
| H hex sweep fixtures (Wave B) | H01 stepped shaft (stacked along X, 4 cap levels), H02 flange with a hub and 6 bolt holes (stacked), H03 L-bracket with holes in both legs and H04 T-bracket (not sweepable as one body: need the block partition of PR-B4), H05 plate with 3 ribs (stacked), H06 tapered ring (revolve), H07 plate with a round boss on a side wall (not sweepable: stays tets) |
| I repair and wrap fixtures (Wave C) | I01 block whose wedge ends in a knife edge rounded at 0.011 mm (a strip face 0.03 mm wide, 420 mm long): every element on the strip fails the default mesh with `repair: "off"`; the repair loop collapses the short boundary edges and absorbs the strip face; I02 block whose top face, pocket ceiling and pocket floor overlap in one plane (a pocket of no depth: the volume mesher stops with "overlapping facets", as on the pilot's chess bishop; the wrap's volume is the block's); I03 block with a through hole as STL with three holes, a flipped patch and a doubled patch (`truth.stl`: the clean triangles' volume, what was removed, turned and doubled) |
| J thin-walled parts, fasteners and connections (Wave D) | J01 sheet-metal enclosure (open box 120 x 80 x 40, wall 1.5, a 10 mm lip around the rim, a hole in the floor and one in a wall), J02 ribbed bracket (base and upright 3 thick, two triangular ribs, three holes), J03 tube (wall 2, mid radius 50) with a welded end plate. Each carries `truth.midsurface`: wall thickness, mid-surface area, face count, free-edge count, and the mass of the shell against the solid (area x thickness: 0 % for J01, whose corners are neutral, +2.353 % for J02, where every rib foot is counted twice, -0.0045 % for J03), all closed-form; J04 plate with a step in thickness and a tapered end (2 mm, 4 mm on the same mid-plane, then a taper from 4 to 2 between two planes: the mid-surface is the plane that halves their angle, and `truth.midsurface` gives the thickness along it in closed form, `taper`), J05 hopper with a round collar (four flat walls 3 thick at 60 and 75 degrees to the floor, none of the junctions at 90 degrees, a collar 2 thick under a hole in the floor); both carry `walls`, one row per wall thickness (PR-D2: general junctions); J07 bolted flange pair: two flanges face to face, 8 M10 hexagon bolts (every second one put in from the other side) each with two washers and a nut, and one stud in a blind hole drawn at the stud's diameter with a nut on the other flange; 36 bodies, 6 distinct parts placed by the file, clearances of 1 mm on the radius (no sliver face, no short edge); `truth.fasteners`: the 9 joints with their parts, axis, shank radius, grip length and what bears on the flange |

**How the truth is made.** Every solid is built from primitives with closed-form mass properties (`massprops.py`:
prisms of rectangles, discs, quarter discs, sectors, polygons, fillet spandrels and triangles; spheres; tori; rigid motions), so volume,
centroid and the unit-density inertia tensor are exact. Areas, distances, angles, gaps and small features are
closed-form too. Generation then re-imports each written file with OpenCASCADE and stops if `getMass`,
`getCenterOfMass`, `getMatrixOfInertia`, topology counts, locators, measurements, gaps or the small-feature rule
disagree (tolerances 1e-7 volume, 1e-6 area and inertia). Fields with `truth_source: occ` (topology of curved or
filleted parts) are observed on the file because no closed form is practical.

**Locators** follow the pinned rule in `tests/agentic/README.md`: points lie on their entity, face points stay more than
2 × tol from edges, face normals are outward. Features smaller than the locator tolerance (B03 / B04 small features,
0.05 mm and 0.08 mm gaps) are not locators: small features carry an `at` point, and gaps are measured between bodies.
`test_corpus.py` checks every locator against the mesher's own geometry worker with both an exact OpenCASCADE resolver
(`locate_exact.py`) and the harness resolver (`tests/agentic/harness/locate.ts`); both must give the same tag.

**E-tier settings** (`E/E0x.settings.json`) hold mesh settings whose entity references are `{name, locator}`:
`operations[].body` resolves on v1 without operations, everything else on v1 with the operations replayed. `expect`
gives each reference's designed status (`found` = kept or remapped, `unmatched`, `ambiguous`), checked at generation
by applying the remap rule of `services/mesher/mesh0_mesher/remap.py` to OpenCASCADE fingerprints of v1 and v2.

**Units.** STEP files declaring INCH or METRE are converted to mm by OpenCASCADE on import, so the mesher's
`scale_applied` is 1.0 for them (see `geometry_io.resolve_scale`); `truth.units` records the declared unit and the
override scenarios (source unit, scale factor, target unit).

**Sweep classes.** `mesh_expect.sweep_class` gives, per STEP / BREP file, the sweep class of every body in file order
(`one_to_one`, `stacked`, `revolve`, `blocks`, `none`), declared in `SWEEP_CLASS` of the generator from how each part
is built. `blocks` (Wave B PR-B4): no single sweep, but plane cuts at concave edges divide the body into blocks that
each have one; the kernel's sweep analyser alone calls it `none` and its cut search (`geometry_kernel/decompose.py`)
finds the blocks. `services/mesher/tests/test_wb1_sweep_analyser.py` holds the kernel to it. `mesh_expect.hex_sweepable`
is derived: the primary file has bodies and none of them is `none`.

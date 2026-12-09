# mesh0 user guide (prototype)

## 1. Create a project
Dashboard → **New project** → drop a STEP/IGES/BREP/STL file or pick a sample part (Bracket, Pipe flange,
Housing assembly, Small features). The geometry job imports, heals and analyses the model; progress and the
gmsh log stream into the **Log** dock.

## 2. Inspect the geometry
* The **outline** (left) lists bodies → faces → edges. Hover a row to highlight it in the viewport, click to
  select, use the eye to hide a body, the crosshair to zoom.
* The **inspector** (right) shows file, units (read from the STEP header), bounding box, volume, area, counts,
  suggested global sizing and small-feature warnings. The **Issues** dock lists short edges, sliver/small
  faces and tiny bodies with a *Locate* button.
* **Shell** (server mesher, thin-walled bodies): when the import finds that a body is made of walls of one thickness, the
  body inspector offers **Mesh as: Solid / Shell** with the wall table (thickness, faces, area) and the mass of the
  shell against the solid. "Shell" meshes the mid-surface with quadrilateral shell elements (S8R, or S4 for linear
  elements; **Shell elements** in the global settings changes the formulation) and writes one `*SHELL SECTION` per
  wall thickness, naming the material `MESH0_SHELL_MATERIAL` for you to define. Named selections made on the solid
  keep their meaning: a wall face becomes a surface on that side of the shell, a rim becomes shell edges. The viewer
  draws the wall thickness around the mesh (**Shell thickness** in the mesh panel). A body with no offer is not thin
  enough or not supported yet, and the wall report says which. Shell and solid bodies in one mesh come later: switch
  off "Include in mesh" on the solid bodies to get the shell mesh. A shell on the mid-surface is softer than the solid
  where thick walls meet over short spans (a few per cent at a span of 50 walls): compare with a solid mesh when that
  matters.
* **Connections** (server mesher, assemblies): the geometry inspector lists the bolts, screws, studs, nuts and washers
  the import found, grouped into joints, each with its evidence (name, shape, what it passes through). Screws that
  hold nothing in the model and bodies that only look like fasteners are listed apart, with the reason. Nothing is
  idealised until you ask. Tick the rows and press **Idealise selected**: the next mesh leaves the bodies of those
  fasteners out and the deck gets a pre-tensioned beam bolt for each, coupled to the faces it bears on. The preload is
  one number per size (empty: 75 % of the proof load of class 8.8, shown next to the field). **Interfaces in the
  deck** says how touching bodies are joined: tie, contact (penalty, with a friction coefficient) or nothing. Bodies
  that share their nodes are one mesh and have no choice; for contact give each side its own body group under Healing
  & units, or switch the conformal assembly off. The mesh panel and the head of the deck say what was taken out.
* **Healing & units** lets you change ShapeFix options and the small-feature threshold and re-import. Its Units section sets how the file's numbers are read (STEP: the unit the file declares, converted to mm; BREP/STL/OBJ: mm unless you pick another unit), the model unit (mm, or m for an SI deck) and an extra scale factor. The geometry panel shows the result, e.g. `mm (file in m, converted)`.
* Selecting a body shows **mass properties**: pick a material or type a density to get mass and the inertia tensor about the centroid, in the deck's consistent unit set (mm-t or m-kg).
  Multi-body files are fragmented so touching bodies share faces (conformal meshes) unless you turn it off.
* **Share topology per group** (Healing & units → *Share topology*): select bodies (or faces of them) and click
  *New group*. Bodies of one group share faces and mesh conformally; bodies in different groups keep their own
  faces and are meshed separately, so each part can have its own sizes. Bodies in no group share topology with each
  other. After *Re-import geometry* the interfaces list marks contacts between groups as **Tied**, and the `.inp`
  gets a `*SURFACE` for each side (`TIE1_SLAVE`, `TIE1_MASTER`; the slave is the side with the smaller area, or
  the finer mesh when the areas are equal) and a `*TIE` per interface. Groups follow their bodies through
  re-imports and unit changes like any other control. With no groups, every body shares topology, as before.

## 3. Select things in the viewport
Selection filter in the floating toolbar or keys `1` body · `2` face · `3` edge · `4` vertex. Click to select,
Shift/Ctrl-click to extend, `Esc` to clear, click empty space to deselect. Hover shows the entity
id top-right. `E` toggles feature edges, `X` toggles the section cut, `Q` toggles quality colouring.

**Expand, invert and select other.** Right-click the viewport (without dragging) or use the buttons in the
Inspector's selection panel:
- *Tangent chain* adds every face that meets the selected faces tangentially (normals within 1° along the shared
  edge), repeatedly, e.g. a boss, its fillet and the face the fillet runs into.
- *Same radius* adds cylinders, cones, spheres or tori of the same type whose radius matches a selected face's
  (relative 1e-4; for a torus the tube radius, so all fillets of one radius). Radii are measured on the display
  tessellation.
- *Same area* (faces, within 0.5 %) or *Same length* (edges, within 0.5 %).
- *Invert* selects every visible entity of the current selection mode that was not selected.
- *Select other* (`N`, with the cursor over the model) swaps the picked entity for the next one behind it along
  the view ray, wrapping round, so a face hidden behind another can be picked without hiding bodies.
Entities on hidden bodies are never added.

**Box select.** Shift+drag on the viewport, or turn on box mode (toolbar button or `B`) and drag. Dragging left
to right draws a solid *window* that selects entities lying entirely inside it; dragging right to left draws a
dashed *crossing* box that selects anything inside it or crossing its border. It works in the current selection
mode on the tessellated faces, edges, vertices or whole bodies, and selects through the part (hide bodies or use
the section cut to leave entities out). Shift adds to the selection; a plain drag in box mode replaces it.

**Visibility.** `H` hides the bodies of the selection, `I` isolates them (press again to show everything), and
`Shift+A` or the "hidden · Show all" chip top-right shows all bodies. In the Inspector of a body you can give it a
display colour and a transparency, isolate it, or reset its look; the outline shows a colour dot for styled bodies.
These are display settings only and never reach the mesher. Hovering an entity shows its area (faces), length
(edges) or volume (bodies) next to its id.

**Named selections as scopes.** A named selection shows the total area, length and volume of its entities. A
sizing or inflation control can take its scope from a named selection ("Scope from" in its Inspector); it then
uses the set's entities of the matching type every time you estimate or mesh, so later edits to the set apply.
Deleting the set leaves the control with its last entities.

### Views and keys
Press `?` (or the **?** button in the toolbar) for the full list of keyboard shortcuts.
* **Fit**: `F` fits the selection (everything when nothing is selected), `A` fits everything. Double-click an
  entity to frame it, double-click empty space to fit everything.
* **Standard views** (Z up): numpad `1` front, `3` right, `7` top; `Ctrl` + numpad for back, left and bottom;
  `Home` (or numpad `0`) for the isometric view; numpad `5` switches between perspective and orthographic.
  Without a number pad, use the views menu (compass button above the view cube), which also has the projection
  and render mode. Some browsers keep `Ctrl` + numpad for tab switching: the menu always works.
* **Node mode** (`5`, or the crosshair in the selection filter, once a mesh is open): click the mesh to pick the
  nearest node; the panel top-left shows its id (the same id as in the exported .inp deck) and coordinates.
  Shift-click adds nodes; with two picked it shows the distance between them. `Esc` clears.
* **Render modes**: shaded with edges, shaded, wireframe. `F6` or `W` cycles them; wireframe shows feature
  edges on the CAD model and element edges on a mesh.

## 4. Set up the mesh
**Global settings**: physics presets (Mechanical / Nonlinear / CFD-grade), element shape (Tet, Hex, Tri, Quad),
order (linear / quadratic), automatic fineness or manual min/max sizes, growth rate, curvature capture with the
normal angle, algorithms and optimisation under *Advanced*.

**Hex formulation** (shown when the shape is Hex) picks the CalculiX element written to the `.inp`. Quadratic
hexes default to `C3D20R` (reduced integration, no volumetric or shear locking) with `C3D20` (full integration)
as the alternative. Linear hexes default to `C3D8I` (incompatible modes, accurate in bending) with `C3D8` (full
integration, locks in bending) and `C3D8R` (reduced integration, needs fine meshes to avoid hourglassing).
Tets (`C3D4` / `C3D10`) and prism-layer wedges (`C3D6` / `C3D15`) have a single formulation in CalculiX.

**Small-feature size floor** (Sizing, on by default) raises the minimum element size to the small-feature
threshold set under Geometry healing (0.4 % of the diagonal by default), so curvature and proximity refinement
stop at features smaller than that instead of filling tiny fillets, holes and steps with elements. Edges the
geometry itself forces (a 0.15 mm step stays 0.15 mm) and explicit local sizing controls can still go below it.
Turn it off to resolve every feature. The fineness label shows the floored minimum.

**Local controls** (outline → Mesh → `+`, or the quick-action buttons in the inspector when something is
selected):
* **Sizing** on bodies, faces, edges (size or number of divisions) or vertices, with growth rate and
  influence distance.
* **Inflation**: first layer thickness, growth rate, number of layers; *Extruded layers* grow true prism layers
  into the body when the whole body surface is selected (face subsets, interface faces of assemblies and layer
  stacks thicker than 8 % of the body automatically fall back to *Graded refinement*, with a warning).
* **Regions of influence**: sphere or box with its own element size; *place at selection* positions it.
* **Named selections**: faces/edges/vertices/bodies exported as `*NSET` / `*ELSET` / `*SURFACE` so loads and
  supports can be applied by name in the solver. CalculiX takes only letters, digits, `_` and `-` (up to 70
  characters, not starting with a digit): the inspector shows the deck name under a selection or body name, in
  amber when other characters had to change, and the mesh warnings list every such name.
* **Hex sweep** (server): the Body inspector says whether the body can be meshed with swept hexahedra: "Sweepable: one-to-one along Z" (a prism), "stacked along X, 4 cap levels" (a stack of prisms), "revolve about Z", "2 blocks, 1 cut" (a body that is cut into prisms, see below), or "Not sweepable" with the reason and a button that selects the faces in the way. The numbers next to it select the source, target and side faces and the linking edges. The outline shows a short tag per body (`1:1 Z`, `stack X`, `rev Z`, `no sweep`) and the geometry panel the count of sweepable bodies. This is what the geometry allows; the mesh job adds its own verdict per body.
* **Blocks** (server): a body with no single sweep direction, such as an L- or T-bracket with holes in both legs, is cut along its inside corners into blocks that each can be swept. The Body inspector lists the blocks with their sweep direction, the number of cuts (the link selects the inside-corner edges they start from) and the volume kept. **Show blocks** draws the cut faces and the box of every block in the viewport before anything is meshed. A hex job finds the cuts by itself and meshes the blocks as one mesh that shares its nodes across the cuts; the geometry, its faces and your selections stay as they are. **Keep these cuts** records them in the Prep Recipe, so later jobs apply the same cuts, also on a changed part, where the cut is found again from its corner edge; **Release cuts** goes back to the search. Bodies that touch each other and can each be swept are meshed the same way: one mesh with shared nodes on the contact and no tie.
* **Body** inspector: *Include in mesh* suppresses bodies.

Each control shows its scope as chips; *Pick* switches the selection filter, *Add* adds the current viewport
selection, the replace icon swaps it.

## 5. Estimate and generate
The **Cost estimate** card re-estimates automatically after settings change (a fast surface-mesh probe):
elements, nodes, time, credits and dollars, with the formula behind them on hover. **Generate mesh**
(or `Shift+G`) runs the job; the top bar and the Log dock show live phase/progress and a running meter
computed from the published rate; *Cancel* stops it. If the HXT kernel cannot mesh a geometry the job is
retried once with the Delaunay kernel (noted in the warnings).

**Out-of-date meshes and status marks.** A generated mesh is *out of date* when the geometry changed since it
was made (replaced, re-healed or split: the geometry hash differs) or when the mesh settings changed
(global settings, enabled sizing / inflation controls, regions of influence, named selections, virtual
topology, meshed bodies or body names). Display-only edits do not count: control names, selection colours,
thread count and disabled controls. An out-of-date mesh gets a warning triangle in **Generated meshes**
(hover it for the reasons), the mesh inspector lists the reasons with a **Regenerate** button, and the
Generate card says so when the mesh in the viewport is out of date. The outline uses the same marks
elsewhere: a triangle on controls whose entities were lost after a geometry change and on the geometry file
when healing reported warnings, and a red cross when geometry processing or the last mesh job failed
(click it to open the log).

**When meshing fails.** mesh0 reads gmsh's log and puts a diagnostics card above the raw log in the Log
dock: what went wrong in plain words (for example "The surface mesh intersects itself"), the entities gmsh
named (surface, curve or volume tags, the facet of an HXT/Delaunay intersection, or the curve or surface being
meshed when 1D/2D meshing stopped) and a hint. **Locate** selects those entities and frames them (and the
intersection point, when gmsh gives one). **Retry** offers, most likely fix first: another 3D algorithm
(Delaunay, HXT, Frontal), a coarser local size on the failing faces (adds a face sizing control at the global
maximum size), a higher defeature threshold, or geometry healing (turns every healing step on, or raises the
healing tolerance tenfold when it is already on). The last two rebuild the geometry and then mesh again on their own.

**Wrap and mesh.** When the volume mesher refuses the surface (faces that cross or overlap, an STL with holes or
flipped triangles), the card also offers **Wrap and mesh** (server mesher only). It builds a watertight wrap of the
part at the global element size and meshes that with tetrahedra. Nothing wraps unless you press it. A wrapped mesh
keeps a banner in the viewport, "Wrapped geometry", with the volume change against the source and the largest
distance of the wrap from it; the same lines head the exported deck. Sharp edges come out rounded at about the
element size, and a wall thinner than two elements is named in a warning before the wrap runs (use a smaller size).
Local size controls, inflation layers and hex methods are not applied to a wrapped part. Turn the wrap off again in
the Generate card.

## 6. Check quality
After meshing the viewport switches to the mesh (toggle CAD/Mesh in the toolbar). The **Quality** dock shows
histograms for Element Quality (Ansys definition), SICN (gmsh), gamma, aspect ratio, skewness (with the Ansys
excellent→bad bands) and scaled Jacobian / Jacobian ratio, each with its acceptance threshold and pass rate.
Click a card to colour the mesh by that metric; the worst 25 elements can be marked and located. The
**section cut** (`X`) slices through the volume elements along X/Y/Z so interior quality is visible.

**Quality gates** (spec 4.3) sit at the top of the Quality dock's right column with a Pass, Warn or Fail
verdict. A FAIL must be fixed before solving; a WARN needs review. The mesh node in the outline gets a dot
(amber for warn, red for fail), and a failing mesh raises a toast. *Show in viewport* colours each element
green, amber or red by its worst gate. Exported `.inp` decks carry `QUALITY_FAIL` and `QUALITY_WARN` element
sets so the elements can be found in the solver pre-processor. *Isolate flagged* shows only the elements that fail or warn a gate.
Click any histogram bar to show only the elements in that bin (click it again, or *Show all*, to return). Statistics also list degrees of freedom
(3 per node), and each metric card shows its standard deviation and 99.9th percentile tail.

| Gate | FAIL | WARN |
| --- | --- | --- |
| Jacobian (min/max det J or scaled) | ≤ 0 or < 0.025 | < 0.1 |
| Inverted or zero-volume element (SICN ≤ 0) | any | |
| Duplicate nodes (closer than 1e-9 of the model diagonal), free nodes | any | |
| Aspect (edge ratio) | > 30 | > 10 |
| Min angle (dihedral for tets, corner for hex/wedge/shells) | | < 5° tet, < 10° hex |
| Max angle | | > 170° tet, > 160° hex |
| Tet shape factor (Abaqus, 1 − equivolume skewness) | | < 1e-4 |
| Skewness | | > 0.9 |

## 7. Export
Mesh inspector → Export: CalculiX/Abaqus `.inp` (sets + surfaces, ready for `*BOUNDARY`, `*CLOAD`,
`*DSLOAD`), gmsh `.msh`, VTK, UNV, Nastran BDF. Every mesh keeps a settings snapshot and its receipt
(seconds × cores × rate).

## Metric definitions
| Metric | Definition | Good |
| --- | --- | --- |
| Element quality (Ansys) | C · V / √(ΣL²)³ (3D), C · A / ΣL² (2D), Ansys constants | ≥ 0.05 warning limit; > 0.3 typical |
| SICN | gmsh signed inverse condition number | ≥ 0.1; ≤ 0 inverted |
| Gamma | inscribed / circumscribed radius ratio (simplices) | ≥ 0.15 |
| Edge ratio | longest / shortest edge of the element (gmsh maxEdge/minEdge; not the Ansys height-based aspect ratio) | ≤ 10 |
| Skewness | equivolume (tets) / equiarea (tris); Ansys bands 0–0.25 excellent … 0.9–1 bad | ≤ 0.9 |
| Jacobian (min/max det J) | min/max Jacobian determinant of quadratic simplices (inverse of Ansys' ≥ 1 ratio); scaled Jacobian for hex/prism; not shown for linear simplices where it is identically 1 | ≥ 0.1 |

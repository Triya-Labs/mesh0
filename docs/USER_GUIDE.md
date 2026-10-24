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
* **Healing & defeaturing** lets you change ShapeFix options and the small-feature threshold and re-import.
  Multi-body files are fragmented so touching bodies share faces (conformal meshes) unless you turn it off.

## 3. Select things in the viewport
Selection filter in the floating toolbar or keys `1` body · `2` face · `3` edge · `4` vertex. Click to select,
Shift/Ctrl-click to extend, `Esc` to clear, `F` to fit, click empty space to deselect. Hover shows the entity
id top-right. `E` toggles feature edges, `X` toggles the section cut, `Q` toggles quality colouring.

## 4. Set up the mesh
**Global settings**: physics presets (Mechanical / Nonlinear / CFD-grade), element shape (Tet, Hex, Tri, Quad),
order (linear / quadratic), automatic fineness or manual min/max sizes, growth rate, curvature capture with the
normal angle, algorithms and optimisation under *Advanced*.

**Local controls** (outline → Mesh → `+`, or the quick-action buttons in the inspector when something is
selected):
* **Sizing** on bodies, faces, edges (size or number of divisions) or vertices, with growth rate and
  influence distance.
* **Inflation**: first layer thickness, growth rate, number of layers; *Extruded layers* give true prisms on
  whole bodies (tetrahedral layers on face subsets); *Graded refinement* is the robust fallback.
* **Regions of influence**: sphere or box with its own element size; *place at selection* positions it.
* **Named selections**: faces/edges/vertices/bodies exported as `*NSET` / `*ELSET` / `*SURFACE` so loads and
  supports can be applied by name in the solver.
* **Body** inspector: *Include in mesh* suppresses bodies.

Each control shows its scope as chips; *Pick* switches the selection filter, *Add* adds the current viewport
selection, the replace icon swaps it.

## 5. Estimate and generate
The **Cost estimate** card re-estimates automatically after settings change (a fast surface-mesh probe):
elements, nodes, time, credits and dollars, with the formula behind them on hover. **Generate mesh** (or `G`)
runs the job; the top bar and the Log dock show live phase/progress and a running meter; *Cancel* stops it.

## 6. Check quality
After meshing the viewport switches to the mesh (toggle CAD/Mesh in the toolbar). The **Quality** dock shows
histograms for Element Quality (Ansys definition), SICN (gmsh), gamma, aspect ratio, skewness (with the Ansys
excellent→bad bands) and scaled Jacobian / Jacobian ratio, each with its acceptance threshold and pass rate.
Click a card to colour the mesh by that metric; the worst 25 elements can be marked and located. The
**section cut** (`X`) slices through the volume elements along X/Y/Z so interior quality is visible.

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
| Aspect ratio | longest / shortest edge | ≤ 8 (tets), ≤ 20 MAPDL warning |
| Skewness | equivolume (tets) / equiarea (tris); Ansys bands 0–0.25 excellent … 0.9–1 bad | ≤ 0.95 |
| Scaled Jacobian / Jacobian ratio | min scaled Jacobian (linear) or min/max det J (quadratic simplices) | ≥ 0.2 |

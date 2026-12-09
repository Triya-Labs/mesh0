# mesh0 architecture

## Goals

1. **Industry-standard meshing in the browser.** Geometry processing + automatic and manual meshing with the
   vocabulary engineers already know (Ansys Meshing / HyperMesh): sizing, inflation, named selections,
   capture curvature, growth rate, mesh metrics.
2. **Transparent pricing.** The user sees the price of a job before running it, pays for measured compute at
   a published rate, and gets an itemised receipt. No seats, no quotes, no hidden "core hours" conversion.
3. **Solver-ready output.** CalculiX today, Code_Aster later; the mesher must emit the sets and surfaces that
   boundary conditions will be attached to.
4. **A foundation that scales.** Every expensive operation runs in an isolated worker process so that a crash
   or a runaway mesh never takes the API down; the same contract works for a pool of containers later.

## System overview

```
 Browser (apps/web)                         Service (services/mesher)                   Workers (one process per job)
 ┌──────────────────────────┐   REST/SSE    ┌──────────────────────────┐   JSON lines     ┌──────────────────────────┐
 │ Dashboard (projects,     │◄────────────► │ FastAPI                  │◄────────────────►│ geometry_worker.py       │
 │  pricing, ledger)        │               │  routers/projects  ──────┼─ spawn ─────────►│  import → heal → topology│
 │ Workspace                │  M0B binary   │  routers/meshes    ──────┼─ spawn ─────────►│  → tessellation (M0B)    │
 │  outline tree            │◄──────────────┤  routers/events (SSE)    │                  ├──────────────────────────┤
 │  three.js viewport       │               │  jobs.py JobManager      │                  │ mesh_worker.py           │
 │   CAD picking (BVH)      │               │  store.py (JSON + files) │                  │  settings → gmsh options │
 │   mesh skin, section cut │               │  pricing.py              │                  │  + size fields + BL      │
 │  inspector editors       │               └──────────────────────────┘                  │  → quality → exports     │
 │  job log / quality dock  │                                                             │  → viewer buffers (M0B)  │
 └──────────────────────────┘                                                             └──────────────────────────┘
```

### Why gmsh (and one process per job)

gmsh is the most widely used open-source mesher, ships with the OpenCASCADE kernel (STEP/IGES/BREP import,
healing, booleans), Delaunay/Frontal/HXT tetrahedral algorithms (HXT is parallel and fast), quad/hex
recombination and subdivision, boundary-layer extrusion, size fields, second-order elements with curved
optimisation, element quality measures and writers for msh/vtk/unv/bdf/inp. It is the industrial-strength
core behind several commercial CAE clouds. Its Python API is a C-API binding with **global state**: it is not
thread-safe, and an exception raised during `generate()` leaves the internal mesher lock set (observed:
every later `generate()` silently returns "I'm busy"). Therefore every job runs `python -m
mesh0_mesher.worker.<x> <job_dir>` in a fresh process, communicates progress as JSON lines on stdout, and gmsh's
own terminal log lines (`Info : Meshing 3D...`) are relayed and parsed by the service into phase/percent.

### Data contracts

* `mesh0_mesher/models.py` is the single source of truth; `apps/web/src/lib/types.ts` mirrors it.
* **MeshSettings** = global settings + healing + sizing controls + inflation controls + refinement regions +
  named selections + virtual topology + body subset. Entities are referenced as `{dim, tag}` (gmsh tags from
  the deterministic import; re-import with other healing options can renumber them, which the UI warns about).
* **M0B** (`worker/binary.py`, `lib/m0b.ts`): magic + JSON header + 4-byte aligned typed buffers. Used for the
  CAD tessellation (positions, normals, indices, faceId per vertex, edge polylines with edgeId, vertices) and
  the mesh (compact nodes, corner connectivity per element type, per-element quality arrays, element→body,
  skin triangles with geometric face tag / parent element / quad-half flag).

### Geometry pipeline (`geometry_io.py`, `geometry_worker.py`)

1. OCC import with `Geometry.OCCImportLabels`, fix-degenerated/small-edges/small-faces options; **sewing and
   solid creation only when the file has no solids** (IGES, surface STEP) because sewing a multi-body solid
   model merges touching bodies into one shell and drops the solids.
2. `removeAllDuplicates`, then `occ.fragment` of all bodies so touching bodies share faces → conformal
   assembly meshes; stray lower-dimensional entities are removed. **A merge that returns damaged bodies is refused**
   (PR-D7, `geometry_io.merge_damage`): when a merged body is inside out, or the merged bodies together have less
   volume than the largest body of the file alone or more than all of them together, the file is read again and the
   bodies come in as the file has them, not merged. The first warning says so, the overlaps are listed under
   Interfaces, and the report's `kernel.conformal = "refused"` (with `conformal_reason`) makes every later job that
   reads the geometry by that route skip the merge. Measured on a pilot duct whose insulation body contains its
   sheet body and cuts both flanges: OpenCASCADE's fragment gave a body of negative volume, and the mesh job ended
   with "Unknown model region with tag 1".
3. Topology: bodies (name from STEP labels, volume, area, bbox, centroid, faces, edges), faces (surface type,
   area, adjacent bodies/edges), edges (curve type, length), vertices.
4. Small features relative to the bounding-box diagonal (default 0.4 %): short edges, small faces (< thr²),
   sliver faces (area/perimeter² < 0.006), tiny bodies (< thr³), each with a remediation hint.
5. Display tessellation: curvature-adapted 2D mesh (40 elements per 2π, max size diag/30), per-face vertex
   arrays (so `faceId` is a vertex attribute), parametric normals oriented against the triangle winding.
   **Narrow faces first, on one thread** (PR-D7, `geometry_worker.narrow_faces`): a face whose area is under
   2π / (32 · elements per turn) of its perimeter squared (a ring or strip narrower than the chord error of its
   own boundary) is meshed before the parallel pass, which then meshes only the empty faces. On such a face the
   boundary polygon crosses itself, gmsh splits the 1D mesh of its curves again ("intersections in the 1D mesh") and
   the other threads read those curves meanwhile: a pilot duct with 0.4 mm end rings 850 mm across crashed the
   import with signal 11 in 4 of 9 runs. A parallel pass that logs that message anyway is thrown away and done
   again on one thread, and the stage is announced for every CAD model on more than one thread, so a crash there
   relaunches the import once on one thread. A face crossed by an internal edge is drawn with the nodes of the
   curves embedded in it (it was "not tessellated" before).

### Geometry kernel (`geometry_kernel/`, Wave A)

The server is built around three engines with one direction of flow: the **geometry kernel** prepares the geometry,
**gmsh** meshes it, **MMG** repairs the mesh (Wave C). The kernel is OpenCASCADE 8.0.1 through `cadquery-ocp-novtk`
(pinned exactly). `KERNEL_API = 5` (Wave B PR-B1: sweep reports, recipe steps `partition` and `hex_method`; PR-B4: sweep class `blocks`;
Wave D PR-D1: wall reports, mid-surfaces, recipe step `midsurface`; PR-D5: fastener candidates and groups; PR-D3: the map
from a body to its mid-surface; PR-D2, number 5: mid-surfaces by the general method, with thickness fields and bends); only plain
data crosses the package boundary.

| module | what it does | imports OCP |
| --- | --- | --- |
| `__init__.py` | `KERNEL_API`, `ocp_available()`, `gmsh_versions()` | no |
| `_ocp.py` | the only `import OCP` in the service; hides the OCP 8 names; silences OpenCASCADE's stdout messages | yes |
| `shapes.py` | read STEP / IGES / BREP, write BREP, scale, kernel-index order, bounding box, mass properties | yes |
| `signature.py` | body, face and edge signatures (type, size, centroid, mean normal, adjacency hash; body `shape_key` with chirality) | yes |
| `check.py` | per body: `BRepCheck_Analyzer` plus a self-interference check under a time budget | yes |
| `handoff.py` | BREP to gmsh with a kernel-index to gmsh-tag map, verified entity by entity on every hand-off | yes |
| `recipe.py` | Prep Recipe v1 schema and validation (`split`, `defeature`, `merge_faces`, `collapse_edges`, `instancing`; Wave B: `partition`, which the project export writes for recorded cuts into blocks, PR-B4, and `hex_method`, which the project export writes for bodies with a chosen mesh method, PR-B5; Wave C: `repair`, the Mesh-to-Spec contract of the repair stage, schema only in PR-C1) | no |
| `features.py` | recognises removable features on a body: small holes (through and blind), fillets, chamfers, engraved or embossed text; each with its faces, a size and a limit (PR-A4) | yes |
| `defeature.py` | removes feature groups one by one (`BRepAlgoAPI_Defeaturing`, gmsh as the second engine), checks each result, rolls a failed group back, and reports volume / mass / area / centroid change, the engine and the face history (PR-A4) | yes |
| `assembly.py` | STEP assembly through XDE (`STEPCAFControl`): every body with its product name, tree path, colour, face names and face colours; the matching writer for test parts | yes |
| `instancing.py` | repeated bodies: candidates by signature, then a rigid transform per copy that is verified (volume, face and vertex positions) before it is accepted | yes |
| `topology.py` | entity rows of one body (faces, edges, vertices, boxes, inertia) and how they move under a rigid transform | yes |
| `tessellate.py` | display triangles of a body from `BRepMesh`, per face | yes |
| `parallel.py` | forked children for kernel work (`fork_map`, `Background`): OCP holds the GIL, so threads do not help | no |
| `sweep.py` | sweep class of a body (Wave B PR-B1): `one_to_one`, `stacked`, `revolve` or `none` with the reason and the faces in the way; axis, source / target / side faces, linking edges, cap levels | yes |
| `arrangement.py` | plane section of a stacked or revolved body for the swept mesher (Wave B PR-B3): the fuse of its caps on one plane or its meridian section, as vertices, line / circle edges and faces in plane coordinates, with the body entity (or inside / outside) each lies on at every station of the sweep | yes |
| `decompose.py` | MultiZone-lite (Wave B PR-B4): plane cuts at the straight concave edges of a body with no sweep direction, the search for the cuts that leave only sweepable pieces, the partition with shared faces (general fuse), and per block its sweep report, plane section and the place of its faces, edges and vertices on the body | yes |
| `thinwall.py` | walls of a body (Wave D PR-D1): pairs of opposite faces found by inward rays from a fixed lattice on the exact surface, the exact distance of each pair, and the class `sheet`, `mixed` or `solid` with the reason and the faces without a partner | yes |
| `midsurface.py` | mid-surface of a sheet body (Wave D PR-D1): each wall pair moved half the wall inward and overlapped, junction strips and corner patches where walls meet at 90 degrees, one general fuse, sewing, and the checks (one connected shell, every free edge expected, origin faces, mass delta); a body this rule refuses for its junctions goes to `junctions.py`; any other body is refused by the name of the reason and nothing is built | yes |
| `junctions.py` | mid-surface by the general method (Wave D PR-D2): walls at any angle and against curved neighbours, bends, several wall thicknesses, tapers between two planes. Each wall pair gives a face of its own mid-surface a little larger than the wall, cut by the body's rims; one general fuse splits the faces where they cross, and a fragment is kept when it holds points of its wall. Same checks and the same report as `midsurface.py`, plus a thickness field on a tapered face | yes |
| `shell_map.py` | what the shell mesher needs of a mid-surface beside its faces (Wave D PR-D3): the size and centre of every face, edge and vertex in kernel order (the proof that gmsh numbers them alike), the side of each mid face its origin faces lie on and which is the larger, and where the body's other entities went (a rim or hole wall becomes mid edges, an edge the mid edge half a wall away, a vertex the nearest mid vertex) | yes |
| `fasteners.py` | fastener recognition in assemblies (Wave D PR-D5): candidates by product name and by shape (bolt, pin, nut, washer, sleeve), the context test along the shank, groups (bolt or stud, washers, nut or insert, clamped bodies) with axis, shank radius, grip length and the faces the joint bears on; shapes judged once per prototype, context per instance, under a time budget | yes |

* **Lazy import.** OCP costs 0.6 to 1 s and about 230 MB of resident memory per process. Modules that import it are
  imported at the point of use inside a worker; the FastAPI process and a gmsh-path import never load it
  (`test_wa1_kernel.py` checks `sys.modules` in both).
* **Kernel path (opt-in).** `healing.kernel = "ocp"` on a STEP or BREP file: the kernel reads and scales the file,
  writes ASCII BREP, gmsh imports it, and `handoff.to_gmsh` proves that gmsh entity k is kernel entity k (volume /
  area / length and centre within 1e-9) for every body, face, edge and vertex, or stops the import. The rest of
  `load_geometry` (healing, interfaces, groups, fragment) is unchanged. `"auto"` and `"gmsh"` keep gmsh's own importer,
  untouched. The topology report's `kernel` block records the path taken, the versions of both engines, the hand-off
  and the geometry check. STEP files are read through `assembly.py`, so bodies carry their product names and colours
  and faces their names and colours; a face named `NS_<name>` becomes a CAD named selection of faces (gmsh's importer
  reads body names only). IGES stays with gmsh (see `KERNEL_FORMATS` in `geometry_io.py`).
* **Instanced import of large assemblies (PR-A2, `worker/instanced.py`).** In large-assembly mode (auto above 250
  bodies or 10,000 faces, or `large_assembly = "on"`) a STEP file takes the kernel path with instancing unless
  `healing.kernel = "gmsh"`, split operations, share-topology groups, or one of the large-assembly opt-ins
  (small-feature fixes, conformal fragment) rules it out: each of those changes individual bodies in gmsh, so copies
  would stop being copies. `topology.kernel.reason` says which way the file went and why.
  1. `assembly.read_step_assembly` reads the file once. Bodies the file itself places several times are instances
     already; `instancing.find_instances` adds the bodies that are separate solids of the same shape. A copy is
     accepted only when its rigid transform maps every face centre and vertex of the prototype onto the body within
     1e-6 of the model diagonal (and 1e-5 of the body's own size) and the volumes and face areas agree to 1e-6; a
     rejected candidate stays a prototype of its own.
     Mirrored parts are never copies (chirality).
  2. Every prototype is measured once (`topology.body_rows`) and triangulated once (`tessellate`, in a forked child
     beside the measuring); rows and triangles of a copy are the prototype's, moved by its transform. Entity tags are
     gmsh's for one compound of all bodies in file order, written as `prepared.brep` with `prepared.json` /
     `prepared.npz` (what each tag must measure).
  3. `topology.json` and `tess.m0b` are written and the worker sends a `ready` event: **geometry ready**. The job
     manager publishes the files, the project shows the model, and `seconds` of the job is this time.
  4. Follow-on stage, same job: gmsh loads `prepared.brep` and every body and face is compared with the report
     (`instanced.import_prepared`; a mismatch fails the job and withdraws the geometry), the interface checks of the
     gmsh path run unchanged, and the kernel checks each prototype for validity. `topology.interface_status` goes
     from `"checking"` to `"done"` (or `"failed"`: the geometry stays, the interfaces are reported as not checked).
  Mesh and measure jobs load `prepared.brep` with the same verification (`route` / `prepared_dir` in their input)
  instead of reading the STEP file again; the prepared files are rebuilt when missing and refused when they do not
  belong to the source file. The report carries `instancing` (counts, families, largest deviation) and each body
  its `prototype`, `instance` kind and `transform`.
* **Instanced meshing (PR-A3, `worker/instancing.py`).** A mesh job on an instanced import meshes each shape once.
  1. `instancing.plan` groups the bodies by prototype and picks the lowest-tag body of each group as the one gmsh
     meshes. Every other placement is proven again in the loaded gmsh model before it may receive a copy: a rotation
     with determinant +1 (1e-9), the same face-edge and edge-vertex structure by local index, every vertex where the
     motion puts it (1e-8 of the model diagonal). A body that fails is meshed on its own and named with the reason.
  2. Controls are moved onto the meshed body (`map_settings`): a size, an inflation control or a virtual face set on
     any body of a shape acts on all of them. `settings.instancing.unique` ("Make unique") takes a body out; so does a
     region of influence that reaches it. A shape that carries prism layers is meshed body by body, the control
     applied to each. Local size fields are restricted to their own bodies, so the meshed body does not pick up
     grading from neighbours its copies do not have.
  3. The copies are hidden (`Mesh.MeshOnlyVisible`) while gmsh meshes; the part cap, the crossing-body check and the
     estimate look at the meshed bodies and count every placement.
  4. After the mesh is final (second order, straightening, purge) `copy_meshes` writes each mesh onto its copies:
     new nodes at the moved positions, new elements with the same node order, on the copy's own vertices, edges,
     faces and volume. They enter gmsh as one MSH 4.1 file that is merged (adding them through the API costs a
     rebuild of gmsh's node index per call), then nodes and elements are renumbered as after any meshing run.
  From there nothing knows about instances: quality is computed on the copied elements themselves, the deck has an
  element set per body, named selections and surfaces on a copy's faces hold that copy's nodes, and the `.msh`
  master (and vtk / unv / bdf) holds every body. The summary carries `instancing` and each copied body's row its
  `mesh_of`. Touching bodies are not joined: their coincident nodes stay separate, as in every large-assembly mesh.
* **Defeaturing (PR-A4).** `MeshSettings.defeature_steps` holds the steps: a rule (`holes`, `fillets`, `chamfers`,
  `text` up to a size; no size means `small_feature_fraction` x diagonal; listed faces are kept) or an explicit list
  of faces to remove. An enabled step puts a STEP or BREP import on the kernel path. `worker/prepare.py` replays the
  steps right after the kernel reads the file and before the hand-off to gmsh, so healing, interfaces, groups and
  splits all see the simplified shape. Each feature group is removed on its own and kept only if the body is still
  valid, the faces are really gone and the volume change stays under the step's limit (0.5 % by default); otherwise
  that group is rolled back and reported with the reason, and the rest is still applied. Engine order is OpenCASCADE,
  then gmsh's `occ.defeature` in a scratch model; the report names the engine per feature. Nothing is simplified
  without a number: the report (`topology.defeature`) carries volume before / after / percent, mass, area, centroid
  shift and the faces removed, per step and in total. The geometry job stores the result as `defeatured.brep` +
  `defeatured.json`; mesh and measure jobs read that instead of defeaturing again (a job without it replays the steps).
  Steps target faces by signature (fingerprint + adjacency), so a recipe replays on revised CAD: a moved hole is
  found and reported as `remapped`, a missing one as `not_found`. `POST .../geometry/defeature/preview` lists the
  candidates without changing anything (`worker/defeature_worker.py`); `GET .../geometry/recipe` returns the steps
  as a Prep Recipe. IGES and mesh files answer `unsupported`. The names and colours the STEP file gives follow the
  history onto the defeatured bodies and faces (`prepare.relabel`). A file with defeature steps is never instanced
  (`instanced.not_eligible`), and its cache files are `defeatured.*`, separate from the instanced import's
  `prepared.*`.
* **References after defeaturing.** The face history of each removal (modified, removed, kept) goes to
  `remap_settings` first: a selection on a face that a removal reshaped follows the history even when the fingerprint
  no longer matches; a selection on a removed face is reported as `removed` in the mapping dialog, never dropped
  silently. When a step is undone, the previous import's history is traced backwards so the selection returns to the
  original face. Look-alike faces (two sides of a thin wall) are told apart by exact coincidence when a history is in
  play. `match_ref`, the rule shared with the browser engine, is unchanged.
* **Bounded self-interference check.** `BRepAlgoAPI_Check` cannot be interrupted and ran for more than ten minutes on
  the defeatured impeller, so `check.py` runs it in a forked child that streams one line per body and is killed at the
  budget; bodies not reached are counted as not checked, as before.
* **Sweep classes (Wave B PR-B1, `geometry_kernel/sweep.py`, `worker/sweep_report.py`).** Every body of the topology
  report carries `sweep`, and the report a summary. For a direction, every face must be a cap (a plane across it) or
  a wall (its normal is perpendicular to it everywhere: exact for planes, cylinders and extrusions, sampled on
  free-form faces). Two cap levels make a prism (`one_to_one`), more a stack of prisms (`stacked`); a body whose faces
  are all surfaces of revolution about one axis, or planes through it, is a `revolve` unless its section touches the
  axis. Otherwise the class is `none` with a reason code, the best direction tried and the faces in the way. The
  tolerances are angles (1e-6 rad exact, 1e-5 rad sampled) and lengths relative to the body, so the class does not
  depend on units or placement. The verdict is geometric: it is necessary for a swept hex mesh, not sufficient (the
  mesh job adds its own verdict on the source mesh, PR-B2).
  * **What the swept mesher adds (PR-B2, PR-B3).** `worker/hex_sweep.py` analyses the final model of a mesh job the
    same way, decides body by body, and sweeps one-to-one bodies itself; stacked and revolved bodies go to
    `worker/hex_stacked.py`, which sweeps the plane section `arrangement.py` returns (asked for only in mesh jobs)
    through the cap levels or about the axis. `worker/quad_source.py` meshes the source face or the section.
  * **Blocks (PR-B4).** A body of class `none` is handed to `geometry_kernel/decompose.py`, which looks for plane
    cuts at its straight concave edges that leave only sweepable pieces. Found: the body's class is `blocks` and its
    entry carries `partition` (cuts, blocks, interfaces, volume before and after). The model itself is not cut. In a
    mesh job every block also carries its plane section and the place of each of its entities on the body;
    `worker/hex_blocks.py` sweeps the blocks from one shared lattice (`worker/intervals.py`), joins their nodes on
    the cuts and puts the elements on the body's own entities. Touching sweepable bodies of one file are meshed the
    same way, as blocks with the cuts already made.
  * **What is classified.** The model that will be meshed: on the default import the final gmsh model (after healing,
    operations and fragmenting) is written as BREP and read by the kernel; bodies, faces and edges are found again by
    size and centre (1e-6), and the report names them by its own tags. On the instanced import the prototypes are
    analysed once and `sweep.moved` places the result on every copy. Mesh files (STL) and a server without the kernel
    answer "not analysed" with the reason.
  * **Where it runs.** A helper process, forked by the geometry worker before gmsh starts, loads the kernel while the
    file is being imported and analyses the BREP at the end; the worker itself stays free of OCP on the default
    import. A failure or a time-out (30 s) never fails the import: the bodies then say why they were not analysed.
    Cost: none on imports that take longer than the kernel's load; small parts wait for it (about 0.5 s).
* **Fasteners (Wave D PR-D5, `geometry_kernel/fasteners.py`, `worker/fastener_report.py`).** The topology report of an
  assembly carries `fasteners`: candidates with three kinds of evidence kept apart, and the groups that are
  pre-selected for the Connections panel. *Name*: the product name states a class (standard-part names, DIN / ISO
  numbers, size names such as `M3_45mm`). *Shape*, once per prototype: the body is a solid of revolution as far as
  its mass goes (centre of mass on one line of its round faces, equal transverse inertia, so a hexagon head or a
  cross recess passes), and along that line a shank with a wider head (bolt), one radius (pin), or a ring (washer,
  nut, sleeve). *Context*, per instance: from under the head the holes of other bodies around the shank must start at
  the head (within 0.35 shank radii), follow one another without a gap, be narrower than what bears on them, and
  belong to at least two bodies that are not washers; the shank may end in a nut, an insert (a ring seated in its
  host), a hole at thread diameter, or in material with no hole drawn (found with one line cast per body). A headless
  pin is a stud when a nut sits at its end and the same walk passes from under the nut. Shape alone is never enough:
  bearings are rings and shafts are pins, and a ring seated in a bore is a bearing, not a nut. A screw by name or by
  the drive in its head that sits in one body and clamps nothing is a group of its own kind (`seated_screw`,
  `joint: false`): pre-selected to be left out, never a connection. Each joint carries its axis, shank radius, grip
  length and the faces it bears on (a point of the ring must lie on the face, so on a conformal import the footprint
  of the washer alone). The analysis only reports: no mesh, export or measure module reads it. On the default path it
  runs in the helper process that already reads the model for the sweep classes; on the instanced path after
  "geometry ready", beside the interface checks (`status: "checking"` until then). Times are `stage_seconds.fasteners`.
  Benchmark: `tests/agentic/pilot/bench_fasteners.py` against the committed name list `fastener_names.json`.
* **Connections (Wave D PR-D6, `worker/connections.py`).** Nothing is idealised until the user asks:
  `MeshSettings.connections` holds the accepted fasteners (each row a list of bolt bodies, with an optional preload)
  and one choice per interface (tie, contact, none). A mesh job with accepted rows reads the fastener groups of the
  import, leaves the bodies of each accepted group out of the mesh (by name, in the report and in the deck header),
  and writes after the element sets one block of connectors per bolt: reference node A at the centre of the head
  ring and B at the nut ring (or on the wall of a threaded hole), each tied to the nodes of its ring by `*COUPLING`
  + `*KINEMATIC` on dofs 1 to 3; a cut node M on A; one B31 from B to M with `*BEAM SECTION, SECTION=CIRC` of the
  shank and `*PRE-TENSION SECTION, ELEMENT=`; three SPRING2 elements from M to A with the shank's axial and shear
  stiffness in the bolt's own `*ORIENTATION`; two `*EQUATION`s that keep M on B across the axis. The beam is kept
  off the coupling nodes because CalculiX removes a pre-tensioned B31 and writes a linear constraint between its
  nodes, which cannot share a node with the nonlinear constraint of a coupling once a contact pair is in the model
  (matrix found to be singular). The bolt is therefore pin-ended: it carries tension and shear, no bending. Rings on
  a conformal import are the washers' footprint faces; where a ring is not a face of its own (bodies that keep their
  faces), the elements with their centre in the ring are taken and the mesh is refined there. An interface between
  bodies that keep their own faces becomes `*TIE` or `*CONTACT PAIR` with the named `*SURFACE INTERACTION`
  `MESH0_CONTACT` (linear pressure-overclosure, friction when asked); a pair that shares its nodes cannot be a
  contact and the report says so. The fastener material `MESH0_FASTENER_STEEL` and the interaction are placeholders
  the solver setup replaces. No load is written: the deck ends with a commented table of pre-tension nodes and
  preloads (75 % of the proof load of property class 8.8 unless typed), and a note that locking the bolts with
  `*BOUNDARY, FIXED` needs a nonlinear step. The summary's `connections` block repeats all of it (bolts, nodes,
  stiffness, ring areas against the exact ring, bodies left out, what was not applied and why). Settings follow a
  replaced geometry by fingerprint, a moved bolt by the nearest free bolt of its size; the recipe step `connections`
  replays them. The deck validator checks the block (`connections.*` rows); `tests/agentic/oracles/bolt_check.py`
  solves the preload step and a locked step in CalculiX and reads each bolt's force. Benchmark:
  `tests/agentic/pilot/bench_connections.py`.
* **Why BREP and not a pointer.** gmsh links its own OpenCASCADE 7.8.1; passing an 8.0.1 shape through
  `importShapesNativePointer` would hand one library's objects to the other.
* **Signatures.** A face's "normal" is its area-weighted mean outward normal, computed from the boundary loops
  (Stokes), so it does not depend on the surface parametrisation; the mean normals of a closed body sum to zero,
  which the tests use as the invariant. A body's `shape_key` holds only what a rigid motion keeps, plus a chirality
  number that flips under a mirror; equal keys are a candidate for instancing, never a proof.

### Thin walls and mid-surfaces (`geometry_kernel/thinwall.py`, `midsurface.py`, `junctions.py`, Wave D PR-D1 and PR-D2)

Every import says for every body whether it is made of thin walls, and whether it can be meshed as a shell on its
mid-surface. PR-D1 builds the surface and reports it; a mesh job uses it only for the bodies set to "Shell" (next
section), so every other job gives the mesh and the deck it gave before.

* **Wall pairs** (`thinwall.analyse_body`). From a fixed lattice of points on the exact surface of each face (never
  on display triangles) a ray goes into the body along the inward normal. Two faces are a pair when the ray of one
  ends on the other and the normals there are opposite within 20 degrees. The thickness of a plane, cylinder, cone,
  sphere or torus pair is taken from the two surfaces (exact); only other surfaces use the ray lengths, with their
  spread. A pair is a wall when it is thin against its own extent (thickness at most half of twice the overlap area
  over the perimeter of the smaller face). The lattice is fixed and the ray budget is 3,000 per body, so the result
  repeats.
* **Class.** `sheet`: the walls make up the body (at least 75 % of its volume); `mixed`: walls and solid parts;
  `solid`: no wall, with the reason. Faces across the thickness (the cut edges of the sheet) and faces without a
  partner are listed.
* **Mid-surface** (`midsurface.build`). For a sheet body with one wall thickness: both faces of each pair are moved
  half the wall inward (planes by a translation, other surfaces by an offset) and overlapped. Each boundary edge of
  the result is traced back to the body: a convex edge is a free end; where the wall runs into another wall at 90
  degrees the mid face is extended by half the neighbour's wall with a junction strip, and corner patches close
  the corners where two strips meet; a smooth continuation needs nothing. All pieces go through one general fuse
  (`BOPAlgo_Builder`, ordered by face index, fuzzy value 1e-8 of the diagonal, not parallel), are sewn
  (non-manifold, so a rib keeps its T junction) and unified per surface. A strip on a cylinder is built on the
  wall's own cylinder, so that it merges with it.
* **Checks, or nothing.** The result is kept only when it is one connected shell, every free edge is one the
  builder expects (an end of a wall or a hole), every mid face names its origin faces, and area times thickness is
  within 5 % of the body's volume. Otherwise, and for every body this version does not support, the report names
  the reason and no surface is returned: `thick` (wall over 3 % of the diagonal), `thick_for_curvature` (wall over
  a fifth of the radius), `several_thicknesses`, `variable_thickness`, `junction_not_supported` (walls that do not
  meet at 90 degrees: PR-D2), `attached_solid` (a boss on a plate), `not_a_sheet`, `no_wall_pair`, and the failure
  codes of the build itself. There is no partial shell.
* **Honest numbers.** The report carries the thickness per mid face, the free and junction edge counts, the area,
  and the mass delta: area times thickness against the body's volume. A box corner is neutral; a rib foot is
  counted in the rib and in the wall it stands on, so corpus J02 is 2.35 % heavier as a shell.
* **In the product** (`worker/thinwall_report.py`). The analysis rides on the sweep analysis of the import job: the
  same BREP export, the same helper process, the same matching of faces to report tags; on the instanced path the
  prototypes are analysed once. `BodyInfo.thin_wall` holds the class, the walls and pairs in report tags, and
  `shell`: `offered`, the mid-surface's numbers and a digest of its BREP, or the reason. `GeometryTopology.thin_wall`
  holds the counts. The whole analysis has a budget of 10 s per import; bodies past it say "not analysed". Its time
  is in `stats.stage_seconds.thin_wall`, so two imports give the same report.
* **Contained** (`thinwall_report.run_contained`). The kernel work of the walls runs after the sweep classes, in a
  forked child that sends one entry per body as it finishes. A body that ends the child is reported as such
  ("crashed") and a fresh child goes on with the rest (at most three times); a child still inside one body 5 s
  after the budget is stopped and the bodies it did not reach say "budget". A crash or a hang in this analysis
  therefore costs neither the import nor the sweep classes nor the other bodies.
* **Settings and recipe.** `MeshSettings.body_methods` records "shell" or "solid" per body (references follow a
  replaced geometry like every other control). The project's Prep Recipe gets a `midsurface` step per "shell"
  choice: the bodies by signature, the walls built, and an outcome with the numbers above, or the reason per body.
  The mesh job reads the choice (next section).

### Shell meshes and shell decks (`worker/shell_mesh.py`, `geometry_kernel/shell_map.py`, Wave D PR-D3)

A body set to "Shell" is meshed with shell elements on its mid-surface, and the deck carries the wall thickness. No
setting is "Shell" unless the user chose it, so every other deck is the one of before, bit for bit.

* **When a job is a shell job.** Only when every body of the job is set to "Shell" and the kernel builds every
  mid-surface. A body it refuses stays a solid, by the name of the reason; a job with shell and solid bodies, an
  instanced job, a wrapped job and a mesh-file source are meshed as solids and say so in the first warning (shells
  beside solids, with their ties, are PR-D4). There is no partly shelled body and no silently shelled one.
* **Hand-over** (`prepare`). The model in gmsh is written as BREP; a child process reads it with OCP, builds the
  mid-surface of every chosen body and the map of `shell_map.py`, and writes one BREP per body. The mesh worker
  imports them into a model of their own and checks every face, edge and vertex against the kernel's numbering
  (size, and centre within 1e-6 of the diagonal). The worker process itself never imports OCP.
* **What follows the solid.** Named selections and sizing controls keep meaning what they meant: a wall face gives
  its mid face, a rim or a hole wall gives mid edges, an edge gives the mid edge half a wall away, a vertex the
  nearest mid vertex. What has no counterpart is named in a warning; nothing is dropped silently.
* **Quad rules** (`set_rules`). A four-sided face with corners between 40 and 140
  degrees and opposite edges within a factor 2 is mapped (transfinite; the division counts are settled per chain
  of opposite edges so that neighbouring mapped faces agree). Other planar faces get frontal quads (gmsh Algorithm
  8) recombined with Blossom; curved faces get frontal triangles (Algorithm 6) recombined with Blossom, because
  Algorithm 8 left elements several times the asked size on cylinders. gmsh's quasi-structured mesher (Algorithm
  11) runs only when `algorithm_2d` is `quasi_structured_quad`: in a forked child, on one thread with its size
  map off, under a budget of 60 s (`MESH0_SHELL_ALG11_BUDGET_S`), never in a deterministic job; when it does not finish or fails, the
  default rules mesh the shell and the first warning says why.
* **Normals** (`orient`). Elements are turned so that the normal is continuous across every edge shared by exactly
  two faces, and points to the larger of the two sides of the wall (the outside of an enclosure). A junction of
  three walls ends a patch. The quadratic nodes lie on the mid-surface (gmsh's own second-order step on the mid
  faces).
* **Deck** (`deck`, `inp_writer`). Quadrilaterals are `S8R` (quadratic) or `S4` (linear) by default; `S4R` and
  `S8` by `GlobalMeshSettings.shell_formulation` (`reduced`, `full`); the triangles the quad mesher leaves are
  `S6` / `S3`. One `*SHELL SECTION, ELSET=SHELL_<body>_T<k>, MATERIAL=MESH0_SHELL_MATERIAL` per body and wall
  thickness. The mesh deck defines no material: the solver setup defines one under that name (CalculiX reads
  materials before sections wherever they stand). A wall whose thickness varies by more than 1 % gets
  `SHELL_<body>_N<k>` with `NODAL THICKNESS` and a `*NODAL THICKNESS` block. PR-D1 builds no such wall, so the
  path is proven by a planted taper. A mid face of the kernel's report states a taper as
  `thickness_field` (`kind: linear`, the value at a `point`, the `gradient`, `min` and `max`: the form of the
  general junctions of PR-D2), or as `thickness_samples: [[x, y, z, t], ...]`, read as a linear field by least
  squares and by the nearest sample when the samples are not linear.
* **Named selections.** A wall face gives a node set, an element set and a surface on the side of the shell that
  face is on (`S1` negative, `S2` positive side of the normal), so a pressure on the outside of the solid lands on
  the outside of the shell. A rim or a hole wall gives a node set and a surface of shell edges (`S3` to `S6`).
  The header states the idealisation: bodies, walls, mass of the shell against the solid.
* **Report.** `MeshSummary.shell`: `bodies` (tag, name, thickness, sections with their element set, elements,
  quad fraction, area, solid volume, shell volume, mass delta, free and junction edges), `elements`, `quads`,
  `triangles`, `quad_fraction`, `rules` (method, mapped and curved faces, the Algorithm 11 outcome), `normals`
  (patches, faces reversed, conflicts), `face_rules`, `material`, `formulation`, `selections`,
  `nodal_thickness_nodes`. Degrees of
  freedom are 6 per node. The viewer gets the thickness per skin element (`elemThickness`) and draws both sides
  of every wall as a translucent slab (`lib/shellSlab.ts`, `viewport/ShellThickness.tsx`).
* **Checks** (`tests/agentic/oracles`). `inp_validate` checks a shell deck for: every shell element in exactly one
  section, the section's set and material, positive thickness, no inverted element, consistent normals across
  manifold edges, thickness against the radius of curvature, body sets covering the shells, and on request the
  area against the manifest and the share of quadrilaterals. `ccx_check` solves shell decks (material per
  section, 6 degrees of freedom at a fixed selection, edge and face loads) and reads deflection at named probes
  and stress at gauge points through a least-squares fit over the nearest nodes, for a shell against a solid
  reference that is first proven converged (decision D1 of the Wave D plan).
* **What a mid-surface shell is not.** A shell on the mid-surface ignores the size of the joints: every span is
  measured between mid-surfaces and every corner is a hinge line of no width. On parts that carry their load in
  bending across folded walls the shell is softer than the solid by an amount that grows with wall thickness over
  span. Measured on an open box held by its rim with the load on the floor: +5.5 % deflection at span / wall 52,
  +2.3 % at 106; J01 and J02 are in that range (+2.5 to +4.3 % at the probes). A strip in bending matches beam
  theory to 0.004 % and the tube J03 is within 1 % of its solid, so the elements, sections and loads are right;
  the difference is the idealisation. `bench_wave_d.py shell` measures it; the gate reading is PR-D8's.

**General junctions (`junctions.py`, PR-D2).** `midsurface.build` tries the rule above first, so a body it takes
(J01, J02, J03) comes out byte for byte as before. A body it refuses for its junctions, its thicknesses or a taper
goes to the general method, which answers in the same form (`method: "general"` in the report; `"square"` for the
rule above).

* **A mid-surface per wall.** The surface of one side moved half the wall into the body: a plane, cylinder, cone,
  sphere or torus where the side is one, an offset surface otherwise (of the side whose own surface reaches further
  past the face). A tapered pair of planes gets the plane that halves their angle, and a linear thickness field
  measured along that plane's normal, which is how a shell element carries thickness.
* **Pieces.** The piece of a wall is a face of that surface a little larger than the wall, and at every junction
  line as much larger as it takes to reach the neighbour's mid-surface. It is cut by the faces of the body next to
  the wall that are not sides of a wall (rims, holes; on a free-form wall by the whole surface of the rim), at bend
  lines and at a step in thickness on one mid-surface (the edge swept through the wall), and at the tip of a junction
  line that ends on a rim (square to the line where the neighbour runs on, as at the end of a rib; along the rim
  where both walls end there).
* **One fuse, then a test per fragment.** `BOPAlgo_Builder` splits all pieces where they cross (pair order, not
  parallel). A fragment is kept when points of a fixed low-discrepancy sequence in it have both sides of the pair
  straight across at half the wall, on the side faces themselves; what lies past a neighbour's mid-surface has none
  and is dropped. Sewing and unifying follow as above; faces of one surface with two thicknesses stay apart.
* **Checks, or nothing.** One connected shell; every free edge on a face of the body that is not the side of a wall
  or on a tip cut; no face with two thicknesses; area times thickness within 5 % of the volume. New named refusals:
  `thickness_step` (a step with one side flush: the two mid-surfaces run side by side and do not meet). A refusal
  keeps the code of the first rule as `first`.
* **Free-form walls.** OpenCASCADE finds the line where two offset surfaces cross at one fuzzy value and misses it
  at another, so a body with a free-form wall is tried at 1e-6, 1e-8 and 1e-7 of the diagonal until it stitches.
  Such a body takes 4 to 6 s (the pilot's square-to-round transitions), a body of planes and cylinders 0.02 to 0.5 s.
* **Thin against its own curve.** A curved wall thicker than a fifth of its mid radius is refused by name
  (`thick_for_curvature`), as before, with one exception: a bend between two walls. `thinwall.py` now pairs the two
  coaxial cylinders of a bend although they are narrower than the wall is thick (pair `bend: true`), when each runs
  on into a side of a wall of the same thickness. The general method takes a bend up to a wall of 1.6 times the mid
  radius (inner radius an eighth of the wall): CalculiX S8R shells on the mid-surface of an L strip stay within 0.6 %
  of converged C3D20R solids in deflection over that whole range. The face of a bend tighter than a fifth says so
  (`bend: {radius, thickness_over_radius}`), because stress inside such a bend is not a shell result.
* **Budget.** The general method has an allowance of its own, 15 s per import (`GENERAL_BUDGET_S`), so that it never
  costs another body its wall class; the helper's parent follows the two clocks. A body it does not reach keeps its
  class and its walls and says that the time budget ran out (`first`: what the rule above said); a hang is stopped
  when the allowance is used up and a crash is contained, each at the cost of that one body's shell.
* **Report.** `thickness` is null for a body with several thicknesses or a taper; `thickness_table` has one row per
  thickness (`tapered: true` on the row of a taper, by its mean); a tapered face carries `thickness_field`
  (`kind: "linear"`, a point, the value there, the gradient, min, max and the value at every vertex;
  `midsurface.thickness_at(face_row, point)` evaluates it for a node). The faces of one row carry the row's number
  exactly, so the shell job (PR-D3) writes one section per wall thickness; a tapered face gets its nodes on a
  `*NODAL THICKNESS` card from the field (J04: 747 nodes within 2e-9 of the closed form; as a cantilever held at
  either end within 0.1 % of the beam integral of its outline, `bench_wave_d.py shell --only J04`).

### Repair engine (`repair/`, Wave C)

The third engine works on the finished mesh: plain arrays in, plain arrays and a report out. `REPAIR_API = 2`
(PR-C2): the loop changes the mesh. PR-C1 brought the package, the contract, the report and a stage that only
measured; PR-C3 the curve guard, which works at the end of the quadratic step (below); PR-C2 the operators on the
linear mesh (surgery on short boundary edges, MMG inside the body, one re-mesh with a finer local size) and the
write-back into the gmsh model.

| module | what it does | imports |
| --- | --- | --- |
| `spec.py` | `RepairSpec`, the Mesh-to-Spec contract: target minimum SICN (default the gate's fail line 0.01), optional maximum edge ratio, element cap, how far a boundary node may move (a fifth of the local element size and 0.5 % of the body diagonal by default) and the largest volume change. A target below the gate's fail line is refused: stricter than the gate, never looser | pydantic |
| `metrics.py` | the product's tetrahedron metrics on arrays: SICN (equal to gmsh's `minSICN` within 1e-12 on every element of A03 and G03), volume, edge lengths, edge ratio | numpy |
| `patch.py` | `TetMesh` (corner skeleton with the CAD face of every boundary triangle and the CAD curve of every curve edge), `Patch` (failing elements and 2 rings, one per body and connected group; the skin split into interface triangles, which are required, and CAD triangles with their face tag; triangles on locked faces required too), `put_back`, and `causes` | numpy |
| `mmg.py` | MMG3D on a patch in a **child process** under a time budget: the only module that imports `mmgpy` (and through it scipy), and only inside the child. An overrun kills the child; an overrun, a crash, an MMG error or a moved required node all return "no change" with the reason | numpy; mmgpy in the child |
| `collapse.py` | surgery on a patch, the operators for elements the surface mesh itself makes: `collapse` (a short edge between two boundary nodes becomes one node; a CAD vertex node is kept before a curve node, a curve node before a face node), `snap` (a boundary node lying on the opposite edge of a skin triangle splits that edge: two CAD edges on top of each other), `peel` (a flat element with two or three faces on one CAD face is removed, the diagonal swapped). A step is kept only if nothing it writes is inverted, the allowed move holds and fewer of the elements it touches are targets. Interface nodes and triangles of locked faces are never removed. The whole patch is checked at the end (inner faces used twice, skin closed and classified) | numpy |
| `loop.py` | the loop: patches of the targets, surgery first, then MMG (surface frozen) only on patches that still hold a target with at most two boundary nodes. A patch result is kept only with fewer targets, inside the volume limit and the element caps, and with no more elements than before that the gate fails or warns about (never worse). Budgets: 20 s per MMG patch, 60 s per job | numpy |
| `report.py` | the report format of `summary["repair"]`: status, contract, counts before and after by cause, one row per operator, largest node move, volume before and after, elements that fail only when curved, patch sizes, per body | none |

* **Where it sits.** `worker/repair_stage.py` reads the gmsh model into a `TetMesh` between the linear mesh and
  `high_order.make_quadratic`, runs the loop and writes the difference back: elements that went are removed from
  their entity, new ones are added to it (every boundary triangle on its CAD face, every curve edge on its CAD
  curve), untouched nodes and elements keep their tags. A mesh without a failing element is not written at all:
  its deck, `.msh` and viewer buffer are bit for bit those of a job with `repair: "off"`
  (`test_wc1_repair_foundation.py` test 7, `test_wc2_sliver_repair.py` test 6). The stage runs before instance
  copies and swept hexahedra are made, so a prototype is repaired once and every copy carries the repair.
* **Settings.** `GlobalMeshSettings.repair` is `"auto"` (default) or `"off"`, `repair_contract` is the `RepairSpec`
  ("Mesh to spec" in the global settings panel: target minimum SICN, maximum edge ratio, element cap over the whole
  mesh, allowed deviation, and `local_remesh`, on by default). The Prep Recipe step `repair` carries the same two;
  the project's recipe export writes it with its outcome (`recipe.repair_outcome`: repaired = applied, improved =
  partly applied, unchanged = failed, nothing to repair = skipped).
* **Never worse (PR-C2).** `metrics.tet_flagged` counts the elements the gate fails (SICN at or below 0.01) or warns
  about (edge ratio above 10, skewness above 0.9, a dihedral angle under 5 or over 170 degrees) with the gate's own
  constants on arrays. A patch replacement (surgery, MMG) with more of them than the patch had is refused ("more
  elements with a quality warning than before"). Read on the job's gates: failed and failed + warned are at most
  those of `repair: "off"`. A rescued element usually becomes a warned one, so "warned" alone can rise. The re-mesh
  below follows the same rule with **one stated exception** (`repair_stage.keep_remesh`): it may bring more flagged
  elements when it takes the mesh from elements that the gate fails to none, because FAIL is the verdict that stops
  the user; the report's message then says how many more elements carry a warning. Measured on the pilot suite's
  blower, whose 41 remaining elements stand on faces shared by its three bodies: 45 failing to 0, 200 warned to 529,
  verdict FAIL to WARN. Since Wave D (decision D4, PR-D7) the row is graded as it is worded there, by
  `repair/report.never_worse` on the gate counts of a deterministic pair: the failing count never higher, failing
  plus warned never higher except where the finer re-mesh was kept and takes the mesh from FAIL to not FAIL, the
  verdict never worse. The Wave C plan's first wording (failing not higher and warned not higher) is a reported
  column, `as_first_worded`. On the 34 corpus parts that mesh both ways: 34 never worse (C02 by the exception),
  33 as first worded.
* **Last operator, one re-mesh (PR-C2).** When targets are left, the worker meshes the model once more with a
  finer size in a ball around each of them, on top of the job's own size fields (`mesh_worker._local_size_remesh`),
  runs the loop on the new mesh and keeps it under the rule above and the caps; otherwise the model is put back
  exactly as it was (same node and element tags; a test compares the deck with that of a job that never tried).
* **What the loop cannot change.** A triangle on a face between two bodies, on a tied face or on the boundary of an
  instanced prototype is locked bit for bit, so an element whose short edge lies on such a face is out of reach of
  surgery; only the re-mesh can reach it, and the report lists what is left with its cause (`left`, status
  `improved` or `unchanged`).
* **What a collapse does to the CAD mapping.** A CAD face or curve that lost every element is reported like a face
  removed by defeaturing (`absorbed`: faces, curves, the named selections that pointed at them) with a warning. A
  mesh edge that lies on two CAD curves after a collapse is written on one of them before `setOrder(2)` and on the
  other afterwards (`repair_stage.finish`). The report's `regions` (centre, radius, box per patch that changed) is
  what the viewer highlights.
* **Causes** of a failing straight-sided tetrahedron, in the order tested: `short_boundary_edge` (an edge under 0.15
  of the element's longest, both ends on the boundary, all four nodes on the boundary), `short_boundary_edge_apex_inside`
  (the same with a node inside the body), `boundary_feature` (four boundary nodes across three or more CAD faces, no
  short edge: features under the element size), `interior` (at most two boundary nodes), `other`. After the quadratic
  step the stage counts `curved_only`: quadratic tetrahedra at or below the target whose straight-sided SICN is above it.
  G03 as imported: 108 failing in a deterministic run (106 to 107 in normal runs), 77 + 31 on short boundary edges;
  with the loop 0 are left (39 collapses, 7 snaps, 3 peels, largest node move 0.004 mm, verdict PASS). A sixth cause
  from PR-C2, `overlapping_boundary_edges`, is the one `snap` answers.
* **Curve guard (PR-C3), the operator of the cause `curved_only`.** It cannot run in the stage (the mesh is linear
  there): `high_order.curve_guard` runs at the end of `make_quadratic`, after the Jacobian check, when the job's
  repair is `"auto"`. It reads tet10 elements of volume entities only (swept hexahedra are written later, a mesh
  with inflation layers has no quadratic step). An element whose `minSICN` is at or below `contract.min_sicn` while
  its corner tetrahedron is above it gets its six mid-side nodes on the edge midpoints; the elements around a moved
  node are measured again, the Jacobian check runs on the result, and the two take turns until nothing moves. An
  element that fails with straight sides too is left to the verdict; one whose straightening would move a boundary
  mid-side node farther than `contract.allowed_move(edge length, body diagonal)` keeps its curved edges and is
  counted (`over_allowed_move`, `left`). The result is `summary.high_order.curve_guard` (complete count, the worst 100
  elements with both SICN values, node moves, the volume of the curved tetrahedra before and after), a warning, two
  comment lines at the head of the deck, and one operator row in `summary.repair` (`repair_stage.add_curve_guard`:
  name `curve_guard`, `changed` true when an element was straightened). A part with no such element gives the deck
  of `repair: "off"` bit for bit. ODRI foot structure: 24 failing elements to 0 (largest move 0.002 mm).
* **Mid-side nodes of repaired edges (PR-C3).** An operator that writes elements into the model calls
  `repair_stage.note_repaired_nodes(tags)` with the corner nodes of what it wrote. `make_quadratic` reads their
  coordinates before `setOrder(2)` (gmsh gives the corner nodes of a hand-edited mesh new tags when it raises the
  order; the coordinates stay bit for bit) and `high_order.recurve_repaired` then checks the mid-side node of every
  boundary edge between two such nodes against the curve of its line element, else the face of its triangle, and
  moves it to the closest point of that entity when gmsh left it off. The Jacobian check and the curve guard run
  afterwards, so these nodes pass both. Measured on a simulated collapse across a 0.05 strip: gmsh placed all of
  them itself, and `setOrder(2)` refuses the mesh ("Mesh edges from different curves share nodes") as long as two
  line elements on different curves share both nodes: the write-back must drop one of them.
* **Interfaces are locked.** A CAD face between two volumes (shared topology) is in `TetMesh.locked_faces`; PR-C2 adds
  tied faces and the boundaries of instance prototypes. Their triangles are required in every patch.
* **Cost.** The stage takes 1 ms on A06 (2,086 tetrahedra), 6 ms on C04, 20 ms on G03 with its 3 patches and
  0.13 s on the impeller as imported (43,000 tetrahedra, 114 failing, all on short boundary edges). MMG on
  one G03 patch (424 to 806 tetrahedra) takes about 1 s including the start of the child. mmgpy 0.18.0 (MIT bindings,
  MMG 5.8.0 inside, LGPL) adds 6 lock entries, the largest being scipy.
* **Process rules.** The FastAPI process imports none of mmgpy, scipy, OCP (checked on `sys.modules` after a whole
  import and mesh job through the service). gmsh, OCP and mmgpy load side by side in one worker process. The wrap
  (below) uses scipy inside the mesh worker, imported inside the functions that need it.

### Watertight wrap (`repair/wrap.py`, `worker/wrap_stage.py`, Wave C PR-C4)

"Wrap and mesh" is the fallback for a part whose surface cannot bound a volume mesh: an STL with holes, flipped or
doubled triangles, a B-Rep whose faces cross or overlap. It runs **only when the job asks** (`global_settings.wrap`,
default false; the recipe step `wrap`), and the mesh it gives says so in a banner that cannot be dismissed. The mesh
follows a wrap of the source, not the source: sharp edges are rounded at about the element size.

| module | what it does | imports |
| --- | --- | --- |
| `repair/wrap.py` | the engine on plain arrays (`WRAP_API = 1`): weld and `orient` the triangle soup (doubled triangles dropped, patches made consistent across manifold edges, inside-out shells turned unless the others enclose them: a cavity), generalised winding number with a tree (`WindingTree`, equal to the exact sum within 1e-6), signed distance to the triangles, a Kuhn background grid, the level set handed to MMG, the skin snapped back onto the source, labels of the skin by nearest source face, thin walls (`thin_walls`), distances and volume of what is delivered | numpy; scipy inside functions (k-d tree, connected components) |
| `repair/mmg.py` | `levelset(...)`: MMG3D's level-set discretisation in the **child process** under a time budget (`WRAP_BUDGET_S`, the stage gives 300 s, `MESH0_WRAP_BUDGET_S`); overrun, crash or MMG error fail the job in plain words | as before |
| `worker/wrap_stage.py` | the stage of the mesh job: the source triangles (the surface mesh gmsh can make of the CAD faces at a tessellation size tied to the job's size, or the triangles of a mesh file), the wrap, the wrapped body written into the gmsh model as discrete entities named after the source faces, the report, the banner | gmsh |

* **Where it sits.** `mesh_worker._run` calls `wrap_stage.run` after the model is loaded and before any meshing. The
  CAD bodies are hidden, the wrapped body takes their place, and the rest of the job (repair stage, quadratic step,
  quality gates, named selections, deck, viewer buffers) reads it like a meshed body. `algorithm_3d_used` is
  `mmg_levelset`. Bodies that touch are wrapped as one body (faces between two wrapped bodies are left out of the
  source).
* **Sizes.** The wrap takes the job's global size (the background cell is the size, MMG's `hmax` the size, `hmin`
  the job's minimum). Local size controls, inflation layers and hex methods are not applied to a wrapped body and
  the job says which (`wrap.not_applied`). Level-set values closer to a grid node than a fifth of the cell are moved
  to that distance, so that MMG's cut leaves no edge a hundredth of an element long (bishop: min SICN 0.007 to 0.17).
* **Quadratic meshes.** After `setOrder(2)` the mid-side nodes of the skin are put on the source where it is nearer
  than 0.15 of the edge (a wrapped sphere with straight edges would lose 0.4 % of its volume); a tetrahedron that the
  move takes under SICN 0.05 gets its nodes back (`wrap.midside.restored_by_guard`).
* **What is stated.** `summary["wrap"]`: volume of the delivered mesh, the reference (volume of the CAD bodies, or
  of the source triangles after `orient`, with `reference_exact` false when they do not close), `volume_delta_percent`
  (null when the source has no volume), largest and mean distance of the skin from the source, faces of the source
  that no skin triangle is nearest to (`faces.not_on_wrap`), thin walls, seconds, and the banner text, which is also
  the first warning of the summary and five comment lines at the head of the deck. The recipe step `wrap` carries
  the same numbers. Before the wrap runs, walls thinner than two elements are named by face (`thin_walls`): a wall
  thinner than the element size does not survive a wrap, and a wrap that comes out empty fails the job with the
  size that would do.
* **Refused, not written (PR-D7).** A wrap that keeps under 90 % of the source's volume, or has over 110 % of it, is
  not written: the job fails with the two volumes, the reason (walls thinner than two elements with their faces,
  bodies wrapped as one, features under the element size) and a size to try (`wrap_stage.MIN_KEPT_VOLUME`,
  `MAX_KEPT_VOLUME`, `refusal_message`). Judged where the source's volume is known: CAD bodies, or triangles that
  close. Where the winding numbers on the wrap's grid show that the source covers space more than once or inside
  out (`wrap.source.cover`: bodies that overlap, faces that cross), its volume is called approximate
  (`reference_exact` false, `reference_note`) and the wrap is refused only on what still holds: under 90 % of the
  volume divided by the most covers of one point, over 110 % only when nothing is inside out.
* **A finer size is proposed (PR-D7).** Outside 1 % of a known volume, `wrap.proposal` gives the element size to
  wrap with next: from the volume delta (the size times the square root of 0.5 % over the delta) and, where thin
  walls were found, two elements across the thinnest; the finer of the two that stays under the part's cap, with
  the element count it means. It is the second warning of the summary and a line on the page with a button that takes
  the size for the next mesh. `wrap.distance.max_in_element_sizes` gives the largest distance in element sizes, also in the banner.
* **Contained (PR-D7).** The wrap is a stage of the containment ladder (`announce("wrap", "deterministic")`): a
  crash in it relaunches the job once on one thread, and a second crash fails the job with the stage's name. The
  source tessellation meshes only the faces of the source, the narrow ones first on one thread (see the display
  tessellation below `geometry_worker.narrow_faces`).
* **The offer.** `jobs.wrap_offer` adds `diagnostics.wrap` to a **failed** mesh job when the volume mesher refused
  the surface (crossing or overlapping faces, boundary recovery, open volume) or a mesh file encloses no volume. The
  failure card shows it as a button; pressing it sets the flag and meshes again. No job sets the flag itself.
* **Cost** (4 vCPU, default size): D05 leaky sphere 10 s (44,000 tetrahedra), F01 5 s, I02 8 s, I03 15 s, the pilot's
  chess bishop 15 s. The tessellation of the source is the part that grows with the CAD (bishop: 57,000 triangles).

### Crash containment (`jobs.py`, `worker/crash_guard.py`, Wave C PR-C7)

gmsh's meshers can end the worker process with a signal (a segmentation fault in the surface mesher under several
threads, in boundary recovery, in the Netgen optimiser). A signal never ends a mesh job without a further attempt:

* **Announced stages and the ladder.** The worker announces every stage that calls into the meshers (`mesh_2d`,
  `mesh_3d`, `inflation`, `repair_remesh`, `high_order`) with the fallback of the next attempt. When the worker dies inside an
  announced stage the job manager launches it again with that fallback added to `stage_fallbacks`. The ladder for
  the two meshing stages: `deterministic` (one thread, Delaunay), then for a large assembly `isolate`, for any
  other model `other_surface_algorithm` (MeshAdapt, after a crash in the surface mesh) or `no_optimisation` (after
  a crash in the volume mesh). `inflation` has `without_layers`; `high_order` keeps PR-P2's `straighten` and
  `straight`; `repair_remesh` (the repair loop's re-mesh with a finer local size, a second meshing pass inside the
  job) has `without_local_remesh`: the job as asked, the loop without that operator; `wrap` (the watertight wrap,
  PR-D7) has `deterministic`. No fallback is used twice and a job has at most `MAX_RELAUNCHES` (3) further launches, so a worker that
  always crashes ends the job after the announced attempts with a message that names the stage and the retries.
* **Forks (`crash_guard.in_child`).** A call that may crash runs in a fork of the worker: the child has the whole
  gmsh model copy on write, answers through a pickle file and leaves with `os._exit`; the parent reads the answer,
  the signal or the overrun of the budget. Used for the isolated meshing and for the repair pass on flat tetrahedra.
* **Isolated meshing (`crash_guard.mesh_isolated`, fallback `isolate`).** The bodies of a large assembly that carry
  a mesh are grouped by shared vertices and meshed in forks of 16 groups; a fork that crashes, overruns or raises
  is split in two until the body that fails is alone. The meshes come back as arrays and enter the model in one
  MSH 4.1 merge. On G01 the deck is the deck of the normal deterministic run, byte for byte.
* **A body the engine fails on.** It is removed from the model with the copies of its shape and named in
  `summary.containment.unmeshed` (`tag`, `name`, `reason`, `bodies`), with a warning; every other body is delivered.
  The gate row `unmeshed_bodies` (level fail, unit bodies) makes the verdict FAIL whatever the elements say.
* **The repair pass on flat tetrahedra (`high_order.guard_zero_volume`).** It runs on the bodies that hold flat
  tetrahedra only (every other volume is marked transfinite for the call, which both gmsh optimisers skip), first
  in a fork under 120 s. If the fork survives, the worker repeats the pass on the model; if it dies the body keeps
  its mesh. Flat tetrahedra that remain end a single part's job as before (`ZeroVolumeError`). In a large assembly
  the body gets a second try (`crash_guard.remesh_alone`): a fork throws its mesh away, meshes its curves, faces
  and volume again with nothing else in the mesher's view, on one thread, and runs the repair pass if the new mesh
  has flat tetrahedra too; a clean mesh replaces the first one in the model (`containment.remeshed`), otherwise the
  body is left out by name. This was the krc_actuator crash of the Wave B gate run (B6-4): Netgen on 4 flat
  tetrahedra of one chip body, in the one step no stage announced.
* **Forks after a parallel mesh.** The threads of an OpenMP team do not exist in a fork, so a fork that meshes sets
  the mesher to one thread first (`crash_guard._one_thread`; a parallel region in a fork never returns otherwise).
  After meshes exist in the model, gmsh's `generate(2)` meshes no curve and `generate(1)` empties every face and
  volume, hidden ones too: the fork of the second try calls 1, 2, 3 in turn and only its own body's mesh comes back.
* **What the summary says.** `summary.containment` (absent when the first attempt made the whole mesh):
  `attempts`, `fallbacks`, `path` (the fallback that produced the mesh, `isolated`, or `as_asked`), `isolated`
  (forks, crashes, seconds), `remeshed`, `unmeshed`, `unmeshed_bodies`. `summary.retries` and the warnings name each crash.
  The page shows a tile ("2nd attempt", or "N bodies without a mesh" with the names) on server meshes.

* **The job's time limit (Wave D decision D5 b, PR-D7).** The watchdog kills a job at its limit, relaunches
  included: `jobs.job_time_limit`. 30 minutes (`settings.job_timeout_s`) for a part and for every job that is not
  instanced; an instanced job gets 4 s more per distinct body (`topology.instancing.prototypes`), at most 2 hours.
  krc_actuator (313 distinct bodies, 17 to 24 minutes per attempt) gets 50.9 minutes. `MESH0_JOB_TIMEOUT_S`, when
  set, is the limit of every job, as before (docker-compose no longer sets it).

### Mesh pipeline (`sizing.py`, `mesh_worker.py`)

| UI control | gmsh mechanism |
| --- | --- |
| Fineness / manual sizes | `Mesh.MeshSizeMin/Max`; auto: max = diag·exp(lerp(ln 0.08, ln 0.012, fineness)), min = max/10 |
| Growth rate | `Mesh.SmoothRatio` + Threshold-field blend distance `(H−h)/(g−1)` |
| Capture curvature, normal angle θ | `Mesh.MeshSizeFromCurvature = 360/θ`, `MinimumElementsPerTwoPi` |
| Element shape | tets (Algorithm3D HXT/Delaunay/Frontal); hex = `SubdivisionAlgorithm 2` on Delaunay tets; quads = `RecombineAll` + Blossom |
| Element order | Server: linear mesh, then `setOrder(2)` with `SecondOrderIncomplete` (serendipity) and curved mid-side nodes; the elements whose curved shape is invalid (minSJ < 0.1 or a mid-side node off its edge by > 0.5 x edge) are straightened (`worker/high_order.py`). gmsh's `HighOrder` optimiser only when chosen, bounded (5 passes, 120 s budget, crash guard) and followed by the same straightening (PR-P2). With `repair: "auto"` a volume mesh then passes the curve guard (PR-C3): a tetrahedron whose curved SICN is at or below the repair contract's target while its straight-sided SICN is above it gets straight edges, so no element is curved below the fail line |
| Body / face / edge / vertex sizing | `Constant` (bodies) + `Distance`→`Threshold` fields, `setTransfiniteCurve` for edge divisions, `setSize` for vertices; all combined with a `Min` field |
| Region of influence | `Ball` / `Box` field with transition thickness |
| Inflation (prism layers) | surface mesh → `geo.extrudeBoundaryLayer` with **negative surface tags** (inward along the normal; positive tags would grow the layers outside the part) on the whole body surface → rebuild the core from the layer tops → volume mesh. Face subsets, interface faces of assemblies and stacks thicker than 8 % of the body fall back to graded refinement; quadratic meshes with layers keep straight mid-side nodes |
| Inflation (graded) | Threshold field with first-layer size over the total layer thickness |
| Virtual topology | `mesh.setCompound` |
| Named selections / bodies | physical groups → `*NSET`/`*ELSET`/`*SURFACE` |

Only the `.inp` and a binary `.msh` master are written by the job; `.vtk`/`.unv`/`.bdf` are derived on first
download by a small export worker and cached (the five ASCII writers were 40 % of a large job's wall time).

After generation the worker computes per-element quality (gmsh `getElementQualities`: minSICN, gamma,
minEdge/maxEdge → aspect ratio, volume & circumradius → equivolume skewness for simplices, minSJ or
minDetJac/maxDetJac → Jacobian), histograms with acceptance thresholds, the 25 worst elements with centroids,
the boundary skin (faces of volume elements appearing once; hashed sorted node ids) with parent element and
CalculiX local face id, maps skin triangles to geometric faces, writes the `.inp` and the gmsh formats, and
packs the viewer buffers.

The estimate mode runs only the 1D/2D mesh with the same size field and extrapolates
`N_tet ≈ 1.4 · V · (T/A)^1.5` (calibrated on the samples), with factors for second order and hex subdivision;
`pricing.predict_seconds` turns that into a duration from measured gmsh throughput.

**Robustness**: local sizes lower `Mesh.MeshSizeMin` so they are never clipped by the global minimum; quad
recombination is ignored for volume meshes (it would create pyramids CalculiX cannot read); when HXT fails the
worker finalises gmsh (the only way to clear its lock), re-initialises and retries once with Delaunay. CalculiX
decks wrap element lines at 16 entries (C3D20) and carry the detected length unit.

### Frontend

* **State**: one zustand store (`store/workspace.ts`) holds the project, topology, tessellation, selection
  (mode + selected + hovered), the mesh-settings draft (autosaved, debounced), jobs with live logs, meshes and
  the loaded mesh buffers, display options and panel layout. Selectors return stable references.
* **Viewport**: a single indexed BufferGeometry for all CAD faces with a `faceId` attribute; a `DataTexture`
  of per-tag states (hover / selected / tinted / hidden) read with `texelFetch` in a custom shader so
  highlighting never rebuilds geometry. Picking uses three-mesh-bvh on the tessellation; lines/points are
  raycast only in edge/vertex mode. The mesh skin is a flat-shaded soup with barycentric wireframe (hidden
  quad diagonals), a LUT texture for quality colours, and a shader clip plane. The **section cut** worker
  keeps the full volume connectivity, classifies elements by centroid side, hashes faces of kept elements
  and emits the boundary of the kept set (outer skin + jagged cut) as a new soup. Camera: camera-controls
  with Z-up, fit-to-sphere so the orientation is preserved.
* **Jobs**: SSE (`/api/jobs/{id}/events`) with automatic polling fallback; logs are appended incrementally.

### Pricing model

```
credits = max(1, wall_seconds × cores × 12/3600)      1 credit = $0.01   (→ 12 credits = $0.12 per core-hour)
```
The rate is about 2.7× AWS on-demand vCPU cost; meshing is deliberately close to free, solver time is where
revenue lives (see docs/RESEARCH.md, pricing section).
The estimate uses the same formula on the predicted duration. The ledger stores seconds, cores and the rate
used so any line can be recomputed by hand. Storage is quoted per GB-month (not yet metered in the prototype).

## In-browser backend (the PWA build)

```
 Page (React UI, unchanged)          lib/api.ts                     Web Worker per job (engine/worker.ts)
 ┌─────────────────────────┐  same   ┌──────────────────────────┐   ┌──────────────────────────────────────┐
 │ dashboard, workspace,   │  API    │ local/localApi.ts         │──►│ gmsh-wasm (gmsh 5.0 + OCCT 7.8)       │
 │ viewport, store         │◄───────►│  projects/meshes: IndexedDB│◄──│ engine/geometry.ts  (geometry job)    │
 └─────────────────────────┘         │  local/jobs.ts: progress,  │   │ engine/mesh.ts      (mesh/estimate)  │
                                     │  gmsh log parsing, cancel  │   │ engine/{sizing,quality,inpWriter,…}  │
 service worker (src/sw.js): precache app + 41 MB wasm + samples, adds COOP/COEP headers, offline navigation
```

* `VITE_BACKEND` selects the implementation of `lib/api.ts`: the in-browser backend (default) or the FastAPI
  service (`server`). Both satisfy the same `Api` type, so the UI does not know which one it talks to.
* `src/engine` is a line-by-line TypeScript twin of `mesh0_mesher/worker`: the same gmsh calls in the same order,
  the same sizing fields, prism-layer logic, quality metrics, skin extraction, `.inp` writer (byte-identical) and
  M0B container. numpy's sort-and-hash face matching is replaced by an exact open-addressing hash table.
* Process-per-job isolation becomes **worker-per-job**: gmsh keeps global state and can stay locked after a
  failure, so the page terminates the worker when a job ends (also how cancellation works).
* The engine runs gmsh on one thread (OpenMP threads give no speed-up in this build) and adds one safeguard the
  service does not need: a tetrahedral HXT mesh with near-degenerate tets (gamma < 0.01) is re-meshed with
  Delaunay, because gmsh-wasm's HXT occasionally leaves slivers that native gmsh does not.
* gmsh-wasm is shipped untouched under `/gmsh/` (a Vite plugin serves it in dev and emits it in the build), because
  its pthread workers and `.wasm` resolve relative to `gmsh-core.mjs`.
* Validation: `apps/web/tests` runs the engine in Node on gmsh-wasm and the Python workers on native gmsh on the
  same inputs (identical topology reports on all samples; meshes within 3 % in counts and mean quality; the ported
  pipeline tests), and `tests/e2e` drives the production build in Chromium, including offline.

Measured in Chromium on this container: bracket (13 k C3D10) 4.3 s from click to result, of which 3.2 s in the
worker (import + healing 1.2 s, gmsh 1.0 s, quality/skin/exports 0.5 s). The flange at 1 mm (670 k C3D4) takes
17.3 s in the worker (meshing 7 s, quality 4 s, skin 2.7 s, exports 1.3 s); the Python service needs 14.6 s on 4 cores.

## Measured performance (this 4-core container, gmsh 4.15.2)

| Case | Elements | gmsh time | Whole job (import → quality → skin → 5 exports → buffers) | Viewer buffer |
| --- | --- | --- | --- | --- |
| Bracket, C3D10, defaults | 17 k | 0.3 s | 3.5 s | 1.3 MB |
| Bracket, C3D10, fineness 50 % (old defaults) | 44 k | 0.9 s | 2.3–7 s | 2.6 MB |
| Flange, C3D4, manual 1 mm | 667 k | 2.1 s | 11.9 s | 31 MB |
| Bracket, whole-body prism layers (4 layers) | 99 k (55 k tets + 44 k prisms) | 4.1 s | 5.7 s | – |
| Bracket, hex by subdivision, C3D8 | 150 k | 1.7 s | 7.0 s | – |

HXT generation is a small fraction of the job; quality metrics, skin extraction (numpy hashing) and the
writers dominate (numbers above include the five ASCII exports that are now derived on demand). Next steps
for scale: compute edge-based metrics in one numpy pass instead of seven gmsh passes, stream the viewer buffer
to disk instead of building it three times in memory, and move the interior section cut to the server above
~1.5 M elements. Measured worker peak memory is about 1.0 KB per linear and 1.6 KB per quadratic element.

## Running in production (what changes)

* Replace the JSON file store with Postgres + object storage (S3) — the store module is the only place that
  touches disk layout.
* Replace the in-process JobManager with a queue (Redis/SQS) and a pool of worker containers (same worker
  scripts, same JSON-lines protocol); stream logs through Redis pub/sub instead of process pipes.
* Authentication (OIDC) and per-workspace accounts; credit purchases via Stripe; the ledger already has the
  shape of a double-entry log.
* Resource limits per job (cgroups: CPU = `threads`, memory from the estimate) and the existing element-count
  guard; large meshes (>1.5 M elements) should stream buffers in chunks and the interior cut should move to the
  server or to a decimated proxy.

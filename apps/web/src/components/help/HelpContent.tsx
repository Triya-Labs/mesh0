/** The Help guide's chapters. Every statement describes what the current UI does; features the app does not have are
 * left out. The shortcut table of chapter 7 is generated from lib/shortcuts.ts. */
import type { ReactNode } from 'react'
import { Kbd } from '../ui'
import { HELP_IMAGES, shortcutTable, type HelpChapterId, type HelpImage } from './chapters'

function Figure({ img, caption }: { img: HelpImage; caption: ReactNode }) {
  const { file, alt } = HELP_IMAGES[img]
  return (
    <figure className="my-4">
      <img src={`${import.meta.env.BASE_URL}docs/${file}`} alt={alt} width={1440} height={900} loading="lazy" decoding="async"
        className="w-full h-auto rounded-lg border border-line-2 bg-bg-1" data-testid="help-image" />
      <figcaption className="text-[11.5px] text-fg-4 mt-1.5">{caption}</figcaption>
    </figure>
  )
}

function H({ children }: { children: ReactNode }) {
  return <h3 className="text-[14px] font-semibold text-fg-1 mt-6 mb-2">{children}</h3>
}

function P({ children }: { children: ReactNode }) {
  return <p className="text-[13px] leading-relaxed text-fg-2 my-2">{children}</p>
}

function UL({ children }: { children: ReactNode }) {
  return <ul className="list-disc pl-5 my-2 flex flex-col gap-1 text-[13px] leading-relaxed text-fg-2">{children}</ul>
}

function Steps({ children }: { children: ReactNode }) {
  return <ol className="list-decimal pl-5 my-2 flex flex-col gap-1.5 text-[13px] leading-relaxed text-fg-2">{children}</ol>
}

function Tip({ children }: { children: ReactNode }) {
  return <div className="my-3 rounded-md border border-accent/30 bg-accent-soft px-3 py-2 text-[12.5px] text-fg-2">{children}</div>
}

/** UI label as it appears on screen. */
function B({ children }: { children: ReactNode }) {
  return <b className="font-semibold text-fg-1">{children}</b>
}

function C({ children }: { children: ReactNode }) {
  return <code className="mono text-[12px] px-1 py-0.5 rounded bg-bg-4 text-fg-1">{children}</code>
}

function Quickstart() {
  return (
    <>
      <P>mesh0 turns CAD geometry into a solver-ready finite element mesh. This chapter takes you from a STEP file to a CalculiX deck in five steps; the later chapters explain each step in depth.</P>
      <Steps>
        <li><B>Import.</B> On the projects page click <B>New project</B>, drop a STEP file (or pick a sample part) and click <B>Create project</B>. The geometry is imported with OpenCASCADE, healed, and its topology is analysed; progress shows in the top bar and the <B>Log</B> tab.</li>
        <li><B>Inspect.</B> The <B>Outline</B> on the left lists the file, its bodies and the mesh controls. Click the file name to see body, face and edge counts, the size of the part, its units and any contacts between bodies. Check that the units are right before you go on.</li>
        <li><B>Mesh.</B> The <B>Generate</B> card at the bottom right shows an estimate of the element count and run time. Click <B>Generate mesh</B> (or press <Kbd>Shift+G</Kbd>). The defaults give quadratic tetrahedra (C3D10) sized from the part.</li>
        <li><B>Check quality.</B> When the job ends, the mesh opens in the viewport and the inspector shows its <B>Quality gates</B> verdict: <B>Pass</B>, <B>Warn</B> or <B>Fail</B>. The <B>Quality</B> tab at the bottom has a histogram per metric.</li>
        <li><B>Export.</B> In the mesh inspector, under <B>Export</B>, click <B>CalculiX / Abaqus .inp</B>. Add your material, steps and boundary conditions to the deck and run it.</li>
      </Steps>
      <Figure img="overview" caption="The workspace: outline (left), viewport with the selection toolbar (centre), inspector and Generate card (right), the dock with Log, Statistics, Quality and Issues tabs (bottom)." />
      <Tip>Press <Kbd>?</Kbd> in the workspace at any time for the list of keyboard shortcuts.</Tip>
    </>
  )
}

function WorkspaceTour() {
  return (
    <>
      <H>The four areas</H>
      <UL>
        <li><B>Outline</B> (left): the geometry file, geometry operations, every body with its faces and edges, the mesh settings and controls, and the generated meshes. Click a row to show it in the inspector. Toggle it with the panel button at the right of the top bar.</li>
        <li><B>Viewport</B> (centre): the 3D model. Drag to orbit, right-drag to pan, scroll to zoom. Double-click an entity to fit it, double-click empty space to fit everything.</li>
        <li><B>Inspector</B> (right): properties of what you clicked or selected. Below it, the <B>Generate</B> card estimates and starts mesh jobs.</li>
        <li><B>Dock</B> (bottom): <B>Log</B> (live job log), <B>Statistics</B> (counts per element type and per body, run time), <B>Quality</B> (histograms) and <B>Issues</B> (small features, overlaps, gaps and meshing warnings). Click a tab to open or close it.</li>
      </UL>
      <H>Toolbar</H>
      <P>The floating toolbar at the top of the viewport holds the selection modes (body, face, edge, vertex, node), <B>Box select</B>, the <B>CAD / Mesh</B> switch once a mesh exists, and toggles for feature edges, element edges, transparency, the grid, the section cut, colour by quality, fit view and the shortcut list.</P>
      <H>Views and render modes</H>
      <UL>
        <li>The <B>Views</B> menu next to the view cube turns the camera to the home (isometric), front, back, left, right, top or bottom view, switches between perspective and orthographic projection, and picks the render mode. With a number pad, <Kbd>Num 1</Kbd>, <Kbd>Num 3</Kbd> and <Kbd>Num 7</Kbd> give front, right and top (with <Kbd>Ctrl</Kbd> the opposite side) and <Kbd>Num 5</Kbd> toggles the projection.</li>
        <li>Render modes: shaded with edges, shaded, wireframe. <Kbd>W</Kbd> cycles them; <Kbd>E</Kbd> toggles the feature edges.</li>
        <li><B>Section cut</B> (<Kbd>X</Kbd>) clips the model along X, Y or Z with a slider, or along the plane of a split operation; the flip button shows the other side.</li>
      </UL>
      <H>Body colours, transparency, hide and isolate</H>
      <P>Select a body to give it a display colour and a transparency in the inspector (<B>Reset look</B> undoes both). In the outline, hover a body for its zoom, isolate and visibility buttons. With bodies selected, <Kbd>H</Kbd> hides them, <Kbd>I</Kbd> isolates them and <Kbd>Shift+A</Kbd> shows everything again; a chip in the viewport counts the hidden bodies. Hiding only affects the display: hidden bodies are still meshed.</P>
      <H>Node mode</H>
      <P>Once a mesh is open, the node mode (<Kbd>5</Kbd>, crosshair button) picks the mesh node nearest to the click and lists its id and coordinates; <B>Shift</B>-click adds nodes, and with exactly two picked the panel shows the distance between them. Node ids are the ones written to the exported .inp deck.</P>
    </>
  )
}

function GeometryPrep() {
  return (
    <>
      <H>Supported files</H>
      <UL>
        <li><B>STEP</B> (.step, .stp) is the preferred format: units, body names and the full B-rep come through.</li>
        <li><B>IGES</B> (.iges, .igs): surface-only files are sewn into solids where possible.</li>
        <li><B>BREP</B> (.brep, .brp): OpenCASCADE native; the file has no unit, so set it under <B>Healing &amp; units</B>.</li>
        <li><B>STL</B> (and .obj): a triangulated surface, remeshed from the triangles. Only a closed surface gives a volume mesh.</li>
      </UL>
      <P>Files up to 200 MB are accepted. Use the upload button in the geometry inspector to replace the geometry of a project with a revised file (see chapter 4).</P>
      <H>Units and scaling</H>
      <P>Click the file in the outline. The geometry inspector shows the bounding box size, diagonal, volume and surface area, and the <B>Units</B> row. Click it, or open <B>Healing &amp; units</B> in the outline, to set:</P>
      <UL>
        <li><B>File unit</B>: how the numbers in the file are read. Override it when a part was modelled at the wrong scale or the format carries no unit.</li>
        <li><B>Model unit</B>: the unit of the model, the mesh sizes and the solver deck (mm-N-MPa-tonne or m-N-Pa-kg).</li>
        <li><B>Extra scale</B>: a uniform factor applied on import.</li>
      </UL>
      <Figure img="prep" caption="Geometry inspector of a three-body assembly: size and units, the topology report and the contacts between bodies." />
      <H>Healing and the topology report</H>
      <P><B>Healing &amp; units</B> also holds the OpenCASCADE repair options applied on import: fix degenerated edges and faces, fix small edges and faces, sew faces of surface-only input, build solids from closed shells, remove duplicate entities, and <B>Conformal assembly</B>. Click <B>Re-import geometry</B> to apply new settings; re-importing renumbers faces and edges, and controls that refer to removed entities are reported before meshing. Healing warnings put a warning mark on the file row; hover it for the details.</P>
      <H>Small features</H>
      <P>Edges and faces smaller than the <B>Small feature threshold</B> (a fraction of the bounding-box diagonal) are flagged. A warning chip on the Geometry heading opens the <B>Issues</B> tab with the list. They often force tiny elements: the global setting <B>Floor sizes at the small-feature threshold</B> stops curvature and proximity refinement from going below that size.</P>
      <H>Defeaturing: removing small holes, fillets, chamfers and text</H>
      <P>Open <B>Defeature</B> under the file in the outline (meshing service only; the file must be STEP or BREP). Tick what to remove and, if you want, give a size limit per kind: hole diameter, fillet radius, chamfer width, or the face size of engraved or embossed text and logos (the square root of the area of a glyph's faces). An empty limit means automatic: the small-feature threshold times the model diagonal.</P>
      <UL>
        <li><B>Find features</B> lists what the limits would remove without changing anything. Click a row to see the feature in the viewport; untick a row to keep that feature.</li>
        <li><B>Remove selected faces</B> adds a step for faces you picked yourself, for anything the recognition does not cover.</li>
        <li><B>Apply and rebuild geometry</B> removes the features with OpenCASCADE, one at a time. Each removal is checked: the solid must stay closed and valid, and the volume change must fit the feature. A feature that fails the check is left in place and listed under <B>Not removed</B> with the reason; gmsh's defeaturing is tried as a second engine first.</li>
      </UL>
      <P>The <B>Change report</B> gives the exact volume before and after, the change in percent (the same number is the mass change at uniform density), the change in surface area, the shift of the centre of mass, and which engine did the work. A step stops when its total volume change would pass 0.5 %. Named selections and other controls follow their faces through the change. A control on a face that was removed keeps the reference and is marked <B>outdated</B>; the mapping report lists it as removed by defeaturing. The steps are saved with the project and replayed after every re-import and Replace, where they find their features again by shape, not by number.</P>
      <P>Part names, colours and <C>NS_</C> face names from the STEP file stay on the bodies and faces that remain; the name of a removed face goes with it. Limits of this version: an assembly with defeature steps is not imported as instances (each body is read on its own); IGES and STL files cannot be defeatured; fillets that blend into each other at a corner and holes that cross other holes are often not recognised, or are left in place and reported.</P>
      <H>Strip faces and short edges</H>
      <P>Some CAD files carry faces a few microns wide (a tiny step between two surfaces, a sliver left by a fillet). The mesher has to put an edge on both sides of such a strip, which gives near-degenerate elements and a failed quality check. On the server, the geometry inspector lists strip faces and short edges smaller than 1/10,000 of the part size and offers <B>Suppress them and rebuild geometry</B>. Each strip is then taken out of the topology and its neighbours meet at one edge; no surface is moved or re-fitted. The operation appears under <B>Geometry operations</B>, where you can change its limit or switch it off, and its status reports how many features were suppressed, the largest deviation from the CAD, the volume before and after, and any feature that was left as it is with the reason. This is not available with the in-browser engine.</P>
      <H>Plane splits</H>
      <P>Select a body and click <B>Split body by plane</B> in the inspector, or use the + of <B>Geometry operations</B> in the outline. Set the plane by a point and normal, take it from the section plane, preview it, and choose which side to keep (both sides, behind or in front of the normal). Click <B>Apply and rebuild geometry</B>; the operation's status shows which bodies it produced.</P>
      <H>Contacts, overlaps and gaps</H>
      <P>For assemblies the geometry inspector lists the interfaces between bodies: contacts (touching faces), overlaps (bodies that intersect, usually a modelling error) and gaps (bodies closer than the <B>Gap tolerance</B>, 0.1 mm by default, that do not touch). Every row has a <B>Locate</B> button; contact and overlap rows also turn their faces into a named selection with one click, ready for a contact definition in the solver.</P>
      <H>Connections: bolts, screws, nuts and washers</H>
      <P>On the server the import also looks for fasteners and lists them under <B>Connections</B> in the geometry inspector. A bolt counts as a bolt because of the joint around it: its head (or a washer under it) bears on a part, the shank passes through the holes of the parts without a gap, and it ends in a nut, a threaded insert or a threaded hole. Each row is a kind of joint with the name of its bolt and how often it occurs; open it to read the evidence (what the name says, what the shape is, what the fastener passes through) and the parts of every joint, and use the buttons to select the fastener bodies or the faces the joint bears on. A screw that sits in one part and holds nothing in the model is listed apart as <B>Holds nothing</B>. Bodies that only look like fasteners (a bolt-shaped part in no hole, a pin with no nut) are listed below with the reason and are not pre-selected. Every body is still meshed, and nothing is replaced unless you ask for it.</P>
      <H>Idealising fasteners and choosing contact</H>
      <P>Tick the rows of the joints you accept (the ones the import pre-selected are ticked) and click <B>Idealise selected</B>. The next mesh leaves the bolts, nuts and washers of those joints out, and the deck gets one <B>beam bolt</B> for each: two reference nodes coupled to the faces the joint bears on (<C>*COUPLING</C> with <C>*KINEMATIC</C>), the shank stiffness between them, and a <C>*PRE-TENSION SECTION</C> with its own node. Accepted fasteners are listed by size; type a <B>preload per bolt</B> in newtons, or leave it empty to use 75 % of the proof load of property class 8.8 at that size. A screw that holds nothing is only left out. The mesh panel and the first lines of the deck say how many bodies were left out and their volume.</P>
      <P>The deck holds the mesh and the connections, not the analysis: put each preload on its pre-tension node in the first step (the deck lists the nodes and values as comments), and fix those nodes in later steps with <C>*BOUNDARY, FIXED</C>; the reaction there is the bolt force. In CalculiX 2.21 a step that fixes them must be nonlinear (contact in the model, or <C>NLGEOM</C> on the step), which the deck also says. The material and section of the bolts are placeholders for the solver setup to replace.</P>
      <P><B>Interfaces in the deck</B> lists the pairs of touching bodies and how each is written: <B>Tie</B> (glued), <B>Contact</B> (the faces can press and separate; penalty contact, with a friction coefficient for all contact pairs) or <B>None</B>. A pair has this choice only when the two bodies keep their own faces. With <B>Conformal assembly</B> on, touching bodies share their nodes and are one mesh: give each side its own <B>body group</B> under Healing &amp; units (keep the washers with the part they sit on), or switch the conformal assembly off, and process the geometry again. Parts held together by contact alone can slide when the friction coefficient is 0, and a static step then has no solution: give a friction coefficient or hold each part by a support.</P>
      <H>Measuring</H>
      <P>Select two entities (click one, <B>Shift</B>-click the other) and click <B>Measure</B> in the inspector: it reports the minimum distance between them and, between faces or edges, the angle. Hovering any entity shows its area, length or volume in the top-right corner of the viewport.</P>
      <H>Body groups: shared topology or *TIE</H>
      <P>With <B>Conformal assembly</B> on, touching bodies share their contact faces, so the mesh is continuous across the interface (one node set, no contact needed). To mesh parts separately instead, create <B>body groups</B> under Healing &amp; units: bodies in one group share faces, while touching bodies of different groups are meshed independently and joined with a <C>*TIE</C> in the deck. Tied interfaces are marked in the contacts list.</P>
    </>
  )
}

function SelectionAndControls() {
  return (
    <>
      <H>Picking</H>
      <UL>
        <li>Choose what you pick with the selection modes: bodies <Kbd>1</Kbd>, faces <Kbd>2</Kbd>, edges <Kbd>3</Kbd>, vertices <Kbd>4</Kbd>. Click to select, <B>Shift</B>-click to add, <Kbd>Esc</Kbd> to clear.</li>
        <li><B>Select other</B> (<Kbd>N</Kbd>) steps to the next entity under the cursor, for faces hidden behind others.</li>
        <li><B>Box select</B> (<Kbd>B</Kbd>, or <B>Shift</B>+drag): dragging left to right selects what is entirely inside the box, right to left what it touches.</li>
        <li>Right-click the model for the selection menu.</li>
      </UL>
      <H>Expanding a selection</H>
      <P>With faces or edges selected, the inspector offers:</P>
      <UL>
        <li><B>Tangent chain</B>: adds faces that meet the selection tangentially (within 1°), repeatedly, so one click on a fillet picks the whole rounded edge.</li>
        <li><B>Same radius</B>: adds cylinders, cones, spheres or tori with the same radius (all holes of one size).</li>
        <li><B>Same area</B> / <B>Same length</B>: adds faces with the same area or edges with the same length (within 0.5 %).</li>
        <li><B>Invert</B>: selects every visible entity of the current mode that is not selected.</li>
      </UL>
      <Figure img="selection" caption="A tangent chain picked from one side face, and a face sizing control added from the selection." />
      <H>Named selections</H>
      <P>Click <B>Selection</B> in the inspector (or the + of <B>Named selections</B> in the outline) to save the current selection under a name. Each one becomes node and element sets and a surface in the exported deck, ready for loads and supports. Sizing and inflation controls can take their scope from a named selection, so editing the set updates the control.</P>
      <H>Element types and presets</H>
      <P>Open <B>Global settings</B> in the outline:</P>
      <UL>
        <li><B>Physics preference</B>: <B>Mechanical</B> (quadratic tets, growth 1.5, automatic curvature angle), <B>Nonlinear</B> (quadratic tets, fixed 60° curvature angle) or <B>CFD-grade</B> (linear tets, growth 1.2). Every value stays editable.</li>
        <li><B>Element shape</B>: <B>Tet</B> (C3D4 / C3D10), <B>Hex</B> (swept hexahedra, C3D20R / C3D8I), and surface <B>Tri</B> (S3 / S6) or <B>Quad</B> (S4 / S8) for shells.</li>
        <li><B>Element order</B>: quadratic elements capture bending and stress gradients far better than linear tets, which are too stiff.</li>
      </UL>
      <H>Thin-walled bodies as shells</H>
      <P>On the server the import checks every body for thin walls. When a body is made of walls of one thickness that meet at right angles (an enclosure, a bracket, a tube), its inspector offers <B>Mesh as: Solid / Shell</B> with the wall table and the mass of the shell against the solid. <B>Shell</B> meshes the mid-surface of the walls with quadrilateral shell elements and writes the wall thickness into the deck. Named selections made on the solid keep their meaning: a wall face becomes a surface on that side of the shell, a rim or a hole wall becomes shell edges. <B>Shell thickness</B> in the mesh panel draws both sides of every wall around the mesh. A body without the offer stays a solid. Shell and solid bodies can be meshed together: the solids keep their volume mesh and every place where a shell touched another body becomes a <B>*TIE</B> in the deck, with the shell as the slave (a shell edge on a solid face, a shell side on a solid face, a shell edge on another shell's side). Two shells that lie face on face, or meet edge to edge, are not tied, and the mesh warnings say so. In an assembly of instances, a body placed several times and set to <B>Shell</B> everywhere is meshed once and copied. When a volume mesh fails on a model with thin bodies, the failure card offers <B>Mesh thin bodies as shells</B> instead of the wrap, which cannot keep walls thinner than two elements. A shell on the mid-surface ignores the size of the corners, so it is softer than the solid where thick walls meet over short spans (a few per cent at a span of 50 wall thicknesses).</P>
      <H>Hexahedral meshes</H>
      <P><B>Hex</B> means swept: the mesher puts quadrilaterals on one end face of a body and carries them along it in layers, so the hexahedra follow the part. A body can be swept this way when it is a prism: two flat, parallel end faces of the same shape and straight walls between them (a bar, a tube, a plate with through holes, an extruded profile). A stack of prisms is swept too (a stepped shaft, a flange with a hub, a plate with blind pockets, bosses or ribs: all its flat faces across one direction are laid onto one plane, meshed once, and each layer keeps only the columns where the part is solid), and so is a solid of revolution whose section stays off the axis (a ring, a torus, a turned sleeve, also through part of a turn): its section is turned about the axis. A body with no single sweep direction is cut into blocks when it has inside corners between flat faces to cut along (an L- or T-bracket with holes in both legs, a bracket with a gusset): each block is swept and the blocks share their nodes on the cuts, so the body is still one mesh. The outline tag and the inspector show each body's sweep class after import.</P>
      <UL>
        <li><B>Body by body</B>: a body is either all hexahedra or all tetrahedra. A body that cannot be swept gets tetrahedra, and the warning and the <B>Statistics</B> tab say which body and why. Parts with a round boss or a hole on a wall and no inside corner to cut at, faces inclined to the sweep, stacked or revolved bodies whose section has an edge that is neither straight nor circular, and IGES or STL imports get tetrahedra for now.</li>
        <li><B>Blocks</B>: for a body that is cut into blocks the inspector lists the blocks, the cuts and the volume kept, and <B>Show blocks</B> draws them in the viewport before meshing. The geometry is not changed: faces and named selections stay whole. <B>Keep these cuts</B> records the cuts in the preparation recipe, so the same cuts are applied to a revised part; without it every hex job searches for them.</li>
        <li><B>Assemblies</B>: every body is decided on its own, so one job can hold swept bodies and bodies with tetrahedra. Touching bodies that can each be swept on one common grid are meshed as blocks of one mesh and share the nodes on their contact. Otherwise a swept body keeps its own nodes where it touches another body, and each such contact is joined by a <C>*TIE</C> in the deck; the warning lists them. When a contact cuts into a face of a body (a block standing on a plate), that body gets tetrahedra unless the two are put in different body groups. In large-assembly mode a repeated shape is swept once and copied to its instances.</li>
        <li><B>Per body</B>: select a body and set <B>Mesh method</B> in the inspector to <B>Tetrahedra</B> to keep it out of the sweep, or to <B>Swept hexahedra</B> to sweep it in a tetrahedral job. The choice follows the body when the geometry is rebuilt and is written into the preparation recipe.</li>
        <li><B>Quality bar</B>: the quadrilaterals on the end face must reach a scaled Jacobian of 0.35 at their worst corner and 0.85 at the median, or the body gets tetrahedra. Each swept body reports how its end face or section was meshed, its layers and its scaled Jacobian. A thin step or a shallow pocket sets a thin layer through the whole part, so the mesher refines the section to keep the elements from getting flat, and says so; removing such a feature first (<B>Defeature</B>) gives a far smaller mesh. When a swept body comes out with several times the elements tetrahedra would need, the warning and the estimate say so and name the thin level that causes it.</li>
        <li><B>Small features on the end face</B>: an end face with edges far shorter than the element size (a small fillet, chamfer or step) is meshed with quadrilaterals that are small at those edges and grow away from them, so the body is still swept. The elements at those edges are long along the sweep, and the body's line in <B>Statistics</B> says how long. When they would be more than 150 times longer than wide (they would fail the quality check), the body keeps tetrahedra and the reason says so: removing the feature first lets it be swept.</li>
        <li><B>After virtual topology</B>: a body whose strip faces or short edges were removed by <B>Suppress strip faces</B> or <B>Suppress short edges</B> is swept within the distance that step measured (for example 0.004 mm), not the exact tolerance: its nodes lie that close to the original faces, and the warning and the body's line in <B>Statistics</B> give both numbers.</li>
        <li><B>Sizes</B>: the global size sets the end-face mesh and the layer height. A number of divisions on an edge that runs along the sweep sets the layer count (on a stacked body: the layers between the two levels the edge joins; a revolved body gets at least one layer every 30 degrees), and face and edge sizing on the end face is followed. Region sizing and inflation are not applied to a swept body, and the warning says so.</li>
        <li><B>Elements</B>: quadratic swept hexahedra are <C>C3D20R</C>; linear ones are <C>C3D8I</C> (incompatible modes), which bend correctly on a coarse mesh. <C>C3D8R</C> and <C>C3D8</C> can be chosen under <B>Hex formulation</B>, with a warning.</li>
        <li><B>Subdivision (legacy)</B>: under <B>Advanced</B>, <B>Hex method</B> can be set to cut every tetrahedron into four hexahedra instead. It works on any part but gives many more, poorer elements. The in-browser engine only has this method.</li>
      </UL>
      <H>Global sizing</H>
      <UL>
        <li><B>Size mode</B>: <B>Automatic</B> derives the sizes from the part and a fineness slider; <B>Manual</B> sets the maximum and minimum element size.</li>
        <li><B>Growth rate</B>: the size ratio between neighbouring elements.</li>
        <li><B>Capture curvature</B>: refines curved faces so each element spans at most the curvature normal angle (automatic by default).</li>
        <li><B>Capture proximity</B>: refines thin walls and narrow slots to a number of cells across the gap.</li>
        <li><B>Algorithms &amp; quality</B>: surface and volume algorithm, tetrahedron optimisation, curved-element optimisation and smoothing.</li>
      </UL>
      <H>Local controls</H>
      <UL>
        <li><B>Sizing</B>: select bodies, faces, edges or vertices and click <B>Sizing</B> in the inspector. Set the element size, growth rate and influence distance; edges can take a fixed number of divisions.</li>
        <li><B>Regions of influence</B>: a sphere or box with its own element size inside, and an optional transition thickness.</li>
        <li><B>Inflation</B>: boundary layers on selected faces or a whole body, by first layer thickness, number of layers and growth rate; extruded prism layers or graded near-wall refinement.</li>
        <li><B>Suppression</B>: switch off <B>Include in mesh</B> on a body to leave it out of the mesh.</li>
      </UL>
      <P>Every control has an <B>Enabled</B> switch and a delete button, and shows up in the outline.</P>
      <H>Replacing the geometry</H>
      <P>Upload a revised file with the replace button of the geometry inspector. mesh0 finds the bodies, faces and edges of your controls again on the new geometry and opens a report that counts the references kept, remapped, unmatched and ambiguous. Controls with references that could not be matched are marked outdated in the outline; re-pick their entities.</P>
    </>
  )
}

function QualityAndFailures() {
  return (
    <>
      <H>The verdict: Pass, Warn, Fail</H>
      <P>Every mesh is checked against quality gates (element shape metrics, Jacobians, free and duplicate nodes). The mesh inspector shows the verdict:</P>
      <UL>
        <li><B>Pass</B>: no element fails a gate, and at most 0.05 % of the elements warn.</li>
        <li><B>Warn</B>: more elements warn than that; review them before solving.</li>
        <li><B>Fail</B>: at least one element fails a gate (or the mesh has free or duplicate nodes); fix it before solving.</li>
      </UL>
      <P>The inspector also shows the element and node counts, the minimum element quality, the degrees of freedom, and the mesh warnings. <B>Color by quality</B> (<Kbd>Q</Kbd>) colours the mesh by a metric or by the gate verdict, and <B>Mark 25 worst elements</B> highlights the weakest ones.</P>
      <Figure img="mesh" caption="A finished mesh: element and node counts, the quality verdict and the histograms in the Quality tab." />
      <H>Histograms and isolating a bin</H>
      <P>The <B>Quality</B> tab has one card per metric (element quality, SICN, gamma, edge ratio, skewness, Jacobian, minimum and maximum angle, tet shape factor) with its histogram. Click a bar to isolate the elements of that bin in the viewport; a chip at the top shows the range and count, and a second click (or <B>Show all</B>) brings the whole mesh back. The gates card next to the histograms colours or isolates the elements by verdict, and the 25 worst elements are listed with their .inp id and a zoom button.</P>
      <Figure img="isolate" caption="The worst histogram bin isolated in the viewport, with a node picked in Node mode." />
      <H>Mesh repair and "Mesh to spec"</H>
      <P>On the server, a mesh job repairs the elements that would fail the gate before it finishes. Short edges on the boundary (a strip face a few microns wide, a rounded knife edge) are collapsed, flat elements on a face are removed, slivers inside a body are re-meshed with the surface kept as it is, and as a last step the job is meshed once more with a finer size around what is left. A step is kept only if it leaves fewer such elements and no more elements with a warning. The one exception is the last step: the finer mesh may carry more warnings when it leaves no failing element at all, and the report then says how many. Faces that two bodies share and tied faces are never changed by the local steps.</P>
      <P>Nothing is done silently. The <B>Quality</B> tab has a <B>Mesh repair</B> card with the count before and after, one line per operator, the largest distance a node moved, the volume change, and the CAD faces that lost all their elements to a collapse (a named selection that pointed at such a face is named in the mesh warnings). <B>Show repaired region</B> draws a box around every place where elements were rewritten.</P>
      <P><B>Mesh to spec</B> in the global mesh settings holds the contract: the target minimum SICN (0.01 is the gate's fail line; a higher value also works on elements the gate only warns about), an optional maximum edge ratio, an optional element cap, the allowed deviation from the CAD in percent of the local element size (0 keeps the surface where it is), and whether the finer re-mesh is allowed. A target can be stricter than the gate, never looser. Switch <B>Repair failing elements</B> off to get the mesh exactly as the mesher made it.</P>
      <H>Out-of-date meshes</H>
      <P>When you change a setting, a control or the geometry after meshing, the mesh is marked out of date: a warning mark on its row in the outline and a note on the Generate card, with the reasons on hover. The old mesh stays available; click <B>Generate mesh</B> (or <B>Regenerate</B> in the mesh inspector) for a new one.</P>
      <H>When meshing fails</H>
      <P>A failed job opens a diagnostics card in the dock's <B>Log</B> tab with the reason in plain words, and its row in the outline gets a failure mark.</P>
      <UL>
        <li><B>Locate</B> selects and frames the failing faces or the point where meshing stopped.</li>
        <li><B>Retry</B> opens the fixes mesh0 can apply for you: another volume algorithm, coarsen or refine the failing faces with a local sizing control, or re-import with (stronger) geometry healing. Each option says what it changes, then starts a new job.</li>
        <li><B>Wrap and mesh</B> is offered on the server when the volume mesher failed on the part (faces that cross or overlap) or an STL surface does not close. It meshes a watertight wrap of the geometry instead of the geometry itself: holes and overlaps are closed and sharp edges are rounded at about the element size. A wrap is sized by the global element size only (local controls are set aside and listed), and walls thinner than two elements are named in a warning before it runs. It never runs unless you ask for it, and it stays on for the next meshes until you turn it off on the Generate card.</li>
        <li>The <B>Log</B> tab has the full gmsh output for anything the card does not explain.</li>
      </UL>
      <P>If the meshing engine itself crashes, the server starts the job again on its own, each time in a more careful way: on one thread with the Delaunay algorithm, then with another surface algorithm or without optimisation of the volume mesh. A mesh made this way shows a <B>Meshing attempts</B> tile in its summary that names the attempt and the way it was made, and a warning says what crashed. In a large assembly the last attempt meshes every body on its own, and a body whose mesh has flat elements that cannot be repaired is meshed again on its own (<B>Second try</B> tile): a body the engine still fails on is left out and named with the reason (<B>Not meshed</B> tile, hover for the list), every other body is delivered, and the verdict is FAIL because the deck does not hold the whole assembly.</P>
      <P>A wrapped mesh keeps a banner over the viewport for as long as it is shown: the <B>volume delta</B> against the source and the <B>largest distance</B> of the wrap from the source surface. The same sentence is the first warning of the mesh and is written into the header of the exported deck. Named selections on faces follow the wrap by the nearest source face; a face that is not on the wrap is reported. Use a smaller element size to bring the wrap closer to the source.</P>
      <Figure img="failure" caption="A self-intersecting part that cannot be meshed: Locate selected the failing faces (highlighted), and the Retry menu lists the fixes." />
    </>
  )
}

function Export() {
  return (
    <>
      <P>The mesh inspector's <B>Export</B> section offers <B>CalculiX / Abaqus .inp</B>, <B>gmsh .msh 4.1</B>, <B>VTK legacy</B>, <B>Ideas UNV</B> and <B>Nastran BDF</B>.</P>
      <H>What the .inp deck holds</H>
      <UL>
        <li><C>*HEADING</C> and a comment with the unit system (mm-N-MPa-tonne or m-N-Pa-kg).</li>
        <li><C>*NODE</C> with all nodes in the set <C>NALL</C>.</li>
        <li><C>*ELEMENT</C> blocks per element type, with an element set per body (named after the body, so rename bodies with <Kbd>F2</Kbd> first), and <C>EALL</C>.</li>
        <li>For each named selection: <C>*ELSET</C>, <C>*NSET</C> and an element-face <C>*SURFACE</C>, ready for <C>*BOUNDARY</C>, <C>*CLOAD</C> and <C>*DSLOAD</C> cards.</li>
        <li><C>*TIE</C> cards with their slave and master surfaces for touching bodies in different body groups, and for a swept body and each body it touches.</li>
      </UL>
      <P>Material, steps and boundary conditions are yours to add: the deck ends after the mesh.</P>
      <H>Element types</H>
      <UL>
        <li>Tetrahedra: <C>C3D4</C> (linear) or <C>C3D10</C> (quadratic, the default and the recommended choice).</li>
        <li>Hexahedra: <C>C3D20R</C> (quadratic, reduced integration, recommended) or <C>C3D20</C>; linear <C>C3D8I</C> (the default for swept hexahedra), <C>C3D8</C> or <C>C3D8R</C>, chosen under <B>Hex formulation</B>. Linear subdivision hexes are poor in bending.</li>
        <li>Shells: <C>S3</C> / <C>S6</C> triangles and <C>S4</C> / <C>S8</C> quads. Inflation layers add wedges (<C>C3D6</C> / <C>C3D15</C>).</li>
        <li>Bodies meshed as shells on their mid-surface: <C>S8R</C> (quadratic, the default) or <C>S4</C> (linear), <C>S4R</C> or <C>S8</C> under <B>Shell elements</B>, with a few <C>S6</C> / <C>S3</C> triangles. Each wall thickness has a <C>*SHELL SECTION</C> that names the material <C>MESH0_SHELL_MATERIAL</C>: define a material of that name in your solver setup. Surfaces of named selections use <C>S1</C> / <C>S2</C> for the two sides of the shell and <C>S3</C> to <C>S6</C> for its edges.</li>
      </UL>
      <H>QUALITY_WARN and QUALITY_FAIL</H>
      <P>Elements that warn or fail a quality gate are also written as the element sets <C>QUALITY_WARN</C> and <C>QUALITY_FAIL</C>, so you can find them in your pre-processor or exclude them from a check.</P>
      <Figure img="export" caption="The keyboard shortcuts dialog; its Full guide link opens chapter 7 of this guide." />
    </>
  )
}

function ShortcutsFaq() {
  const mac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
  return (
    <>
      <H>Keyboard shortcuts</H>
      <P>Shortcuts work in the workspace when no text field has focus. <Kbd>Ctrl</Kbd> also matches <Kbd>⌘</Kbd> on a Mac.</P>
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-x-6 gap-y-4 text-[12.5px]" data-testid="help-shortcut-table">
        {shortcutTable(mac).map(({ group, rows }) => (
          <div key={group}>
            <div className="section-title mb-1.5">{group}</div>
            {rows.map((r) => (
              <div key={r.action} data-shortcut={r.action} className="flex items-start justify-between gap-3 py-1 border-b border-line-1 last:border-0">
                <div>
                  <div className="text-fg-2">{r.label}</div>
                  {r.note && <div className="text-[11px] text-fg-4">{r.note}</div>}
                </div>
                <div className="flex gap-1 shrink-0">{r.keys.map((k, i) => <Kbd key={i}>{k}</Kbd>)}</div>
              </div>
            ))}
          </div>
        ))}
      </div>
      <H>Frequently asked questions</H>
      <dl className="flex flex-col gap-3 text-[13px] leading-relaxed">
        <div><dt className="font-semibold text-fg-1">My STL gives no volume mesh.</dt><dd className="text-fg-2">An STL is only a surface. If it has holes or non-manifold edges it does not enclose a volume, and mesh0 reports that the surface is not closed. Repair the STL in your CAD tool, or export STEP instead.</dd></div>
        <div><dt className="font-semibold text-fg-1">My part is 25.4 times too big (or too small).</dt><dd className="text-fg-2">The file was written in inches, or with a wrong unit. Open <B>Healing &amp; units</B>, set the <B>File unit</B> to what the part was really modelled in and apply. Always check the size row of the geometry inspector after import.</dd></div>
        <div><dt className="font-semibold text-fg-1">Which bodies get a *TIE?</dt><dd className="text-fg-2">Touching bodies that sit in different body groups, and a body with swept hexahedra and each body it touches. Other bodies in the same group (or all bodies, when there are no groups) share faces instead and need no tie. With several groups, every touching pair across groups gets its own *TIE.</dd></div>
        <div><dt className="font-semibold text-fg-1">Why are my elements so small?</dt><dd className="text-fg-2">Usually small features or tight curvature. Look at the <B>Issues</B> tab, turn on <B>Floor sizes at the small-feature threshold</B>, or raise the curvature normal angle.</dd></div>
        <div><dt className="font-semibold text-fg-1">The mesh is marked out of date.</dt><dd className="text-fg-2">A setting, control or the geometry changed since it was generated. Hover the mark for the reasons and generate again.</dd></div>
        <div><dt className="font-semibold text-fg-1">Linear or quadratic?</dt><dd className="text-fg-2">Quadratic for structural analysis: linear tetrahedra are too stiff in bending and under-predict stresses.</dd></div>
      </dl>
    </>
  )
}

export function ChapterBody({ id }: { id: HelpChapterId }) {
  switch (id) {
    case 'quickstart': return <Quickstart />
    case 'workspace-tour': return <WorkspaceTour />
    case 'geometry-prep': return <GeometryPrep />
    case 'selection-and-controls': return <SelectionAndControls />
    case 'quality-and-failures': return <QualityAndFailures />
    case 'export': return <Export />
    case 'shortcuts-faq': return <ShortcutsFaq />
  }
}

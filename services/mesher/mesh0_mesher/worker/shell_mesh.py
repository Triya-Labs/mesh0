"""Shell meshes on the mid-surface (Wave D PR-D3): the bodies set to "Shell" are meshed as shells and the deck gets
shell elements with their sections.

How a shell job runs (mesh_worker._run calls the steps in this order):

1. `prepare`   The model in gmsh is written as BREP and read by the OCP kernel in a child process, which builds the
               mid-surface of every chosen body (geometry_kernel/midsurface.py) and the map from the body's faces,
               edges and vertices to it (geometry_kernel/shell_map.py). The mid-surfaces are imported into a gmsh
               model of their own, and every face, edge and vertex is checked against the kernel's numbering (size
               and centre, the rule of the kernel hand-over). Named selections and sizing controls made on the solid
               are carried over: a wall face gives the mid face, a rim or a hole wall gives mid edges, an edge gives
               the mid edge half a wall away, a vertex the nearest mid vertex; what has no counterpart is named.
               A body whose mid-surface the kernel refuses stays a solid, with the reason. This version meshes a
               job as shells only when every body of the job is a shell (shells beside solids, with their ties, and
               instanced shells are PR-D4): otherwise the job is meshed as solids and says so. Nothing partial.
2. `set_rules` Quad rules, in this order: a four-sided face is mapped (transfinite, with division counts that agree
               across neighbouring mapped faces); the others get frontal quads recombined with Blossom (gmsh
               Algorithm 8 on planes; on curved faces Algorithm 8 was measured to leave elements several times the
               asked size, so they get frontal triangles, Algorithm 6, recombined with Blossom). gmsh's
               quasi-structured mesher (Algorithm 11) runs only when the job asks for it (algorithm_2d
               "quasi_structured_quad"), in a child process on one thread under a time budget, and falls back to
               the default rules with the reason. The existing sizing controls act as on any surface mesh.
3. `generate`  The surface mesh; then `orient` makes the normals consistent over every part of a shell that hangs
               together across edges of two faces, pointing to the larger of the two faces of the solid.
4. `deck`      Element types (S8R by default for quadratic quadrilaterals, S4 for linear, S4R / S8 on request; the
               triangles left are S6 / S3), one *SHELL SECTION per body and thickness, *NODAL THICKNESS where the
               kernel reports a wall that tapers, and sets and surfaces for the named selections: a wall face gives
               a node set, an element set and a surface on the side of the shell that face is on (S1 = negative,
               S2 = positive), a rim gives a node set and a surface of shell edges (S3 to S6).

The section names a material that the deck does not define (SHELL_MATERIAL): the mesh deck has no materials, the
solver setup defines it under that name (CalculiX reads materials before sections wherever they stand).

gmsh and the kernel are imported inside the functions; the kernel only in the child process.
"""
from __future__ import annotations

import math
import os
import textwrap
import time
from typing import Any, Callable

import numpy as np

SHELL_MATERIAL = "MESH0_SHELL_MATERIAL"
# element name in the deck by formulation (GlobalMeshSettings.shell_formulation); triangles have one formulation
SHELL_TYPES = {"S8": {"default": "S8R", "reduced": "S8R", "full": "S8"}, "S4": {"default": "S4", "reduced": "S4R", "full": "S4"}}
EXTRACT_BUDGET_S = 120.0        # the mid-surfaces of all shell bodies of one job
ALG11_BUDGET_S = 60.0           # Algorithm 11 on request, meshing time; MESH0_SHELL_ALG11_BUDGET_S overrides
ALG11_BUDGET_ENV = "MESH0_SHELL_ALG11_BUDGET_S"
MATCH_RTOL = 1e-6               # the mid-surface in gmsh against the kernel: size, and centre as a fraction of the diagonal
MAPPED_ANGLES = (40.0, 140.0)   # corner angles (degrees) of a face that is mapped
MAPPED_OPPOSITE = 2.0           # longest / shortest of two opposite edges of a mapped face
NODAL_SPREAD = 0.01             # a wall whose thickness varies by more than this gets nodal thickness
CACHE: dict[str, Any] = {}      # the kernel's answer, kept for a retry of the same job in this process


def solver_type(ccx: str, formulation: str = "default") -> str:
    table = SHELL_TYPES.get(ccx)
    return table.get(formulation, table["default"]) if table else ccx


def alg11_budget() -> float:
    try:
        return max(0.0, float(os.environ.get(ALG11_BUDGET_ENV, ALG11_BUDGET_S)))
    except ValueError:
        return ALG11_BUDGET_S


def _g(x: float) -> str:
    return f"{x:.6g}"


def _names(tags: list[int], labels: dict[int, str]) -> str:
    shown = ", ".join(f"'{labels.get(t, f'Body {t}')}'" for t in tags[:5])
    return shown + (f" and {len(tags) - 5} more" if len(tags) > 5 else "")


# ----------------------------------------------------------------------------------------------
# the kernel's part (child process)
# ----------------------------------------------------------------------------------------------
def extract_in_kernel(path: str, rows: dict[str, list[dict[str, Any]]], diag: float, out_dir: str,
                      budget_s: float = EXTRACT_BUDGET_S) -> dict[int, dict[str, Any]]:
    """{body tag: {"status": "shell" | "refused", "entry": the body's thin_wall entry (report tags and words),
    "brep": the mid-surface as a BREP file, "map": geometry_kernel.shell_map.describe in report tags, "seconds"}} for
    the bodies of rows["bodies"], read from the BREP export of the model. Loads OCP; no gmsh."""
    from ..geometry_kernel import midsurface, shapes, shell_map, thinwall
    from . import sweep_report, thinwall_report

    t0 = time.monotonic()
    shape = shapes.read_brep(path)
    solids = shapes.subshapes(shape, "body")
    body_finder = sweep_report._Finder([{**b, "size": b["volume"]} for b in rows["bodies"]], "size", diag)
    face_finder = sweep_report._Finder(rows["faces"], "area", diag)
    edge_finder = sweep_report._Finder(rows["edges"], "length", diag)
    vertex_xyz = {int(v["tag"]): np.array(v["xyz"], dtype=float) for v in rows["vertices"]}
    by_tag = {int(b["tag"]): b for b in rows["bodies"]}
    out: dict[int, dict[str, Any]] = {}
    taken: set[int] = set()
    matched: list[tuple[int, Any]] = []
    for solid in solids:
        mp = shapes.mass_properties(solid, 3)
        tag = body_finder.find(list(by_tag), None, abs(mp["mass"]), mp["centroid"], taken)
        if tag is not None:
            taken.add(tag)
            matched.append((int(tag), solid))
    for tag, solid in matched:
        t1 = time.monotonic()
        body = by_tag[tag]
        left = budget_s - (t1 - t0)
        if left <= 0:
            out[tag] = {"status": "refused", "entry": thinwall_report.not_analysed("budget"), "seconds": 0.0}
            continue
        s_faces = shapes.subshapes(solid, "face")
        f_tags, f_taken, f_map = sorted(body["face_tags"]), set(), {}

        def face_tag(j: int) -> int | None:
            if j not in f_map:
                m = shapes.mass_properties(s_faces[j - 1], 2)
                guess = f_tags[j - 1] if len(f_tags) == len(s_faces) else None
                f_map[j] = face_finder.find(f_tags, guess, m["mass"], m["centroid"], f_taken)
                if f_map[j] is not None:
                    f_taken.add(f_map[j])
            return f_map[j]

        try:
            walls = thinwall.analyse_body(solid)
            mid_shape, mid = (None, None)
            if walls["class"] == "sheet":
                mid_shape, mid = midsurface.build(solid, walls, budget_s=max(0.5, min(midsurface.BUDGET_S, left)))
            entry = thinwall_report.entry(walls, mid, face_tag, None)
        except Exception as e:   # one body must not cost the others
            out[tag] = {"status": "refused", "entry": thinwall_report.not_analysed("error", f"{type(e).__name__}: {e}"), "seconds": 0.0}
            continue
        if mid_shape is None or not entry["entities_listed"]:
            if mid_shape is not None:
                entry = thinwall_report.not_analysed("body_not_found")
            out[tag] = {"status": "refused", "entry": entry, "seconds": round(time.monotonic() - t1, 3)}
            continue
        d = shell_map.describe(solid, mid_shape, mid, walls)
        # the body's edges and vertices in report tags
        s_edges = shapes.subshapes(solid, "edge")
        e_tags, e_taken = sorted(body["edge_tags"]), set()

        def edge_tag(k: int) -> int | None:
            m = shapes.mass_properties(s_edges[k - 1], 1)
            t = edge_finder.find(e_tags, None, m["mass"], m["centroid"], e_taken)
            if t is not None:
                e_taken.add(t)
            return t

        s_vertices = shapes.subshapes(solid, "vertex")
        v_tags = sorted(body["vertex_tags"])

        def vertex_tag(k: int) -> int | None:
            from ..geometry_kernel import _ocp as K

            p = K.BRep_Tool.Pnt_s(K.as_vertex(s_vertices[k - 1]))
            p = np.array([p.X(), p.Y(), p.Z()])
            best = min(v_tags, key=lambda t: float(np.linalg.norm(vertex_xyz[t] - p)), default=None)
            return best if best is not None and float(np.linalg.norm(vertex_xyz[best] - p)) <= MATCH_RTOL * diag else None

        lost = {"edge_faces": 0, "edges": 0, "vertices": 0}
        for f in d["faces"]:
            f["sides"] = {face_tag(int(o)): s for o, s in f["sides"].items()}
            f["origin_faces"] = [face_tag(int(o)) for o in f["origin_faces"]]
            mid_row = mid["faces"][f["index"] - 1]
            if mid_row.get("thickness_field"):      # a wall that tapers: the kernel's linear field (PR-D2)
                field = mid_row["thickness_field"]
                f["thickness_field"] = {"kind": field.get("kind", "linear"), "point": [float(x) for x in field["point"]], "value": float(field["value"]),
                                        "gradient": [float(x) for x in field["gradient"]],
                                        **{k: float(field[k]) for k in ("min", "max") if field.get(k) is not None}}
            if "thickness_samples" in mid_row:      # or the thickness at points of the face
                f["thickness_samples"] = [[float(x) for x in row] for row in mid_row["thickness_samples"]]
        edge_faces = {face_tag(int(o)): js for o, js in d["edge_faces"].items()}
        body_edges, body_vertices, edge_vertices = {}, {}, {}
        for k, js in d["body_edges"].items():
            t = edge_tag(int(k))
            if t is None:
                lost["edges"] += 1
            else:
                body_edges[t] = js
        for k, j in d["body_vertices"].items():
            t = vertex_tag(int(k))
            if t is None:
                lost["vertices"] += 1
            else:
                body_vertices[t] = j
        brep = os.path.join(out_dir, f"shell_body_{tag}.brep")
        shapes.write_brep(mid_shape, brep)
        out[tag] = {"status": "shell", "entry": entry, "brep": brep, "seconds": round(time.monotonic() - t1, 3),
                    "map": {"measures": d["measures"], "faces": d["faces"], "edges": d["edges"], "edge_faces": edge_faces,
                            "body_edges": body_edges, "body_vertices": body_vertices,
                            "unmapped": {"edge_faces": [face_tag(int(o)) for o in d["unmapped"]["edge_faces"]],
                                         "edges": len(d["unmapped"]["edges"]), "vertices": len(d["unmapped"]["vertices"])},
                            "lost": lost}}
    for tag in by_tag:
        out.setdefault(tag, {"status": "refused", "entry": thinwall_report.not_analysed("body_not_found"), "seconds": 0.0})
    return out


# ----------------------------------------------------------------------------------------------
# the plan of a shell job
# ----------------------------------------------------------------------------------------------
class Face:
    """One face of a mid-surface in the gmsh model."""

    def __init__(self, tag: int, body: int, row: dict[str, Any]):
        self.tag, self.body, self.index = int(tag), int(body), int(row["index"])
        self.thickness = float(row["thickness"])
        self.origin_faces = [int(o) for o in row["origin_faces"] if o is not None]
        self.sides = {int(o): int(s) for o, s in row["sides"].items() if o is not None}   # against the kernel's normal
        self.outer = int(row["outer"])
        self.point, self.normal = row["point"], row["normal"]
        self.samples = np.array(row["thickness_samples"], dtype=float) if row.get("thickness_samples") else None
        field = row.get("thickness_field")
        self.field = field if field and field.get("kind", "linear") == "linear" else None
        self.mesh_sign = 1          # the mesh normal against the kernel's normal (set by Plan.orient)
        self.rule = "frontal_quads"

    def tapers(self) -> bool:
        """The wall of this face varies by more than NODAL_SPREAD: by the kernel's field (its range over the face, or
        the slope the mesh will show) or by its samples."""
        if self.field is not None:
            lo, hi = self.field.get("min"), self.field.get("max")
            if lo is not None and hi is not None:
                return float(hi - lo) > NODAL_SPREAD * abs(float(self.field["value"]))
            return float(np.linalg.norm(self.field["gradient"])) > 0.0
        if self.samples is None or len(self.samples) < 2:
            return False
        t = self.samples[:, 3]
        return float(t.max() - t.min()) > NODAL_SPREAD * float(abs(t).mean())

    def thickness_at(self, xyz: np.ndarray) -> np.ndarray:
        """The wall thickness at points of the face. The kernel's linear field (value at a point and gradient, as
        geometry_kernel.midsurface.thickness_at reads it; kept inside its range, since a node may lie a rounding
        error outside the face), or the linear field through the kernel's samples (least squares; the nearest sample
        where the samples are not a linear field to 1e-6 of the thickness)."""
        if self.field is not None:
            t = float(self.field["value"]) + (xyz - np.asarray(self.field["point"], dtype=float)) @ np.asarray(self.field["gradient"], dtype=float)
            lo, hi = self.field.get("min"), self.field.get("max")
            return np.clip(t, lo, hi) if lo is not None and hi is not None else t
        s = self.samples
        A = np.hstack([s[:, :3] - s[:, :3].mean(axis=0), np.ones((len(s), 1))])
        coef, *_ = np.linalg.lstsq(A, s[:, 3], rcond=None)
        if float(np.abs(A @ coef - s[:, 3]).max()) <= 1e-6 * float(np.abs(s[:, 3]).max()):
            return np.hstack([xyz - s[:, :3].mean(axis=0), np.ones((len(xyz), 1))]) @ coef
        d = np.linalg.norm(xyz[:, None, :] - s[None, :, :3], axis=2)
        return s[np.argmin(d, axis=1), 3]


class Plan:
    """The shell bodies of a job: their faces in the gmsh model, the map from the solid's entities, and what the
    mesher did. See the module text for the order of the calls."""

    def __init__(self) -> None:
        self.bodies: dict[int, dict[str, Any]] = {}        # body tag -> {"name", "entry", "faces": [gmsh tags], "edges", ...}
        self.faces: dict[int, Face] = {}                   # gmsh face tag -> Face
        self.edges: dict[int, dict[str, Any]] = {}         # gmsh edge tag -> {"body", "uses", "faces": [gmsh face tags]}
        self.to_faces: dict[int, list[int]] = {}           # face of the solid (a wall side) -> mid faces
        self.to_edges_of_face: dict[int, list[int]] = {}   # face of the solid (a rim, a hole wall) -> mid edges
        self.to_edges: dict[int, list[int]] = {}           # edge of the solid -> mid edges
        self.to_vertex: dict[int, int] = {}                # vertex of the solid -> mid vertex
        self.body_faces: dict[int, list[int]] = {}         # body of the solid -> mid faces
        self.side_of: dict[str, dict[int, int]] = {}       # named selection -> {mid face: +1 | -1 (side of the kernel's normal)}
        self.unresolved: dict[str, int] = {}               # named selection -> entities without a counterpart
        self.mapped: list[int] = []
        # PR-D4: shells beside solids in one model. mixed: the job's solids stay in the model and are meshed as they
        # are; interfaces: every place a shell body touches another body, found before the shell's solid left the
        # model, with what it became (a *TIE, or the reason it is not one)
        self.mixed = False
        self.solids: list[int] = []
        self.interfaces: list[dict[str, Any]] = []
        self.tie_rows: list[dict[str, Any]] = []
        # PR-D4: instanced shell bodies. copies: meshed shell body -> [(copy body, its 3x4 motion, {dim: [copy
        # entity tags in the source's order]})]; the copies' mid-surfaces are in the model, hidden while gmsh meshes
        self.copies: dict[int, list[tuple[int, np.ndarray, dict[int, list[int]]]]] = {}
        self.copied: dict[str, int] = {"bodies": 0, "nodes": 0, "elements": 0}
        self._face_ids: dict[int, np.ndarray] = {}
        self._edge_lookup: dict[tuple[int, int], list[tuple[int, int]]] | None = None
        self._corners: np.ndarray | None = None
        self._quad: np.ndarray | None = None
        self.rules: dict[str, Any] = {}
        self.normals: dict[str, Any] = {}
        self.seconds: dict[str, float] = {}

    # ---- settings ----
    def entities_for(self, dim: int, tag: int) -> list[tuple[int, int]] | None:
        """Where an entity of the solid went on the mid-surface: [(dim, tag)], or None when it has no counterpart."""
        if dim == 3:
            return [(2, f) for f in self.body_faces[tag]] if tag in self.body_faces else None
        if dim == 2:
            if tag in self.to_faces:
                return [(2, f) for f in self.to_faces[tag]]
            return [(1, e) for e in self.to_edges_of_face[tag]] if tag in self.to_edges_of_face else None
        if dim == 1:
            return [(1, e) for e in self.to_edges[tag]] if tag in self.to_edges else None
        return [(0, self.to_vertex[tag])] if tag in self.to_vertex else None

    def remap(self, settings: Any, warnings: list[str]) -> Any:
        """The job's settings on the mid-surface model: named selections and sizing controls point at mid faces,
        edges and vertices; what cannot act on a shell is left out, by name. In a mixed model (PR-D4) an entity of a
        body that stays a solid keeps its reference (self.kept: the solid model's entities after the shell bodies
        left it); a face where a shell touches a solid keeps it and gets the shell's counterpart beside it."""
        from ..models import EntityRef

        kept = getattr(self, "kept", None) or {}

        def resolve(dim: int, tag: int) -> list[tuple[int, int]] | None:
            out = [(dim, tag)] if int(tag) in kept.get(int(dim), ()) else []
            got = self.entities_for(int(dim), int(tag))
            if got:
                out += [dt for dt in got if dt not in out]
            return out or None

        selections = []
        for sel in settings.named_selections:
            ents: dict[tuple[int, int], None] = {}
            lost = 0
            sides: dict[int, int] = {}
            for e in sel.entities:
                got = resolve(int(e.dim), int(e.tag))
                if got is None:
                    lost += 1
                    continue
                for dt in got:
                    ents.setdefault(dt, None)
                if e.dim == 2 and e.tag in self.to_faces:
                    for f in self.to_faces[e.tag]:
                        s = self.faces[f].sides.get(int(e.tag))
                        if s is not None:
                            # both sides of a wall in one selection: the first one named gives the side
                            sides.setdefault(f, s)
            if lost:
                self.unresolved[sel.name] = lost
                warnings.append(f"Named selection '{sel.name}': {lost} entit{'y has' if lost == 1 else 'ies have'} no counterpart on "
                                "the mid-surface (an edge across the wall, or a face that is neither a side of a wall nor a rim) "
                                f"and {'is' if lost == 1 else 'are'} left out of the shell deck.")
            self.side_of[sel.name] = sides
            selections.append(sel.model_copy(update={"entities": [EntityRef(dim=d, tag=t) for d, t in ents]}))
        controls = []
        for c in settings.sizing_controls:
            if not c.enabled or not c.entities:
                continue
            by_dim: dict[int, dict[int, None]] = {}
            lost = 0
            for e in c.entities:
                got = resolve(int(e.dim), int(e.tag))
                if got is None:
                    lost += 1
                    continue
                for d, t in got:
                    by_dim.setdefault(d, {}).setdefault(t, None)
            if lost:
                warnings.append(f"Sizing '{c.name}': {lost} entit{'y has' if lost == 1 else 'ies have'} no counterpart on the mid-surface.")
            for d, tags in sorted(by_dim.items(), reverse=True):
                upd: dict[str, Any] = {"kind": {3: "body", 2: "face", 1: "edge", 0: "vertex"}[d], "entities": [EntityRef(dim=d, tag=t) for t in tags]}
                if d != 1 or c.kind != "edge":
                    upd["num_divisions"] = None      # a division count belongs to the edge it was given for
                if len(by_dim) > 1:
                    upd["id"] = f"{c.id}_{d}"
                controls.append(c.model_copy(update=upd))
        if self.mixed:
            return self._remap_mixed(settings, selections, controls, kept, warnings)
        dropped = []
        if any(c.enabled for c in settings.inflation_controls):
            dropped.append("inflation layers")
        if settings.virtual_topology:
            dropped.append("virtual topology")
        if dropped:
            warnings.append(f"{' and '.join(dropped).capitalize()} {'do' if len(dropped) > 1 or dropped[0].endswith('s') else 'does'} "
                            "not act on a shell mesh and "
                            f"{'were' if len(dropped) > 1 or dropped[0].endswith('s') else 'was'} left out.")
        gs = settings.global_settings.model_copy(update={"element_type": "surface_quad", "wrap": False})
        return settings.model_copy(update={"global_settings": gs, "named_selections": selections, "sizing_controls": controls,
                                           "inflation_controls": [], "virtual_topology": [], "bodies": [], "hex_methods": [],
                                           "partitions": [], "body_methods": []})

    def _remap_mixed(self, settings: Any, selections: list[Any], controls: list[Any], kept: dict[int, set[int]],
                     warnings: list[str]) -> Any:
        """The rest of the settings of a mixed model: what acts on the solids stays when every entity it names is still
        a solid's; inflation layers and virtual topology on a shell body's entities are left out, by name."""
        inflation = []
        for c in settings.inflation_controls:
            if not c.enabled or all(int(e.tag) in kept.get(int(e.dim), ()) for e in c.entities):
                inflation.append(c)
            else:
                warnings.append(f"Inflation '{c.name}' names entities of a body set to \"Shell\": a shell has no layers, the control was left out.")
        virtual = []
        for v in settings.virtual_topology:
            if all(int(t) in kept.get(int(v.dim), ()) for t in v.tags):
                virtual.append(v)
            else:
                warnings.append(f"Virtual topology '{v.name}' names entities of a body set to \"Shell\" and was left out.")
        hex_methods = [h.model_copy(update={"bodies": [e for e in h.bodies if int(e.tag) in kept.get(3, ())]}) for h in settings.hex_methods]
        gs = settings.global_settings.model_copy(update={"wrap": False})
        return settings.model_copy(update={"global_settings": gs, "named_selections": selections, "sizing_controls": controls,
                                           "inflation_controls": inflation, "virtual_topology": virtual,
                                           "hex_methods": [h for h in hex_methods if h.bodies], "body_methods": []})

    def physical_groups(self) -> None:
        """One physical group per shell body (the .msh and the formats derived from it name the bodies by them)."""
        import gmsh

        for b in sorted(self.bodies):
            gmsh.model.addPhysicalGroup(2, self.body_faces[b], name=f"Shell_{self.bodies[b]['name']}")

    # ---- quad rules ----
    def set_rules(self, settings: Any, sizes: dict[str, Any], log: Callable[..., None], recombination_fallback: bool = False) -> None:
        """After sizing.apply_global: the algorithm of every face and the mapped faces. With algorithm_2d
        "packing_parallelograms" the job's own choice stands on every face. In a mixed model (PR-D4) the rules are set
        on the shell faces alone, face by face (the solids' faces keep the job's algorithm, and are not recombined)."""
        import gmsh

        gs = settings.global_settings
        if self.mixed:
            # the solid job's options do not recombine; the shell faces are recombined one by one, with Blossom (the
            # simple algorithm after a Blossom crash, as in a shell job)
            sizes["recombination"] = "simple" if recombination_fallback else "blossom"
            gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 0 if recombination_fallback else 1)
            for tag in self.faces:
                gmsh.model.mesh.setRecombine(2, tag)
        self.rules = {"requested": gs.algorithm_2d, "method": "mapped_then_frontal_quads", "mapped_faces": 0, "curved_faces": 0,
                      "recombination": sizes.get("recombination")}
        if gs.algorithm_2d == "packing_parallelograms" and not self.mixed:
            self.rules["method"] = "packing_parallelograms"
            for f in self.faces.values():
                f.rule = "packing_parallelograms"
            return
        if self.mixed:
            for tag in self.faces:
                gmsh.model.mesh.setAlgorithm(2, tag, 8)
        else:
            gmsh.option.setNumber("Mesh.Algorithm", 8)     # Algorithm 11 never runs in this process (see generate)
        for tag, f in self.faces.items():
            if gmsh.model.getType(2, tag) != "Plane":
                gmsh.model.mesh.setAlgorithm(2, tag, 6)
                f.rule = "frontal_triangles_blossom"
                self.rules["curved_faces"] += 1
        self.mapped = self._map_faces(settings, sizes)
        for tag in self.mapped:
            self.faces[tag].rule = "mapped"
        self.rules["mapped_faces"] = len(self.mapped)
        log(f"Shell quad rules: {len(self.mapped)} mapped face(s), {len(self.faces) - len(self.mapped)} with frontal quads and Blossom "
            f"({self.rules['curved_faces']} curved)")

    def _map_faces(self, settings: Any, sizes: dict[str, Any]) -> list[int]:
        """Mark the four-sided faces transfinite, with division counts that agree along every chain of opposite
        edges. Returns the faces marked. Not with refinement regions or proximity sizing (a mapped face cannot
        grade inside), and not for a face or an edge that carries a vertex control."""
        import gmsh

        gs = settings.global_settings
        if any(getattr(r, "enabled", True) for r in settings.refinement_regions) or gs.capture_proximity:
            return []
        hmax, hmin = float(sizes["hmax"]), float(sizes["effective_min"])
        face_size: dict[int, float] = {}
        edge_size: dict[int, float] = {}
        edge_count: dict[int, int] = {}
        pinned: set[int] = set()        # vertices with a local size
        for c in settings.sizing_controls:
            if not c.enabled:
                continue
            size = max(float(c.element_size), hmin * 0.1)
            for e in c.entities:
                if c.kind == "face" and e.dim == 2:
                    face_size[e.tag] = min(face_size.get(e.tag, hmax), size)
                elif c.kind == "edge" and e.dim == 1:
                    if c.num_divisions:
                        edge_count[e.tag] = int(c.num_divisions)
                    else:
                        edge_size[e.tag] = min(edge_size.get(e.tag, hmax), size)
                elif c.kind == "vertex" and e.dim == 0:
                    pinned.add(e.tag)
        per_circle = float(gmsh.option.getNumber("Mesh.MeshSizeFromCurvature"))

        def turn(e: int) -> float:
            """The angle the edge's tangent turns through, from 9 samples."""
            lo, hi = gmsh.model.getParametrizationBounds(1, e)
            us = np.linspace(lo[0], hi[0], 9)
            d = np.array(gmsh.model.getDerivative(1, e, us.tolist())).reshape(-1, 3)
            d /= np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 1e-300)
            return float(np.arccos(np.clip(np.einsum("ij,ij->i", d[:-1], d[1:]), -1.0, 1.0)).sum())

        candidates: dict[int, list[int]] = {}       # face -> its four edges in loop order
        corners_of: dict[int, list[int]] = {}
        for tag in self.faces:
            b = gmsh.model.getBoundary([(2, tag)], combined=False, oriented=False, recursive=False)
            es = [abs(int(t)) for _, t in b]
            if len(es) != 4 or len(set(es)) != 4 or gmsh.model.mesh.getEmbedded(2, tag):
                continue
            ends = {}
            for e in es:
                vs = [int(t) for _, t in gmsh.model.getBoundary([(1, e)], combined=False, oriented=False)]
                if len(vs) != 2 or vs[0] == vs[1]:
                    break
                ends[e] = vs
            if len(ends) != 4 or len({v for vs in ends.values() for v in vs}) != 4 or pinned & {v for vs in ends.values() for v in vs}:
                continue
            # walk the loop: e0, the edge that shares e0's second vertex, and so on
            loop, at = [es[0]], ends[es[0]][1]
            corners = [ends[es[0]][0], at]
            while len(loop) < 4:
                nxt = next((e for e in es if e not in loop and at in ends[e]), None)
                if nxt is None:
                    break
                loop.append(nxt)
                at = ends[nxt][0] if ends[nxt][1] == at else ends[nxt][1]
                corners.append(at)
            if len(loop) != 4 or corners[4] != corners[0]:
                continue
            xyz = np.array([gmsh.model.getValue(0, v, []) for v in corners[:4]])
            lengths = [float(gmsh.model.occ.getMass(1, e)) for e in loop]
            if (max(lengths[0], lengths[2]) > MAPPED_OPPOSITE * min(lengths[0], lengths[2])
                    or max(lengths[1], lengths[3]) > MAPPED_OPPOSITE * min(lengths[1], lengths[3])):
                continue
            ok = True
            for k in range(4):
                a, o, c = xyz[k - 1], xyz[k], xyz[(k + 1) % 4]
                u, v = a - o, c - o
                cosang = float(np.dot(u, v) / max(np.linalg.norm(u) * np.linalg.norm(v), 1e-300))
                ang = math.degrees(math.acos(max(-1.0, min(1.0, cosang))))
                ok = ok and MAPPED_ANGLES[0] <= ang <= MAPPED_ANGLES[1]
            if ok:
                candidates[tag] = loop
                corners_of[tag] = corners[:4]
        if not candidates:
            return []
        # chains of opposite edges share one division count
        parent: dict[int, int] = {}

        def root(e: int) -> int:
            parent.setdefault(e, e)
            while parent[e] != e:
                parent[e] = parent[parent[e]]
                e = parent[e]
            return e

        for loop in candidates.values():
            parent[root(loop[0])] = root(loop[2])
            parent[root(loop[1])] = root(loop[3])
        users: dict[int, list[int]] = {}
        for tag in self.faces:
            for _, e in gmsh.model.getBoundary([(2, tag)], combined=False, oriented=False, recursive=False):
                users.setdefault(abs(int(e)), []).append(tag)
        counts: dict[int, int] = {}
        fixed: dict[int, int] = {}
        for e in list(parent):
            h = min([edge_size.get(e, hmax)] + [face_size.get(f, hmax) for f in users.get(e, [])])
            length = float(gmsh.model.occ.getMass(1, e))
            n = max(1, int(math.ceil(length / max(h, 1e-300) - 1e-9)))
            if gs.capture_curvature and per_circle > 0:
                n = max(n, int(math.ceil(turn(e) / (2.0 * math.pi) * per_circle - 1e-9)))
            r = root(e)
            counts[r] = max(counts.get(r, 1), n)
            if e in edge_count:
                fixed[r] = max(fixed.get(r, 0), edge_count[e])
        for e in list(parent):
            r = root(e)
            gmsh.model.mesh.setTransfiniteCurve(e, fixed.get(r, counts[r]) + 1)
        for tag in candidates:
            gmsh.model.mesh.setTransfiniteSurface(tag, cornerTags=corners_of[tag])
            gmsh.model.mesh.setRecombine(2, tag)
        return sorted(candidates)

    # ---- meshing ----
    def generate(self, settings: Any, log: Callable[..., None], warnings: list[str], scratch: str | None,
                 announce: Callable[..., None] | None = None) -> None:
        """The surface mesh of the mid-surfaces. Algorithm 11 on request first (child process, one thread, time
        budget); a mapped face that gmsh refuses sends its job back to frontal quads on every face."""
        import gmsh

        t0 = time.monotonic()
        gs = settings.global_settings
        if gs.algorithm_2d == "quasi_structured_quad" and self.mixed:
            self.rules["quasi_structured"] = {"used": False, "reason": "the model has solids beside the shells"}
            warnings.append("The quasi-structured quad mesher (gmsh Algorithm 11) is not used in a model with shells beside solids: the "
                            "shells were meshed with mapped faces and frontal quads.")
        elif gs.algorithm_2d == "quasi_structured_quad":
            why = self._quasi_structured(gs, log, scratch)
            if why is None:
                self.seconds["mesh"] = round(time.monotonic() - t0, 3)
                return
            self.rules["quasi_structured"] = {"used": False, "reason": why}
            warnings.append(f"The quasi-structured quad mesher (gmsh Algorithm 11) was asked for and not used: {why}. The shell was "
                            "meshed with mapped faces and frontal quads instead.")
        try:
            gmsh.model.mesh.generate(2)
        except Exception as e:
            if not self.mapped:
                raise
            log(f"Mapped shell faces refused by gmsh ({e}); meshing every face with frontal quads", "warning")
            gmsh.model.mesh.clear()
            if self.mixed:      # the solids' own constraints stay; the shell faces lose theirs and are set again
                shell_edges = sorted({abs(int(t)) for f in self.faces for _, t in
                                      gmsh.model.getBoundary([(2, f)], combined=False, oriented=False, recursive=False)})
                gmsh.model.mesh.removeConstraints([(2, f) for f in self.faces] + [(1, e) for e in shell_edges])
                for tag in self.faces:
                    gmsh.model.mesh.setRecombine(2, tag)
                    gmsh.model.mesh.setAlgorithm(2, tag, 8)
            else:
                gmsh.model.mesh.removeConstraints()
            for tag, f in self.faces.items():
                if gmsh.model.getType(2, tag) != "Plane":
                    gmsh.model.mesh.setAlgorithm(2, tag, 6)
                if f.rule == "mapped":
                    f.rule = "frontal_quads" if gmsh.model.getType(2, tag) == "Plane" else "frontal_triangles_blossom"
            self.rules["mapped_refused"] = str(e)[:200]
            self.rules["mapped_faces"] = 0
            self.mapped = []
            gmsh.model.mesh.generate(2)
        self.seconds["mesh"] = round(time.monotonic() - t0, 3)

    def _quasi_structured(self, gs: Any, log: Callable[..., None], scratch: str | None) -> str | None:
        """Algorithm 11 in a fork of this process. Returns None when its mesh is in the model, else the reason."""
        import gmsh

        from . import crash_guard

        if gs.deterministic:
            return "it is not repeatable, so a deterministic job does not use it"
        if not crash_guard.can_fork():
            return "it runs only in a child process, which this system cannot start"
        budget = alg11_budget()

        def child() -> dict[str, Any]:
            crash_guard._one_thread()
            gmsh.model.mesh.removeConstraints()     # no mapped faces, no per-face algorithm
            gmsh.option.setNumber("Mesh.Algorithm", 11)
            gmsh.option.setNumber("Mesh.RecombineAll", 1)
            gmsh.option.setNumber("Mesh.QuadqsSizemapMethod", 0)
            gmsh.model.mesh.generate(2)
            nodes, elements = [], []
            for dim, tag in gmsh.model.getEntities():
                if dim > 2:
                    continue
                nt, xyz, par = gmsh.model.mesh.getNodes(dim, tag, includeBoundary=False, returnParametricCoord=True)
                nt = np.asarray(nt, dtype=np.int64)
                if len(nt):
                    par = np.asarray(par, dtype=float)
                    nodes.append((dim, tag, nt, np.asarray(xyz, dtype=float).reshape(-1, 3),
                                  par if dim in (1, 2) and len(par) == dim * len(nt) else np.zeros(0)))
                et, tg, nd = gmsh.model.mesh.getElements(dim, tag)
                for e, t, n in zip(et, tg, nd):
                    if len(t):
                        elements.append((dim, tag, int(e), len(t), np.asarray(n, dtype=np.int64)))
            return {"bodies": [], "nodes": nodes, "elements": elements}

        out = crash_guard.in_child(child, budget, scratch)
        if not out.ok:
            if out.status == "timeout":
                return f"it did not finish within its time budget of {_g(budget)} s"
            if out.status == "signal":
                return f"it crashed (signal {out.signal})"
            return f"it failed ({out.error})"
        n2 = sum(n for dim, _, _, n, _ in out.value["elements"] if dim == 2)
        if not n2:
            return "it made no elements"
        crash_guard._merge([out.value], scratch)
        for f in self.faces.values():
            f.rule = "quasi_structured"
        self.mapped = []
        self.rules.update(method="quasi_structured", mapped_faces=0, quasi_structured={"used": True, "seconds": round(out.seconds, 2)})
        log(f"Shell meshed with gmsh Algorithm 11 in a child process ({out.seconds:.1f} s, {n2:,} elements)")
        return None

    # ---- normals ----
    def orient(self, log: Callable[..., None], warnings: list[str]) -> None:
        """Make the element normals consistent over every patch of faces that hang together across edges of two
        faces, and point each patch to the larger face of the solid (Face.outer of its largest face). gmsh gives
        all elements of a face one direction, so whole faces are reversed."""
        import gmsh

        def elements(tag: int) -> list[np.ndarray]:
            out = []
            ets, _, nds = gmsh.model.mesh.getElements(2, tag)
            for et, nd in zip(ets, nds):
                nn = int(gmsh.model.mesh.getElementProperties(int(et))[3])
                corners = int(gmsh.model.mesh.getElementProperties(int(et))[5])
                out.append(np.asarray(nd, dtype=np.int64).reshape(-1, nn)[:, :corners])
            return out

        elems = {tag: elements(tag) for tag in self.faces}
        xyz_cache: dict[int, np.ndarray] = {}

        def xyz(n: int) -> np.ndarray:
            if n not in xyz_cache:
                xyz_cache[n] = np.asarray(gmsh.model.mesh.getNode(int(n))[0], dtype=float)
            return xyz_cache[n]

        # the mesh normal of every face against the kernel's normal
        for tag, f in self.faces.items():
            rows = next((c for c in elems[tag] if len(c)), None)
            if rows is None or f.normal is None:
                continue
            p = np.array([xyz(n) for n in rows[0]])
            n_el = np.cross(p[1] - p[0], p[2] - p[0])
            c = p.mean(axis=0)
            cad_c = np.asarray(gmsh.model.getNormal(tag, gmsh.model.getParametrization(2, tag, c.tolist())))
            cad_p = np.asarray(gmsh.model.getNormal(tag, gmsh.model.getParametrization(2, tag, list(f.point))))
            f.mesh_sign = (1 if float(np.dot(n_el, cad_c)) >= 0 else -1) * (1 if float(np.dot(cad_p, f.normal)) >= 0 else -1)

        def direction(tag: int, a: int, b: int) -> int:
            """+1 when an element of the face runs a -> b along one of its sides, -1 for b -> a, 0 when none has it."""
            for c in elems[tag]:
                k = c.shape[1]
                for i in range(k):
                    if np.any((c[:, i] == a) & (c[:, (i + 1) % k] == b)):
                        return 1
                    if np.any((c[:, i] == b) & (c[:, (i + 1) % k] == a)):
                        return -1
            return 0

        # neighbours across manifold edges: relation +1 (consistent as meshed) or -1
        links: dict[int, list[tuple[int, int]]] = {tag: [] for tag in self.faces}
        for e, row in self.edges.items():
            if row["uses"] != 2 or len(row["faces"]) != 2:
                continue
            _, _, nd = gmsh.model.mesh.getElements(1, e)
            if not len(nd) or len(nd[0]) < 2:
                continue
            a, b = int(nd[0][0]), int(nd[0][1])
            fa, fb = row["faces"]
            da, db = direction(fa, a, b), direction(fb, a, b)
            if da and db:
                rel = 1 if da != db else -1     # consistent neighbours run a shared edge in opposite directions
                links[fa].append((fb, rel))
                links[fb].append((fa, rel))
        flip: dict[int, bool] = {}
        patches = conflicts = 0
        area = {tag: float(gmsh.model.occ.getMass(2, tag)) for tag in self.faces}
        for seed in sorted(self.faces, key=lambda t: (-area[t], t)):
            if seed in flip:
                continue
            patches += 1
            f = self.faces[seed]
            flip[seed] = f.mesh_sign * f.outer < 0
            stack = [seed]
            while stack:
                a = stack.pop()
                for b, rel in links[a]:
                    want = flip[a] if rel > 0 else not flip[a]
                    if b not in flip:
                        flip[b] = want
                        stack.append(b)
                    elif flip[b] != want:
                        conflicts += 1
        turned = sorted(t for t, v in flip.items() if v)
        if turned:
            gmsh.model.mesh.reverse([(2, t) for t in turned])
            for t in turned:
                self.faces[t].mesh_sign *= -1
        self.normals = {"patches": patches, "faces_reversed": len(turned), "conflicts": conflicts // 2,
                        "rule": "consistent across every edge of two faces; each patch points to the larger face of the solid"}
        if conflicts:
            warnings.append("The shell normals could not be made consistent everywhere: the mid-surface has a patch that cannot "
                            "be oriented (a twisted band).")
        log(f"Shell normals: {patches} patch(es), {len(turned)} face(s) reversed")

    # ---- deck ----
    def _signs_from_deck(self, coords: np.ndarray) -> None:
        """Measure every face's mesh normal against the kernel's normal again, on the elements as the deck writes them.
        In a model with solids, steps after `orient` can mesh a face again (the sliver repair re-meshes a region,
        gmsh turns surface meshes to their CAD face when it meshes volumes): S1 / S2 must follow the elements that
        are written, not the ones that were oriented."""
        import gmsh

        for tag, f in self.faces.items():
            ids = self._face_ids.get(tag)
            if ids is None or not len(ids) or f.normal is None:
                continue
            c = self._corners[int(ids[0])]
            p = coords[c[c >= 0]]
            if len(p) < 3:
                continue
            n_el = np.cross(p[1] - p[0], p[2] - p[0])
            centre = p.mean(axis=0)
            try:
                cad_c = np.asarray(gmsh.model.getNormal(tag, gmsh.model.getParametrization(2, tag, centre.tolist())))
                cad_p = np.asarray(gmsh.model.getNormal(tag, gmsh.model.getParametrization(2, tag, list(f.point))))
            except Exception:
                continue
            f.mesh_sign = (1 if float(np.dot(n_el, cad_c)) >= 0 else -1) * (1 if float(np.dot(cad_p, f.normal)) >= 0 else -1)

    def positive_side(self, face: int, origin: int) -> bool | None:
        """Whether the face `origin` of the solid lies on the positive side (the side the normals point to) of the
        shell elements of mid face `face`."""
        s = self.faces[face].sides.get(origin)
        return None if s is None else s * self.faces[face].mesh_sign > 0

    def edge_surface(self, curves: list[int]) -> list[tuple[int, int]]:
        """[(deck element id, label S3..S6)] of the shell element edges on these mid edges (after `deck`)."""
        import gmsh

        if self._edge_lookup is None:
            self._edge_lookup = {}
            for eid in np.nonzero(self._is_shell)[0].tolist():
                k = 4 if self._quad[eid] else 3
                c = self._corners[eid]
                for i in range(k):
                    a, bb = int(c[i]), int(c[(i + 1) % k])
                    self._edge_lookup.setdefault((a, bb) if a < bb else (bb, a), []).append((eid + 1, i + 3))
        out: dict[tuple[int, int], None] = {}
        for e in curves:
            ets, _, nds = gmsh.model.mesh.getElements(1, e)
            for et, nd in zip(ets, nds):
                nn = int(gmsh.model.mesh.getElementProperties(int(et))[3])
                ends = self._lut[np.asarray(nd, dtype=np.int64).reshape(-1, nn)[:, :2]]
                for a, bb in ends.tolist():
                    for hit in self._edge_lookup.get((a, bb) if a < bb else (bb, a), []):
                        out.setdefault(hit, None)
        return sorted(out)

    def face_surface(self, faces: list[int], origin: int | None = None, side: int | None = None) -> list[tuple[int, int]]:
        """[(deck element id, S1 | S2)] of the shell elements of these mid faces, on the side of the solid's face
        `origin` (or on side +1 / -1 of the kernel's normal); after `deck`."""
        out = []
        for t in faces:
            s = self.faces[t].sides.get(int(origin)) if origin is not None else side
            positive = True if s is None else s * self.faces[t].mesh_sign > 0
            out += [(int(e) + 1, 2 if positive else 1) for e in self._face_ids.get(t, [])]
        return out

    def deck(self, blocks: list[dict[str, Any]], coords: np.ndarray, lut: np.ndarray, groups: dict[str, Any],
             labels: dict[int, str], formulation: str, base: int = 0, elem_body: np.ndarray | None = None) -> dict[str, Any]:
        """Everything of the deck that is the shell's own, from the collected mesh (mesh_worker._collect_mesh):
        {"elem_body", "elem_thickness", "per_body", "element_sets", "node_sets", "surfaces", "sections", "nodal_thickness",
        "comments", "summary"}. Element ids are 1-based deck ids, node ids 1-based. In a mixed model (PR-D4) the blocks
        hold the solids' elements too: only the 2D blocks are the shell's, the shell bodies are numbered from `base`
        on (after the solid bodies) and `elem_body` (the solids' numbers) is filled in for the shell elements."""
        import gmsh

        n_elem = sum(len(b["tags"]) for b in blocks)
        shell_blocks = [b for b in blocks if b["dim"] == 2]
        order = sorted(self.bodies)
        elem_face = np.zeros(n_elem, dtype=np.int64)
        index = {b["gmsh_type"]: (b["tags"], b["offset"]) for b in shell_blocks}
        face_ids: dict[int, np.ndarray] = {}
        for tag in self.faces:
            ids = []
            ets, tgs, _ = gmsh.model.mesh.getElements(2, tag)
            for et, tg in zip(ets, tgs):
                if int(et) not in index:
                    continue
                tags, off = index[int(et)]
                tg = np.asarray(tg, dtype=np.int64)
                pos = np.clip(np.searchsorted(tags, tg), 0, max(len(tags) - 1, 0))
                ok = tags[pos] == tg
                ids.append(off + pos[ok])
            face_ids[tag] = np.sort(np.concatenate(ids)) if ids else np.zeros(0, dtype=np.int64)
            elem_face[face_ids[tag]] = tag
        body_index = {b: base + i for i, b in enumerate(order)}
        elem_body = np.zeros(n_elem, dtype=np.uint16) if elem_body is None else elem_body
        elem_thickness = np.zeros(n_elem, dtype=np.float32)
        for tag, f in self.faces.items():
            elem_body[face_ids[tag]] = body_index[f.body]
            elem_thickness[face_ids[tag]] = f.thickness
        # corner connectivity, deck order
        corners = np.full((n_elem, 4), -1, dtype=np.int64)
        quad = np.zeros(n_elem, dtype=bool)
        is_shell = np.zeros(n_elem, dtype=bool)
        for b in shell_blocks:
            c = b["conn"][:, : b["corners"]]
            corners[b["offset"]: b["offset"] + len(c), : c.shape[1]] = c
            quad[b["offset"]: b["offset"] + len(c)] = b["corners"] == 4
            is_shell[b["offset"]: b["offset"] + len(c)] = True
        self._face_ids, self._corners, self._quad, self._is_shell, self._edge_lookup = face_ids, corners, quad, is_shell, None
        self._lut = lut
        self._signs_from_deck(coords)

        element_sets: dict[str, np.ndarray] = {}
        node_sets: dict[str, np.ndarray] = {}
        surfaces: dict[str, list[tuple[int, int]]] = {}
        sections: list[dict[str, Any]] = []
        nodal: dict[int, float] = {}
        comments: list[str] = []
        per_body: list[dict[str, Any]] = []
        rows: list[dict[str, Any]] = []
        for b in order:
            body = self.bodies[b]
            name = labels.get(b, f"Body {b}")
            ids = np.nonzero((elem_body == body_index[b]) & is_shell)[0]
            element_sets[f"BODY_{name}"] = ids + 1
            shell = body["entry"]["shell"]
            regions: dict[float, list[int]] = {}
            tapered: list[int] = []
            for tag in body["faces"]:
                if self.faces[tag].tapers():
                    tapered.append(tag)
                else:
                    regions.setdefault(self.faces[tag].thickness, []).append(tag)
            table = []
            for k, (t, faces) in enumerate(sorted(regions.items()), start=1):
                key = f"SHELL_{name}_T{k}"
                element_sets[key] = np.sort(np.concatenate([face_ids[f] for f in faces])) + 1
                sections.append({"elset": key, "thickness": float(t), "material": SHELL_MATERIAL, "nodal": False,
                                 "comment": f"'{name}': wall {_g(t)}, {len(faces)} face{'s' if len(faces) != 1 else ''} of the mid-surface"})
                table.append({"elset": key, "thickness": float(t), "faces": len(faces), "elements": int(len(element_sets[key])),
                              "area": float(sum(gmsh.model.occ.getMass(2, f) for f in faces)), "nodal": False})
            for k, tag in enumerate(tapered, start=1):
                f = self.faces[tag]
                key = f"SHELL_{name}_N{k}"
                element_sets[key] = face_ids[tag] + 1
                nt, xyz, _ = gmsh.model.mesh.getNodes(2, tag, includeBoundary=True)
                node_ids = lut[np.asarray(nt, dtype=np.int64)]
                keep = node_ids >= 0
                values = f.thickness_at(np.asarray(xyz, dtype=float).reshape(-1, 3)[keep])
                for n, t in zip((node_ids[keep] + 1).tolist(), values.tolist()):
                    nodal[int(n)] = float(t)
                sections.append({"elset": key, "thickness": float(f.thickness), "material": SHELL_MATERIAL, "nodal": True,
                                 "comment": f"'{name}': tapered wall {_g(float(values.min()))} to {_g(float(values.max()))}, thickness per node"})
                table.append({"elset": key, "thickness": float(f.thickness), "thickness_min": float(values.min()),
                              "thickness_max": float(values.max()), "faces": 1, "elements": int(len(face_ids[tag])),
                              "area": float(gmsh.model.occ.getMass(2, tag)), "nodal": True})
            n_quads = int(quad[ids].sum())
            delta = shell.get("mass_delta_percent")
            comments.append(f"Shell '{name}': mid-surface of the solid, {len(body['faces'])} face{'s' if len(body['faces']) != 1 else ''}, "
                            f"wall {', '.join(_g(r['thickness']) for r in shell['thickness_table'])}; area x thickness is "
                            f"{delta:+.4f} % of the solid's volume ({_g(shell['shell_volume'])} against {_g(shell['volume'])})")
            row = {"tag": b, "name": name, "elements": int(len(ids)), "method": "shell", "quads": n_quads,
                   "quad_fraction": n_quads / len(ids) if len(ids) else 0.0, "thickness": shell.get("thickness"),
                   "sections": table, "faces": len(body["faces"]), "area": shell["area"], "volume": shell["volume"],
                   "shell_volume": shell["shell_volume"], "mass_delta_percent": delta, "free_edges": shell["free_edges"],
                   "junction_edges": shell["junction_edges"], "thickness_table": shell["thickness_table"],
                   "edge_faces": body["entry"].get("edge_faces", []), "unpaired_faces": body["entry"].get("unpaired_faces", [])}
            per_body.append({k: row[k] for k in ("tag", "name", "elements", "method", "quad_fraction", "thickness", "mass_delta_percent")})
            rows.append(row)

        # sets and surfaces of the named selections
        shell_edges = self.edge_surface

        by_name: dict[str, dict[int, list[int]]] = {}
        for s in groups["selections"]:
            by_name.setdefault(s["name"], {}).setdefault(int(s["dim"]), []).extend(int(t) for t in s["tags"])
        selections = []
        for name, by_dim in by_name.items():
            nodes = []
            for dim, tags in by_dim.items():
                for t in tags:
                    nt, _, _ = gmsh.model.mesh.getNodes(dim, t, includeBoundary=True)
                    ids = lut[np.asarray(nt, dtype=np.int64)]
                    nodes.append(ids[ids >= 0] + 1)
            node_sets[name] = np.unique(np.concatenate(nodes)) if nodes else np.zeros(0, dtype=np.int64)
            surf: list[tuple[int, int]] = []
            sides_used: set[str] = set()
            faces = [t for t in by_dim.get(2, []) if t in self.faces]
            if faces:
                element_sets[name] = np.sort(np.concatenate([face_ids[t] for t in faces])) + 1
                for t in faces:
                    s = self.side_of.get(name, {}).get(t)
                    positive = True if s is None else s * self.faces[t].mesh_sign > 0
                    sides_used.add("positive" if positive else "negative")
                    surf += [(int(e) + 1, 2 if positive else 1) for e in face_ids[t]]
            if by_dim.get(1):
                edges = shell_edges(by_dim[1])
                if edges:
                    sides_used.add("edges")
                surf += edges
            if surf:
                surfaces[name] = surf
            selections.append({"name": name, "nodes": int(len(node_sets[name])), "elements": int(len(element_sets.get(name, []))),
                               "surface": sorted(sides_used), "unresolved": int(self.unresolved.get(name, 0))})
        comments.append(f"Shell sections name the material {SHELL_MATERIAL}: define *MATERIAL, NAME={SHELL_MATERIAL} in the solver setup "
                        "(the mesh deck has no materials). Surfaces of shell faces: S1 is the negative side, S2 the positive side "
                        "(the side the element normals point to); S3 to S6 are element edges.")
        n_quads = int(quad.sum())
        n_shell = int(is_shell.sum())
        summary = {"bodies": rows, "elements": n_shell, "quads": n_quads, "triangles": n_shell - n_quads,
                   "quad_fraction": n_quads / n_shell if n_shell else 0.0, "rules": self.rules, "normals": self.normals,
                   "face_rules": {r: sum(1 for f in self.faces.values() if f.rule == r) for r in sorted({f.rule for f in self.faces.values()})},
                   "material": SHELL_MATERIAL, "formulation": formulation, "selections": selections,
                   "nodal_thickness_nodes": len(nodal), "seconds": dict(self.seconds)}
        return {"elem_body": elem_body, "elem_thickness": elem_thickness, "per_body": per_body, "element_sets": element_sets,
                "node_sets": node_sets, "surfaces": surfaces, "sections": sections,
                "nodal_thickness": sorted(nodal.items()),
                "comments": [line for c in comments for line in textwrap.wrap(c, 120, subsequent_indent="   ")], "summary": summary}


    def surface_counts(self, order: int) -> tuple[int, int]:
        """(elements, nodes) of the shell bodies from their surface mesh (linear), with every copy of an instanced shell
        counted: an estimate's numbers. Quadratic: one more node per element edge (edges ~ nodes + elements)."""
        import gmsh

        n_el = n_nd = 0
        for b, row in self.bodies.items():
            if row.get("mesh_of") is not None:
                continue
            k = 1 + len(self.copies.get(b, []))
            el = sum(len(t) for f in row["faces"] for t in gmsh.model.mesh.getElements(2, f)[1])
            nd = len({int(n) for f in row["faces"] for n in gmsh.model.mesh.getNodes(2, f, includeBoundary=True)[0]})
            n_el += k * el
            n_nd += k * (nd if order == 1 else 2 * nd + el)
        return n_el, n_nd

    # ---- instanced shells (PR-D4) ----
    def copy_meshes(self, log: Callable[..., None], scratch: str | None = None) -> dict[str, int]:
        """Write the final mesh of every meshed shell body onto the mid-surfaces of the bodies that carry it (moved by
        their motion, same parametric coordinates, same node order, so the normals agree), then show them. One MSH
        file merged into the model, as worker/instancing.copy_meshes does for solids."""
        import tempfile

        import gmsh

        from . import instancing

        done = {"bodies": 0, "nodes": 0, "elements": 0}
        if not self.copies:
            return done
        t0 = time.monotonic()
        stale = [(d, int(t)) for cs in self.copies.values() for _, _, ents in cs for d in (2, 1, 0) for t in ents[d]]
        gmsh.model.mesh.clear(sorted(stale, reverse=True))
        first_node = next_node = int(gmsh.model.mesh.getMaxNodeTag()) + 1
        first_elem = next_elem = int(gmsh.model.mesh.getMaxElementTag()) + 1
        node_blocks: list[bytes] = []
        elem_blocks: list[bytes] = []
        for src, cs in sorted(self.copies.items()):
            imported = self.bodies[src]["imported"]
            ents = {0: np.asarray(imported["vertex"], dtype=np.int64), 1: np.asarray(imported["edge"], dtype=np.int64),
                    2: np.asarray(imported["face"], dtype=np.int64)}
            nodes, elements, count = [], [], 0
            for dim in (0, 1, 2):
                for local, tag in enumerate(ents[dim].tolist()):
                    nt, xyz, par = gmsh.model.mesh.getNodes(dim, int(tag), includeBoundary=False, returnParametricCoord=True)
                    nt = np.asarray(nt, dtype=np.int64)
                    if len(nt):
                        par = np.asarray(par, dtype=float)
                        nodes.append((dim, local, nt, np.asarray(xyz, dtype=float).reshape(-1, 3),
                                      par if dim in (1, 2) and len(par) == dim * len(nt) else np.zeros(0)))
                    et, tg, nd = gmsh.model.mesh.getElements(dim, int(tag))
                    for e, t, nn in zip(et, tg, nd):
                        if len(t):
                            elements.append((dim, local, int(e), len(t), np.asarray(nn, dtype=np.int64)))
                            count += len(t)
            own = np.sort(np.concatenate([x[2] for x in nodes])) if nodes else np.zeros(0, dtype=np.int64)
            for _, _, _, _, nd in elements:
                pos = np.clip(np.searchsorted(own, nd), 0, max(0, len(own) - 1))
                if not len(own) or not np.array_equal(own[pos], nd):
                    raise RuntimeError(f"Instanced shells: elements of the shell of body {src} use nodes outside its mid-surface; "
                                       "its copies cannot be written.")
            rank = [np.searchsorted(own, nt).astype(np.uint64) for _, _, nt, _, _ in nodes]
            conn = [np.searchsorted(own, nd).astype(np.uint64).reshape(n, -1) for _, _, _, n, nd in elements]
            for body, motion, cents in cs:
                for (dim, local, nt, xyz, par), r in zip(nodes, rank):
                    pos = instancing.moved(xyz, motion)
                    if len(par):
                        pos = np.hstack([pos, par.reshape(len(nt), dim)])
                    node_blocks.append(instancing._msh_block((dim, int(cents[dim][local]), 1 if len(par) else 0), len(nt),
                                                             r + np.uint64(next_node), np.ascontiguousarray(pos)))
                for (dim, local, et, n, _), c in zip(elements, conn):
                    rows = np.empty((n, c.shape[1] + 1), dtype=np.uint64)
                    rows[:, 0] = np.arange(next_elem, next_elem + n, dtype=np.uint64)
                    rows[:, 1:] = c + np.uint64(next_node)
                    elem_blocks.append(instancing._msh_block((dim, int(cents[dim][local]), et), n, rows))
                    next_elem += n
                next_node += len(own)
                done["bodies"] += 1
                done["nodes"] += len(own)
                done["elements"] += count
                for sf, cf in self.bodies[body]["to_copy"][2].items():
                    self.faces[cf].mesh_sign = self.faces[sf].mesh_sign
        if done["nodes"]:
            fd, path = tempfile.mkstemp(suffix=".msh", prefix="mesh0_shell_copies_", dir=scratch)
            os.close(fd)
            try:
                instancing.merge_msh(path, node_blocks, elem_blocks, done["nodes"], done["elements"], first_node, first_elem, "Instanced shells")
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        gmsh.model.setVisibility(gmsh.model.getEntities(), 1)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 0)
        self.copied = done
        self.seconds["copy"] = round(time.monotonic() - t0, 3)
        log(f"Instanced shells: {len(self.copies)} shell bod{'y' if len(self.copies) == 1 else 'ies'} meshed once, the mesh copied onto "
            f"{done['bodies']} more ({done['nodes']:,} nodes, {done['elements']:,} elements of all dimensions)")
        return done

    # ---- ties (PR-D4) ----
    def _wall(self, body: int) -> float:
        """The thinnest wall of a shell body."""
        return min(float(r["thickness"]) for r in self.bodies[body]["entry"]["shell"]["thickness_table"])

    @staticmethod
    def _rim_gap(curves: list[int], faces: list[int]) -> float:
        """How far the rim (mid edges `curves`) lies from the solid's faces `faces`: the median over points along the
        rim of the distance to the nearest face."""
        import gmsh

        gaps = []
        for e in curves:
            lo, hi = gmsh.model.getParametrizationBounds(1, int(e))
            for u in np.linspace(float(lo[0]), float(hi[0]), 7)[1:-1]:
                p = np.asarray(gmsh.model.getValue(1, int(e), [float(u)]), dtype=float)
                best = np.inf
                for f in faces:
                    q = np.asarray(gmsh.model.getClosestPoint(2, int(f), p.tolist())[0], dtype=float)
                    best = min(best, float(np.linalg.norm(q - p)))
                gaps.append(best)
        return float(np.median(gaps)) if gaps else 0.0

    def _side(self, body: int, face: int) -> tuple[str, list[Any]]:
        """What body `body` has at face `face` of the solid model: ("solid", [face]) for a body meshed as a solid,
        ("edge", mid edges) for a rim of a shell, ("face", [(mid face, face)]) for a side of a shell's wall, ("none", [])
        for any other face of a shell."""
        if body not in self.bodies:
            return "solid", [face]
        edges = [e for e in self.to_edges_of_face.get(face, []) if self.edges[e]["body"] == body]
        mids = [(m, face) for m in self.to_faces.get(face, []) if self.faces[m].body == body]
        if edges:
            return "edge", edges
        if mids:
            return "face", mids
        return "none", []

    def _element_frames(self, mids: list[int], coords: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """(deck element ids, centres, unit normals, corner coordinates (n, 4, 3), the fourth repeated on a triangle) of
        the shell elements of these mid faces, from the elements as the deck writes them."""
        ids = np.concatenate([self._face_ids.get(m, np.zeros(0, dtype=np.int64)) for m in mids]) if mids else np.zeros(0, dtype=np.int64)
        c = self._corners[ids]
        c = np.where(c >= 0, c, c[:, [2]])
        p = coords[c]
        n = np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 1]) + np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]) * (c[:, 3] == c[:, 2])[:, None]
        n = n / np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
        return ids + 1, p.mean(axis=1), n, p

    @staticmethod
    def _boxes(dim: int, tags: list[int], pad: float) -> list[tuple[int, np.ndarray, np.ndarray]]:
        import gmsh

        out = []
        for t in tags:
            try:
                bb = np.asarray(gmsh.model.getBoundingBox(dim, int(t)), dtype=float)
            except Exception:
                continue
            out.append((int(t), bb[:3] - pad, bb[3:] + pad))
        return out

    def _over(self, mids: list[int], masters: list[int], coords: np.ndarray) -> list[tuple[int, int]]:
        """The S1 / S2 faces of the shell elements of these mid faces that lie on one of the master faces (a solid's
        faces): the element's centre is at most 0.75 of its wall from the face, its closest point is inside the face,
        and the element is parallel to it. The side is the one that looks at the face, measured on the elements as
        written (a wall side of a plate is tied where a solid sits on it, not beyond)."""
        import gmsh

        out: list[tuple[int, int]] = []
        if not mids or not masters:
            return out
        reach = 0.75 * max(self.faces[m].thickness for m in mids)
        boxes = self._boxes(2, masters, reach)
        ids, centres, normals, _ = self._element_frames(mids, coords)
        for eid, c, n in zip(ids.tolist(), centres, normals):
            for mf, lo, hi in boxes:
                if np.any(c < lo) or np.any(c > hi):
                    continue
                try:
                    cp, uv = gmsh.model.getClosestPoint(2, mf, c.tolist())
                except Exception:
                    continue
                d = np.asarray(cp, dtype=float) - c
                if float(np.linalg.norm(d)) > reach or not gmsh.model.isInside(2, mf, list(uv), parametric=True):
                    continue
                nm = np.asarray(gmsh.model.getNormal(mf, list(uv)), dtype=float)
                if abs(float(np.dot(nm, n))) < PARALLEL_COS:
                    continue
                out.append((eid, 2 if float(np.dot(n, d)) > 0 else 1))
                break
        return sorted(set(out))

    def _under_rim(self, mids: list[int], rims: list[int], coords: np.ndarray) -> list[tuple[int, int]]:
        """The S1 / S2 faces of the shell elements of these mid faces that carry the rim of another shell (its mid
        edges `rims`, on the wall side of this one): the rim's closest point to the element's centre lies, seen along
        the element's normal, inside the element and at most 0.75 of this wall from its plane. The side is the one
        the rim is on."""
        import gmsh

        out: list[tuple[int, int]] = []
        if not mids or not rims:
            return out
        reach = 0.75 * max(self.faces[m].thickness for m in mids)
        ids, centres, normals, corners = self._element_frames(mids, coords)
        size = np.linalg.norm(corners - centres[:, None, :], axis=2).max(axis=1)
        boxes = self._boxes(1, rims, reach + float(size.max(initial=0.0)))
        for k, (eid, c, n) in enumerate(zip(ids.tolist(), centres, normals)):
            for e, lo, hi in boxes:
                if np.any(c < lo) or np.any(c > hi):
                    continue
                try:
                    cp, _ = gmsh.model.getClosestPoint(1, e, c.tolist())
                except Exception:
                    continue
                d = np.asarray(cp, dtype=float) - c
                h = float(np.dot(d, n))
                q = d - h * n                                   # in the element's plane, from its centre
                if abs(h) > reach or not _inside_polygon(q, corners[k] - c, n):
                    continue
                out.append((eid, 2 if h > 0 else 1))
                break
        return sorted(set(out))

    def tie_interfaces(self, face_elements: dict[int, np.ndarray], coords: np.ndarray, surfaces: dict[str, list[tuple[int, int]]],
                       first: int, labels: dict[int, str], warnings: list[str], log: Callable[..., None]) -> list[dict[str, Any]]:
        """A *TIE for every interface of a shell body with another body (after `deck`): a shell edge on a solid face,
        a shell face on a solid face, a shell edge on another shell's face. The shell is the slave (its edge faces
        S3 to S6, or the side S1 / S2 that touches), the solid's element faces or the other shell's touching side the
        master. Two shells face on face, two shell edges, or a face of the shell that is neither a wall side nor a rim
        are not tied, and the reason is said. Tie names go on from TIE<first>. Returns the ties in the shape of
        mesh_worker._tie_surfaces; the rows of every interface are in self.tie_rows."""
        out: list[dict[str, Any]] = []
        groups: dict[tuple[int, int, str], dict[str, Any]] = {}
        self.tie_rows = []

        def name(b: int) -> str:
            return labels.get(b, f"Body {b}")

        for row in self.interfaces:
            a, b = row["a"], row["b"]
            pairs = [(f, row["faces_b"]) for f in row["faces_a"]] if a in self.bodies else [(f, row["faces_a"]) for f in row["faces_b"]]
            shell, other = (a, b) if a in self.bodies else (b, a)
            for f, others in pairs:
                ks, vs = self._side(shell, f)
                if other in self.bodies:
                    ko, vo = self._side(other, f if f in others else others[0])
                    if row.get("conformal") is False:      # faces of a share-topology group: the other body's own faces
                        ko, vo = "none", []
                        for g in others:
                            ko, vo = self._side(other, g)
                            if ko != "none":
                                break
                else:
                    ko, vo = "solid", list(others)
                # a face of the shell model with no counterpart on the mid-surface (a strip as narrow as the wall that the
                # wall analysis leaves unpaired, the footprint of a rim): its elements are found by where they lie
                if ks == "none" and ko in ("edge", "solid"):
                    ks, vs = "face", [(m, None) for m in self.body_faces.get(shell, [])]
                if ko == "none" and ks == "edge" and other in self.bodies:
                    ko, vo = "face", [(m, None) for m in self.body_faces.get(other, [])]
                if ks == "face" and ko == "edge":       # the other shell's rim on this shell's face
                    ks, vs, ko, vo, shell, other = ko, vo, ks, vs, other, shell
                key = (shell, other, f"{ks}_to_{ko}")
                g = groups.setdefault(key, {"shell": shell, "other": other, "kind": f"{ks}_to_{ko}", "faces": [], "slave": [], "master": []})
                g["faces"].append(int(f))
                g["slave"] += [v for v in vs if v not in g["slave"]]
                g["master"] += [v for v in vo if v not in g["master"]]
        k = first
        for (shell, other, kind), g in sorted(groups.items()):
            rec = {"shell": shell, "shell_name": name(shell), "other": other, "other_name": name(other), "kind": kind,
                   "faces": sorted(set(g["faces"])), "tied": False, "tie": None, "reason": None}
            slave: list[tuple[int, int]] = []
            master: list[tuple[int, int]] = []
            if kind in ("edge_to_solid", "face_to_solid"):
                fl = [face_elements[x] for x in g["master"] if x in face_elements]
                fe = np.concatenate(fl) if fl else np.zeros((0, 2), dtype=np.int64)
                fe = fe[fe[:, 0] != 0xFFFFFFFF]
                master = [(int(e) + 1, int(lab) + 1) for e, lab in np.unique(fe, axis=0)]
                slave = (self.edge_surface(g["slave"]) if kind == "edge_to_solid"
                         else self._over(sorted({m for m, _ in g["slave"]}), g["master"], coords))
                if kind == "edge_to_solid" and slave and master:
                    gap, wall = self._rim_gap(g["slave"], g["master"]), self._wall(shell)
                    if gap > RIM_GAP * wall:
                        rec["gap"] = round(gap, 6)
                        rec["reason"] = (f"the shell's rim stops {_g(gap)} short of the face where the solid bodies touched (its "
                                         f"mid-surface does not reach it; wall {_g(wall)}), so CalculiX would tie none of it; set "
                                         "the body to solid")
            elif kind == "edge_to_face":
                slave = self.edge_surface(g["slave"])
                master = self._under_rim(sorted({m for m, _ in g["master"]}), g["slave"], coords)
            elif kind == "face_to_face":
                rec["reason"] = ("two shells lie face on face: CalculiX 2.21 gives no usable answer for a tie between two shell faces "
                                 "(measured in the Wave D spike); set one of the two bodies to solid")
            elif kind == "edge_to_edge":
                rec["reason"] = "two shell rims meet edge to edge: a tie needs a face on one side; set one of the two bodies to solid"
            else:
                rec["reason"] = ("the face where they touch is neither a side of the shell's wall nor a rim of it, so the mid-surface has "
                                 "nothing on it")
            if rec["reason"] is None and (not slave or not master):
                rec["reason"] = ("the touching faces carry no elements on one side (a body that is not meshed)" if not master and kind != "edge_to_face" else
                                 "no element of the shell lies on the face where they touch: it is neither a side of the shell's wall nor "
                                 "a rim of it")
            if rec["reason"] is None:
                nm = f"TIE{k}"
                surfaces[f"{nm}_SLAVE"] = slave
                surfaces[f"{nm}_MASTER"] = master
                how = {"edge_to_solid": "shell edge on a solid face", "face_to_solid": "shell face on a solid face",
                       "edge_to_face": "shell edge on a shell face"}[kind]
                out.append({"name": nm, "slave": f"{nm}_SLAVE", "master": f"{nm}_MASTER", "shared": False, "shell": True,
                            "comment": "\n** ".join(textwrap.wrap(f"Tie {k}: {name(shell)} (slave) to {name(other)} (master), {how}",
                                                                   120, subsequent_indent="   "))})
                rec.update(tied=True, tie=nm, slave_faces=len(slave), master_faces=len(master))
                k += 1
            else:
                warnings.append(f"'{name(shell)}' (shell) touches '{name(other)}' on {len(rec['faces'])} face{'s' if len(rec['faces']) != 1 else ''} "
                                f"that {'are' if len(rec['faces']) != 1 else 'is'} not tied: {rec['reason']}. The shell is not attached there.")
            self.tie_rows.append(rec)
        if out:
            log(f"Shells tied to their neighbours: {len(out)} *TIE ({', '.join(sorted({r['kind'] for r in self.tie_rows if r['tied']}))})")
        return out

    def tie_nodes(self, surfaces: dict[str, list[tuple[int, int]]], ties: list[dict[str, Any]], blocks: list[dict[str, Any]]) -> np.ndarray:
        """Compact ids (0-based) of the nodes of the shell ties' surfaces (they sit on the solid's face, or half a wall
        off it, on purpose: the node gates do not count them as coincident)."""
        offsets = np.array([b["offset"] for b in blocks], dtype=np.int64)
        parts = []
        for t in ties:
            for role in ("slave", "master"):
                ids = np.array([eid - 1 for eid, _ in surfaces.get(t[role], [])], dtype=np.int64)
                if not len(ids):
                    continue
                which = np.searchsorted(offsets, ids, side="right") - 1
                for bi in np.unique(which).tolist():
                    b = blocks[bi]
                    parts.append(b["conn"][ids[which == bi] - b["offset"]].ravel())
        return np.unique(np.concatenate(parts)) if parts else np.zeros(0, dtype=np.int64)


# ----------------------------------------------------------------------------------------------
# prepare: from the model of solids to the model of mid-surfaces
# ----------------------------------------------------------------------------------------------
def _model_rows(bodies: list[int]) -> dict[str, list[dict[str, Any]]]:
    import gmsh

    from .geometry_worker import _center, _mass

    rows: dict[str, list[dict[str, Any]]] = {"bodies": [], "faces": [], "edges": [], "vertices": []}
    faces: set[int] = set()
    edges: set[int] = set()
    vertices: set[int] = set()

    def boundary(dimtags: list[tuple[int, int]]) -> list[int]:
        return sorted({abs(int(t)) for _, t in gmsh.model.getBoundary(dimtags, combined=False, oriented=False, recursive=False)}) if dimtags else []

    for t in bodies:
        fs = boundary([(3, t)])
        es = boundary([(2, f) for f in fs])
        vs = boundary([(1, e) for e in es])
        rows["bodies"].append({"tag": int(t), "volume": abs(_mass(3, t)), "centroid": _center(3, t), "face_tags": fs, "edge_tags": es,
                               "vertex_tags": vs})
        faces.update(fs)
        edges.update(es)
        vertices.update(vs)
    rows["faces"] = [{"tag": f, "area": _mass(2, f), "centroid": _center(2, f)} for f in sorted(faces)]
    rows["edges"] = [{"tag": e, "length": _mass(1, e), "centroid": _center(1, e)} for e in sorted(edges)]
    rows["vertices"] = [{"tag": v, "xyz": [float(x) for x in gmsh.model.getValue(0, v, [])]} for v in sorted(vertices)]
    return rows


def _extract(bodies: list[int], diag: float, scratch: str, log: Callable[..., None]) -> dict[int, dict[str, Any]]:
    """The kernel's answer for these bodies of the model in gmsh (a child process loads the kernel)."""
    import gmsh

    from ..geometry_kernel import parallel

    key = ",".join(map(str, bodies))
    if CACHE.get("key") == key and all(os.path.exists(g["brep"]) for g in CACHE["got"].values() if g.get("brep")):
        return CACHE["got"]     # a retry: the files are removed once imported, so a retry after that extracts again
    rows = _model_rows(bodies)
    path = os.path.join(scratch, "shell_model.brep")
    scaling = gmsh.option.getNumber("Geometry.OCCScaling")
    try:
        gmsh.option.setNumber("Geometry.OCCScaling", 1.0)     # the model is in its final units already
        gmsh.write(path)
    finally:
        gmsh.option.setNumber("Geometry.OCCScaling", scaling)
    try:
        got = parallel.Background(lambda: extract_in_kernel(path, rows, diag, scratch)).result()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    CACHE.update(key=key, got=got)
    return got


def _import(plan: Plan, body: int, name: str, got: dict[str, Any], diag: float) -> None:
    """One mid-surface into the current gmsh model, checked entity by entity against the kernel's numbering."""
    import gmsh

    from ..geometry_kernel import import_brep

    out = import_brep(got["brep"])
    gmsh.model.occ.synchronize()
    m = got["map"]
    tags: dict[str, list[int]] = {}
    for kind, dim in (("face", 2), ("edge", 1), ("vertex", 0)):
        seen: dict[int, None] = {}
        for d, t in out:
            if d == dim:
                seen.setdefault(int(t), None)
        tags[kind] = list(seen)
        want = m["measures"][kind]
        if len(tags[kind]) != len(want):
            raise RuntimeError(f"the mid-surface of '{name}' has {len(want)} {kind}(s) in the kernel and {len(tags[kind])} in gmsh")
        for k, (t, w) in enumerate(zip(tags[kind], want), start=1):
            size = float(gmsh.model.occ.getMass(dim, t)) if dim else 0.0
            if dim == 0:
                c = [float(x) for x in gmsh.model.getValue(0, t, [])]
            elif w[0] == 0.0:
                bb = gmsh.model.occ.getBoundingBox(dim, t)
                c = [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]
                size = 0.0 if size <= 1e-12 * diag ** dim else size
            else:
                c = [float(x) for x in gmsh.model.occ.getCenterOfMass(dim, t)]
            if not (abs(size - w[0]) <= MATCH_RTOL * max(abs(w[0]), 1e-300) + 1e-300 and math.dist(c, w[1:]) <= MATCH_RTOL * diag):
                raise RuntimeError(f"{kind} {k} of the mid-surface of '{name}' is not gmsh {kind} {t} "
                                   f"(size {w[0]:.12g} against {size:.12g})")
    faces = []
    for row in m["faces"]:
        tag = tags["face"][row["index"] - 1]
        plan.faces[tag] = Face(tag, body, row)
        faces.append(tag)
        for o in plan.faces[tag].origin_faces:
            plan.to_faces.setdefault(o, []).append(tag)
    for row in m["edges"]:
        tag = tags["edge"][row["index"] - 1]
        plan.edges[tag] = {"body": body, "uses": int(row["uses"]), "faces": [tags["face"][i - 1] for i in row["faces"]]}
    # a face or an edge of the solid model can belong to two bodies (a conformal interface): both bodies' counterparts
    for o, js in m["edge_faces"].items():
        if o is not None:
            plan.to_edges_of_face.setdefault(int(o), []).extend(tags["edge"][j - 1] for j in js)
    for e, js in m["body_edges"].items():
        plan.to_edges.setdefault(int(e), []).extend(tags["edge"][j - 1] for j in js)
    for v, j in m["body_vertices"].items():
        plan.to_vertex.setdefault(int(v), tags["vertex"][j - 1])
    plan.body_faces[body] = faces
    plan.bodies[body] = {"name": name, "entry": got["entry"], "faces": faces, "edges": [tags["edge"][r["index"] - 1] for r in m["edges"]],
                         "unmapped": m["unmapped"], "seconds": got["seconds"], "imported": tags}


def _interfaces(shells: list[int], notes: dict[str, Any]) -> list[dict[str, Any]]:
    """Every place a shell body touches another body, in the model of solids before the shells leave it: faces two
    bodies share (the conformal import) and the tied interfaces of share-topology groups (notes["ties"], which lose
    the rows of shell bodies here: the shell's faces are not in the mesh any more, its tie is made by the shell plan).
    [{"a", "b", "faces_a", "faces_b", "conformal"}]."""
    import gmsh

    shell_set = set(shells)
    rows: dict[tuple[int, int], dict[str, Any]] = {}
    for sb in shells:
        for _, f in gmsh.model.getBoundary([(3, sb)], combined=False, oriented=False, recursive=False):
            f = abs(int(f))
            up, _ = gmsh.model.getAdjacencies(2, f)
            for o in (int(v) for v in up):
                if o == sb:
                    continue
                key = (min(sb, o), max(sb, o)) if o in shell_set else (sb, o)
                r = rows.setdefault(key, {"a": key[0], "b": key[1], "faces_a": [], "faces_b": [], "conformal": True})
                if f not in r["faces_a"]:
                    r["faces_a"].append(f)
                    r["faces_b"].append(f)
    keep = []
    for t in notes.get("ties") or []:
        if int(t["a"]) in shell_set or int(t["b"]) in shell_set:
            rows[(int(t["a"]), int(t["b"]), "group")] = {"a": int(t["a"]), "b": int(t["b"]), "faces_a": [int(x) for x in t["faces_a"]],
                                                       "faces_b": [int(x) for x in t["faces_b"]], "conformal": False}
        else:
            keep.append(t)
    if notes.get("ties"):
        notes["ties"] = keep
    return list(rows.values())


PARALLEL_COS = 0.9     # a shell element tied face on face lies parallel to the face it is tied to (within about 25 degrees)
RIM_GAP = 0.05                 # a shell rim further than this x its wall from the solid face it touched is not tied


def _inside_polygon(q: np.ndarray, corners: np.ndarray, n: np.ndarray, tol: float = 1e-6) -> bool:
    """Whether the point q (in the plane of the polygon, relative to its centre like the corners) is inside the
    convex polygon of these corners (a triangle repeats its last corner), with a tolerance of tol x its size."""
    k = len(corners)
    scale = float(np.linalg.norm(corners, axis=1).max()) or 1.0
    for i in range(k):
        a, b = corners[i], corners[(i + 1) % k]
        if np.allclose(a, b):
            continue
        if float(np.dot(np.cross(b - a, q - a), n)) < -tol * scale * scale:
            return False
    return True


def _take_apart(inst: Any, src: int) -> None:
    """Take the family of the meshed body `src` apart in the instancing plan: every copy is shown and meshed on its
    own (part of the family is set to "Shell", the rest not)."""
    import gmsh

    for c in inst.copies.pop(int(src), []):
        inst.motion.pop(c, None)
        inst.hidden.discard(c)
        inst.source[c] = c
        inst.alone.add(c)
        inst.detached.append({"body": c, "reason": "part of its shape's bodies are set to \"Shell\""})
        gmsh.model.setVisibility([(3, c)], 1, recursive=True)


def _move(dim_tags: list[tuple[int, int]], m: np.ndarray) -> None:
    """Move OCC entities by the rigid motion m (3 x 4: p -> R p + t) as a rotation about the origin and a translation.
    gmsh's affineTransform goes through a general transform of the shape, which can rebuild its faces ("OpenCASCADE
    transform changed the number of shapes" on a plain plate); a rotation and a translation keep the shape as it is."""
    import gmsh

    top = max((d for d, _ in dim_tags), default=0)
    dim_tags = [(d, t) for d, t in dim_tags if d == top]     # their boundaries move with them
    r, t = m[:, :3], m[:, 3]
    angle = float(np.arccos(np.clip((np.trace(r) - 1.0) / 2.0, -1.0, 1.0)))
    if angle > 1e-12:
        axis = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]])
        if np.linalg.norm(axis) < 1e-9:             # a half turn: the axis is a column of (R + I) / 2
            s = (r + np.eye(3)) / 2.0
            axis = s[:, int(np.argmax(np.diag(s)))]
        axis = axis / np.linalg.norm(axis)
        gmsh.model.occ.rotate(dim_tags, 0.0, 0.0, 0.0, float(axis[0]), float(axis[1]), float(axis[2]), angle)
    if np.linalg.norm(t) > 0.0:
        gmsh.model.occ.translate(dim_tags, float(t[0]), float(t[1]), float(t[2]))


def _place_copies(plan: Plan, src: int, got: dict[str, Any], copies: list[tuple[int, np.ndarray]], labels: dict[int, str]) -> None:
    """The mid-surface of a meshed shell body once more for every body that carries its mesh, moved by that body's
    motion and hidden from gmsh (its mesh is copied after meshing, `copy_meshes`)."""
    import gmsh

    from ..geometry_kernel import import_brep

    for body, motion in copies:
        out = import_brep(got["brep"])
        _move(out, np.asarray(motion, dtype=float).reshape(3, 4))
        gmsh.model.occ.synchronize()
        ents: dict[int, list[int]] = {}
        for d in (2, 1, 0):
            seen: dict[int, None] = {}
            for dd, t in out:
                if dd == d:
                    seen.setdefault(int(t), None)
            ents[d] = list(seen)
        gmsh.model.setVisibility([(d, t) for d in (2, 1, 0) for t in ents[d]], 0)
        plan.copies.setdefault(src, []).append((int(body), np.asarray(motion, dtype=float).reshape(3, 4), ents))


def prepare(settings: Any, notes: dict[str, Any], labels: dict[int, str], diag: float, warnings: list[str],
            log: Callable[..., None], scratch: str, instanced: bool = False, wrapped: bool = False,
            inst: Any = None) -> tuple[Plan | None, Any]:
    """(the plan, the settings on the new model) when this job meshes shells; (None, settings unchanged) when it is
    meshed as solids: the warnings say why, body by body.

    Every body of the job a shell: the current gmsh model holds the mid-surfaces and nothing else (PR-D3).
    Shells beside solids, or shells of an instanced import (PR-D4, plan.mixed): the solids stay in the model as they
    are, the shell bodies leave it and their mid-surfaces come in beside them; where a shell touched another body
    (plan.interfaces) the deck gets a *TIE. A body whose mid-surface the kernel refuses stays a solid, with the reason.
    inst: the instancing plan of the job (worker/instancing.py): a shell body that is meshed for others is meshed once
    and its mesh copied onto their mid-surfaces; the shell families leave the instancing plan."""
    import gmsh

    from .. import geometry_kernel as gk
    from . import instancing, thinwall_report

    t0 = time.monotonic()
    present = [int(t) for _, t in gmsh.model.getEntities(3)]
    chosen = [t for t in settings.shell_bodies() if t in present]
    gone = [t for t in settings.shell_bodies() if t not in present]
    if not chosen:
        return None, settings
    n = len(chosen)
    them = _names(chosen, labels)
    as_solids = f"{them} {'is' if n == 1 else 'are'} set to \"Shell\" and {'is' if n == 1 else 'are'} meshed as {'a solid' if n == 1 else 'solids'}"

    def stay(why: str) -> tuple[None, Any]:
        warnings.append(f"{why}: {as_solids}.")
        return None, settings

    if notes.get("source_kind") != "cad":
        return stay("A shell needs CAD faces (STEP, IGES or BREP geometry), and this model comes from a mesh file")
    if not gk.ocp_available():
        return stay("The OCP geometry kernel is not installed on this server, so no mid-surface can be made")
    if wrapped:
        return stay("A wrapped body is a new solid and has no walls to take a mid-surface from")
    # an instanced job (PR-D4): a shape placed more than once whose every body is set to "Shell" is extracted and
    # meshed once and its mesh copied; a family where only some are is taken apart, each of its bodies meshed alone
    family: dict[int, list[int]] = {}
    if inst is not None:
        wanted = set(chosen)
        for t in chosen:
            src = int(inst.source.get(t, t))
            members = inst.bodies_of(src)
            if len(members) < 2 or src in family:
                continue
            if all(b in wanted for b in members):
                family[src] = members[1:]
            else:
                _take_apart(inst, src)
                log(f"Instanced meshing: only some bodies of the shape of '{labels.get(src, f'Body {src}')}' are set to \"Shell\": "
                    f"its {len(members)} bodies are meshed one by one", "warning")
    followers = {c for cs in family.values() for c in cs}
    try:
        got = _extract([t for t in chosen if t not in followers], diag, scratch, log)
    except Exception as e:
        return stay(f"The mid-surface could not be made ({type(e).__name__}: {e})")
    for src, cs in family.items():
        for c in cs:
            got[c] = got.get(src, {})
    refused = [t for t in chosen if got.get(t, {}).get("status") != "shell"]
    for t in refused:
        entry = (got.get(t) or {}).get("entry") or thinwall_report.not_analysed("body_not_found")
        reason = (entry.get("shell") or {}).get("reason") or entry.get("reason") or {}
        warnings.append(f"'{labels.get(t, f'Body {t}')}' is set to \"Shell\" and stays a solid: "
                        f"{reason.get('text') or 'its mid-surface could not be made.'}")
    shells = [t for t in chosen if t not in refused]
    if not shells:
        return None, settings
    # an instanced job: the bodies that carry a shell body's mesh (its copies) are shells too
    copies: dict[int, list[tuple[int, np.ndarray]]] = {}
    for src, cs in family.items():
        if src in shells:
            copies[src] = [(int(c), inst.motion[int(c)]) for c in cs]
    copied = [c for cs in copies.values() for c, _ in cs]
    shells = [t for t in shells if t not in copied]
    solids = [t for t in present if t not in shells and t not in copied]
    plan = Plan()
    if not solids and not copied:
        # every body a shell (PR-D3): the mid-surfaces replace the model of solids; where two shells touch they are
        # tied (PR-D4)
        plan.interfaces = _interfaces(shells, notes)
        solid_model = gmsh.model.getCurrent()
        gmsh.model.add("shell")
        try:
            for t in shells:
                _import(plan, t, labels.get(t, f"Body {t}"), got[t], diag)
        except Exception as e:
            gmsh.model.remove()
            gmsh.model.setCurrent(solid_model)
            return stay(f"The mid-surface could not be passed to the mesher ({e})")
        gmsh.model.setCurrent(solid_model)
        gmsh.model.remove()
        gmsh.model.setCurrent("shell")
    else:
        # PR-D4: shells beside solids (and the copies of instanced shells) in the model of solids
        plan.mixed = True
        plan.solids = solids
        plan.interfaces = _interfaces(shells + copied, notes)
        if inst is not None:
            instancing.drop(inst, shells)       # the shell families are meshed and copied here, not by instancing
        gmsh.model.occ.remove([(3, t) for t in shells + copied], recursive=True)
        gmsh.model.occ.synchronize()
        plan.kept = {d: {int(t) for _, t in gmsh.model.getEntities(d)} for d in range(4)}
        try:
            for t in shells:
                _import(plan, t, labels.get(t, f"Body {t}"), got[t], diag)
                if copies.get(t):
                    _place_copies(plan, t, got[t], copies[t], labels)
        except Exception as e:
            # the solids of the shell bodies have left the model: nothing can be meshed as asked
            raise RuntimeError(f"The mid-surface of a shell body could not be passed to the mesher ({e}); set the body to solid "
                               "or mesh it on its own.") from e
        if plan.copies:
            gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
            for src, cs in plan.copies.items():
                for body, motion, ents in cs:
                    _copy_rows(plan, src, body, motion, ents, labels.get(body, f"Body {body}"))
        if solids:
            log(f"Shells beside solids: {len(shells) + len(copied)} shell bod{'y' if len(shells) + len(copied) == 1 else 'ies'}, "
                f"{len(solids)} solid{'s' if len(solids) != 1 else ''}; {len(plan.interfaces)} interface{'s' if len(plan.interfaces) != 1 else ''} "
                "where a shell touches another body")
    for t in shells:
        try:
            os.unlink(got[t]["brep"])
        except OSError:
            pass
    plan.seconds["mid_surface"] = round(time.monotonic() - t0, 3)
    if gone:
        log(f"{len(gone)} body(ies) set to \"Shell\" are not part of this job")
    for t in shells:
        shell = plan.bodies[t]["entry"]["shell"]
        log(f"Shell '{labels.get(t, f'Body {t}')}': mid-surface with {len(plan.body_faces[t])} face(s), wall "
            f"{', '.join(_g(r['thickness']) for r in shell['thickness_table'])}, mass {shell['mass_delta_percent']:+.4f} % against the solid"
            + (f", meshed once for {1 + len(copies[t])} bodies" if copies.get(t) else ""))
    return plan, plan.remap(settings, warnings)


def _copy_rows(plan: Plan, src: int, body: int, motion: np.ndarray, ents: dict[int, list[int]], name: str) -> None:
    """The plan's rows of a copy of a shell body: its faces (thickness, sides, the kernel's normal and the thickness
    field moved by the motion) and its edges, in the source's order."""
    R, tr = motion[:, :3], motion[:, 3]
    imported = plan.bodies[src]["imported"]       # the source's entities in the order of its BREP: the copy's are in the same
    to_copy = {d: dict(zip(imported[kind], ents[d])) for d, kind in ((2, "face"), (1, "edge"), (0, "vertex"))}
    faces = []
    for sf in plan.body_faces[src]:
        f0 = plan.faces[sf]
        tag = to_copy[2][sf]
        f = Face.__new__(Face)
        f.__dict__.update(f0.__dict__)
        f.tag, f.body = int(tag), int(body)
        f.point = (R @ np.asarray(f0.point, dtype=float) + tr).tolist() if f0.point is not None else None
        f.normal = (R @ np.asarray(f0.normal, dtype=float)).tolist() if f0.normal is not None else None
        if f0.field is not None:
            f.field = {**f0.field, "point": (R @ np.asarray(f0.field["point"], dtype=float) + tr).tolist(),
                       "gradient": (R @ np.asarray(f0.field["gradient"], dtype=float)).tolist()}
        if f0.samples is not None:
            f.samples = np.hstack([f0.samples[:, :3] @ R.T + tr, f0.samples[:, 3:]])
        plan.faces[int(tag)] = f
        faces.append(int(tag))
    for se in plan.bodies[src]["edges"]:
        row = plan.edges[se]
        plan.edges[to_copy[1][se]] = {"body": int(body), "uses": row["uses"], "faces": [to_copy[2][x] for x in row["faces"]]}
    plan.body_faces[int(body)] = faces
    plan.bodies[int(body)] = {**plan.bodies[src], "name": name, "faces": faces, "edges": [to_copy[1][e] for e in plan.bodies[src]["edges"]],
                              "mesh_of": int(src), "to_copy": to_copy}

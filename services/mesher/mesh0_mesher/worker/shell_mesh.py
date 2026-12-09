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
        edges and vertices; what cannot act on a shell is left out, by name."""
        from ..models import EntityRef

        selections = []
        for sel in settings.named_selections:
            ents: dict[tuple[int, int], None] = {}
            lost = 0
            sides: dict[int, int] = {}
            for e in sel.entities:
                got = self.entities_for(int(e.dim), int(e.tag))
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
                got = self.entities_for(int(e.dim), int(e.tag))
                if got is None:
                    lost += 1
                    continue
                for d, t in got:
                    by_dim.setdefault(d, {}).setdefault(t, None)
            if lost:
                warnings.append(f"Sizing '{c.name}': {lost} entit{'y has' if lost == 1 else 'ies have'} no counterpart on the mid-surface.")
            for d, tags in sorted(by_dim.items(), reverse=True):
                upd: dict[str, Any] = {"kind": {2: "face", 1: "edge", 0: "vertex"}[d], "entities": [EntityRef(dim=d, tag=t) for t in tags]}
                if d != 1 or c.kind != "edge":
                    upd["num_divisions"] = None      # a division count belongs to the edge it was given for
                if len(by_dim) > 1:
                    upd["id"] = f"{c.id}_{d}"
                controls.append(c.model_copy(update=upd))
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

    def physical_groups(self) -> None:
        """One physical group per shell body (the .msh and the formats derived from it name the bodies by them)."""
        import gmsh

        for b in sorted(self.bodies):
            gmsh.model.addPhysicalGroup(2, self.body_faces[b], name=f"Shell_{self.bodies[b]['name']}")

    # ---- quad rules ----
    def set_rules(self, settings: Any, sizes: dict[str, Any], log: Callable[..., None]) -> None:
        """After sizing.apply_global: the algorithm of every face and the mapped faces. With algorithm_2d
        "packing_parallelograms" the job's own choice stands on every face."""
        import gmsh

        gs = settings.global_settings
        self.rules = {"requested": gs.algorithm_2d, "method": "mapped_then_frontal_quads", "mapped_faces": 0, "curved_faces": 0,
                      "recombination": sizes.get("recombination")}
        if gs.algorithm_2d == "packing_parallelograms":
            self.rules["method"] = "packing_parallelograms"
            for f in self.faces.values():
                f.rule = "packing_parallelograms"
            return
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
        if gs.algorithm_2d == "quasi_structured_quad":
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
    def positive_side(self, face: int, origin: int) -> bool | None:
        """Whether the face `origin` of the solid lies on the positive side (the side the normals point to) of the
        shell elements of mid face `face`."""
        s = self.faces[face].sides.get(origin)
        return None if s is None else s * self.faces[face].mesh_sign > 0

    def deck(self, blocks: list[dict[str, Any]], coords: np.ndarray, lut: np.ndarray, groups: dict[str, Any],
             labels: dict[int, str], formulation: str) -> dict[str, Any]:
        """Everything of the deck that is the shell's own, from the collected mesh (mesh_worker._collect_mesh):
        {"elem_body", "elem_thickness", "per_body", "element_sets", "node_sets", "surfaces", "sections", "nodal_thickness",
        "comments", "summary"}. Element ids are 1-based deck ids, node ids 1-based."""
        import gmsh

        n_elem = sum(len(b["tags"]) for b in blocks)
        order = sorted(self.bodies)
        elem_face = np.zeros(n_elem, dtype=np.int64)
        index = {b["gmsh_type"]: (b["tags"], b["offset"]) for b in blocks}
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
        body_index = {b: i for i, b in enumerate(order)}
        elem_body = np.zeros(n_elem, dtype=np.uint16)
        elem_thickness = np.zeros(n_elem, dtype=np.float32)
        for tag, f in self.faces.items():
            elem_body[face_ids[tag]] = body_index[f.body]
            elem_thickness[face_ids[tag]] = f.thickness
        # corner connectivity, deck order
        corners = np.full((n_elem, 4), -1, dtype=np.int64)
        quad = np.zeros(n_elem, dtype=bool)
        for b in blocks:
            c = b["conn"][:, : b["corners"]]
            corners[b["offset"]: b["offset"] + len(c), : c.shape[1]] = c
            quad[b["offset"]: b["offset"] + len(c)] = b["corners"] == 4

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
            ids = np.nonzero(elem_body == body_index[b])[0]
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
        edge_lookup: dict[tuple[int, int], list[tuple[int, int]]] | None = None

        def shell_edges(curves: list[int]) -> list[tuple[int, int]]:
            nonlocal edge_lookup
            if edge_lookup is None:
                edge_lookup = {}
                for eid in range(n_elem):
                    k = 4 if quad[eid] else 3
                    c = corners[eid]
                    for i in range(k):
                        a, bb = int(c[i]), int(c[(i + 1) % k])
                        edge_lookup.setdefault((a, bb) if a < bb else (bb, a), []).append((eid + 1, i + 3))
            out: dict[tuple[int, int], None] = {}
            for e in curves:
                ets, _, nds = gmsh.model.mesh.getElements(1, e)
                for et, nd in zip(ets, nds):
                    nn = int(gmsh.model.mesh.getElementProperties(int(et))[3])
                    ends = lut[np.asarray(nd, dtype=np.int64).reshape(-1, nn)[:, :2]]
                    for a, bb in ends.tolist():
                        for hit in edge_lookup.get((a, bb) if a < bb else (bb, a), []):
                            out.setdefault(hit, None)
            return sorted(out)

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
        summary = {"bodies": rows, "elements": n_elem, "quads": n_quads, "triangles": n_elem - n_quads,
                   "quad_fraction": n_quads / n_elem if n_elem else 0.0, "rules": self.rules, "normals": self.normals,
                   "face_rules": {r: sum(1 for f in self.faces.values() if f.rule == r) for r in sorted({f.rule for f in self.faces.values()})},
                   "material": SHELL_MATERIAL, "formulation": formulation, "selections": selections,
                   "nodal_thickness_nodes": len(nodal), "seconds": dict(self.seconds)}
        return {"elem_body": elem_body, "elem_thickness": elem_thickness, "per_body": per_body, "element_sets": element_sets,
                "node_sets": node_sets, "surfaces": surfaces, "sections": sections,
                "nodal_thickness": sorted(nodal.items()),
                "comments": [line for c in comments for line in textwrap.wrap(c, 120, subsequent_indent="   ")], "summary": summary}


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
    if CACHE.get("key") == key:
        return CACHE["got"]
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
    for o, js in m["edge_faces"].items():
        if o is not None:
            plan.to_edges_of_face[int(o)] = [tags["edge"][j - 1] for j in js]
    for e, js in m["body_edges"].items():
        plan.to_edges[int(e)] = [tags["edge"][j - 1] for j in js]
    for v, j in m["body_vertices"].items():
        plan.to_vertex[int(v)] = tags["vertex"][j - 1]
    plan.body_faces[body] = faces
    plan.bodies[body] = {"name": name, "entry": got["entry"], "faces": faces, "edges": [tags["edge"][r["index"] - 1] for r in m["edges"]],
                         "unmapped": m["unmapped"], "seconds": got["seconds"]}


def prepare(settings: Any, notes: dict[str, Any], labels: dict[int, str], diag: float, warnings: list[str],
            log: Callable[..., None], scratch: str, instanced: bool = False, wrapped: bool = False) -> tuple[Plan | None, Any]:
    """(the plan, the settings on the mid-surface model) when this job is meshed as shells; then the current gmsh
    model holds the mid-surfaces and nothing else. (None, settings unchanged) when it is meshed as solids: the
    warnings say why, body by body."""
    import gmsh

    from .. import geometry_kernel as gk
    from . import thinwall_report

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
    if instanced:
        return stay("Shell meshing of an instanced import (a large assembly) is not in this version yet")
    solids = [t for t in present if t not in chosen]
    if solids:
        return stay(f"Shell and solid bodies in one mesh are not in this version yet ({len(solids)} bod{'y' if len(solids) == 1 else 'ies'} "
                    f"of this job stay{'s' if len(solids) == 1 else ''} solid). To get a shell mesh, mesh the shell bodies on their own (choose the bodies to mesh)")
    try:
        got = _extract(chosen, diag, scratch, log)
    except Exception as e:
        return stay(f"The mid-surface could not be made ({type(e).__name__}: {e})")
    refused = [t for t in chosen if got.get(t, {}).get("status") != "shell"]
    if refused:
        for t in refused:
            entry = (got.get(t) or {}).get("entry") or thinwall_report.not_analysed("body_not_found")
            reason = (entry.get("shell") or {}).get("reason") or entry.get("reason") or {}
            warnings.append(f"'{labels.get(t, f'Body {t}')}' is set to \"Shell\" and stays a solid: "
                            f"{reason.get('text') or 'its mid-surface could not be made.'}")
        rest = [t for t in chosen if t not in refused]
        if rest:
            warnings.append(f"Shell and solid bodies in one mesh are not in this version yet: {_names(rest, labels)} "
                            f"{'is' if len(rest) == 1 else 'are'} meshed as {'a solid' if len(rest) == 1 else 'solids'} too.")
        return None, settings
    solid_model = gmsh.model.getCurrent()
    plan = Plan()
    gmsh.model.add("shell")
    try:
        for t in chosen:
            _import(plan, t, labels.get(t, f"Body {t}"), got[t], diag)
    except Exception as e:
        gmsh.model.remove()
        gmsh.model.setCurrent(solid_model)
        return stay(f"The mid-surface could not be passed to the mesher ({e})")
    gmsh.model.setCurrent(solid_model)
    gmsh.model.remove()
    gmsh.model.setCurrent("shell")
    for t in chosen:
        try:
            os.unlink(got[t]["brep"])
        except OSError:
            pass
    plan.seconds["mid_surface"] = round(time.monotonic() - t0, 3)
    if gone:
        log(f"{len(gone)} body(ies) set to \"Shell\" are not part of this job")
    for t in chosen:
        shell = plan.bodies[t]["entry"]["shell"]
        log(f"Shell '{labels.get(t, f'Body {t}')}': mid-surface with {len(plan.body_faces[t])} face(s), wall "
            f"{', '.join(_g(r['thickness']) for r in shell['thickness_table'])}, mass {shell['mass_delta_percent']:+.4f} % against the solid")
    return plan, plan.remap(settings, warnings)

"""Connection manager (Wave D PR-D6): accepted fasteners become beam bolts, interfaces become ties or contact pairs.

Nothing here runs unless the mesh settings choose it (`MeshSettings.connections`): with no accepted fastener and no
interface choice the mesh job never builds a Plan and the deck is bit for bit the deck without this module.

The bolt (decision D2 of the Wave D plan, CalculiX 2.21), per accepted group of the import's fastener report:

    head ring ==*COUPLING/*KINEMATIC== A --SPRING2 (shank)-- M ~~B31 + *PRE-TENSION SECTION~~ B ==*COUPLING/*KINEMATIC== nut ring
                                                             M ..*EQUATION across the axis.. B          (or thread wall)

* A and B are reference nodes at the centres of the two bearing rings (B at mid-engagement for a threaded hole);
  each is coupled to the element faces of its ring with `*COUPLING` + `*KINEMATIC` on dofs 1 to 3.
* The pre-tensioned B31 runs from B to a third node M that sits on A. CalculiX removes a pre-tensioned beam element and
  writes one linear constraint along its axis in its place (ccx source, pretensionsections.f). That constraint must not
  sit on the coupling reference nodes themselves: a kinematic coupling is a set of nonlinear constraints, and the two
  kinds on one node end in "matrix found to be singular" as soon as the flanges are in contact (the spike of this PR,
  docs/qa-audit/WAVE_D_PLAN.md section 3.7). M keeps them apart.
* M is joined to A by three SPRING2 elements in the bolt's own axes: the shank's axial stiffness E A / L along the
  axis and its shear stiffness across it. Two `*EQUATION`s hold M on B across the axis, so the bolt carries shear
  like a pin-ended beam; it carries no bending.
* The pre-tension node P takes the preload as a `*CLOAD` on its dof 1 in the first step; a later step fixes it with
  `*BOUNDARY, FIXED`, and its reaction force is then the bolt force. The deck names the node set and the preload of
  every bolt in comments: steps belong to the solver setup (Wave E).
* The bolt, nut and washer bodies leave the mesh by name; the report lists them with their volume.

The section and the material `MESH0_FASTENER_STEEL` are the minimum the block cannot exist without and are marked as
placeholders in the deck.

Interfaces: a pair of touching bodies that keep their own faces is written as `*TIE` (what the deck does today
between share-topology groups), as `*CONTACT PAIR` with a named `*SURFACE INTERACTION` (penalty, optional friction),
or not at all, per pair or for all. Bodies that share their nodes cannot be put in contact: the job says so.

This module imports gmsh only inside functions and never OCP: the groups come from the import's report.
"""
from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np

from .elements import FACES, FAMILY

MATERIAL = "MESH0_FASTENER_STEEL"
E_MPA, NU = 210000.0, 0.3
SHEAR_FACTOR = 0.9                 # circular section
INTERACTION = "MESH0_CONTACT"
PENALTY_N_PER_MM3 = 1.0e7          # normal stiffness of the contact pairs (about 50 x E of steel per mm)
STICK_RATIO = 0.01                 # stick slope of friction over the normal stiffness
PRELOAD_SHARE = 0.75               # of the proof load
PROOF_MPA = ((16.0, 580.0), (math.inf, 600.0))   # ISO 898-1, property class 8.8: proof stress by nominal diameter
# ISO 898-1 table 4: nominal stress area of coarse-pitch threads, mm^2 by nominal diameter in mm
STRESS_AREA = {1.6: 1.27, 2.0: 2.07, 2.5: 3.39, 3.0: 5.03, 3.5: 6.78, 4.0: 8.78, 5.0: 14.2, 6.0: 20.1, 7.0: 28.9, 8.0: 36.6,
               10.0: 58.0, 12.0: 84.3, 14.0: 115.0, 16.0: 157.0, 18.0: 192.0, 20.0: 245.0, 22.0: 303.0, 24.0: 353.0,
               27.0: 459.0, 30.0: 561.0, 33.0: 694.0, 36.0: 817.0, 39.0: 976.0}
# how the bolts are driven by the steps the user (or Wave E) adds; measured on J07 (docs/DECISIONS.md)
USE = ("Use: step 1 puts the preload on dof 1 of each node of BOLT_PRETENSION_NODES (*CLOAD); later steps lock the bolts "
       "with *BOUNDARY, FIXED on the same dof, and the reaction there is the bolt force. CalculiX 2.21 locks a bolt "
       "correctly only in a nonlinear step (contact in the model, or NLGEOM on the *STEP line): a linear step holds the "
       "mesh undeformed and reports a wrong bolt force.")
PRELOAD_RULE = "75 % of the proof load of property class 8.8 at this size (ISO 898-1)"
FORMULA = ("B31 + *PRE-TENSION SECTION between the nut reference node and a cut node on the head reference node; "
           "SPRING2 elements carry the shank stiffness; *COUPLING + *KINEMATIC (dofs 1 to 3) to the bearing rings")
RING_REFINE = 1.0                  # element size asked for on a ring that is not a face of its own: ring width / this (measured on J07: 1.5 more than doubles the mesh for no better ring area)
REASONS = {
    "not_a_group": "is not the bolt of a fastener group in this geometry",
    "no_report": "this geometry has no fastener report",
    "embedded": "no hole is drawn for its thread, so there is no face to couple the end to",
    "no_faces": "the fastener report names no face for one of its ends",
    "not_meshed": "a body it bears on is not among the bodies to mesh",
    "in_another": "one of its bodies belongs to another accepted fastener",
    "holds": "one of its bodies is clamped by another accepted fastener",
    "no_element_faces": "no element face of the mesh lies on one of its bearing faces",
}


def mm_per_unit(units: str) -> float:
    return 1000.0 if units == "m" else 1.0


def stress_area_mm2(d_mm: float) -> float:
    """Nominal stress area of a coarse thread of this nominal diameter; between table sizes, of the thread formula
    with the pitch interpolated from the table's own ratio (0.74 of the shank area at M10)."""
    for d, a in STRESS_AREA.items():
        if abs(d - d_mm) <= 0.03 * d:
            return a
    sizes = sorted(STRESS_AREA)
    ratio = np.interp(d_mm, sizes, [STRESS_AREA[d] / (math.pi * d * d / 4.0) for d in sizes])
    return float(ratio) * math.pi * d_mm * d_mm / 4.0


def default_preload(diameter: float, units: str = "mm") -> float:
    """The preload of a bolt of this shank diameter when the user gave none, in newtons, to three figures."""
    d = diameter * mm_per_unit(units)
    proof = next(p for limit, p in PROOF_MPA if d <= limit)
    f = PRELOAD_SHARE * proof * stress_area_mm2(d)
    return float(f"{f:.3g}")


def shank_stiffness(radius: float, length: float, units: str = "mm") -> tuple[float, float]:
    """(axial, shear) stiffness of a round steel shank in force per model length: E A / L, and the shear stiffness of
    a beam of that length whose ends stay square (bending and shear flexibility in series)."""
    e = E_MPA * (1.0e6 if units == "m" else 1.0)
    g = e / (2.0 * (1.0 + NU))
    area = math.pi * radius * radius
    inertia = math.pi * radius ** 4 / 4.0
    length = max(length, 1e-9 * max(radius, 1e-30))
    axial = e * area / length
    shear = 1.0 / (length ** 3 / (12.0 * e * inertia) + length / (SHEAR_FACTOR * g * area))
    return axial, shear


def _unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def _perpendicular(n: np.ndarray) -> np.ndarray:
    k = int(np.argmin(np.abs(n)))
    e = np.zeros(3)
    e[k] = 1.0
    return _unit(e - float(e @ n) * n)


def _g(v: float) -> str:
    return f"{float(v):.6g}"


LINE_MAX = 120      # CalculiX truncates lines over 132 characters; comment lines are wrapped well before that


def _wrap(text: str, prefix: str = "", width: int = LINE_MAX) -> list[str]:
    """`text` as lines of at most `width` characters, each starting with `prefix`; continuation lines are indented."""
    words, lines, cur = text.split(), [], prefix
    for w in words:
        if len(cur) + len(w) + 1 > width and cur.strip(" *"):
            lines.append(cur.rstrip())
            cur = prefix + "  " + w
        else:
            cur = (cur + " " + w) if cur != prefix else cur + w
    if cur.strip(" *"):
        lines.append(cur.rstrip())
    return lines


class Plan:
    """What the settings ask for, resolved against the import's fastener report and interfaces before meshing."""

    def __init__(self) -> None:
        self.units = "mm"
        self.bolts: list[dict[str, Any]] = []          # accepted joints, in group order
        self.left_out: list[dict[str, Any]] = []       # every body that leaves the mesh: {tag, name, group, volume}
        self.left_only: list[int] = []                 # groups that are only left out (they hold nothing)
        self.not_idealised: list[dict[str, Any]] = []  # {body, name, code, reason}
        self.regions: list[dict[str, Any]] = []        # refinement regions for rings that are not a face of their own
        self.settings: Any = None                      # ConnectionSettings
        self.interfaces: list[dict[str, Any]] = []     # touching pairs with their own faces, from the import's report
        self.not_applied: list[str] = []
        self.labels: dict[int, str] = {}

    # ---- before meshing -------------------------------------------------------------------------------------------
    @property
    def removed(self) -> set[int]:
        return {int(b["tag"]) for b in self.left_out}

    def apply(self, settings: Any, all_bodies: list[int]) -> Any:
        """The mesh settings with the fastener bodies taken out of the bodies to mesh, and a refinement region on every
        bearing ring that is not a face of its own (so that the ring holds element faces)."""
        update: dict[str, Any] = {}
        if self.removed:
            wanted = [int(t) for t in (settings.bodies or all_bodies)]
            update["bodies"] = [t for t in wanted if t not in self.removed]
        if self.regions:
            from ..models import RefinementRegion

            update["refinement_regions"] = list(settings.refinement_regions) + [RefinementRegion(**r) for r in self.regions]
        return settings.model_copy(update=update) if update else settings

    def interface_kinds(self, ties: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """(ties, contacts, rows): the interfaces the deck writes as *TIE and as *CONTACT PAIR, as
        mesh_worker._tie_surfaces takes them, and a row per interface for the report. ties: the job's own ties (bodies
        of different share-topology groups, swept bodies with their neighbours)."""
        cs = self.settings
        chosen: dict[frozenset[int], Any] = {}
        for c in cs.interfaces:
            if c.enabled and not c.outdated:
                chosen[frozenset((int(c.body_a.tag), int(c.body_b.tag)))] = c
        out_t: list[dict[str, Any]] = []
        out_c: list[dict[str, Any]] = []
        rows: list[dict[str, Any]] = []
        seen: set[frozenset[int]] = set()

        def take(t: dict[str, Any], was: str) -> None:
            pair = frozenset((int(t["a"]), int(t["b"])))
            if pair & self.removed:
                return
            c = chosen.get(pair)
            kind = c.kind if c is not None else (was if cs.interface_default == "as_imported" else cs.interface_default)
            if t.get("shared") and kind != "tie":
                # a swept body and its neighbour use one face: its element faces cannot be told apart for a contact
                self.not_applied.append(f"{self._pair(t)}: a swept body is joined to its neighbour by a tie on the face they share; "
                                        f"\"{kind}\" is not available there, the tie is kept.")
                kind = "tie"
            friction = None
            if kind == "contact":
                friction = float(c.friction) if c is not None and c.friction is not None else float(cs.friction)
            row = {"a": int(t["a"]), "b": int(t["b"]), "kind": kind, "was": was, "friction": friction, "chosen": c is not None}
            rows.append(row)
            if kind == "tie":
                out_t.append(t)
            elif kind == "contact":
                out_c.append({**t, "friction": friction, "row": row})

        for t in ties:
            seen.add(frozenset((int(t["a"]), int(t["b"]))))
            take(t, "tie")
        for i in self.interfaces:
            pair = frozenset((int(i["a"]), int(i["b"])))
            if pair in seen:
                continue
            seen.add(pair)
            take({**i, "why": "touching bodies that keep their own faces"}, "none")
        for pair, c in chosen.items():
            if pair not in seen and not (pair & self.removed) and c.kind != "none":
                names = " and ".join(self.labels.get(t, f"Body {t}") for t in sorted(pair))
                self.not_applied.append(f"{names}: \"{c.kind}\" was chosen, but the two bodies share their nodes or do not touch in this "
                                        "geometry. Contact and ties need bodies that keep their own faces: put them in different "
                                        "share-topology groups or switch the conformal assembly off.")
        return out_t, out_c, rows

    def _pair(self, t: dict[str, Any]) -> str:
        return f"{self.labels.get(int(t['a']), 'Body ' + str(t['a']))} and {self.labels.get(int(t['b']), 'Body ' + str(t['b']))}"

    # ---- after meshing --------------------------------------------------------------------------------------------
    def build(self, coords: np.ndarray, blocks: list[dict[str, Any]], face_elements: dict[int, np.ndarray], elem_body: np.ndarray,
              body_index: dict[int, int], next_element: int, avoid: list[list[tuple[int, int]]] | None = None,
              contacts: list[dict[str, Any]] | None = None, interface_rows: list[dict[str, Any]] | None = None,
              tie_count: int = 0) -> "Deck":
        """The deck entities of the plan on the finished mesh. coords: (N, 3), node id = row + 1; blocks: the element
        blocks of mesh_worker._collect_mesh with their offsets; face_elements: CAD face -> rows (element index, local
        face), both from 0; elem_body: element -> index in the job's body list, body_index: body tag -> that index;
        next_element: the first free element id; avoid: surfaces [(element id, local face), both from 1] whose nodes are
        dependent in a tie already and must not be coupled again (the slave sides of the ties); contacts: [{"slave", "master", "friction", "comment"}] naming surfaces the job
        made; interface_rows: the report rows of Plan.interface_kinds."""
        deck = Deck(self, len(coords), next_element)
        mesh = _MeshFaces(coords, blocks, face_elements, elem_body, body_index)
        used = np.zeros(len(coords), dtype=bool)
        for surface in avoid or []:
            if len(surface):
                used[mesh.nodes_of(np.asarray(surface, dtype=np.int64) - 1)] = True
        for b in self.bolts:
            ends = []
            for end in b["ends"]:
                rows, info = mesh.end_faces(end, used)
                ends.append((rows, info))
            if any(len(rows) == 0 for rows, _ in ends):
                self.not_idealised.append({"body": b["body"], "name": b["name"], "code": "no_element_faces",
                                           "reason": f"{b['name']} {REASONS['no_element_faces']}: its bodies are left out and no "
                                                     "bolt is written in their place."})
                continue
            for rows, _ in ends:
                used[mesh.nodes_of(rows)] = True
            deck.add_bolt(b, ends)
        deck.contacts = list(contacts or [])
        deck.interface_rows = list(interface_rows or [])
        deck.tie_count = tie_count
        return deck


class _MeshFaces:
    """Element faces of the volume mesh on CAD faces: their nodes, centres and areas."""

    def __init__(self, coords: np.ndarray, blocks: list[dict[str, Any]], face_elements: dict[int, np.ndarray], elem_body: np.ndarray,
                 body_index: dict[int, int]):
        self.coords, self.blocks, self.face_elements, self.elem_body, self.body_index = coords, blocks, face_elements, elem_body, body_index

    def rows_on(self, faces: list[int], body: int) -> np.ndarray:
        parts = [self.face_elements[int(f)] for f in faces if int(f) in self.face_elements]
        rows = np.concatenate(parts).astype(np.int64) if parts else np.zeros((0, 2), dtype=np.int64)
        rows = rows[rows[:, 0] != 0xFFFFFFFF]
        bi = self.body_index.get(int(body))
        if bi is None:
            return rows[:0]
        rows = rows[self.elem_body[rows[:, 0]] == bi]
        return np.unique(rows, axis=0) if len(rows) else rows

    def _each(self, rows: np.ndarray):
        """(mask of rows, (n, k) corner node ids, all node ids of the face's elements) per block and local face."""
        for blk in self.blocks:
            fam = FAMILY.get(blk["gmsh_type"])
            if fam is None:
                continue
            inb = (rows[:, 0] >= blk["offset"]) & (rows[:, 0] < blk["offset"] + len(blk["conn"]))
            if not inb.any():
                continue
            for k, f in enumerate(FACES[fam]):
                m = inb & (rows[:, 1] == k)
                if m.any():
                    yield m, blk["conn"][rows[m, 0] - blk["offset"]][:, list(f)], blk, k

    def geometry(self, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Centre and area of every row's element face (corner nodes)."""
        centre = np.zeros((len(rows), 3))
        area = np.zeros(len(rows))
        for m, corners, _, _ in self._each(rows):
            p = self.coords[corners]
            centre[m] = p.mean(axis=1)
            a = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
            if corners.shape[1] == 4:
                a = a + 0.5 * np.linalg.norm(np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 0]), axis=1)
            area[m] = a
        return centre, area

    def corner_nodes(self, rows: np.ndarray) -> list[np.ndarray]:
        """Per row, the ids of the face's corner nodes."""
        out: list[np.ndarray] = [np.zeros(0, dtype=np.int64)] * len(rows)
        for m, corners, _, _ in self._each(rows):
            for i, c in zip(np.nonzero(m)[0], corners):
                out[int(i)] = c
        return out

    def nodes_of(self, rows: np.ndarray) -> np.ndarray:
        """Every node of the element faces (mid-side nodes included): the nodes a coupling on these faces constrains."""
        parts = []
        for m, corners, blk, k in self._each(rows):
            conn = blk["conn"][rows[m, 0] - blk["offset"]]
            if conn.shape[1] == corners.shape[1] or conn.shape[1] <= blk["corners"]:
                parts.append(corners.ravel())
                continue
            # a higher-order node belongs to the face when it lies in the plane of the face's corners or on its curved
            # patch: take the nodes of the element whose two nearest corners are both corners of this face (mid-side
            # nodes of the face's edges), by position
            p = self.coords[conn]                       # (n, nn, 3)
            pc = self.coords[corners]                   # (n, k, 3)
            nc = blk["corners"]
            mids = conn[:, nc:]
            pm = p[:, nc:]
            pall = p[:, :nc]
            edges = [(a, b) for a in range(nc) for b in range(a + 1, nc)]
            mid_of = np.stack([(pall[:, a] + pall[:, b]) / 2.0 for a, b in edges], axis=1)      # (n, edges, 3)
            d = np.linalg.norm(pm[:, :, None, :] - mid_of[:, None, :, :], axis=3)                # (n, mids, edges)
            nearest = np.argmin(d, axis=2)                                                       # edge of every mid node
            on_face = np.zeros(mids.shape, dtype=bool)
            face_set = [set(int(x) for x in row) for row in corners]
            ea = np.array([e[0] for e in edges])
            eb = np.array([e[1] for e in edges])
            ca, cb = conn[np.arange(len(conn))[:, None], ea[nearest]], conn[np.arange(len(conn))[:, None], eb[nearest]]
            for i in range(len(conn)):
                fs = face_set[i]
                on_face[i] = [int(a) in fs and int(b) in fs for a, b in zip(ca[i], cb[i])]
            parts.append(corners.ravel())
            parts.append(mids[on_face])
        return np.unique(np.concatenate(parts)) if parts else np.zeros(0, dtype=np.int64)

    def end_faces(self, end: dict[str, Any], used: np.ndarray) -> tuple[np.ndarray, dict[str, Any]]:
        """The element faces one end of a bolt is coupled to, and what the report says about them."""
        rows = self.rows_on(end["faces"], end["body"])
        # method "faces": the end's faces are the bearing faces themselves (the footprint of a washer or a nut, the
        # wall of a threaded hole): nothing is approximated and no exact area is compared. "ring" / "wall_length": the
        # element faces inside the ring or the engaged length of a larger face, with the area they miss or add
        info: dict[str, Any] = {"side": end["side"], "kind": end["kind"], "body": int(end["body"]), "method": "faces", "faces": 0,
                                "area": 0.0, "exact_area": None, "area_delta_percent": None, "dropped": 0}
        if not len(rows):
            return rows, info
        centre, area = self.geometry(rows)
        c0, n = np.asarray(end["centre"], dtype=float), _unit(end["normal"])
        v = centre - c0
        axial = v @ n
        radial = np.linalg.norm(v - np.outer(axial, n), axis=1)
        ri, ro, length = float(end["inner_radius"]), float(end["outer_radius"]), float(end.get("length") or 0.0)
        tol = 1e-6 * max(ro, 1e-30)
        corners = self.corner_nodes(rows)
        if end["kind"] == "ring":
            pts = self.coords[np.unique(np.concatenate(corners))] - c0
            reach = float(np.linalg.norm(pts - np.outer(pts @ n, n), axis=1).max())
            if reach > ro * (1.0 + 1e-3) + tol:
                info["exact_area"] = math.pi * (ro * ro - ri * ri)
                # the bearing face is the body's whole face (an import that does not split it): the ring is the element
                # faces whose centre lies in it; on a mesh too coarse for that, the faces nearest the ring's middle
                info["method"] = "ring"
                keep = (radial >= ri - tol) & (radial <= ro + tol)
                grow = ro
                while area[keep].sum() < 0.5 * info["exact_area"] and grow < 3.0 * ro:
                    grow *= 1.25
                    keep = radial <= grow
                    info["method"] = "ring_widened"
                rows, area, corners = rows[keep], area[keep], [c for c, k in zip(corners, keep) if k]
        elif end["kind"] == "wall" and length > 0:
            pts = (self.coords[np.unique(np.concatenate(corners))] - c0) @ n
            if pts.min() < -1e-3 * length - tol or pts.max() > length * (1.0 + 1e-3) + tol:
                info["method"] = "wall_length"
                keep = (axial >= -tol) & (axial <= length + tol)
                if not keep.any():
                    keep = np.abs(axial - 0.5 * length) <= np.abs(axial - 0.5 * length).min() + tol
                rows, area, corners = rows[keep], area[keep], [c for c, k in zip(corners, keep) if k]
                info["exact_area"] = 2.0 * math.pi * ro * length
        # a node can be the dependent of one constraint only: faces that touch a node already tied or coupled are dropped
        if len(rows):
            free = np.array([not used[c].any() for c in corners], dtype=bool)
            if free.any() and not free.all():
                info["dropped"] = int((~free).sum())
                rows, area = rows[free], area[free]
            elif not free.any():
                info["dropped"] = int(len(rows))
                rows, area = rows[:0], area[:0]
        info["faces"] = int(len(rows))
        info["area"] = float(area.sum())
        if info["exact_area"]:
            info["area_delta_percent"] = round(100.0 * (info["area"] - info["exact_area"]) / info["exact_area"], 3)
        return rows, info


class Deck:
    """The connection block of one deck: nodes, elements, surfaces and keyword lines, with its report."""

    def __init__(self, plan: Plan, mesh_nodes: int, next_element: int):
        self.plan = plan
        self.first_node = mesh_nodes + 1
        self.next_node = mesh_nodes + 1
        self.next_element = int(next_element)
        self.nodes: list[tuple[int, np.ndarray]] = []
        self.surfaces: dict[str, list[tuple[int, int]]] = {}
        self.bolts: list[dict[str, Any]] = []
        self.contacts: list[dict[str, Any]] = []
        self.interface_rows: list[dict[str, Any]] = []
        self.tie_count = 0

    def _node(self, xyz) -> int:
        nid = self.next_node
        self.next_node += 1
        self.nodes.append((nid, np.asarray(xyz, dtype=float)))
        return nid

    def _element(self) -> int:
        eid = self.next_element
        self.next_element += 1
        return eid

    def add_bolt(self, b: dict[str, Any], ends: list[tuple[np.ndarray, dict[str, Any]]]) -> None:
        k = len(self.bolts) + 1
        pa, pb = np.asarray(b["ends"][0]["point"], dtype=float), np.asarray(b["ends"][1]["point"], dtype=float)
        a, bn, m = self._node(pa), self._node(pb), self._node(pa)
        p = self._node(0.5 * (pa + pb))
        names = []
        for (rows, info), end in zip(ends, b["ends"]):
            name = f"BOLT{k}_{end['side'].upper()}"
            if name in names:
                name += "_2"
            names.append(name)
            self.surfaces[name] = [(int(e) + 1, int(l) + 1) for e, l in rows]
            info["surface"] = name
        self.bolts.append({**{key: b[key] for key in ("group", "label", "kind", "body", "name", "diameter", "preload", "preload_source",
                                                      "removed")},
                           "id": k, "length": b["length"], "axis": [float(x) for x in b["axis"]],
                           "stiffness": {"axial": b["axial"], "shear": b["shear"]},
                           "nodes": {"head": a, "end": bn, "cut": m, "pretension": p}, "element": self._element(),
                           "springs": [self._element(), self._element(), self._element()],
                           "ends": [info for _, info in ends], "radius": b["radius"]})

    # ---- what the deck writer and the job take --------------------------------------------------------------------
    def node_rows(self) -> np.ndarray:
        return np.array([[nid, *xyz] for nid, xyz in self.nodes], dtype=float).reshape(-1, 4)

    def comments(self) -> list[str]:
        """Lines for the head of the deck: every simplification says what it took out (mission rule)."""
        plan = self.plan
        out: list[str] = []
        if self.bolts:
            out.append(f"Connections: {len(self.bolts)} fastener(s) idealised as beam bolts ({FORMULA}).")
        if plan.left_out:
            counts: dict[str, int] = {}
            for r in plan.left_out:
                base = r["name"].rsplit(" (", 1)[0] if r["name"].endswith(")") else r["name"]
                counts[base] = counts.get(base, 0) + 1
            named = ", ".join(f"{n} x {c}" if c > 1 else n for n, c in list(counts.items())[:12]) + (" ..." if len(counts) > 12 else "")
            vol = sum(r["volume"] or 0.0 for r in plan.left_out)
            out.append(f"Connections: {len(plan.left_out)} fastener bodies are left out of the mesh ({named}); their volume "
                       f"{_g(vol)} {plan.units}^3 is not in the model.")
        for r in plan.not_idealised:
            out.append(f"Connections: not idealised: {r['reason']}")
        n_c = len(self.contacts)
        if n_c:
            out.append(f"Connections: {n_c} interface(s) written as *CONTACT PAIR (penalty, surface to surface).")
        return [line for text in out for line in _wrap(text, width=LINE_MAX - 3)]

    def lines(self, surface_names: dict[str, str]) -> list[str]:
        """The keyword lines of the block. surface_names: {name given: name written} of the deck's surfaces."""
        plan = self.plan
        L: list[str] = []
        if not self.bolts and not self.contacts:
            return L
        L.append("** ---- Connections (mesh0 connection manager) ----")
        if self.bolts:
            L.append(f"** {len(self.bolts)} beam bolt(s). Each: reference nodes A (head side) and B (other end) coupled to the bearing faces,")
            L.append("** a cut node M on A, a pre-tensioned B31 from B to M, SPRING2 elements from M to A with the shank stiffness,")
            L.append("** and a pre-tension node P. CalculiX replaces the pre-tensioned B31 by a constraint along its axis.")
            L += _wrap(USE, "** ")
            for b in self.bolts:
                gone = ", ".join(r["name"] for r in b["removed"])
                L += _wrap(f"BOLT{b['id']}: {b['name']}, diameter {_g(b['diameter'])}, length {_g(b['length'])}, preload {_g(b['preload'])} N "
                           f"({'set by the user' if b['preload_source'] == 'user' else PRELOAD_RULE}); A {b['nodes']['head']}, B {b['nodes']['end']}, "
                           f"M {b['nodes']['cut']}, P {b['nodes']['pretension']}; replaces {gone}", "** ")
            for label, key in (("BOLT_REF_NODES", ("head", "end")), ("BOLT_CUT_NODES", ("cut",)), ("BOLT_PRETENSION_NODES", ("pretension",))):
                L.append(f"*NODE, NSET={label}")
                want = {b["nodes"][k] for b in self.bolts for k in key}
                L += [f"{nid}, {xyz[0]:.10g}, {xyz[1]:.10g}, {xyz[2]:.10g}" for nid, xyz in self.nodes if nid in want]
            for b in self.bolts:
                L.append(f"*NSET, NSET=BOLT{b['id']}_PRETENSION")
                L.append(f"{b['nodes']['pretension']}")
            for b in self.bolts:
                L.append(f"*ELEMENT, TYPE=B31, ELSET=BOLT{b['id']}")
                L.append(f"{b['element']}, {b['nodes']['end']}, {b['nodes']['cut']}")
                for eid, part in zip(b["springs"], ("AXIAL", "SHEAR1", "SHEAR2")):
                    L.append(f"*ELEMENT, TYPE=SPRING2, ELSET=BOLT{b['id']}_{part}")
                    L.append(f"{eid}, {b['nodes']['cut']}, {b['nodes']['head']}")
            L.append("*ELSET, ELSET=BOLT_BEAMS")
            ids = [str(b["element"]) for b in self.bolts]
            L += [", ".join(ids[i:i + 16]) for i in range(0, len(ids), 16)]
            e = E_MPA * (1.0e6 if plan.units == "m" else 1.0)
            L.append(f"** Placeholder material and sections of the fasteners: the least this block cannot exist without. The solver setup")
            L.append("** replaces them (material, preload and steps are not part of a mesh deck).")
            L.append(f"*MATERIAL, NAME={MATERIAL}")
            L.append("*ELASTIC")
            L.append(f"{_g(e)}, {NU}")
            for b in self.bolts:
                n = np.asarray(b["axis"])
                p1 = _perpendicular(n)
                L.append(f"*BEAM SECTION, ELSET=BOLT{b['id']}, MATERIAL={MATERIAL}, SECTION=CIRC")
                L.append(f"{_g(b['radius'])}, {_g(b['radius'])}")
                L.append(f"{p1[0]:.10g}, {p1[1]:.10g}, {p1[2]:.10g}")
                L.append(f"*ORIENTATION, NAME=BOLT{b['id']}_AXIS, SYSTEM=RECTANGULAR")
                L.append(f"{n[0]:.10g}, {n[1]:.10g}, {n[2]:.10g}, {p1[0]:.10g}, {p1[1]:.10g}, {p1[2]:.10g}")
                for dof, part, kk in ((1, "AXIAL", b["stiffness"]["axial"]), (2, "SHEAR1", b["stiffness"]["shear"]), (3, "SHEAR2", b["stiffness"]["shear"])):
                    L.append(f"*SPRING, ELSET=BOLT{b['id']}_{part}, ORIENTATION=BOLT{b['id']}_AXIS")
                    L.append(f"{dof}, {dof}")
                    L.append(f"{kk:.10g}")
            for b in self.bolts:
                for end, ref in zip(b["ends"], (b["nodes"]["head"], b["nodes"]["end"])):
                    s = surface_names.get(end["surface"], end["surface"])
                    L.append(f"*COUPLING, REF NODE={ref}, SURFACE={s}, CONSTRAINT NAME={s}")
                    L.append("*KINEMATIC")
                    L.append("1, 3")
            # every pre-tension section before the equations across the axis: CalculiX then takes the cut node's dof
            # along the axis for the pre-tension constraint and the equations take its other two
            for b in self.bolts:
                n = np.asarray(b["axis"])
                L.append(f"*PRE-TENSION SECTION, ELEMENT={b['element']}, NODE={b['nodes']['pretension']}")
                L.append(f"{n[0]:.10g}, {n[1]:.10g}, {n[2]:.10g}")
            for b in self.bolts:
                n = np.asarray(b["axis"])
                i = int(np.argmax(np.abs(n)))
                m, bn = b["nodes"]["cut"], b["nodes"]["end"]
                for j in (x for x in range(3) if x != i):
                    c = float(n[j] / n[i])
                    terms = [(m, j + 1, 1.0), (bn, j + 1, -1.0)]
                    if abs(c) > 1e-12:
                        terms += [(m, i + 1, -c), (bn, i + 1, c)]
                    L.append("*EQUATION")
                    L.append(f"{len(terms)}")
                    L.append(", ".join(f"{nd}, {dof}, {co:.12g}" for nd, dof, co in terms))
        if self.contacts:
            k = PENALTY_N_PER_MM3 * (1.0e9 if plan.units == "m" else 1.0)
            written: set[str] = set()
            for c in self.contacts:
                mu = float(c.get("friction") or 0.0)
                name = INTERACTION if mu == 0 else f"{INTERACTION}_MU{int(round(mu * 1000)):03d}"
                c["interaction"] = name
                if name not in written:
                    written.add(name)
                    L.append("** Contact: penalty, surface to surface; the normal stiffness is a placeholder (about 50 x E of steel per mm)")
                    L.append(f"*SURFACE INTERACTION, NAME={name}")
                    L.append("*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=LINEAR")
                    L.append(f"{_g(k)}")
                    if mu > 0:
                        L.append("*FRICTION")
                        L.append(f"{_g(mu)}, {_g(k * STICK_RATIO)}")
            for c in self.contacts:
                slave, master = surface_names.get(c["slave"]), surface_names.get(c["master"])
                if not slave or not master:
                    continue
                if c.get("comment"):
                    L += _wrap(c["comment"], "** ")
                L.append(f"*CONTACT PAIR, INTERACTION={c['interaction']}, TYPE=SURFACE TO SURFACE")
                L.append(f"{slave}, {master}")
        if self.bolts:
            L.append("** Preload, for the solver setup: in the first step a *CLOAD on dof 1 of each pre-tension node,")
            L.append("** in later steps *BOUNDARY, FIXED on that dof (the reaction force there is then the bolt force):")
            for b in self.bolts:
                L.append(f"**   {b['nodes']['pretension']}, 1, {_g(b['preload'])}")
        return L

    def report(self, surface_names: dict[str, str] | None = None) -> dict[str, Any]:
        plan = self.plan
        names = surface_names or {}
        bolts = []
        for b in self.bolts:
            row = {k: v for k, v in b.items() if k not in ("radius",)}
            row["ends"] = [{**e, "surface": names.get(e["surface"], e["surface"])} for e in b["ends"]]
            bolts.append(row)
        interfaces = []
        for r in self.interface_rows:
            interfaces.append({**r, "names": [plan.labels.get(r["a"], f"Body {r['a']}"), plan.labels.get(r["b"], f"Body {r['b']}")]})
        contacts = [{"slave": names.get(c["slave"], c["slave"]), "master": names.get(c["master"], c["master"]),
                     "interaction": c.get("interaction"), "friction": c.get("friction")} for c in self.contacts
                    if not names or (c["slave"] in names and c["master"] in names)]
        vol = sum(r["volume"] or 0.0 for r in plan.left_out)
        e = E_MPA * (1.0e6 if plan.units == "m" else 1.0)
        return {
            "summary": {"bolts": len(bolts), "couplings": 2 * len(bolts), "pretension_nodes": len(bolts),
                        "bodies_left_out": len(plan.left_out), "left_out_only": len(plan.left_only),
                        "contact_pairs": len(contacts), "ties": int(self.tie_count),
                        "preload_total": float(sum(b["preload"] for b in bolts)), "removed_volume": float(vol),
                        "not_idealised": len(plan.not_idealised)},
            "bolts": bolts, "left_out": plan.left_out, "left_out_only": plan.left_only,
            "not_idealised": plan.not_idealised, "interfaces": interfaces, "contacts": contacts, "not_applied": plan.not_applied,
            "material": {"name": MATERIAL, "elastic": [e, NU], "placeholder": True},
            "interaction": {"name": INTERACTION, "normal_stiffness": PENALTY_N_PER_MM3 * (1.0e9 if plan.units == "m" else 1.0),
                            "stick_ratio": STICK_RATIO, "placeholder": True},
            "preload_rule": PRELOAD_RULE, "formula": FORMULA, "use": USE, "units": plan.units,
        }


def plan(settings: Any, context: dict[str, Any] | None, labels: dict[int, str], warnings: list[str], units: str = "mm",
         volume_of: Callable[[int], float | None] | None = None, face_reach: Callable[[int, list[float]], float | None] | None = None,
         log: Callable[[str], None] | None = None) -> Plan | None:
    """Resolve `settings.connections` against the import's fastener report and interfaces (context: {"fasteners":
    the report, "interfaces": [...]}, both in the report's tags, which are the model's). None when nothing is chosen.

    labels: body tag -> name; volume_of(tag) -> the body's volume or None; face_reach(face tag, centre) -> the largest
    distance of the face's bounding box from `centre`, or None (used to tell a ring that is a face of its own from a
    ring on a whole flange face). A fastener that cannot be idealised is named with the reason and stays in the mesh."""
    cs = settings.connections
    if not cs.active():
        return None
    out = Plan()
    out.units, out.settings, out.labels = units, cs, dict(labels)
    context = context or {}
    report = context.get("fasteners") or {}
    groups = {int(g["bolt"]): g for g in report.get("groups") or []} if report.get("status") == "done" else {}
    wanted = set(int(t) for t in settings.bodies) if settings.bodies else None

    def name(t: int) -> str:
        return labels.get(int(t)) or f"Body {t}"

    def refuse(tag: int, code: str) -> None:
        out.not_idealised.append({"body": int(tag), "name": name(tag), "code": code, "reason": f"{name(tag)} {REASONS[code]}."})

    accepted: list[tuple[dict[str, Any], float | None]] = []
    seen: set[int] = set()
    for c in cs.fasteners:
        if not c.enabled:
            continue
        for ref in c.bolts:
            tag = int(ref.tag)
            if ref.dim != 3 or tag in seen:
                continue
            seen.add(tag)
            if not groups:
                refuse(tag, "no_report")
            elif tag not in groups:
                refuse(tag, "not_a_group")
            else:
                accepted.append((groups[tag], c.preload))
    accepted.sort(key=lambda x: int(x[0]["id"]))
    taken: dict[int, int] = {}
    clamped_by: set[int] = set()
    passed: list[tuple[dict[str, Any], float | None]] = []
    for g, preload in accepted:
        bodies = [int(t) for t in g["bodies"]]
        if any(t in taken for t in bodies):
            refuse(int(g["bolt"]), "in_another")
            continue
        if g.get("joint"):
            ends = [g["bearing"][0], g["bearing"][-1]] if len(g.get("bearing") or []) >= 2 else []
            if not ends or any(e["kind"] == "embedded" for e in ends):
                refuse(int(g["bolt"]), "embedded" if ends else "no_faces")
                continue
            if any(not e.get("faces") for e in ends):
                refuse(int(g["bolt"]), "no_faces")
                continue
            if wanted is not None and any(int(e["body"]) not in wanted for e in ends):
                refuse(int(g["bolt"]), "not_meshed")
                continue
        for t in bodies:
            taken[t] = int(g["id"])
        clamped_by.update(int(e["body"]) for e in (g.get("bearing") or []))
        passed.append((g, preload))
    # a fastener body that another accepted fastener bears on cannot leave the mesh
    final: list[tuple[dict[str, Any], float | None]] = []
    for g, preload in passed:
        if any(int(t) in clamped_by for t in g["bodies"]):
            refuse(int(g["bolt"]), "holds")
            for t in g["bodies"]:
                taken.pop(int(t), None)
            continue
        final.append((g, preload))
    for g, preload in final:
        removed = [{"tag": int(t), "name": name(t), "group": int(g["id"]), "volume": volume_of(int(t)) if volume_of else None} for t in g["bodies"]]
        out.left_out += removed
        if not g.get("joint"):
            out.left_only.append(int(g["id"]))
            continue
        ends = []
        for e in (g["bearing"][0], g["bearing"][-1]):
            n = _unit(e["normal"])
            centre = np.asarray(e["centre"], dtype=float)
            point = centre + n * (0.5 * float(e.get("length") or 0.0)) if e["kind"] == "wall" else centre
            ends.append({"side": e["side"], "kind": e["kind"], "body": int(e["body"]), "faces": [int(f) for f in e["faces"]],
                         "centre": [float(x) for x in centre], "normal": [float(x) for x in n], "inner_radius": float(e["inner_radius"]),
                         "outer_radius": float(e["outer_radius"]), "length": float(e.get("length") or 0.0), "point": [float(x) for x in point]})
            if e["kind"] == "ring" and face_reach is not None:
                reach = max((face_reach(int(f), [float(x) for x in centre]) or 0.0) for f in e["faces"])
                ro, ri = float(e["outer_radius"]), float(e["inner_radius"])
                if reach > 1.5 * ro and ro > ri:
                    out.regions.append({"name": f"Bearing ring of {name(g['bolt'])}", "shape": "sphere", "center": [float(x) for x in centre],
                                        "radius": 1.2 * ro, "element_size": (ro - ri) / RING_REFINE})
        pa, pb = np.asarray(ends[0]["point"]), np.asarray(ends[1]["point"])
        length = float(np.linalg.norm(pa - pb))
        axis = _unit(pa - pb) if length > 0 else _unit(g["axis"]["direction"])
        radius = float(g["shank_radius"])
        axial, shear = shank_stiffness(radius, length, units)
        out.bolts.append({"group": int(g["id"]), "label": g.get("label") or name(g["bolt"]), "kind": g["kind"], "body": int(g["bolt"]),
                          "name": name(g["bolt"]), "radius": radius, "diameter": 2.0 * radius, "length": length, "axis": axis,
                          "axial": axial, "shear": shear, "ends": ends, "removed": removed,
                          "preload": float(preload) if preload is not None else default_preload(2.0 * radius, units),
                          "preload_source": "user" if preload is not None else "rule"})
    for r in out.not_idealised:
        warnings.append(f"Fastener not idealised: {r['reason']} It is meshed as the solid it is.")
    # touching pairs that keep their own faces (an import that does not merge them), for ties and contact pairs
    for i in context.get("interfaces") or []:
        if i.get("kind") != "contact" or not i.get("faces_a") or not i.get("faces_b"):
            continue
        if set(i["faces_a"]) & set(i["faces_b"]):
            continue    # shared faces: one mesh, nothing to join
        out.interfaces.append({"a": int(i["body_a"]), "b": int(i["body_b"]), "faces_a": [int(f) for f in i["faces_a"]],
                               "faces_b": [int(f) for f in i["faces_b"]]})
    if log is not None:
        if out.bolts or out.left_out:
            log(f"Connections: {len(out.bolts)} fastener(s) become beam bolts; {len(out.left_out)} bodies leave the mesh"
                + (f" ({len(out.left_only)} fastener(s) that hold nothing are only left out)" if out.left_only else "") + ".")
        if out.regions:
            log(f"Connections: {len(out.regions)} bearing ring(s) lie on a whole face of their body: the mesh is refined there so that "
                "the ring holds element faces.")
    return out


def report_warnings(report: dict[str, Any]) -> list[str]:
    """What the job's warnings say about a connection report: a ring that had to be widened, faces dropped from a
    coupling, a bolt whose bodies left the mesh with nothing written in their place."""
    out: list[str] = []
    for b in report["bolts"]:
        for e in b["ends"]:
            if e["method"] == "ring_widened":
                out.append(f"BOLT{b['id']} ({b['name']}): the mesh is too coarse for its bearing ring; the coupling takes the element "
                           f"faces nearest to it ({e['area_delta_percent']:+.0f} % of the ring's area). A finer mesh there gives the ring itself.")
            if e.get("dropped"):
                out.append(f"BOLT{b['id']} ({b['name']}): {e['dropped']} element face(s) of its {e['side']} coupling touch a node that a tie or "
                           "another coupling already constrains and were left out of the coupling.")
    for r in report["not_idealised"]:
        if r.get("code") == "no_element_faces":
            out.append(f"Fastener not connected: {r['reason']}")
    return out

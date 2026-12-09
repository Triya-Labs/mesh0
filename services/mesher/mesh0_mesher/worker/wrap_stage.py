"""Wrap stage of the mesh job (Wave C PR-C4): "Wrap and mesh", the watertight fallback.

Runs only when the job asks for it (`global_settings.wrap`): an STL with holes, flipped or doubled triangles has no
volume to fill, and a B-Rep whose faces cross or overlap stops the volume mesher. The stage takes the triangles of
every face of the model as imported (the input triangles of a mesh file, a fine tessellation of a CAD file), hands
them to the repair engine (`repair/wrap.py`: winding number, background mesh, MMG3D level set in a child process) and
replaces the model by the wrapped body: discrete volumes with the tetrahedra, and one discrete face per source face
that is still on the wrap, under the tag of that face, so face selections keep their meaning.

From there the job is the product's own: quality gates, verdict, quadratic step, sets, deck, .msh and viewer read the
model as for any other mesh. gmsh meshes nothing in a wrapped job (the wrapped bodies are hidden from it).

Nothing is silent: `Wrapped.report` goes into the summary as "wrap" with the volume of the wrap, the reference volume
and where it comes from, the volume delta, the largest and mean distance of the wrap from the source, the thin walls
named before the wrap ran, the faces that are not on the wrap, and what of the job's settings a wrap cannot apply.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

import gmsh
import numpy as np

from ..models import MeshSettings
from ..repair import wrap as W
from . import instancing, part_cap
from .sizing import resolve_sizes, threads_for

# source tessellation of a CAD face: segments per full circle (the chord error is 0.06 % of the radius, so a wrapped
# cylinder loses 0.08 % of its volume to the source alone) and the largest triangle edge as a share of the diagonal
TESSELLATION_PER_CIRCLE = 90
TESSELLATION_MAX = 0.1
TESSELLATION_MIN_PER_SIZE = 1.0 / 6.0   # smallest source triangle edge as a share of the wrap's element size
MMG_BUDGET_S = 300.0     # MESH0_WRAP_BUDGET_S overrides
# a mid-side node of the skin is put on the source only when that moves it by at most this share of its edge
MIDSIDE_MAX = 0.15
# ... and a tetrahedron that the move takes under this SICN (the gate fails at 0.01) gets those nodes back
MIDSIDE_SICN_FLOOR = 0.05
MIDSIDE_GUARD_ROUNDS = 4
# rough element count of a wrap from the source's volume and area and the element size (leaky sphere and F01 at the
# default size): the estimate job does not run the wrap
ESTIMATE_PER_VOLUME = 5.5
ESTIMATE_PER_AREA = 23.0


# Wave D PR-D7 (findings C8-6 and C8-7 of the Wave C gate run):
# a wrap that keeps less than this share of the source's volume is refused with the reason, and nothing is written
# (two pilot assemblies and a thin duct wrapped to 23 %, 44 % and 41 % of their volume and still gave a mesh and a
# deck). Judged where the source's volume is known: CAD bodies, or triangles that close
MIN_KEPT_VOLUME = 0.90
# ... and so is one with more than this share of it (not in the plan's wording, which names the loss only: the 1 mm
# plate B01 comes out 16 % heavier at an element size of 2.6 mm, because a wall under an element thickens before it
# vanishes; a closed gap or cavity reads the same way)
MAX_KEPT_VOLUME = 1.10
# outside this volume delta a finer element size is proposed (the pilot counts a wrapped model only inside it) ...
VOLUME_LINE_PERCENT = 1.0
# ... the size at which the delta should be this: a wrap rounds sharp edges at about the element size, so the volume
# it loses goes with the square of the size
PROPOSAL_TARGET_PERCENT = 0.5
# the volume of the source counts space once for every body that covers it and inside-out space as negative; the
# wrap counts what is inside once. Where the winding numbers on the wrap's grid say the two differ by more than this
# share (bodies that overlap, faces that cross: repair/wrap.cover), the source's volume is called approximate and
# the wrap is refused only on what still holds: under MIN_KEPT_VOLUME of the volume divided by the most covers of
# one point (what is inside is at least that much), over MAX_KEPT_VOLUME only when nothing is inside out
COVER_TOLERANCE = 0.01
COVER_NOTE = "bodies of the source overlap or its faces cross, so its volume counts some space more than once or as negative"


class WrapFailed(RuntimeError):
    """The wrap could not be made: the job fails with this message (no retry would change it)."""


def propose_size(size: float, delta_percent: float | None, thin: list[dict[str, Any]], tetrahedra: int, cap: int | None,
                 refused: bool = False) -> dict[str, Any] | None:
    """The finer element size to wrap with next, or None when the wrap is inside VOLUME_LINE_PERCENT and not refused:
    {"element_size", "now", "because", "estimated_elements", "over_cap"}. From the volume delta (size x
    sqrt(PROPOSAL_TARGET_PERCENT / |delta|)) and, where walls thinner than two elements were found, from the thinnest
    of them (two elements across it): the smaller of the two whose element count stays under the part's cap, or, when
    neither does, the larger with "over_cap". The element count is this wrap's times the cube of the size ratio."""
    outside = delta_percent is not None and abs(delta_percent) > VOLUME_LINE_PERCENT
    if not outside and not refused:
        return None
    options: list[tuple[float, str]] = []
    if delta_percent is not None and abs(delta_percent) > PROPOSAL_TARGET_PERCENT:
        options.append((size * (PROPOSAL_TARGET_PERCENT / abs(delta_percent)) ** 0.5, "volume"))
    if thin:
        least = min(float(r["thickness"]) for r in thin)
        if 0 < least / W.THIN_ELEMENTS < size:
            options.append((least / W.THIN_ELEMENTS, "thin_walls"))
    if not options:
        return None
    count = lambda h: int(round(tetrahedra * (size / h) ** 3))  # noqa: E731
    fits = [o for o in options if cap is None or count(o[0]) <= cap]
    best, because = min(fits) if fits else max(options)
    return {"element_size": float(f"{best:.3g}"), "now": float(size), "because": because, "estimated_elements": count(best),
            "over_cap": not fits}


def proposal_text(p: dict[str, Any] | None, units: str, cap: int | None = None) -> str:
    """The sentence that carries a proposal ("" for none)."""
    if not p:
        return ""
    why = ("two elements across the thinnest wall" if p["because"] == "thin_walls"
           else f"the volume a wrap is off by goes with the square of the element size; aimed at {PROPOSAL_TARGET_PERCENT:g} %")
    text = (f"Try an element size of about {p['element_size']:.3g} {units} (now {p['now']:.3g}; {why}): about "
            f"{p['estimated_elements']:,} elements")
    if p["over_cap"]:
        text += f", which is over the limit of {cap:,} per part" if cap else ", which is over the limit per part"
    return text + "."


def refusal_message(kept: float, volume: float, ref: float, ref_from: str, units: str, size: float, thin: list[dict[str, Any]],
                    bodies: int, proposal: dict[str, Any] | None, cap: int | None, low: float = MIN_KEPT_VOLUME,
                    high: float = MAX_KEPT_VOLUME) -> str:
    """Why a wrap with under MIN_KEPT_VOLUME or over MAX_KEPT_VOLUME of the source's volume is not written, and what
    to try. low / high: the limits used (wider for a source that covers space more than once, see COVER_TOLERANCE)."""
    lost = kept < 1.0
    if thin:
        least = min(float(r["thickness"]) for r in thin)
        shown = ", ".join(str(r["label"]) for r in thin[:8]) + (" ..." if len(thin) > 8 else "")
        why = (f"Walls or gaps thinner than two elements (thinnest about {least:.3g} {units} at face{'s' if len(thin) != 1 else ''} "
               f"{shown}; element size {size:.3g} {units}) are not resolved by a wrap: "
               + ("such a wall vanishes." if lost else "such a wall comes out thicker, and a gap closes.")
               + " A thin-walled body can be meshed as a shell on its mid-surface instead (Mesh as: Shell, in the body's inspector).")
    elif bodies > 1:
        why = (f"The {bodies} bodies are wrapped as one body, and what is smaller than an element ({size:.3g} {units}) is "
               + ("not on the wrap." if lost else "filled."))
    else:
        why = f"Features smaller than the element size ({size:.3g} {units}) are " + ("not on the wrap." if lost else "filled.")
    line = (f"under the {100.0 * low:.0f} % a wrap has to keep" + ("" if low == MIN_KEPT_VOLUME else " of a source whose bodies overlap") if lost
            else f"over the {100.0 * high:.0f} % a wrap may have")
    return (f"Wrap and mesh refused: the wrap has {100.0 * kept:.0f} % of the source's volume ({volume:.6g} against {ref:.6g}, "
            f"the {ref_from}), {line}. {why} No mesh was written. "
            + (proposal_text(proposal, units, cap) if proposal else "Use a smaller element size."))


class Wrapped:
    """The wrapped bodies in the model, in the shape worker/part_cap.py asks of what gmsh does not mesh."""
    shown: list[tuple[int, int]] = []

    def __init__(self, bodies: list[int], report: dict[str, Any], nearest: W.Nearest | None = None):
        self.hidden = set(bodies)
        self.report = report
        self.nearest = nearest

    def finish(self, order: int, high_order_summary: dict[str, Any] | None, warnings: list[str], log: Callable[..., None]) -> None:
        """After the quadratic step: put the mid-side nodes of the skin on the source where it is near (straight
        edges of a wrapped sphere would cut 0.4 % off its volume), let the product's Jacobian guard straighten what
        that makes invalid, then measure the mesh as it is delivered and state it (report, banner, first warning)."""
        r = self.report
        if order == 2 and self.nearest is not None:
            r["midside"] = self._curve(high_order_summary, warnings, log)
        ref = r["reference_volume"]
        delta = (r["volume"] - ref) / ref * 100.0 if ref > 0 else None
        r["volume_delta_percent"] = delta
        units = r["units"]
        # PR-D7 (C8-7): the largest distance in element sizes, and a finer size when the volume is outside 1 %
        size = float(r.get("element_size") or 0.0)
        r["kept_volume"] = r["volume"] / ref if ref > 0 else None
        in_sizes = r["distance"]["max"] / size if size > 0 else None
        r["distance"]["max_in_element_sizes"] = in_sizes
        r["proposal"] = (propose_size(size, delta, r.get("thin_walls") or [], int(r.get("tetrahedra") or 0), r.get("part_cap"))
                         if size > 0 and r["reference_exact"] else None)
        r["banner"] = (
            "WRAPPED GEOMETRY: this mesh follows a watertight wrap of the source, not the source itself. Volume "
            + (f"{delta:+.2f} % against the {r['reference']}"
               + ("" if r["reference_exact"] else f" (approximate: {r.get('reference_note') or 'the source does not close'})")
               if delta is not None else "delta not available (the source encloses no volume)")
            + f"; largest distance from the source {r['distance']['max']:.3g} {units} ("
            + (f"{in_sizes:.2g} element size{'' if f'{in_sizes:.2g}' == '1' else 's'}; " if in_sizes is not None else "")
            + f"mean {r['distance']['mean']:.3g}). Sharp edges are rounded at about the element size.")
        warnings.insert(0, r["banner"])
        log(r["banner"], "warning")
        if r["proposal"]:
            text = (f"Wrap: the volume is {delta:+.2f} % off the source, outside {VOLUME_LINE_PERCENT:g} %. "
                    + proposal_text(r["proposal"], units, r.get("part_cap")))
            warnings.insert(1, text)
            log(text, "warning")

    def _curve(self, high_order_summary: dict[str, Any] | None, warnings: list[str], log: Callable[..., None]) -> dict[str, Any]:
        from . import high_order

        tags, coords, _ = gmsh.model.mesh.getNodes()
        tags = np.asarray(tags, dtype=np.int64)
        lut = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
        lut[tags] = np.arange(len(tags))
        xyz = np.asarray(coords, dtype=np.float64).reshape(-1, 3).copy()
        tri6 = [lut[np.asarray(nd, dtype=np.int64)].reshape(-1, 6) for _, f in gmsh.model.getEntities(2)
                for et, nd in zip(*gmsh.model.mesh.getElements(2, f)[::2]) if int(et) == 9]
        if not tri6:
            return {"moved": 0, "largest_move": 0.0, "straightened_again": 0}
        tri6 = np.concatenate(tri6)
        mid = np.concatenate([tri6[:, 3], tri6[:, 4], tri6[:, 5]])
        ends = np.concatenate([tri6[:, [0, 1]], tri6[:, [1, 2]], tri6[:, [2, 0]]])
        mid, first = np.unique(mid, return_index=True)
        ends = ends[first]
        length = np.linalg.norm(xyz[ends[:, 0]] - xyz[ends[:, 1]], axis=1)
        gap, _, foot = self.nearest.query(xyz[mid])
        move = (gap > 0) & (gap <= MIDSIDE_MAX * length)
        straight = xyz[mid].copy()
        before = _tet_sicn()
        for node, point in zip(mid[move], foot[move]):
            gmsh.model.mesh.setNode(int(tags[node]), point.tolist(), [])
        res = high_order.straighten_invalid(3, log)
        # the guard of this step: a tetrahedron the move took under the floor gets its moved mid-side nodes back on
        # the straight edge (the product's own guard above looks at the Jacobian only)
        restored = np.zeros(len(mid), dtype=bool)
        if before is not None:
            where = np.full(len(tags), -1, dtype=np.int64)
            where[mid] = np.arange(len(mid))
            for _ in range(MIDSIDE_GUARD_ROUNDS):
                after = _tet_sicn()
                bad = (after[1] < MIDSIDE_SICN_FLOOR) & (after[1] < before[1] - 1e-12)
                back = where[lut[after[2][bad]].reshape(-1)]
                back = np.unique(back[back >= 0])
                back = back[move[back] & ~restored[back]]
                if not len(back):
                    break
                for k in back:
                    gmsh.model.mesh.setNode(int(tags[mid[k]]), straight[k].tolist(), [])
                restored[back] = True
        if res["straightened"]:
            warnings.append(high_order.STRAIGHTENED_WARNING.format(n=res["straightened"], s="" if res["straightened"] == 1 else "s",
                                                                   pct=100.0 * res["straightened"] / max(res["elements"], 1), total=res["elements"]))
        if high_order_summary is not None:
            high_order_summary["straightened"] = int(high_order_summary.get("straightened") or 0) + res["straightened"]
            high_order_summary["mode"] = "curved_straightened" if res["straightened"] else "curved"
            high_order_summary["invalid_left"] = res["invalid_left"]
        # the mesh as delivered
        _, coords, _ = gmsh.model.mesh.getNodes()
        xyz = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
        pull = np.linalg.norm(xyz[mid] - straight, axis=1)
        r = self.report
        r["volume_straight"] = r["volume"]
        r["volume"] = W.quadratic_skin_volume(xyz, tri6)
        r["distance"] = W.skin_distance(xyz, tri6, self.nearest, r["diagonal"])
        out = {"moved": int((pull > 0).sum()), "largest_move": float(pull.max()) if len(pull) else 0.0,
               "straightened_again": int(res["straightened"]), "restored_by_guard": int(restored.sum())}
        log(f"Wrap: {out['moved']:,} of {len(mid):,} mid-side nodes of the skin put on the source (largest move {out['largest_move']:.3g}"
            + (f"; {out['restored_by_guard']:,} put back on the straight edge by the quality guard)" if out["restored_by_guard"] else ")"))
        return out

    def counts(self) -> dict[int, int]:
        return {}

    def hide(self) -> None:
        gmsh.model.setVisibility([(3, b) for b in sorted(self.hidden)], 0, recursive=True)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)

    def show(self) -> None:
        instancing.show_all()

    def deck_comments(self) -> list[str]:
        r = self.report
        delta = r.get("volume_delta_percent")
        return ["Geometry: WRAPPED (watertight wrap fallback, asked for by the user).",
                "The mesh follows a wrap of the source, not the source itself:",
                "sharp edges are rounded at about the element size.",
                f"Wrap volume {r['volume']:.6g}, reference {r['reference_volume']:.6g}",
                f"({r['reference']}), "
                + (f"volume delta {delta:+.3f} %" if delta is not None else "no volume delta (the source has no volume)"),
                f"Largest distance from the source {r['distance']['max']:.4g}, mean {r['distance']['mean']:.4g}."]


def _budget() -> float:
    import os

    try:
        return float(os.environ.get("MESH0_WRAP_BUDGET_S") or MMG_BUDGET_S)
    except ValueError:
        return MMG_BUDGET_S


def _tet_sicn() -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """(tags, minSICN, node tags per element) of the 10-node tetrahedra in the model, None when there are none."""
    tags, nodes = gmsh.model.mesh.getElementsByType(11)
    if not len(tags):
        return None
    return (np.asarray(tags, dtype=np.int64), np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN"), dtype=np.float64),
            np.asarray(nodes, dtype=np.int64).reshape(-1, 10))


def _faces_of(bodies: list[int]) -> list[int]:
    """Faces to wrap: those of the chosen bodies, or every face of the model."""
    if bodies:
        vols = [(3, t) for _, t in gmsh.model.getEntities(3) if t in set(bodies)]
        return sorted({abs(int(t)) for _, t in gmsh.model.getBoundary(vols, combined=False, oriented=False, recursive=False)})
    return [int(t) for _, t in gmsh.model.getEntities(2)]


def _face_owner() -> dict[int, list[int]]:
    """Bodies of every face of the model as imported."""
    owner: dict[int, list[int]] = {}
    for _, v in gmsh.model.getEntities(3):
        for _, f in gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False):
            owner.setdefault(abs(int(f)), []).append(int(v))
    return owner


def source_triangles(faces: list[int], diag: float, mesh_source: bool, log: Callable[..., None], size: float | None = None
                     ) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[int]]:
    """Triangles of the faces with the face tag as label, and the faces that gave none. A mesh file's faces carry
    the input triangles; CAD faces are tessellated here (fault tolerant per face: a face gmsh cannot mesh is left
    out, named, and the winding number bridges the hole). size: the element size of the wrap; the tessellation is no
    finer than a share of it (a free-form part at 90 points per circle and no floor gave 1.5 million triangles)."""
    if not mesh_source:
        from .geometry_worker import _generate_display_mesh

        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", TESSELLATION_PER_CIRCLE)
        gmsh.option.setNumber("Mesh.MeshSizeMax", TESSELLATION_MAX * diag)
        gmsh.option.setNumber("Mesh.MeshSizeMin", max(diag / 5000.0, (size or 0.0) * TESSELLATION_MIN_PER_SIZE))
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.option.setNumber("Mesh.ElementOrder", 1)
        _, errors = _generate_display_mesh(faces, retry=len(faces) <= 2000, per_circle=TESSELLATION_PER_CIRCLE, log=log)
        for e in errors[:5]:
            log(f"Wrap source: {e}", "warning")
    tags, coords, _ = gmsh.model.mesh.getNodes()
    tags = np.asarray(tags, dtype=np.int64)
    lut = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    lut[tags] = np.arange(len(tags))
    xyz = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
    tris, labels, missing = [], [], []
    for f in faces:
        got = 0
        try:
            types, _, nodes = gmsh.model.mesh.getElements(2, f)
        except Exception:
            types, nodes = [], []
        for et, en in zip(types, nodes):
            en = lut[np.asarray(en, dtype=np.int64)]
            if int(et) == 2:
                t = en.reshape(-1, 3)
            elif int(et) == 3:
                q = en.reshape(-1, 4)
                t = np.concatenate([q[:, [0, 1, 2]], q[:, [0, 2, 3]]])
            else:
                continue
            tris.append(t)
            labels.append(np.full(len(t), f, dtype=np.int64))
            got += len(t)
        if not got:
            missing.append(f)
    if not tris:
        return xyz, np.zeros((0, 3), dtype=np.int64), np.zeros(0, dtype=np.int64), missing
    return xyz, np.concatenate(tris), np.concatenate(labels), missing


def reference_volume(bodies: list[int], cad: bool, stats: dict[str, Any]) -> tuple[float, str, bool]:
    """(volume the wrap is compared with, where it comes from, whether that number is exact). CAD bodies: their
    volume by the kernel. Otherwise the signed volume enclosed by the source triangles, which is exact only when
    they close and face one way."""
    if cad:
        vols = [t for _, t in gmsh.model.getEntities(3) if not bodies or t in set(bodies)]
        try:
            total = float(sum(gmsh.model.occ.getMass(3, t) for t in vols)) if vols else 0.0
        except Exception:
            total = 0.0
        if total > 0:
            return total, "volume of the CAD bodies", True
    return abs(float(stats["signed_volume"])), "volume enclosed by the source triangles", bool(stats["closed"])


def _for_wrap(settings: MeshSettings, kept_faces: set[int], body_tags: set[int], warnings: list[str]) -> tuple[MeshSettings, list[str]]:
    """The settings a wrapped job goes on with, and what was set aside (each also as a warning). A wrap has no CAD
    faces, edges or bodies to scope a control to: face selections follow the faces that are still on the wrap, the
    rest is named and dropped."""
    gs = settings.global_settings
    aside: list[str] = []
    update: dict[str, Any] = {}
    if gs.element_type == "hexahedral":
        aside.append("hexahedral elements (a wrap is meshed with tetrahedra)")
    for name, label in (("sizing_controls", "local sizing"), ("inflation_controls", "inflation layers"),
                        ("refinement_regions", "refinement regions"), ("virtual_topology", "virtual topology"),
                        ("hex_methods", "mesh methods of single bodies"), ("partitions", "cuts into blocks"),
                        ("body_methods", "shell or solid of single bodies")):
        active = [c for c in getattr(settings, name) if getattr(c, "enabled", True)]
        if active:
            aside.append(f"{label} ({len(active)})")
        update[name] = []
    selections = []
    for sel in settings.named_selections:
        keep = [e for e in sel.entities if (e.dim == 2 and e.tag in kept_faces) or (e.dim == 3 and e.tag in body_tags)]
        lost_faces = sorted(e.tag for e in sel.entities if e.dim == 2 and e.tag not in kept_faces)
        lower = sum(1 for e in sel.entities if e.dim < 2)
        lost_bodies = sum(1 for e in sel.entities if e.dim == 3 and e.tag not in body_tags)
        if lower:
            warnings.append(f"Named selection '{sel.name}': {lower} edge{'s' if lower != 1 else ''} or point{'s' if lower != 1 else ''} "
                            "cannot be carried onto a wrapped mesh (a wrap keeps faces only, by nearest source face).")
        if lost_faces:
            warnings.append(f"Named selection '{sel.name}': face{'s' if len(lost_faces) != 1 else ''} "
                            f"{', '.join(map(str, lost_faces[:12]))}{' ...' if len(lost_faces) > 12 else ''} "
                            f"{'are' if len(lost_faces) != 1 else 'is'} not on the wrapped mesh (inside the wrap, or smaller than an element).")
        if lost_bodies:
            warnings.append(f"Named selection '{sel.name}': {lost_bodies} bod{'ies were' if lost_bodies != 1 else 'y was'} "
                            "fused with another by the wrap.")
        if keep:
            selections.append(sel.model_copy(update={"entities": keep}))
    update["named_selections"] = selections
    update["bodies"] = []
    update["global_settings"] = gs.model_copy(update={"element_type": "tetrahedral", "capture_proximity": False})
    if aside:
        warnings.append("Not applied to the wrapped mesh: " + "; ".join(aside) + ". A wrap is sized by the global element size only.")
    return settings.model_copy(update=update), aside


def _write_model(res: W.Result, tags: list[int]) -> None:
    """Replace the model by the wrapped bodies: one discrete volume per body under tags[body], one discrete face per
    label, nodes numbered from 1."""
    gmsh.model.remove()
    gmsh.model.add("wrap")
    faces_of_body: dict[int, list[int]] = {}
    skin_body = res.body[res.skin_tet]
    for lab in np.unique(res.skin_label):
        gmsh.model.addDiscreteEntity(2, int(lab))
        for b in np.unique(skin_body[res.skin_label == lab]):
            faces_of_body.setdefault(int(b), []).append(int(lab))
    node_body = np.zeros(len(res.xyz), dtype=np.int64)
    node_body[res.tets.reshape(-1)] = np.repeat(res.body, 4)
    for b, tag in enumerate(tags):
        gmsh.model.addDiscreteEntity(3, tag, faces_of_body.get(b, []))
        mine = np.nonzero(node_body == b)[0]
        gmsh.model.mesh.addNodes(3, tag, (mine + 1).tolist(), res.xyz[mine].reshape(-1).tolist())
        gmsh.model.mesh.addElementsByType(tag, 4, [], (res.tets[res.body == b] + 1).reshape(-1).tolist())
    for lab in np.unique(res.skin_label):
        gmsh.model.mesh.addElementsByType(int(lab), 2, [], (res.skin[res.skin_label == lab] + 1).reshape(-1).tolist())


def _body_tags(res: W.Result, owner: dict[int, list[int]], names: dict[int, str]) -> tuple[list[int], dict[int, str], list[dict[str, Any]]]:
    """Tag and name of every wrapped body: a body made of the faces of one source body keeps that body's tag and
    name; one that fuses several is named after them."""
    a, b, c = (res.xyz[res.skin[:, k]] for k in range(3))
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2.0
    skin_body = res.body[res.skin_tet]
    tags: list[int] = []
    out_names: dict[int, str] = {}
    rows = []
    used: set[int] = set()
    n = int(res.body.max()) + 1
    for k in range(n):
        of = skin_body == k
        share: dict[int, float] = {}
        for lab in np.unique(res.skin_label[of]):
            part = float(area[of & (res.skin_label == lab)].sum())
            for body in owner.get(int(lab), []):
                share[body] = share.get(body, 0.0) + part
        total = float(area[of].sum()) or 1.0
        sources = sorted(body for body, v in share.items() if v > 0.01 * total)
        tag = next((s for s in sources if s not in used), None)
        if tag is None:
            tag = next(t for t in range(1, n + len(used) + 2) if t not in used and t not in owner_bodies(owner))
        used.add(tag)
        tags.append(tag)
        if len(sources) == 1 and names.get(sources[0]):
            out_names[tag] = names[sources[0]]
        elif len(sources) > 1:
            out_names[tag] = f"Wrap of {len(sources)} bodies"
        else:
            out_names[tag] = names.get(tag) if not owner and names.get(tag) else (f"Wrapped body {k + 1}" if n > 1 else "Wrapped body")
        rows.append({"tag": tag, "name": out_names[tag], "source_bodies": sources})
    return tags, out_names, rows


def owner_bodies(owner: dict[int, list[int]]) -> set[int]:
    return {b for bodies in owner.values() for b in bodies}


def thin_wall_warning(thin: list[dict[str, Any]], size: float, units: str) -> str | None:
    """The warning that names the walls thinner than two elements (None when there are none)."""
    if not thin:
        return None
    shown = ", ".join(str(r["label"]) for r in thin[:12]) + (" ..." if len(thin) > 12 else "")
    least = min(r["thickness"] for r in thin)
    return (f"Thin walls: face{'s' if len(thin) != 1 else ''} {shown} bound{'s' if len(thin) == 1 else ''} a wall or a gap "
            f"thinner than two elements (smallest about {least:.3g} {units}, element size {size:.3g} {units}). A wrap does not "
            "resolve it: the wall can vanish or get holes, a gap can close. Use a smaller element size there.")


def run(settings: MeshSettings, notes: dict[str, Any], inp: dict[str, Any], body_names: dict[int, str], diag: float,
        warnings: list[str], log: Callable[..., None], progress: Callable[..., None], scratch: Path) -> tuple[MeshSettings, Wrapped]:
    """Wrap the model as imported and put the wrapped bodies in its place. Returns the settings the job goes on with
    and the wrapped bodies (hidden from gmsh). body_names is rewritten to the names of the wrapped bodies."""
    t0 = time.monotonic()
    gs = settings.global_settings
    if gs.element_type not in ("tetrahedral", "hexahedral"):
        raise WrapFailed("Wrap and mesh makes a solid mesh: choose tetrahedral elements.")
    mesh_source = notes.get("source_kind") == "mesh"
    units = settings.healing.target_unit
    faces = _faces_of(settings.bodies)
    owner = _face_owner()
    # a face between two wrapped bodies is a wall inside the wrap, not its surface: the wrap joins bodies that touch
    chosen = set(settings.bodies) or {t for _, t in gmsh.model.getEntities(3)}
    between = [f for f in faces if len(chosen.intersection(owner.get(f, []))) >= 2]
    if between:
        faces = [f for f in faces if f not in set(between)]
        log(f"Wrap: {len(between)} face(s) between two bodies are left out of the source; the bodies they join are wrapped as one")
    hmax, hmin = resolve_sizes(gs, diag)
    progress(4, "wrap", "Wrap: reading the source triangles")
    xyz, tris, labels, missing = source_triangles(faces, diag, mesh_source, log, hmax)
    if len(tris) == 0:
        raise WrapFailed("There is nothing to wrap: no face of the model could be turned into triangles.")
    if missing:
        warnings.append(f"Wrap: face{'s' if len(missing) != 1 else ''} {', '.join(map(str, missing[:12]))}"
                        f"{' ...' if len(missing) > 12 else ''} could not be tessellated and {'are' if len(missing) != 1 else 'is'} "
                        "missing from the source; the wrap bridges the gap.")
    wx, wt, wl = W.weld(xyz, tris, labels)
    stats = W.soup_stats(wx, wt)
    log(f"Wrap source: {len(wt):,} triangles on {len(np.unique(wl)):,} faces; {stats['open_edges']:,} open, "
        f"{stats['nonmanifold_edges']:,} non-manifold, {stats['flipped_edges']:,} flipped edges; element size {hmax:.4g}")

    def named(thin: list[dict[str, Any]]) -> None:
        w = thin_wall_warning(thin, hmax, units)
        if w:
            warnings.append(w)
            log(w, "warning")
        progress(8, "wrap", "Wrap: level set (MMG)")

    cap = part_cap.tet_cap(inp.get("max_tets_per_part"))
    try:
        res = W.wrap(wx, wt, wl, hmax, min_size=max(hmin, hmax / 8.0), growth=min(float(gs.growth_rate), 1.6),
                     budget_s=_budget(), threads=threads_for(gs), scratch=str(scratch), log=log, max_elements=cap, on_thin=named)
    except W.WrapError as e:
        raise WrapFailed(f"Wrap and mesh failed: {e}") from None
    report = res.report
    # the volume the wrap is compared with: of the source after its triangles were turned one way (repair/wrap.orient)
    ref, ref_from, ref_exact = reference_volume(settings.bodies, not mesh_source, {
        "signed_volume": report["source"]["oriented_volume"], "closed": report["source"]["oriented_closed"]})
    if not report["closed"]:
        raise WrapFailed(f"Wrap and mesh failed: the wrap is not a closed, manifold surface at this element size "
                         f"({report['skin_edges_not_used_twice']:,} edges where bodies touch along a line). Use a smaller element size.")
    # PR-D7 (C8-6): a wrap that lost more than a tenth of a source whose volume is known is refused, with the reason
    judged, ref_note, low, high = ref_exact, None, MIN_KEPT_VOLUME, MAX_KEPT_VOLUME
    cover = report["source"].get("cover") or {}
    ratio = cover.get("signed_ratio")
    if ref_exact and ratio is not None and abs(ratio - 1.0) > COVER_TOLERANCE:
        ref_exact, ref_note = False, COVER_NOTE
        low = MIN_KEPT_VOLUME / max(int(cover.get("depth") or 1), 1)
        high = MAX_KEPT_VOLUME if not cover.get("inside_out_nodes") else float("inf")
    kept_volume = report["volume"] / ref if ref > 0 else None
    if judged and kept_volume is not None and not low <= kept_volume <= high:
        first = propose_size(hmax, (kept_volume - 1.0) * 100.0, report["thin_walls"], report["tetrahedra"], cap, refused=True)
        raise WrapFailed(refusal_message(kept_volume, report["volume"], ref, ref_from, units, hmax, report["thin_walls"],
                                         len(chosen), first, cap, low, high))
    progress(40, "wrap", "Wrap: writing the wrapped body")
    names_in = dict(body_names)
    tags, names, rows = _body_tags(res, owner, names_in)
    kept = {int(v) for v in np.unique(res.skin_label)}
    out, aside = _for_wrap(settings, kept, set(tags), warnings)
    _write_model(res, tags)
    body_names.clear()
    body_names.update(names)
    for key in ("instances", "ties", "groups", "virtual_topology"):
        notes.pop(key, None)
    delta = (report["volume"] - ref) / ref * 100.0 if ref > 0 else None
    report.update({
        "asked": True, "reference_volume": ref, "reference": ref_from, "reference_exact": ref_exact, "reference_note": ref_note,
        "volume_delta_percent": delta, "units": units, "source_kind": "mesh" if mesh_source else "cad",
        "faces": {"source": len(faces), "on_wrap": len(kept), "missing_from_source": missing, "between_bodies": between,
                  "not_on_wrap": sorted(set(faces) - kept - set(missing))},
        "bodies_rows": rows, "not_applied": aside, "seconds_stage": round(time.monotonic() - t0, 3),
        "element_size": float(hmax), "kept_volume": kept_volume, "part_cap": cap,
        "proposal": propose_size(hmax, delta, report["thin_walls"], report["tetrahedra"], cap) if ref_exact else None,
    })
    report["distance"]["max_in_element_sizes"] = report["distance"]["max"] / hmax
    lost = report["faces"]["not_on_wrap"]
    if report["background_coarsened"]:
        warnings.append(f"Wrap: the element size {hmax:.3g} {units} is finer than a wrap resolves on this model; features under "
                        f"about {report['background_cell']:.3g} {units} are not resolved.")
    if report["dropped_components"]["count"]:
        d = report["dropped_components"]
        warnings.append(f"Wrap: {d['count']} loose piece{'s' if d['count'] != 1 else ''} (volume {d['volume']:.3g}, under "
                        f"{W.SMALL_COMPONENT:.2%} of the wrap) {'were' if d['count'] != 1 else 'was'} dropped.")
    if lost:
        log(f"Wrap: {len(lost)} source face(s) are not on the wrap (inside it, or smaller than an element): "
            f"{', '.join(map(str, lost[:20]))}{' ...' if len(lost) > 20 else ''}")
    wrapped = Wrapped(tags, report, res.nearest)
    wrapped.hide()
    return out, wrapped


def estimate(settings: MeshSettings, notes: dict[str, Any], diag: float, warnings: list[str], log: Callable[..., None]) -> dict[str, Any]:
    """Rough size of a wrapped mesh without running the wrap: from the volume and area of the source and the
    element size."""
    gs = settings.global_settings
    mesh_source = notes.get("source_kind") == "mesh"
    hmax, hmin = resolve_sizes(gs, diag)
    xyz, tris, labels, _ = source_triangles(_faces_of(settings.bodies), diag, mesh_source, log, hmax)
    wx, wt, _ = W.weld(xyz, tris, labels)
    stats = W.soup_stats(wx, wt)
    volume, _, _ = reference_volume(settings.bodies, not mesh_source, stats)
    tets = int(ESTIMATE_PER_VOLUME * volume / hmax ** 3 + ESTIMATE_PER_AREA * stats["area"] / hmax ** 2)
    warnings.append("Wrap and mesh is on: the estimate is a rough count for the wrapped mesh (the wrap itself runs with the mesh job).")
    return {"surface_elements": int(stats["area"] / (0.433 * hmax ** 2)), "elements": tets,
            "nodes": int(tets * (0.2 if gs.element_order == 1 else 1.45)), "volume": volume, "area": stats["area"],
            "hmax": hmax, "hmin": hmin, "wrap": True}

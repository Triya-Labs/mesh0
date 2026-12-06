"""Instanced import of large assemblies (Wave A, PR-A2).

In large-assembly mode a STEP or BREP file is read by the OCP kernel (geometry_kernel): the assembly reader gives the
bodies with their names and colours, instancing finds the bodies that are the same part placed more than once, and
only the prototypes are measured and tessellated. Topology rows and display buffers are then written for every
instance, with its own entity tags, so the report and the viewer look exactly as if every body had been imported.

Entity tags: the model the mesh job loads into gmsh is one compound of all bodies in file order, every instance being
its prototype's shape under a rigid transform. gmsh numbers the entities of an imported shape in OpenCASCADE's
exploration order, which is the kernel-index order, so body k / face k / edge k / vertex k of that compound is tag
k. The geometry job computes these tags without loading the model into gmsh ("geometry ready" does not wait for it);
every load into gmsh (the mesh job, measuring, the interface checks that follow "geometry ready") verifies them:
volume and centre of every body, area and centre of every face, counts of all four kinds. A mismatch raises
HandoffMismatch and nothing runs on an unproven map.

Prepared geometry: prepared.brep (the compound), prepared.json (key, instance table) and prepared.npz (the expected
sizes and centres) are written next to topology.json. A job that finds them, with a matching key, imports the BREP
straight into gmsh and never loads the kernel; without them the kernel rebuilds the same compound from the source
file.

This module imports neither gmsh nor OCP at import time, so the service process can use plan_import and the names.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any

import numpy as np

from ..models import HealingSettings

PREPARED_VERSION = 1
PREPARED_FILES = ("prepared.brep", "prepared.json", "prepared.npz")
KERNEL_FORMATS = {".step", ".stp", ".brep", ".brp"}
# relative tolerance of the tag-map proof (sizes; centres as a fraction of the model diagonal)
VERIFY_RTOL = 1e-9


class HandoffMismatch(RuntimeError):
    """gmsh did not number the prepared geometry the way the topology report does."""


class NotInstanced(Exception):
    """The file cannot take the instanced path after all; the message says why (the caller imports it another way)."""


# ---- which way a file is imported -----------------------------------------------------------------------------------
def step_counts(path: str) -> tuple[int, int]:
    """(solids, faces) written in a STEP file, counted in its text: a quick lower bound of what the import will hold
    (a solid placed twice by the file is written once)."""
    solids = faces = 0
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return 0, 0
    solids = data.count(b"MANIFOLD_SOLID_BREP") + data.count(b"BREP_WITH_VOIDS")
    faces = data.count(b"ADVANCED_FACE")
    return solids, faces


def not_eligible(healing: HealingSettings, operations: list[dict[str, Any]] | None) -> str | None:
    """Why this import cannot be instanced, or None. Instancing needs bodies that stay as the file has them: any step
    that changes individual bodies (small-feature healing, a conformal fragment, share-topology groups,
    defeature steps, split or virtual-topology operations) gives each copy its own shape."""
    from .groups import active_groups

    if healing.enabled and healing.large_assembly_small_feature_fixes:
        return "the small-feature fixes are turned on for this large assembly (they can change each copy differently)"
    if healing.conformal_assembly and healing.large_assembly_conformal:
        return "the assembly is fragmented into one conformal model (each copy is imprinted by its own neighbours)"
    if active_groups(healing):
        return "share-topology groups fragment their bodies"
    if any(o.get("kind") == "defeature" for o in operations or []):
        return "defeature steps change individual bodies"
    if operations:
        return "geometry operations (split, virtual topology) change individual bodies"
    return None


def plan_import(path: str, ext: str, healing: HealingSettings, operations: list[dict[str, Any]] | None,
                route: dict[str, Any] | None = None) -> dict[str, Any]:
    """How to import the file: {"path": "gmsh" | "ocp", "instanced": True | False | None, "reason": str}.

    route: the "kernel" entry of the topology report this job must agree with (mesh and measure jobs): it is
    followed as it is, so a geometry imported one way is never re-read another way.
    Without it the rule is: healing.kernel "gmsh", or a format the kernel path does not take, is gmsh. Otherwise the
    instanced path is taken in large-assembly mode (healing.large_assembly "on", or "auto" above the thresholds)
    when nothing rules it out (not_eligible). instanced None means "not known before the file is read": the STEP
    text shows fewer bodies and faces than the thresholds, the caller decides after the import. healing.kernel "ocp"
    always takes the kernel path; "auto" takes it only for the instanced path."""
    from .. import geometry_kernel as gk
    from .geometry_io import LARGE_ASSEMBLY_BODIES, LARGE_ASSEMBLY_FACES

    if route is not None:
        return {"path": "ocp" if route.get("path") == "ocp" else "gmsh", "instanced": bool(route.get("instanced")),
                "reason": "as the geometry was imported"}
    kern = getattr(healing, "kernel", "auto")
    if kern == "gmsh" or ext not in KERNEL_FORMATS:
        return {"path": "gmsh", "instanced": False, "reason": "gmsh importer"}
    if not gk.ocp_available():
        if kern == "ocp":
            raise ValueError(f"The OCP geometry kernel was requested (healing.kernel = \"ocp\") but {gk.OCP_DISTRIBUTION} "
                             f"{gk.OCP_VERSION} is not installed on this server.")
        return {"path": "gmsh", "instanced": False, "reason": "the OCP kernel is not installed on this server"}
    base = "ocp" if kern == "ocp" else "gmsh"
    mode = getattr(healing, "large_assembly", "auto")
    if mode == "off":
        return {"path": base, "instanced": False, "reason": "large-assembly mode is off"}
    why = not_eligible(healing, operations)
    if why:
        return {"path": base, "instanced": False, "reason": why}
    if mode == "on":
        return {"path": "ocp", "instanced": True, "reason": "large-assembly mode is on"}
    solids, faces = step_counts(path) if ext in (".step", ".stp") else (0, 0)
    if solids > LARGE_ASSEMBLY_BODIES or faces > LARGE_ASSEMBLY_FACES:
        return {"path": "ocp", "instanced": True, "reason": f"the file holds {solids:,} solids and {faces:,} faces"}
    return {"path": base, "instanced": None, "reason": "below the large-assembly thresholds in the file text"}


# ---- prepared geometry ----------------------------------------------------------------------------------------------
def prepared_key(path: str, scale: float) -> str:
    """Identifies what a prepared geometry was built from: the source bytes, the scale, the kernel and this format."""
    from .. import geometry_kernel as gk

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            h.update(chunk)
    h.update(f"|{scale!r}|{gk.OCP_VERSION}|{gk.KERNEL_API}|{PREPARED_VERSION}".encode())
    return h.hexdigest()


def read_prepared(prepared_dir: str | None, key: str) -> dict[str, Any] | None:
    """The prepared geometry in a folder when its key matches: {"brep": path, "meta": prepared.json, "expected":
    arrays of prepared.npz}; None when it is missing, unreadable or was built from something else."""
    if not prepared_dir:
        return None
    d = Path(prepared_dir)
    try:
        meta = json.loads((d / "prepared.json").read_text())
        if meta.get("key") != key or meta.get("version") != PREPARED_VERSION or not (d / "prepared.brep").is_file():
            return None
        with np.load(d / "prepared.npz") as z:
            expected = {k: z[k] for k in z.files}
    except (OSError, ValueError, KeyError):
        return None
    return {"brep": str(d / "prepared.brep"), "meta": meta, "expected": expected}


def _instance_summary(names: list[str], proto: list[int], kind: list[str], stats: dict[str, Any], reason: str) -> dict[str, Any]:
    """The instance summary of the topology report (plain data). families: every shape that is placed more than
    once, largest first: the tag of its prototype body, the prototype's name as the file gives it and the number of
    bodies with that shape (the prototype included)."""
    count: dict[int, int] = {}
    for p in proto:
        count[p] = count.get(p, 0) + 1
    families = sorted(((n, p) for p, n in count.items() if n > 1), key=lambda t: (-t[0], t[1]))
    return {"enabled": True, "reason": reason, "bodies": len(proto), "prototypes": len(count),
            "repeated_prototypes": len(families), "instanced_bodies": sum(n for n, _ in families),
            "file_instances": int(stats.get("file_instances", 0)), "geometric_instances": int(stats.get("geometric_instances", 0)),
            "candidates_rejected": int(stats.get("candidates_rejected", 0)), "max_deviation": float(stats.get("max_deviation", 0.0)),
            "families": [{"prototype": p + 1, "name": names[p], "count": n} for n, p in families]}


class Prepared:
    """A large assembly as the kernel prepared it. Plain data except `compound`, `proto_shapes` and `tess` users."""

    def __init__(self) -> None:
        self.compound: Any = None                      # all bodies, kernel handle
        self.proto_shapes: dict[int, Any] = {}         # prototype body index (0-based) -> solid
        self.proto: list[int] = []                     # per body: index (0-based) of its prototype body
        self.matrix: list[list[float]] = []            # per body: 3x4 rigid matrix prototype -> body
        self.kind: list[str] = []                      # per body: "prototype" | "file" | "geometric"
        self.deviation: list[float] = []
        self.face_order: dict[int, list[int]] = {}
        self.labels: list[dict[str, Any]] = []         # per body: name, color, face_names, face_colors, path
        self.rows: dict[int, dict[str, Any]] = {}      # prototype body index -> geometry_kernel.topology.body_rows
        self.final: list[Any] = []                     # per body: its solid in the compound (prototype shape, placed)
        self.boxes: dict[int, dict[str, Any]] = {}     # body index -> topology.shape_boxes, copies that are not placed by quarter turns
        self.measures: dict[int, dict[str, Any]] = {}  # prototype body index -> instancing.measure (unscaled imports)
        self.stats: dict[str, Any] = {}
        self.assembly_stats: dict[str, Any] = {}
        self.scale = 1.0
        self.key = ""
        self.loose_faces = 0
        self.offsets: dict[str, np.ndarray] = {}       # "face" / "edge" / "vertex": first tag - 1 of every body
        self.counts: dict[str, int] = {}
        self.diagonal = 0.0
        self.display_diagonal = 0.0                    # diagonal of the kernel's box of the file (known before measuring)
        self.bbox: list[float] = []
        self.versions: dict[str, Any] = {}


def prepare(path: str, ext: str, scale: float, log: Any, stages: Any, assembly: Any = None, workers: int = 1) -> Prepared:
    """Read the file with the kernel, find the instances and build the compound of all bodies (model units).
    Raises NotInstanced when the file has no solids or its bodies share faces. assembly: the file already read by
    geometry_kernel.assembly.read_step_assembly (the caller read it to count the bodies)."""
    from ..geometry_kernel import _ocp as K
    from ..geometry_kernel import instancing, shapes

    prep = Prepared()
    prep.scale = float(scale)
    prep.versions = {"ocp": K.ocp_version(), "occt": K.occt_version()}
    if assembly is None:
        with stages("kernel", "Reading the CAD file (OCP kernel, assembly structure)"):
            assembly = read_assembly(path, ext)
    solids = [b["shape"] for b in assembly.bodies]
    if not solids:
        raise NotInstanced("the file holds no solid bodies")
    prep.assembly_stats = dict(assembly.stats)
    prep.loose_faces = int(assembly.stats.get("loose_faces", 0))
    with stages("instances", "Finding repeated bodies (instances)"):
        box = shapes.bbox(assembly.shape)
        prep.display_diagonal = (math.dist(box[:3], box[3:]) or 1.0) * prep.scale
        found = instancing.find_instances(solids, math.dist(box[:3], box[3:]) or 1.0, workers)
        prep.proto, prep.kind, prep.deviation = found["prototype"], found["kind"], found["deviation"]
        prep.face_order = found["face_order"]
        prep.stats = found["stats"]
        prep.matrix = [list(m) for m in found["matrix"]]
        final = found["shapes"]
        protos = sorted({p for p in prep.proto})
        if abs(scale - 1.0) > 1e-12:
            # scale every prototype once (a similarity: analytic surfaces stay analytic) and place the copies again
            scaled = {p: shapes.scaled(solids[p], scale) for p in protos}
            for m in prep.matrix:
                for k in (3, 7, 11):
                    m[k] *= scale
            # a rigid motion x -> R x + t of the unscaled model is x -> R x + s t of the scaled one
            final = [scaled[p] if i == p else scaled[p].Moved(K.TopLoc_Location(instancing._trsf(prep.matrix[i])))
                     for i, p in enumerate(prep.proto)]
            prep.deviation = [d * scale for d in prep.deviation]
            prep.stats = {**prep.stats, "max_deviation": prep.stats.get("max_deviation", 0.0) * scale}
            prep.measures = {}
        else:
            prep.measures = found["measures"]
        prep.proto_shapes = {p: final[p] for p in protos}
        prep.final = list(final)
        prep.compound = instancing.compound(final)
        prep.counts = shapes.counts(prep.compound)
        per_body = {p: {k: shapes.count(final[p], kind) for k, kind in (("face", "face"), ("edge", "edge"), ("vertex", "vertex"))}
                    for p in protos}
        for k, total in (("face", "faces"), ("edge", "edges"), ("vertex", "vertices")):
            sizes = np.array([per_body[p][k] for p in prep.proto], dtype=np.int64)
            if int(sizes.sum()) != prep.counts[total]:
                raise NotInstanced("bodies of the file share faces, edges or vertices")
            prep.offsets[k] = np.concatenate([[0], np.cumsum(sizes)[:-1]])
        prep.labels = [{k: b.get(k) for k in ("name", "solid_name", "path", "part", "color", "face_names", "face_colors")}
                       for b in assembly.bodies]
    s = prep.stats
    log(f"Instances: {s['bodies']:,} bodies are {s['prototypes']:,} prototypes ({s['file_instances']:,} placed twice by the "
        f"file, {s['geometric_instances']:,} found by shape; largest position error {s['max_deviation']:.3g})")
    return prep


def read_assembly(path: str, ext: str) -> Any:
    """The file as a geometry_kernel assembly (BREP files have no labels: every solid is an unnamed body)."""
    from ..geometry_kernel import assembly as kasm
    from ..geometry_kernel import shapes

    if ext in (".step", ".stp"):
        return kasm.read_step_assembly(path)
    shape = shapes.read_cad(path, ext)
    bodies = [{"shape": s, "name": "", "solid_name": "", "path": [], "part": 0, "color": None, "face_names": {}, "face_colors": {}}
              for s in shapes.subshapes(shape, "body")]
    loose = shapes.count(shape, "face") - sum(shapes.count(b["shape"], "face") for b in bodies)
    return kasm.Assembly(shape, bodies, {"assemblies": 0, "references": 0, "leaf_instances": 0, "parts": 0, "bodies": len(bodies),
                                         "loose_faces": loose, "unlabelled_bodies": len(bodies)}, {})


def measure_prototypes(prep: Prepared) -> None:
    """Fill prep.rows (entity rows of every prototype), the expected sizes and centres of every body and face, and the
    model box (the union of the boxes of all entities, as gmsh's model box is)."""
    from ..geometry_kernel import topology as ktopo

    for p, solid in prep.proto_shapes.items():
        m = prep.measures.get(p)
        raw = m.get("raw") if m else None
        prep.rows[p] = ktopo.body_rows(solid, raw["faces"] if raw else None, raw["volume"] if raw else None)
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for i, p in enumerate(prep.proto):
        r = prep.rows[p]
        if i != p and not ktopo.is_quarter_turn(prep.matrix[i]):
            # the box of a rotated box is too large: the kernel measures the boxes of this copy itself
            own = prep.boxes[i] = ktopo.shape_boxes(prep.final[i])
            boxes = np.vstack([np.array(own["body"], dtype=float).reshape(1, 6), own["faces"], own["edges"]])
        else:
            boxes = np.vstack([np.array(r["body"]["bbox"], dtype=float).reshape(1, 6), r["faces"]["bbox"], r["edges"]["bbox"],
                               np.hstack([r["vertices"]["xyz"], r["vertices"]["xyz"]])])
            if i != p:
                boxes = ktopo.moved_boxes(np.array([[*boxes[:, :3].min(axis=0), *boxes[:, 3:].max(axis=0)]]), prep.matrix[i])
        lo, hi = np.minimum(lo, boxes[:, :3].min(axis=0)), np.maximum(hi, boxes[:, 3:].max(axis=0))
    prep.bbox = [float(v) for v in (*lo, *hi)]
    prep.diagonal = float(np.linalg.norm(hi - lo)) or 1.0


def expected_arrays(prep: Prepared) -> dict[str, np.ndarray]:
    """Sizes and centres every load into gmsh is checked against: body_volume (n,), body_centroid (n, 3), face_area
    (m,), face_centroid (m, 3), counts [bodies, faces, edges, vertices], diagonal."""
    from ..geometry_kernel import topology as ktopo

    bv, bc, fa, fc = [], [], [], []
    for i, p in enumerate(prep.proto):
        r = prep.rows[p]
        bv.append(r["body"]["volume"])
        bc.append(ktopo.moved_points(np.array([r["body"]["centroid"]]), prep.matrix[i])[0])
        fa.append(r["faces"]["area"])
        fc.append(ktopo.moved_points(r["faces"]["centroid"], prep.matrix[i]))
    c = prep.counts
    return {"body_volume": np.array(bv, dtype=float), "body_centroid": np.array(bc, dtype=float).reshape(-1, 3),
            "face_area": np.concatenate(fa) if fa else np.zeros(0), "face_centroid": np.vstack(fc) if fc else np.zeros((0, 3)),
            "counts": np.array([c["bodies"], c["faces"], c["edges"], c["vertices"]], dtype=np.int64),
            "diagonal": np.array([prep.diagonal], dtype=float)}


def write_prepared(prep: Prepared, prepared_dir: str, names: list[str]) -> dict[str, Any]:
    """Write prepared.brep / .json / .npz into the folder. Returns {"brep": path, "meta", "expected"}."""
    from ..geometry_kernel import shapes

    d = Path(prepared_dir)
    d.mkdir(parents=True, exist_ok=True)
    shapes.write_brep(prep.compound, str(d / "prepared.brep"))
    expected = expected_arrays(prep)
    np.savez(d / "prepared.npz", **expected)
    meta = {"version": PREPARED_VERSION, "key": prep.key, "scale": prep.scale, "counts": prep.counts, "kernel": prep.versions,
            "instances": {"prototype": [p + 1 for p in prep.proto], "kind": prep.kind,
                          "matrix": [[float(v) for v in m] for m in prep.matrix]},
            "names": names, "stats": prep.stats}
    (d / "prepared.json").write_text(json.dumps(meta))
    return {"brep": str(d / "prepared.brep"), "meta": meta, "expected": expected}


def import_prepared(brep: str, expected: dict[str, np.ndarray], log: Any = None, workers: int = 1) -> dict[str, Any]:
    """Import prepared.brep into the current (empty) gmsh model, without synchronizing, and prove that gmsh numbered
    it as the topology report does: counts of bodies, faces, edges and vertices, tags 1..n in order, and the volume
    and centre of every body and the area and centre of every face against `expected` (VERIFY_RTOL). Raises
    HandoffMismatch otherwise. Returns {"counts", "verified", "max_error", "seconds"}.
    workers: forked processes that share the check of the bodies and faces (they only read the imported model)."""
    import gmsh

    from ..geometry_kernel.parallel import fork_map

    t0 = time.monotonic()
    neutral = {"Geometry.OCCScaling": 1.0, "Geometry.OCCFixDegenerated": 0, "Geometry.OCCFixSmallEdges": 0,
               "Geometry.OCCFixSmallFaces": 0, "Geometry.OCCSewFaces": 0, "Geometry.OCCMakeSolids": 0}
    saved = {k: gmsh.option.getNumber(k) for k in neutral}
    try:
        for k, v in neutral.items():
            gmsh.option.setNumber(k, v)
        out = gmsh.model.occ.importShapes(brep, highestDimOnly=False, format="brep")
    finally:
        for k, v in saved.items():
            gmsh.option.setNumber(k, v)
    t_import = time.monotonic()
    want = [int(v) for v in expected["counts"]]
    tags: dict[int, list[int]] = {}
    for dim, n in zip((3, 2, 1, 0), want):
        seen: dict[int, None] = {}
        for d, t in out:
            if d == dim:
                seen.setdefault(int(t), None)
        tags[dim] = list(seen)
        if tags[dim] != list(range(1, n + 1)):
            raise HandoffMismatch(f"Prepared geometry: gmsh imported {len(tags[dim])} entities of dimension {dim} where the "
                                  f"topology report has {n}, or numbered them in another order. The import was stopped.")
    diag = float(expected["diagonal"][0]) or 1.0
    items = [(3, k, "body") for k in range(len(expected["body_volume"]))] + [(2, k, "face") for k in range(len(expected["face_area"]))]
    sizes = {3: expected["body_volume"], 2: expected["face_area"]}
    centres = {3: expected["body_centroid"], 2: expected["face_centroid"]}
    parts = max(1, min(int(workers), 8))

    def check(part: int) -> tuple[float, float, str | None]:
        """(largest size error, largest centre error, first mismatch) over every parts-th body and face."""
        w_size = w_centre = 0.0
        for dim, k, what in items[part::parts]:
            tag, want = k + 1, float(sizes[dim][k])
            got = float(gmsh.model.occ.getMass(dim, tag))
            e_size = abs(got - want) / max(abs(got), abs(want), 1e-300)
            e_centre = math.dist(gmsh.model.occ.getCenterOfMass(dim, tag), centres[dim][k]) / diag if got > 1e-12 * diag ** dim else 0.0
            if not (e_size <= VERIFY_RTOL and e_centre <= VERIFY_RTOL):
                return w_size, w_centre, (
                    f"Prepared geometry: gmsh {what} {tag} is not {what} {tag} of the topology report (size {got:.12g} vs "
                    f"{want:.12g}, centres {e_centre * diag:.3g} apart). The entity numbering of the two engines "
                    "does not agree on this geometry, so the import was stopped.")
            w_size, w_centre = max(w_size, e_size), max(w_centre, e_centre)
        return w_size, w_centre, None

    results = fork_map(check, parts, parts, min_items=2) if len(items) >= 2000 else [check(i) for i in range(parts)]
    for _, _, problem in results:
        if problem:
            raise HandoffMismatch(problem)
    worst_size = max(r[0] for r in results)
    worst_centre = max(r[1] for r in results)
    res = {"counts": {"bodies": want[0], "faces": want[1], "edges": want[2], "vertices": want[3]},
           "verified": ["body", "face"], "max_error": {"size": worst_size, "centre": worst_centre},
           "seconds": {"import": round(t_import - t0, 3), "verify": round(time.monotonic() - t_import, 3)}}
    if log:
        log(f"Prepared geometry in gmsh: {want[0]:,} bodies, {want[1]:,} faces; every body and face verified against the "
            f"topology report (largest size error {worst_size:.2g}, centre error {worst_centre:.2g} of the diagonal)")
    return res


# ---- the topology report and the display buffers, for every instance ------------------------------------------------
def clean_name(name: str | None, fallback: str) -> str:
    """A body name as geometry_io.entity_name gives it: the file's name, or the fallback when the file gives none
    (or only OpenCASCADE's shape type)."""
    from .geometry_io import OCC_SHAPE_TYPES

    name = (name or "").split("/")[-1].strip()
    if not name or name.lower().startswith("open cascade step translator") or name in OCC_SHAPE_TYPES:
        return fallback
    return name


def face_labels(prep: Prepared, i: int) -> tuple[dict[int, str], dict[int, list[float]]]:
    """Names and colours of the faces of body i by local face index (from 1) of its prototype's face order."""
    lab = prep.labels[i]
    names = {int(k): v for k, v in (lab.get("face_names") or {}).items()}
    colors = {int(k): v for k, v in (lab.get("face_colors") or {}).items()}
    order = prep.face_order.get(i)
    if order is not None:
        # this body was written with its faces in another order: prototype face j is its own face order[j]
        back = {own + 1: j + 1 for j, own in enumerate(order)}
        names = {back[k]: v for k, v in names.items() if k in back}
        colors = {back[k]: v for k, v in colors.items() if k in back}
    return names, colors


def topology_rows(prep: Prepared) -> dict[str, list[dict[str, Any]]]:
    """bodies / faces / edges / vertices rows of the topology report for every instance, tags = kernel indices of the
    compound. Bodies also carry "prototype" (tag of their prototype body), "instance" ("prototype", "file" or
    "geometric"), "transform" (3x4, row-major, prototype -> body) and "color"; faces carry "name" / "color" when the
    file gives them."""
    from ..geometry_kernel import topology as ktopo

    bodies, faces, edges, vertices = [], [], [], []
    fo, eo, vo = prep.offsets["face"], prep.offsets["edge"], prep.offsets["vertex"]
    for i, p in enumerate(prep.proto):
        r = prep.rows[p]
        m = prep.matrix[i]
        moved = i != p
        f0, e0, v0 = int(fo[i]), int(eo[i]), int(vo[i])
        nf, ne, nv = len(r["faces"]["type"]), len(r["edges"]["type"]), len(r["vertices"]["xyz"])
        b = r["body"]
        f_cen = ktopo.moved_points(r["faces"]["centroid"], m) if moved else r["faces"]["centroid"]
        own = prep.boxes.get(i)   # measured on the copy itself when it is not placed by a quarter turn
        f_box = own["faces"] if own else ktopo.moved_boxes(r["faces"]["bbox"], m) if moved else r["faces"]["bbox"]
        e_cen = ktopo.moved_points(r["edges"]["centroid"], m) if moved else r["edges"]["centroid"]
        e_box = own["edges"] if own else ktopo.moved_boxes(r["edges"]["bbox"], m) if moved else r["edges"]["bbox"]
        v_xyz = ktopo.moved_points(r["vertices"]["xyz"], m) if moved else r["vertices"]["xyz"]
        lab = prep.labels[i]
        bodies.append({
            "tag": i + 1, "name": clean_name(lab.get("name"), f"Body {i + 1}"), "volume": b["volume"], "area": b["area"],
            "bbox": [float(v) for v in (own["body"] if own else ktopo.moved_boxes(np.array([b["bbox"]]), m)[0] if moved else b["bbox"])],
            "centroid": [float(v) for v in (ktopo.moved_points(np.array([b["centroid"]]), m)[0] if moved else b["centroid"])],
            "inertia": ktopo.moved_inertia(b["inertia"], m) if moved else list(b["inertia"]),
            "face_tags": list(range(f0 + 1, f0 + nf + 1)), "edge_tags": list(range(e0 + 1, e0 + ne + 1)),
            "prototype": p + 1, "instance": prep.kind[i], "transform": [float(v) for v in m], "color": lab.get("color"),
        })
        names, colors = face_labels(prep, i)
        f_cen_l, f_box_l = f_cen.tolist(), f_box.tolist()
        area = r["faces"]["area"].tolist()
        for j in range(nf):
            row = {"tag": f0 + j + 1, "type": r["faces"]["type"][j], "area": area[j], "body_tags": [i + 1],
                   "edge_tags": [e0 + k for k in r["faces"]["edges"][j]], "bbox": f_box_l[j], "centroid": f_cen_l[j]}
            if j + 1 in names:
                row["name"] = names[j + 1]
            if j + 1 in colors:
                row["color"] = colors[j + 1]
            faces.append(row)
        e_cen_l, e_box_l = e_cen.tolist(), e_box.tolist()
        length = r["edges"]["length"].tolist()
        for j in range(ne):
            edges.append({"tag": e0 + j + 1, "type": r["edges"]["type"][j], "length": length[j],
                          "face_tags": [f0 + k for k in r["edges"]["faces"][j]],
                          "vertex_tags": [v0 + k for k in r["edges"]["vertices"][j]], "bbox": e_box_l[j], "centroid": e_cen_l[j]})
        v_l = v_xyz.tolist()
        for j in range(nv):
            vertices.append({"tag": v0 + j + 1, "xyz": v_l[j], "edge_tags": [e0 + k for k in r["vertices"]["edges"][j]]})
    return {"bodies": bodies, "faces": faces, "edges": edges, "vertices": vertices}


DISPLAY_LINEAR = 2.5e-4   # display chord error as a fraction of the model diagonal


def display_settings(diag: float, n_faces: int) -> dict[str, float]:
    """BRepMesh settings of the display tessellation: the chord error is DISPLAY_LINEAR of the model diagonal and the
    angle between neighbouring segments is a full turn over the curvature resolution the gmsh display tessellation
    uses for a model of that many faces (geometry_worker.display_tessellation_sizes)."""
    from .geometry_worker import display_tessellation_sizes

    per_turn = display_tessellation_sizes(diag, n_faces)["curvature"]
    return {"linear": DISPLAY_LINEAR * diag, "angular": 2 * math.pi / per_turn}


def tessellate_prototypes(prep: Prepared, threads: int = 2) -> dict[str, Any]:
    """Triangulate every prototype once. Returns {"bodies": {prototype index: tessellate.body_triangles}, "settings",
    "seconds": {"mesh", "extract"}, "retried", "triangles" (on the prototypes)}. Plain data: it can come back from a
    forked child (geometry_kernel.parallel.Background)."""
    from ..geometry_kernel import tessellate

    protos = sorted(prep.proto_shapes)
    settings = display_settings(prep.diagonal or prep.display_diagonal, prep.counts["faces"])
    res = tessellate.tessellate_bodies([prep.proto_shapes[p] for p in protos], settings["linear"], settings["angular"], threads)
    return {"bodies": dict(zip(protos, res["bodies"])), "settings": settings, "seconds": res["seconds"], "retried": res["retried"],
            "triangles": int(sum(len(b["indices"]) for b in res["bodies"]) // 3)}


def display_buffers(prep: Prepared, tess: dict[str, Any]) -> tuple[dict[str, np.ndarray], dict[str, Any], list[int]]:
    """The viewer's tessellation buffers (the layout of geometry_worker.tessellate) for every instance: the triangles
    of its prototype moved by its transform, with its own face, edge and vertex tags. Returns (buffers, meta, tags of
    the faces left without triangles)."""
    fo, eo, vo = prep.offsets["face"], prep.offsets["edge"], prep.offsets["vertex"]
    positions, normals, indices, face_id, edge_pos, edge_id, vert_pos, vert_tag = [], [], [], [], [], [], [], []
    face_ranges, edge_ranges, missing = [], [], []
    vcount = icount = ecount = 0
    for i, p in enumerate(prep.proto):
        t = tess["bodies"][p]
        a = np.array(prep.matrix[i], dtype=float).reshape(3, 4)
        r, tr = a[:, :3], a[:, 3]
        moved = i != p
        pos = t["positions"] @ r.T + tr if moved else t["positions"]
        nrm = t["normals"] @ r.T if moved else t["normals"]
        f0, e0, v0 = int(fo[i]), int(eo[i]), int(vo[i])
        positions.append(pos.astype(np.float32))
        normals.append(nrm.astype(np.float32))
        indices.append((t["indices"] + vcount).astype(np.uint32))
        ids = np.empty(len(pos), dtype=np.uint32)
        for j, vs, vn, i0, n in t["faces"]:
            ids[vs:vs + vn] = f0 + j
            face_ranges.append({"tag": f0 + j, "start": icount + i0, "count": n})
        face_id.append(ids)
        missing.extend(f0 + j for j in t["missing"])
        ep = t["edge_positions"] @ r.T + tr if moved else t["edge_positions"]
        edge_pos.append(ep.astype(np.float32))
        eids = np.empty(len(ep), dtype=np.uint32)
        for k, s, n in t["edges"]:
            eids[s:s + n] = e0 + k
            edge_ranges.append({"tag": e0 + k, "start": ecount + s, "count": n})
        edge_id.append(eids)
        xyz = prep.rows[p]["vertices"]["xyz"]
        vert_pos.append((xyz @ r.T + tr if moved else xyz).astype(np.float32))
        vert_tag.append(np.arange(v0 + 1, v0 + len(xyz) + 1, dtype=np.uint32))
        vcount += len(pos)
        icount += len(t["indices"])
        ecount += len(ep)

    def cat(parts: list[np.ndarray], dtype: Any, width: int) -> np.ndarray:
        if not parts:
            return np.zeros((0, width) if width > 1 else (0,), dtype=dtype)
        return np.concatenate(parts, axis=0).astype(dtype, copy=False)

    buffers = {"positions": cat(positions, np.float32, 3), "normals": cat(normals, np.float32, 3),
               "indices": cat(indices, np.uint32, 1), "faceId": cat(face_id, np.uint32, 1),
               "edgePositions": cat(edge_pos, np.float32, 3), "edgeId": cat(edge_id, np.uint32, 1),
               "vertexPositions": cat(vert_pos, np.float32, 3), "vertexTag": cat(vert_tag, np.uint32, 1)}
    meta = {"kind": "tessellation", "faces": face_ranges, "edges": edge_ranges, "triangles": int(icount // 3),
            "engine": "BRepMesh", "prototype_triangles": tess["triangles"], "settings": tess["settings"]}
    return buffers, meta, missing


def instance_summary(prep: Prepared, names: list[str], reason: str) -> dict[str, Any]:
    return _instance_summary(names, prep.proto, prep.kind, prep.stats, reason)


def check_prototypes(prep: Prepared, names: list[str], budget_s: float = 20.0) -> tuple[dict[str, Any], list[str]]:
    """The kernel's validity check (geometry_kernel.check) of every prototype, and its warnings by body name; an
    invalid prototype is named once, with the number of bodies that are copies of it."""
    from ..geometry_kernel import check as kcheck
    from ..geometry_kernel import instancing

    protos = sorted(prep.proto_shapes)
    report = kcheck.check_shape(instancing.compound([prep.proto_shapes[p] for p in protos]), budget_s=budget_s)
    copies: dict[int, int] = {}
    for p in prep.proto:
        copies[p] = copies.get(p, 0) + 1
    for e in report["invalid"]:
        if e["index"] > 0:
            p = protos[e["index"] - 1]
            e["body"] = p + 1                       # tag of the prototype body in the topology report
            e["copies"] = copies[p]
    label = [names[p] + (f", {copies[p]} bodies share this shape" if copies[p] > 1 else "") for p in protos]
    warnings = [w.replace(f"Body {e['index']} of the file", f"Body {e['body']}", 1).replace(f"Body {e['body']} (Body {e['body']})", f"Body {e['body']}", 1)
                for e, w in zip(report["invalid"][:10], kcheck.check_warnings(report, label))]
    warnings += kcheck.check_warnings(report, label)[len(report["invalid"][:10]):]
    return report, warnings

"""Shared geometry import + healing so that the topology analysis and the meshing job see the
exact same entity tags (both run the identical deterministic import sequence)."""
from __future__ import annotations

import math
import os
import re
import tempfile
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import gmsh

from ..models import HealingSettings
from . import ipc

CAD_FORMATS = {".step", ".stp", ".iges", ".igs", ".brep", ".brp"}
MESH_FORMATS = {".stl", ".obj", ".off", ".ply"}
SUPPORTED = sorted(CAD_FORMATS | MESH_FORMATS)


def detect_format(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    if ext not in CAD_FORMATS | MESH_FORMATS:
        raise ValueError(f"Unsupported geometry format '{ext}'. Supported: {', '.join(SUPPORTED)}")
    return ext


def init_gmsh(threads: int = 2, verbosity: int = 4) -> None:
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.Verbosity", verbosity)
    gmsh.option.setNumber("General.NumThreads", threads)
    gmsh.option.setNumber("Geometry.OCCImportLabels", 1)
    gmsh.option.setNumber("Geometry.OCCParallel", 1)


def apply_healing_options(h: HealingSettings) -> None:
    # No import-time ShapeFix: with OCCFix* on, gmsh runs ShapeFix inside importShapes even when the transfer is
    # empty (an IGES with an invalid units flag), dereferences a null shape and kills the worker (F-6). The explicit
    # healShapes pass in load_geometry applies the same fixes after a successful import.
    gmsh.option.setNumber("Geometry.OCCFixDegenerated", 0)
    gmsh.option.setNumber("Geometry.OCCFixSmallEdges", 0)
    gmsh.option.setNumber("Geometry.OCCFixSmallFaces", 0)
    # Sewing at import time merges the faces of touching bodies into one shell and silently drops
    # the solids of multi-body files, so sewing / solid creation is only applied as a fallback
    # for surface-only input (see load_geometry).
    gmsh.option.setNumber("Geometry.OCCSewFaces", 0)
    gmsh.option.setNumber("Geometry.OCCMakeSolids", 0)
    if h.tolerance and h.tolerance > 0:
        gmsh.option.setNumber("Geometry.Tolerance", h.tolerance)


# millimetres per unit (source_unit takes mm/cm/m/in/ft; the others can only be declared by a STEP file)
UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "ft": 304.8,
           "um": 1e-3, "dm": 100.0, "km": 1e6, "mil": 0.0254, "yd": 914.4, "mi": 1609344.0}


def resolve_scale(ext: str, declared: str | None, healing: HealingSettings) -> tuple[float, str]:
    """Uniform scale to apply after import, and the unit the file's numbers were read in.

    OpenCASCADE converts STEP/IGES coordinates to millimetres using the unit the file declares, so after
    import the model is in mm (when no unit is declared, the numbers are taken as mm). BREP and mesh formats
    are unitless: their numbers are taken as mm unless source_unit says otherwise.
    """
    native = declared if (ext in (".step", ".stp") and declared in UNIT_MM) else "mm"
    source = native if healing.source_unit == "auto" else healing.source_unit
    scale = UNIT_MM[source] / UNIT_MM[native] / UNIT_MM[healing.target_unit] * float(healing.scale_factor)
    return scale, source


def unit_warnings(ext: str, declared: str | None, healing: HealingSettings) -> list[str]:
    """Warnings about how a STEP file's declared unit and a source_unit override combine.

    OpenCASCADE already converts a STEP file's coordinates from the declared unit to millimetres, so an override
    that differs from the declared unit rescales a model that is already the right size (F-12)."""
    if ext not in (".step", ".stp") or declared is None:
        return []
    if declared not in UNIT_MM:
        return ["The file declares a length unit mesh0 does not recognise; OpenCASCADE converted it to millimetres "
                "on import. Check the model size."]
    source = healing.source_unit
    if source == "auto" or source == declared:
        return []
    ratio = UNIT_MM[source] / UNIT_MM[declared]
    occ = UNIT_MM[declared]  # OpenCASCADE's own conversion factor (declared unit -> mm)
    undo = abs(ratio * occ - 1.0) < 1e-9 or abs(ratio - occ) < 1e-9 * occ
    return [f"The file declares {declared} and OpenCASCADE already converted it to millimetres on import; "
            f"reading its numbers as {source} rescales the model by {ratio:g}"
            + (f", which {'undoes' if ratio < 1 else 'repeats'} that {declared} conversion" if undo and occ != 1.0 else "")
            + ". Use source unit auto unless the file's declared unit is wrong."]


# Large-assembly mode (decision D1 of the pilot hardening plan): switched on after importShapes above these counts.
LARGE_ASSEMBLY_BODIES = 250
LARGE_ASSEMBLY_FACES = 10_000
# wall-clock budget of the interface checks in large-assembly mode (on top of MAX_INTERFERENCE_PAIRS)
INTERFACE_BUDGET_S = 60.0


def large_assembly_mode(healing: HealingSettings, bodies: int, faces: int) -> bool:
    """Whether the import runs in large-assembly mode: healing.large_assembly "on" / "off", or "auto" above
    LARGE_ASSEMBLY_BODIES bodies or LARGE_ASSEMBLY_FACES faces."""
    mode = getattr(healing, "large_assembly", "auto")
    if mode in ("on", "off"):
        return mode == "on"
    return bodies > LARGE_ASSEMBLY_BODIES or faces > LARGE_ASSEMBLY_FACES


class Stages:
    """Wall time of each import stage: `with stages("heal", "Healing"):` logs the label and the elapsed seconds and adds
    them to stages.seconds[name] (a stage entered twice accumulates). on_start(name, label) is called on entry, so a
    worker can report progress before a long stage."""

    def __init__(self, log=ipc.log, on_start: Callable[[str, str], None] | None = None):
        self.seconds: dict[str, float] = {}
        self.log = log
        self.on_start = on_start

    @contextmanager
    def __call__(self, name: str, label: str) -> Iterator[None]:
        if self.on_start is not None:
            self.on_start(name, label)
        t0 = time.monotonic()
        try:
            yield
        finally:
            dt = time.monotonic() - t0
            self.seconds[name] = round(self.seconds.get(name, 0.0) + dt, 3)
            self.log(f"Stage {name}: {label} took {dt:.1f} s")


def large_assembly_warning(bodies: int, faces: int, healing: HealingSettings) -> str:
    """Warning naming what large-assembly mode changed (the parts the user turned back on are left out)."""
    what = []
    if healing.enabled and not healing.large_assembly_small_feature_fixes:
        what.append("healing skipped the small-feature fixes (degenerated edges, small edges, small faces)")
    if not healing.large_assembly_full_interfaces:
        what.append(f"interface detection ran under a {INTERFACE_BUDGET_S:g} s budget")
    if healing.conformal_assembly and not healing.large_assembly_conformal:
        what.append("bodies were not fragmented into one conformal assembly: each body is meshed on its own and "
                    "touching bodies are listed as contacts. Put bodies that must share nodes in a share-topology "
                    "group")
    head = f"Large assembly ({bodies:,} bodies, {faces:,} faces): imported in large-assembly mode"
    if not what:
        return head + " (every part of it turned off in Healing & units)."
    what[0] = what[0][0].upper() + what[0][1:]
    return head + ". " + "; ".join(what) + ". Each can be turned back on in Healing & units."


# Files the OCP kernel path takes in Wave A (instanced.KERNEL_FORMATS is the same set). IGES stays with gmsh's importer: an IGES of trimmed surfaces that has been
# through a BREP file (written by the kernel or by gmsh itself) makes gmsh's small-edge fix throw (corpus D01 .iges),
# and sewing surfaces into solids is still gmsh's job. The kernel can read IGES (shapes.read_iges); routing it here
# waits until that healing runs in the kernel.
KERNEL_FORMATS = {".step", ".stp", ".brep", ".brp"}


def kernel_path(healing: HealingSettings, ext: str, recipe_needs_kernel: bool = False) -> str:
    """Which engine reads the file: "ocp" (geometry_kernel) or "gmsh" (gmsh's own importer).

    Opt-in in Wave A: healing.kernel "ocp", or a recipe step that only the kernel can do (defeature), on a STEP or
    BREP file takes the kernel path. Everything else keeps the gmsh path, unchanged. Needing the kernel on a server
    without it is an error, never a quiet switch to gmsh; asking for it on a file the kernel path does not take is
    answered in notes["kernel"]["reason"]."""
    wanted = getattr(healing, "kernel", "auto") == "ocp"
    if not (wanted or recipe_needs_kernel) or ext not in KERNEL_FORMATS:
        return "gmsh"
    from .. import geometry_kernel as gk

    if not gk.ocp_available():
        why = "was requested (healing.kernel = \"ocp\")" if wanted else "is needed by a defeature step"
        raise ValueError(f"The OCP geometry kernel {why} but {gk.OCP_DISTRIBUTION} "
                         f"{gk.OCP_VERSION} is not installed on this server.")
    return "ocp"


def _kernel_read(path: str, ext: str, scale: float) -> Any:
    """The file as a kernel shape in model units (scaled in the kernel: a similarity transform, as
    Geometry.OCCScaling is on the gmsh path)."""
    from ..geometry_kernel import shapes

    return shapes.scaled(shapes.read_cad(path, ext), scale)


# Wave D PR-D7 (the import failure of fc_duct_square_round_transition, "Unknown model region with tag 1"): the
# conformal merge of bodies that overlap (removeAllDuplicates / fragment, OpenCASCADE's general fuse) can return damaged
# bodies and say nothing. On that duct the insulation solid contains the whole sheet body and both flanges cut into
# it: the merge gives 13 bodies, one of them inside out (-172,444 mm3), and the sum of their volumes (10.53e6) is under
# the volume of the insulation alone (11.21e6). A merged model is never smaller than its largest body and never larger
# than the sum of its bodies, and no body has a negative volume: merge_damage checks exactly that, and load_geometry
# then imports the file again with the bodies as the file has them (not merged), and says so.
MERGE_VOLUME_TOLERANCE = 1e-3


class MergeDamaged(Exception):
    """The conformal merge returned bodies that cannot be right (merge_damage says what). interference: the result of
    the interface checks made before the merge, when they ran (the second import reads the same bodies under the same
    tags and does not repeat them)."""

    def __init__(self, reason: str, interference: dict[str, Any] | None = None):
        super().__init__(reason)
        self.interference = interference


def merge_damage(before: list[float], after: list[float], tolerance: float = MERGE_VOLUME_TOLERANCE) -> str | None:
    """What is wrong with the bodies of a conformal merge, or None: `before` and `after` are the volumes of the
    bodies before and after it. Nothing is judged when a body of the file itself has no positive volume."""
    if not before or not after or min(before) <= 0:
        return None
    largest, total_before, total = max(before), sum(before), sum(after)
    inside_out = [v for v in after if v < -tolerance * largest]
    if inside_out:
        return (f"{len(inside_out)} of the {len(after)} merged bodies {'is' if len(inside_out) == 1 else 'are'} inside out "
                f"(volume {min(inside_out):.6g})")
    if total < (1.0 - tolerance) * largest:
        return (f"the merged bodies have a volume of {total:.6g} together, less than the largest body of the file alone "
                f"({largest:.6g})")
    if total > (1.0 + tolerance) * total_before:
        return (f"the merged bodies have a volume of {total:.6g} together, more than the bodies of the file together "
                f"({total_before:.6g})")
    return None


def merge_refused_warning(reason: str, bodies: int) -> str:
    return (f"The {bodies} bodies of this file overlap in a way the conformal merge cannot resolve: {reason}. The "
            "bodies were imported as the file has them, not merged: bodies that touch share no faces (their meshes "
            "are not conformal there) and the overlaps are listed under Interfaces. Remove the overlap in CAD, or mesh "
            "the bodies one at a time.")


def _body_volumes() -> list[float]:
    return [_occ_mass(3, t) for _, t in gmsh.model.getEntities(3)]


def load_geometry(path: str, healing: HealingSettings, log=ipc.log, detect_interfaces: bool = False,
                  operations: list[dict[str, Any]] | None = None,
                  stages: Stages | None = None, check_geometry: bool = False, route: dict[str, Any] | None = None,
                  prepared_dir: str | None = None, defer_gmsh: bool = False, threads: int = 1,
                  on_progress: Callable[[int, int, str], None] | None = None) -> dict[str, Any]:
    """_load_geometry, and once more without the conformal merge when the merge returned damaged bodies (MergeDamaged,
    PR-D7): notes["kernel"]["conformal"] = "refused" and "conformal_reason" then say so, the first warning explains
    it, and a job routed by that report (route) skips the merge without trying it again."""
    kw = dict(log=log, detect_interfaces=detect_interfaces, operations=operations, stages=stages, check_geometry=check_geometry,
              route=route, prepared_dir=prepared_dir, defer_gmsh=defer_gmsh, threads=threads, on_progress=on_progress)
    known = (route or {}).get("conformal") == "refused"
    try:
        notes = _load_geometry(path, healing, merge=not known, **kw)
        reason = (route or {}).get("conformal_reason") if known else None
    except MergeDamaged as e:
        reason = str(e)
        log(f"Conformal merge refused ({reason}); importing the bodies again as the file has them", "warning")
        gmsh.clear()
        notes = _load_geometry(path, healing, merge=False, interference=e.interference, **kw)
    if reason is not None:
        notes["kernel"].update(conformal="refused", conformal_reason=reason)
        notes["warnings"].insert(0, merge_refused_warning(reason, len(gmsh.model.getEntities(3))))
        if known:       # a job that reads the geometry by the report's route says it in its own log (jobs.MERGE_REFUSED_MARK)
            log(notes["warnings"][0], "warning")
    return notes


def _load_geometry(path: str, healing: HealingSettings, log=ipc.log, detect_interfaces: bool = False,
                   operations: list[dict[str, Any]] | None = None,
                   stages: Stages | None = None, check_geometry: bool = False, route: dict[str, Any] | None = None,
                   prepared_dir: str | None = None, defer_gmsh: bool = False, threads: int = 1,
                   on_progress: Callable[[int, int, str], None] | None = None, merge: bool = True,
                   interference: dict[str, Any] | None = None) -> dict[str, Any]:
    """Import CAD or mesh geometry into the current gmsh model. Returns import notes;
    notes["operations"] holds one status per replayed geometry operation (see operations.py).

    detect_interfaces: check body pairs for overlaps, contacts and gaps before the assembly is fragmented
    (notes["interference"]). The checks leave the model and its entity tags exactly as without them.

    stages: records the wall time of each stage (notes["stage_seconds"] is its dict either way).
    notes["large_assembly"]: whether large-assembly mode was on (see large_assembly_mode).
    notes["kernel"]: which engine read the file and its versions (see kernel_path); on the OCP path also the verified
    hand-off and, with check_geometry, the kernel's validity report of the bodies as imported (its findings are added
    to the warnings). check_geometry does nothing on the gmsh path.

    Defeature steps among the operations (kind "defeature") run in the kernel, before the hand-off to gmsh (so before
    healing and before any split), and put a STEP or BREP file on the kernel path whatever healing.kernel says.
    notes["defeature"] is their report (prepare.summary), with one status per step; notes["operations"] covers the
    other operations. With steps, prepared_dir is also where the defeatured shape is cached (defeatured.brep,
    defeatured.json, see prepare.py): a matching cache there is imported instead of running the steps again;
    otherwise the steps run and the cache is written. on_progress(done, total, label) is called after each feature.
    A file with defeature steps is never instanced (the steps change individual bodies).

    Large assemblies take the instanced path (worker/instanced.py: read by the kernel, repeated bodies found, one
    compound of all bodies handed to gmsh with verified tags) unless something rules it out; notes["kernel"] says
    which way the file went ("instanced", "reason") and notes["instancing"] holds the summary.
    route: the "kernel" entry of the topology report this job has to agree with (mesh and measure jobs pass it, so a
    geometry is always re-read the way it was imported). prepared_dir: the folder holding prepared.brep / .json /
    .npz of that import, when there is one (read instead of the source file, rewritten when missing).
    defer_gmsh (the geometry job): on the instanced path nothing is loaded into gmsh; notes["instanced"] is the
    kernel's prepared assembly (instanced.Prepared) and the caller builds the report from it. threads: forked
    processes the kernel may use to measure bodies."""
    from . import prepare

    st = stages or Stages(log)
    ext = detect_format(path)
    notes: dict[str, Any] = {"format": ext, "warnings": [], "source_kind": "cad" if ext in CAD_FORMATS else "mesh", "operations": [],
                             "stage_seconds": st.seconds, "large_assembly": False}
    steps = prepare.defeature_steps(operations)
    operations = [o for o in (operations or []) if o.get("kind", "split") != "defeature"]
    apply_healing_options(healing)
    with st("units", "Reading the declared unit"):
        declared = detect_step_units(path) if ext in (".step", ".stp") else None
    scale, source_unit = resolve_scale(ext, declared, healing)
    notes.update(declared_units=declared, source_unit=source_unit, units=healing.target_unit, scale=scale)
    notes["warnings"].extend(unit_warnings(ext, declared, healing))

    from ..geometry_kernel import KERNEL_API, gmsh_versions
    from . import instanced

    plan = (instanced.plan_import(path, ext, healing, steps + operations, route) if ext in CAD_FORMATS
            else {"path": "gmsh", "instanced": False, "reason": "mesh file"})
    needs_kernel = bool(steps) and kernel_path(healing, ext, True) == "ocp"
    if needs_kernel and (plan["path"] != "ocp" or plan["instanced"]):
        # a defeature step runs in the kernel whatever healing.kernel says, on the bodies as the file has them
        plan = {"path": "ocp", "instanced": False, "reason": "A defeature step needs the OCP kernel."}
    use_kernel = plan["path"] == "ocp"
    notes["kernel"] = {"requested": getattr(healing, "kernel", "auto"), "path": "ocp" if use_kernel else "gmsh",
                       "api": KERNEL_API, "instanced": False, **gmsh_versions()}
    if needs_kernel and notes["kernel"]["requested"] != "ocp":
        notes["kernel"]["reason"] = "A defeature step needs the OCP kernel."
    if steps and not use_kernel:
        why = ("Defeaturing needs a STEP or BREP file: IGES files are read by gmsh's importer, which the kernel's "
               "defeaturing does not follow." if ext in CAD_FORMATS else "Defeaturing needs CAD input (STEP or BREP).")
        notes["defeature"] = prepare.unsupported_report(steps, why)
        notes["warnings"].extend(prepare.warnings_for(notes["defeature"], healing.target_unit))
    if notes["kernel"]["requested"] == "ocp" and not use_kernel and route is None:
        notes["kernel"]["reason"] = ("IGES files are read by gmsh's importer; the OCP kernel path takes STEP and BREP files."
                                     if ext in CAD_FORMATS else
                                     "The OCP kernel reads CAD files; this mesh file was read by gmsh.")
        if ext in CAD_FORMATS:
            notes["warnings"].append("The OCP kernel was requested, but " + notes["kernel"]["reason"][0].upper()
                                     + notes["kernel"]["reason"][1:])
    kernel: dict[str, Any] | None = None

    if ext in CAD_FORMATS:
        # Scale at import (a similarity transform, so planes, cylinders, ... stay analytic; occ.dilate would
        # convert every surface to a B-spline). Healing and the small-feature checks then work in model units.
        gmsh.option.setNumber("Geometry.OCCScaling", scale)
        if ext in (".iges", ".igs"):
            with open(path, "rb") as fh:
                fixed, _, problem = iges_units(fh.read())
            if problem:
                if healing.source_unit == "auto":
                    raise ValueError(f"The IGES file declares an invalid length unit ({problem}), so the size of the "
                                     "model is unknown. Set the source unit to the unit its coordinates are in, or "
                                     "export the file again (preferably as STEP).")
                notes["warnings"].append(f"The IGES file declares an invalid length unit ({problem}); its coordinates "
                                         f"were read as {healing.source_unit}, the source unit you set.")
        else:
            fixed = None
        assembly = None
        if use_kernel and plan["instanced"]:
            # large assembly, instanced: from the prepared geometry when this job was given one, else from the file
            if _load_instanced(path, ext, scale, healing, notes, st, log, plan, prepared_dir, defer_gmsh, threads,
                               detect_interfaces, None, route is not None):
                return notes
            use_kernel = getattr(healing, "kernel", "auto") == "ocp"   # not instanced after all (reason in the notes)
            notes["kernel"]["path"] = "ocp" if use_kernel else "gmsh"
        if use_kernel:
            # OCP kernel path: the kernel reads and scales the file; gmsh receives the shape as BREP, entity for entity
            from ..geometry_kernel import _ocp, check as kernel_check, shapes as kernel_shapes

            key = prepare.prepared_key(path, scale, steps, healing.small_feature_fraction) if steps else ""
            cache = prepare.read_cache(prepared_dir, key) if steps else None
            report: dict[str, Any] | None = None
            if cache is not None:
                # the steps already ran on this source: gmsh imports the defeatured shape, the kernel is not loaded
                kernel = {"shape": None, "brep": cache["brep"], "handoff": cache["handoff"]}
                report = cache["report"]
                notes["kernel"].update({k: v for k, v in (report.get("versions") or {}).items() if k in ("ocp", "occt")})
                if cache.get("labels"):
                    notes["kernel"]["labels"] = cache["labels"]
                log("Prepared geometry found (defeature steps already applied to this source): importing it")
            else:
                with st("kernel", "Reading the CAD file (OCP kernel)"):
                    assembly = instanced.read_assembly(path, ext)
                notes["kernel"].update(ocp=_ocp.ocp_version(), occt=_ocp.occt_version())
                if not steps and plan["instanced"] is None and large_assembly_mode(healing, len(assembly.bodies), kernel_shapes.count(assembly.shape, "face")):
                    # healing.kernel "ocp" on a file whose text did not show how large it is
                    if _load_instanced(path, ext, scale, healing, notes, st, log, plan, prepared_dir, defer_gmsh, threads,
                                       detect_interfaces, assembly, False):
                        return notes
                with st("kernel", "Reading the CAD file (OCP kernel)"):
                    kernel = {"shape": kernel_shapes.scaled(assembly.shape, scale), "handoff": None}
                    labels = _kernel_labels(assembly, scale)
                if steps:
                    with st("defeature", "Removing small features (OCP kernel)"):
                        kernel["shape"], report = prepare.run(kernel["shape"], steps, scale, healing.small_feature_fraction, on_progress)
                    # names and colours of the file follow the bodies and faces the steps changed; those of removed faces go
                    labels = prepare.relabel(labels, report.get("history"))
                    kernel["labels"] = labels
                    if prepared_dir:
                        os.makedirs(prepared_dir, exist_ok=True)
                        kernel["brep_path"] = os.path.join(prepared_dir, prepare.BREP_NAME)
                notes["kernel"]["labels"] = labels
        with st("import", "Handing the shape to gmsh (BREP)" if use_kernel else "Reading the CAD file (importShapes)"):
            _import_cad(path, ext, fixed, sync=False, kernel=kernel)
        if not use_kernel and plan["instanced"] is None and plan["path"] == "gmsh" and getattr(healing, "kernel", "auto") == "auto":
            # the STEP text showed a small model but the import is a large assembly (bodies placed many times by the
            # file): read it again with the kernel and instance it
            if large_assembly_mode(healing, len(gmsh.model.occ.getEntities(3)), len(gmsh.model.occ.getEntities(2))):
                gmsh.clear()
                if _load_instanced(path, ext, scale, healing, notes, st, log, plan, prepared_dir, defer_gmsh, threads,
                                   detect_interfaces, None, False):
                    notes["kernel"]["path"] = "ocp"
                    return notes
                gmsh.clear()
                with st("import", "Reading the CAD file (importShapes)"):
                    _import_cad(path, ext, fixed, sync=False, kernel=None)
        if kernel is not None:
            h = kernel["handoff"]
            if h is not None:
                notes["kernel"]["handoff"] = {k: h[k] for k in ("counts", "verified", "max_error", "brep_bytes", "seconds")}
            if kernel["shape"] is not None:
                log(f"OCP kernel {notes['kernel']['ocp']} read {h['counts']['bodies']} bodies, {h['counts']['faces']} faces; "
                    f"gmsh tags verified against kernel indices ({', '.join(h['verified'])})")
            if steps and report is not None:
                if cache is None and prepared_dir:
                    prepare.write_meta(prepared_dir, key, report, notes["kernel"].get("handoff"), kernel.get("labels"))
                notes["defeature"] = prepare.summary(report, cached=cache is not None)
                notes["warnings"].extend(prepare.warnings_for(report, healing.target_unit))
                for w in prepare.warnings_for(report, healing.target_unit):
                    log(w)
            if check_geometry:
                with st("kernel_check", "Checking the bodies (BRepCheck, self-intersection)"):
                    if kernel["shape"] is None:
                        from ..geometry_kernel import shapes as kernel_shapes

                        kernel["check_shape"] = kernel_shapes.read_brep(kernel["brep"])
                    report_check = kernel_check.check_shape(kernel["shape"] if kernel["shape"] is not None else kernel["check_shape"])
                notes["kernel"]["check"] = report_check
                notes["warnings"].extend(kernel_check.check_warnings(report_check))
        # counts from the OpenCASCADE model: the gmsh model is not synchronized yet
        nvol = len(gmsh.model.occ.getEntities(3))
        nfaces = len(gmsh.model.occ.getEntities(2))
        large = large_assembly_mode(healing, nvol, nfaces)
        notes["large_assembly"] = large
        if large:
            w = large_assembly_warning(nvol, nfaces, healing)
            log(w)
            notes["warnings"].append(w)
        # Large assemblies are healed before the first synchronize: synchronizing after a heal rebinds every entity
        # (65 s on 1,607 bodies) while the first synchronize after it binds them once (5 s).
        light = large and healing.enabled and not healing.large_assembly_small_feature_fixes
        if not light:
            with st("synchronize", "Binding the imported shapes"):
                gmsh.model.occ.synchronize()
        if abs(scale - 1.0) > 1e-12:
            log(f"Scaled geometry by {scale:g} ({source_unit} -> {healing.target_unit})")
        if healing.enabled and light:
            # one whole-model ShapeFix pass without the three small-feature fixes: they cost 174 s on 1,607 bodies, and
            # they are what removes the pole edges, so no pole check or keep path (re-import + per-body heal) is needed
            surface_only = nvol == 0 and nfaces > 0
            base = healing.tolerance if healing.tolerance > 0 else 1e-8
            keep: list[int] = []
            lite = healing.model_copy(update={"fix_degenerated": False, "fix_small_edges": False, "fix_small_faces": False})
            with st("heal", "Healing (large assembly: no small-feature fixes)"):
                _heal(lite, base, surface_only)
            if surface_only and healing.sew_faces and healing.make_solids and not gmsh.model.getEntities(3):
                def restore_lite() -> None:
                    gmsh.clear()
                    _import_cad(path, ext, fixed, kernel=kernel)
                    _heal(lite, base, surface_only)

                with st("sew", "Sewing surfaces"):
                    _sew_surfaces(base, healing.target_unit, notes, restore_lite, log)
            elif surface_only and gmsh.model.getEntities(3):
                notes["warnings"].append(f"Surfaces were sewn into solid bodies during healing (sewing tolerance "
                                         f"{base:g} {healing.target_unit}).")
                notes["sew_tolerance"] = base
        elif healing.enabled:
            # ShapeFix pass. Sewing + solid creation only when the file carries no solids
            # (IGES, surface-only STEP): on solid models it would merge touching bodies.
            surface_only = nvol == 0 and len(gmsh.model.getEntities(2)) > 0
            base = healing.tolerance if healing.tolerance > 0 else 1e-8
            top = 3 if nvol else 2
            with st("pole_scan", "Finding degenerated (pole) edges"):
                poles = degenerate_curves(top)
            with st("heal", "Healing"):
                _heal(healing, base, surface_only)
            with st("pole_scan", "Finding degenerated (pole) edges"):
                keep = lost_poles(top, poles)
            if keep and large:
                # large assembly with the small-feature fixes turned back on: never the keep path (a re-import plus a
                # heal per body, 1.9 s each); name the bodies instead
                what = ("body" if top == 3 else "face") if len(keep) == 1 else ("bodies" if top == 3 else "faces")
                notes["warnings"].append(
                    f"Healing removed the degenerated (pole) edges of periodic faces in {what} "
                    f"{', '.join(str(t) for t in keep)}; they may not mesh. Turn the small-feature fixes off for this "
                    "large assembly if they fail.")
                keep = []
            if keep:
                # ShapeFix removed the degenerated (pole) edges of a periodic face (a sphere): gmsh cannot mesh that
                # face any more (F-4). Import again and leave those bodies unhealed.
                with st("heal_keep", "Re-importing to keep the pole edges"):
                    gmsh.clear()
                    _import_cad(path, ext, fixed, kernel=kernel)
                    _heal(healing, base, surface_only, keep=keep)
                what = ("body" if top == 3 else "face") if len(keep) == 1 else ("bodies" if top == 3 else "faces")
                shown = ", ".join(str(t) for t in keep)
                log(f"Healing would remove the degenerated (pole) edges of periodic faces in {what} {shown}; "
                    "kept them unhealed")
                notes["warnings"].append(
                    f"Healing left {what} {shown} unhealed: it would remove the degenerated (pole) edges of "
                    "periodic faces (spheres, cones, ...), which then cannot be meshed.")
            if surface_only and healing.sew_faces and healing.make_solids and not gmsh.model.getEntities(3):
                def restore() -> None:
                    gmsh.clear()
                    _import_cad(path, ext, fixed, kernel=kernel)
                    _heal(healing, base, surface_only, keep=keep)

                with st("sew", "Sewing surfaces"):
                    _sew_surfaces(base, healing.target_unit, notes, restore, log)
            elif surface_only and gmsh.model.getEntities(3):
                notes["warnings"].append(f"Surfaces were sewn into solid bodies during healing (sewing tolerance "
                                         f"{base:g} {healing.target_unit}).")
                notes["sew_tolerance"] = base
        vt_done: dict[str, dict[str, Any]] = {}
        if any(o.get("kind") in ("merge_faces", "collapse_edges") and o.get("enabled", True) for o in operations):
            # virtual topology 2.0: after healing (ShapeFix would put the collapsed edges back) and before anything
            # that reads or cuts the bodies, so every later stage and every job sees the same entities
            from .virtual_topology import collapse_small_features

            with st("virtual_topology", "Suppressing strip faces and short edges (OCP kernel)"):
                vt_done = collapse_small_features(operations, scale, notes, log)
        if detect_interfaces and len(gmsh.model.getEntities(3)) > 1:
            # before removeAllDuplicates / fragment: both merge interfering bodies, which hides the overlap
            if interference is not None:
                notes["interference"] = interference   # checked by the first import of this file (MergeDamaged)
            else:
                check_interfaces(healing, notes, st, large)
        from .groups import active_groups, apply_groups

        groups = active_groups(healing) if nvol > 0 else []
        # large assemblies are not fragmented as a whole (> 48 min and 3.5 GB on 1,607 bodies); groups still are
        conformal = healing.conformal_assembly and (not large or healing.large_assembly_conformal)
        if not merge and not groups:
            conformal = False   # PR-D7: this file's merge returned damaged bodies (load_geometry), the bodies stay as they are
        # volumes of the bodies before the merge, to judge its result (merge_damage); only where a merge will run
        before = _body_volumes() if conformal and not groups and len(gmsh.model.getEntities(3)) > 1 else []
        if healing.remove_duplicates and healing.enabled and conformal and not groups:
            # removeAllDuplicates fragments everything: it would share faces across groups (each group's own fragment
            # removes the duplicates within it), share faces with conformal assembly off (F-14) and change the
            # topology with healing off (F-15)
            with st("duplicates", "Removing duplicate entities"):
                gmsh.model.occ.removeAllDuplicates()
                gmsh.model.occ.synchronize()
            damage = merge_damage(before, _body_volumes())
            if damage:
                raise MergeDamaged(damage, notes.get("interference"))
        if operations:
            # before the conformal fragment, which then makes the new interfaces shared with touching bodies
            from .operations import apply_operations

            with st("operations", "Replaying geometry operations"):
                notes["operations"] = apply_operations(operations, log, scale, done=vt_done)
        vols = gmsh.model.getEntities(3)
        if len(vols) == 0:
            faces = gmsh.model.getEntities(2)
            if faces:
                notes["warnings"].append(
                    "No solid bodies found; geometry imported as surfaces (shell). Volume meshing is unavailable "
                    "unless the surfaces form a closed shell."
                )
        if groups and len(vols) > 1:
            # share topology per group: fragment within each group, tie touching bodies of different groups
            _, diag = model_bbox()
            with st("groups", "Sharing topology per body group"):
                res = apply_groups(groups, scale, max(healing.tolerance, 1e-7 * diag), diag, notes["warnings"], log,
                                   fragment_ungrouped=conformal)
            notes["fragmented"] = True
            notes["groups"] = res["groups"]
            notes["ties"] = res["ties"]
        elif conformal and len(vols) > 1:
            # Fragment all bodies against each other so touching bodies share faces -> conformal mesh
            try:
                with st("fragment", "Fragmenting the assembly (conformal)"):
                    gmsh.model.occ.fragment(vols[:1], vols[1:])
                    gmsh.model.occ.synchronize()
                notes["fragmented"] = True
            except Exception as e:  # pragma: no cover - depends on geometry
                notes["warnings"].append(f"Could not make assembly conformal: {e}")
            damage = merge_damage(before, _body_volumes()) if notes.get("fragmented") else None
            if damage:
                raise MergeDamaged(damage, notes.get("interference"))
        if nvol != len(gmsh.model.getEntities(3)):
            log(f"Healing changed body count {nvol} -> {len(gmsh.model.getEntities(3))}")
        # drop free lower-dimensional entities that are not part of any body (stray points / curves)
        with st("cleanup", "Removing stray entities"):
            _remove_stray_entities()
    else:
        gmsh.merge(path)
        if abs(scale - 1.0) > 1e-12:
            gmsh.model.mesh.affineTransform([scale, 0, 0, 0, 0, scale, 0, 0, 0, 0, scale, 0])
            log(f"Scaled geometry by {scale:g} ({source_unit} -> {healing.target_unit})")
        # Reconstruct CAD-like topology from the input triangles in our own code (mesh_shell), not gmsh's
        # classifySurfaces, so both engines get the same faces (F-17); no volume unless the shell is closed (F-16)
        build_mesh_source(notes, log)
        notes["operations"] = [{"id": o.get("id", ""), "status": "unsupported", "body_tag": None, "candidates": [], "pieces": [],
                                "message": "Geometry operations need CAD input (STEP, IGES, BREP)."} for o in operations]
    return notes


def check_interfaces(healing: HealingSettings, notes: dict[str, Any], st: Stages, large: bool) -> None:
    """Run detect_interference on the bodies of the current gmsh model: notes["interference"], and in large-assembly
    mode notes["interface_budget"] (what is left of the budget for the contact areas, at least 10 s)."""
    budget = INTERFACE_BUDGET_S if large and not healing.large_assembly_full_interfaces else None
    with st("interfaces", "Checking body pairs for overlaps, contacts and gaps"):
        from .groups import active_groups

        merged = not large or healing.large_assembly_conformal or bool(active_groups(healing))
        notes["interference"] = detect_interference([t for _, t in gmsh.model.getEntities(3)], healing,
                                                    notes["warnings"], budget=budget, pieces=merged)
    if budget is not None:
        # contact areas (build_interfaces) get what is left of the same budget, at least 10 s
        notes["interface_budget"] = max(10.0, budget - st.seconds.get("interfaces", 0.0))


def _kernel_labels(assembly: Any, scale: float) -> list[dict[str, Any]]:
    """What the STEP file says about each body the kernel read, with the numbers to find the body again after gmsh
    healed, fragmented or renumbered it: [{"name", "color", "volume", "centroid", "faces": [{"name", "color", "area",
    "centroid"}]}] in model units (faces: only those the file names or colours)."""
    from ..geometry_kernel import shapes

    out = []
    for b in assembly.bodies:
        mp = shapes.mass_properties(b["shape"], 3)
        marked = sorted(set(b["face_names"]) | set(b["face_colors"]))
        faces = []
        if marked:
            subs = shapes.subshapes(b["shape"], "face")
            for j in marked:
                fp = shapes.mass_properties(subs[j - 1], 2)
                faces.append({"name": b["face_names"].get(j), "color": b["face_colors"].get(j), "area": fp["mass"] * scale ** 2,
                              "centroid": [c * scale for c in fp["centroid"]]})
        out.append({"name": b["name"], "color": b["color"], "volume": mp["mass"] * scale ** 3,
                    "centroid": [c * scale for c in mp["centroid"]], "faces": faces})
    return out


def _load_instanced(path: str, ext: str, scale: float, healing: HealingSettings, notes: dict[str, Any], st: Stages, log: Any,
                    plan: dict[str, Any], prepared_dir: str | None, defer_gmsh: bool, threads: int,
                    detect_interfaces: bool, assembly: Any, routed: bool) -> bool:
    """The instanced import of a large assembly (worker/instanced.py). True: done, notes are complete (and the model
    is in gmsh unless defer_gmsh). False: this file cannot be instanced; notes["kernel"]["reason"] says why and the
    caller imports it another way."""
    from . import instanced

    k = notes["kernel"]
    key = instanced.prepared_key(path, scale)
    cached = None if defer_gmsh else instanced.read_prepared(prepared_dir, key)
    prep = None
    if cached is None:
        try:
            if assembly is None:
                with st("kernel", "Reading the CAD file (OCP kernel, assembly structure)"):
                    assembly = instanced.read_assembly(path, ext)
            from ..geometry_kernel import shapes as kernel_shapes

            if not routed and not large_assembly_mode(healing, len(assembly.bodies), kernel_shapes.count(assembly.shape, "face")):
                raise instanced.NotInstanced("the file is below the large-assembly thresholds")
            prep = instanced.prepare(path, ext, scale, log, st, assembly, workers=threads)
        except instanced.NotInstanced as e:
            if routed:
                raise ValueError(f"This geometry was imported as an instanced assembly but cannot be read that way now ({e}). "
                                 "Import the file again.")
            k.update(instanced=False, reason=str(e))
            log(f"Not imported as instances: {e}")
            return False
        prep.key = key
        k.update(ocp=prep.versions["ocp"], occt=prep.versions["occt"])
    counts = cached["meta"]["counts"] if cached else prep.counts
    nvol, nfaces = counts["bodies"], counts["faces"]
    k.update(path="ocp", instanced=True, reason=plan["reason"])
    notes["large_assembly"] = True
    w = large_assembly_warning(nvol, nfaces, healing)
    log(w)
    notes["warnings"].append(w)
    if abs(scale - 1.0) > 1e-12:
        log(f"Scaled geometry by {scale:g} ({notes['source_unit']} -> {healing.target_unit})")
    if prep is not None and prep.loose_faces:
        notes["warnings"].append(f"{prep.loose_faces:,} faces of the file belong to no solid body and were not imported "
                                 "(large assemblies are imported as solid bodies).")
    if defer_gmsh:
        notes["instanced"] = prep
        return True
    if cached is None:
        # no prepared geometry to read (or it was built from something else): build it, in prepared_dir when given
        import tempfile

        with st("prepared", "Preparing the bodies (kernel)"):
            instanced.measure_prototypes(prep)
            target = prepared_dir or tempfile.mkdtemp(prefix="mesh0_prepared_")
            try:
                cached = instanced.write_prepared(prep, target, [instanced.clean_name(b.get("name"), f"Body {i + 1}")
                                                                 for i, b in enumerate(prep.labels)])
            except OSError:
                target = tempfile.mkdtemp(prefix="mesh0_prepared_")
                cached = instanced.write_prepared(prep, target, [])
        k["prepared"] = "rebuilt"
    else:
        k["prepared"] = "read"
        if cached["meta"].get("kernel"):
            k.update(ocp=cached["meta"]["kernel"].get("ocp"), occt=cached["meta"]["kernel"].get("occt"))
    with st("import", "Handing the bodies to gmsh (prepared BREP)"):
        k["handoff"] = instanced.import_prepared(cached["brep"], cached["expected"], log, workers=threads)
    with st("synchronize", "Binding the imported shapes"):
        gmsh.model.occ.synchronize()
    notes["instancing"] = {"enabled": True, "bodies": nvol, "prototypes": len(set(cached["meta"]["instances"]["prototype"]))}
    # the table instanced meshing works from (worker/instancing.py): the prototype of every body and its placement
    notes["instances"] = {"prototype": cached["meta"]["instances"]["prototype"], "matrix": cached["meta"]["instances"]["matrix"]}
    if detect_interfaces and nvol > 1:
        check_interfaces(healing, notes, st, True)
    return True


def build_mesh_source(notes: dict[str, Any], log=ipc.log) -> None:
    """Replace the merged triangles by discrete entities from mesh_shell.build_shell: points, curves and faces carrying
    the input triangles, reparametrised for meshing (createGeometry), and one volume per closed shell (cavities as
    inner loops). An open or non-manifold shell gets a "not closed" warning and no volume. notes["mesh_shell"] keeps
    the shell's mass properties (bodies in volume-tag order, face areas, curve lengths) for the topology report."""
    from .mesh_shell import build_shell, closure_warning

    tags, xyz, _ = gmsh.model.mesh.getNodes()
    pos = {int(t): i for i, t in enumerate(tags)}
    tris: list[int] = []
    for et, en in zip(*gmsh.model.mesh.getElements(2)[::2]):
        if et == 2:
            tris.extend(pos[int(x)] for x in en)
        elif et == 3:  # quads (OBJ/PLY): two triangles each
            q = [pos[int(x)] for x in en]
            for k in range(0, len(q), 4):
                tris.extend([q[k], q[k + 1], q[k + 2], q[k], q[k + 2], q[k + 3]])
    shell = build_shell([float(v) for v in xyz], tris)
    st = shell["stats"]
    log(f"Mesh source: {st['triangles']} triangles, {st['nodes']} nodes, {st['shells']} shell(s), "
        f"{st['free_edges']} free / {st['nonmanifold_edges']} non-manifold edges -> {len(shell['faces'])} faces, "
        f"{len(shell['curves'])} curves")
    if st["degenerate_triangles"] or st["duplicate_triangles"]:
        notes["warnings"].append(f"Mesh source: ignored {st['degenerate_triangles']} degenerate and "
                                 f"{st['duplicate_triangles']} duplicate triangles.")
    w = closure_warning(st)
    if w:
        notes["warnings"].append(w)
    gmsh.model.removeEntities(gmsh.model.getEntities(), recursive=True)
    gmsh.model.mesh.clear()
    nodes = shell["nodes"]
    owner = [0] * len(nodes)  # 0: not yet placed on an entity

    def add_nodes(dim: int, tag: int, ids: list[int]) -> None:
        mine = [v for v in ids if not owner[v]]
        for v in mine:
            owner[v] = 1
        if mine:
            gmsh.model.mesh.addNodes(dim, tag, [v + 1 for v in mine], [c for v in mine for c in nodes[v]])

    point_tag = {v: i + 1 for i, v in enumerate(shell["points"])}
    for v, t in point_tag.items():
        gmsh.model.addDiscreteEntity(0, t)
        add_nodes(0, t, [v])
    for c in shell["curves"]:
        ch = c["nodes"]
        gmsh.model.addDiscreteEntity(1, c["tag"], [point_tag[ch[0]], point_tag[ch[-1]]])
        add_nodes(1, c["tag"], ch[1:-1])
        gmsh.model.mesh.addElementsByType(c["tag"], 1, [], [v + 1 for k in range(len(ch) - 1) for v in (ch[k], ch[k + 1])])
    for f in shell["faces"]:
        gmsh.model.addDiscreteEntity(2, f["tag"], f["curves"])
        add_nodes(2, f["tag"], sorted(set(f["tris"])))
        gmsh.model.mesh.addElementsByType(f["tag"], 2, [], [v + 1 for v in f["tris"]])
    gmsh.model.mesh.createGeometry()
    for b in shell["bodies"]:
        try:
            loops = [gmsh.model.geo.addSurfaceLoop(fs) for fs in b["shells"]]
            gmsh.model.geo.addVolume(loops, b["tag"])
        except Exception as e:  # pragma: no cover - a closed shell always bounds a volume
            notes["warnings"].append(f"Closed surface {b['tag']} could not be turned into a volume ({e}).")
    gmsh.model.geo.synchronize()
    notes["classified_faces"] = len(shell["faces"])
    notes["mesh_shell"] = {"closed": shell["closed"], "stats": st,
                           "bodies": {b["tag"]: {k: b[k] for k in ("volume", "area", "centroid", "inertia")} for b in shell["bodies"]},
                           "faces": {f["tag"]: {"area": f["area"], "centroid": f["centroid"]} for f in shell["faces"]},
                           "edges": shell["curve_length"]}


NO_GEOMETRY = ("No geometry could be read from this file: OpenCASCADE transferred no shapes. The file may be corrupt, "
               "truncated or written in a variant mesh0 cannot read.")


def sew_ladder(base: float, diag: float) -> list[float]:
    """Sewing tolerances to try, in order, for surface-only input: the healing tolerance, then 1e-7, 1e-6 and 1e-5 of
    the model diagonal. Trimmed-surface IGES (F-7) leaves gaps far wider than the 1e-8 default healing tolerance."""
    out: list[float] = []
    for t in (base, 1e-7 * diag, 1e-6 * diag, 1e-5 * diag):
        t = max(t, base)
        if not out or t > out[-1] * (1 + 1e-9):
            out.append(t)
    return out


def _import_cad(path: str, ext: str, fixed: bytes | None, sync: bool = True, kernel: dict[str, Any] | None = None) -> None:
    """importShapes, from a rewritten copy when the IGES units had to be fixed (see iges_units). Raises when nothing
    was transferred. sync=False leaves the gmsh model unsynchronized (the caller synchronizes).

    kernel: {"shape": kernel shape, "handoff": ...} on the OCP kernel path. The shape is handed to gmsh as BREP
    instead of reading the file again, and the verified tag map is stored in kernel["handoff"]."""
    if kernel is not None:
        if kernel["shape"] is None:
            # the prepared-geometry cache: the same file, imported the same way as when it was written
            from ..geometry_kernel import import_brep

            import_brep(kernel["brep"])
        else:
            from ..geometry_kernel import handoff

            kernel["handoff"] = handoff.to_gmsh(kernel["shape"], brep_path=kernel.get("brep_path"))
        if sync:
            gmsh.model.occ.synchronize()
        return
    import_path = path
    if fixed is not None:
        fd, import_path = tempfile.mkstemp(suffix=ext)
        with os.fdopen(fd, "wb") as fh:
            fh.write(fixed)
    try:
        gmsh.model.occ.importShapes(import_path, highestDimOnly=False)
    finally:
        if import_path != path:
            os.unlink(import_path)
    if not any(gmsh.model.occ.getEntities(d) for d in range(4)):
        raise ValueError(NO_GEOMETRY)
    if sync:
        gmsh.model.occ.synchronize()


def _heal(healing: HealingSettings, tolerance: float, surface_only: bool, keep: list[int] | None = None) -> None:
    """ShapeFix pass over the whole model, or, with keep, over every top-level entity except those.

    Surface-only input is sewn as a whole, so there keep switches the three small-feature fixes off for the whole pass
    (they are what removes the pole edges) instead of leaving faces out of the sewing."""
    if not keep:
        gmsh.model.occ.healShapes(
            tolerance=tolerance,
            fixDegenerated=healing.fix_degenerated,
            fixSmallEdges=healing.fix_small_edges,
            fixSmallFaces=healing.fix_small_faces,
            sewFaces=healing.sew_faces and surface_only,
            makeSolids=healing.make_solids and surface_only,
        )
        gmsh.model.occ.synchronize()
        return
    if surface_only:
        gmsh.model.occ.healShapes(tolerance=tolerance, fixDegenerated=False, fixSmallEdges=False, fixSmallFaces=False,
                                  sewFaces=healing.sew_faces, makeSolids=healing.make_solids)
        gmsh.model.occ.synchronize()
        return
    others = [(3, t) for _, t in gmsh.model.getEntities(3) if t not in keep]
    if others:
        gmsh.model.occ.healShapes(others, tolerance=tolerance, fixDegenerated=healing.fix_degenerated,
                                  fixSmallEdges=healing.fix_small_edges, fixSmallFaces=healing.fix_small_faces,
                                  sewFaces=False, makeSolids=False)
        gmsh.model.occ.synchronize()
        _remove_unbound(3)


def degenerate_curves(top: int) -> dict[int, int]:
    """Number of degenerated curves (zero length: the pole edges of a sphere or a cone apex) in each top-level entity
    of dimension top (3: bodies, 2: faces). Entities without any are left out."""
    out: dict[int, int] = {}
    _, diag = model_bbox()
    for _, t in gmsh.model.getEntities(top):
        try:
            curves = {abs(c) for _, c in gmsh.model.getBoundary([(top, t)], combined=False, oriented=False, recursive=False)}
            if top == 3:
                curves = {abs(c) for f in curves
                          for _, c in gmsh.model.getBoundary([(2, f)], combined=False, oriented=False, recursive=False)}
        except Exception:  # pragma: no cover - depends on the geometry
            continue
        n = sum(1 for c in curves if _is_degenerate(c, diag))
        if n:
            out[t] = n
    return out


def _is_degenerate(curve: int, diag: float) -> bool:
    """A closed curve of (numerically) zero length, as ShapeFix's degenerated edges are: both ends on the same point,
    length at most 1e-9 of the model diagonal (OCC reports 0 or round-off like 2e-14)."""
    ends = {abs(p) for _, p in gmsh.model.getBoundary([(1, curve)], combined=False, oriented=False, recursive=False)}
    return len(ends) <= 1 and _occ_mass(1, curve) <= 1e-9 * diag


def lost_poles(top: int, before: dict[int, int]) -> list[int]:
    """Top-level entities that had degenerated curves before healing and have fewer now. Healing keeps the tags of the
    entities it fixes; when it changed them, every entity that had degenerated curves counts."""
    if not before:
        return []
    after = degenerate_curves(top)
    tags = {t for _, t in gmsh.model.getEntities(top)}
    if not set(before) <= tags:
        return sorted(before) if sum(after.values()) < sum(before.values()) else []
    return sorted(t for t, n in before.items() if after.get(t, 0) < n)


def _remove_unbound(top: int) -> None:
    """Remove the lower-dimensional entities left without a parent: healing part of a model leaves the old faces,
    curves and points of the healed bodies behind as free entities."""
    for dim in range(top - 1, -1, -1):
        free = [(dim, t) for _, t in gmsh.model.getEntities(dim) if len(gmsh.model.getAdjacencies(dim, t)[0]) == 0]
        if free:
            gmsh.model.occ.remove(free)
            gmsh.model.occ.synchronize()


def _sew_surfaces(base: float, units: str, notes: dict[str, Any], restore, log=ipc.log) -> None:
    """Surface-only input that the healing tolerance did not close: sew and make solids with the larger tolerances of
    sew_ladder until a solid forms. Records the tolerance in notes["sew_tolerance"] and a warning. When no tolerance
    closes it (an open box), restore() re-imports the file so its faces stay exactly as the healing tolerance left
    them."""
    _, diag = model_bbox()
    ladder = sew_ladder(base, diag)
    for t in ladder[1:]:
        gmsh.model.occ.healShapes(tolerance=t, fixDegenerated=False, fixSmallEdges=False, fixSmallFaces=False,
                                  sewFaces=True, makeSolids=True)
        gmsh.model.occ.synchronize()
        if gmsh.model.getEntities(3):
            notes["sew_tolerance"] = t
            log(f"Sewed surfaces into solids at tolerance {t:g} {units}")
            notes["warnings"].append(f"Surfaces were sewn into solid bodies during healing (sewing tolerance {t:g} {units}).")
            return
    if len(ladder) > 1:
        restore()
    notes["warnings"].append(f"Surfaces could not be sewn into a closed solid (tried sewing tolerances up to "
                             f"{ladder[-1]:g} {units}).")


MAX_INTERFERENCE_PAIRS = 2000


def _bbox_gap(a: list[float], b: list[float]) -> float:
    """Largest axis separation of two boxes (negative when they overlap on every axis)."""
    return max(max(a[k] - b[k + 3], b[k] - a[k + 3]) for k in range(3))


def detect_interference(vol_tags: list[int], healing: HealingSettings, warnings: list[str],
                        budget: float | None = None, pieces: bool = True) -> dict[str, Any]:
    """Classify body pairs before they are merged: overlap (interfering volumes), contact (touching) or gap (closer
    than healing.gap_tolerance). Pairs are prefiltered by bounding box. Booleans are computed with their inputs kept
    and their results removed again, so the model and its entity tags stay exactly as without the checks.

    Removing duplicates / fragmenting renumbers bodies and splits overlapping ones, so every body is described by
    fingerprints (volume + centre of mass) of the pieces it will become: itself, or itself minus the bodies it
    overlaps, plus the overlap regions. build_interfaces matches them against the final bodies.

    budget (seconds, large-assembly mode): the cheapest pairs (fewest faces) are checked first and the checks stop when
    the budget is spent; one warning says how many of the candidate pairs were checked. The boolean results are kept
    until the end and then removed without recursion: every OCC entity that did not exist before the checks, highest
    dimension first (a recursive removal costs ~2 s per result on a model of 1,600 bodies, 76 s for 75 results).

    pieces=False: the bodies will not be merged (large assembly, no conformal fragment), so overlapping bodies keep
    only their "full" fingerprint and the cut that describes their pieces is skipped."""
    _, diag = model_bbox()
    touch = max(healing.tolerance, 1e-7 * diag)
    reach = max(healing.gap_tolerance, 0.0) + touch
    boxes = {t: list(gmsh.model.getBoundingBox(3, t)) for t in vol_tags}
    volumes = {t: _occ_mass(3, t) for t in vol_tags}
    candidates = [(a, b) for i, a in enumerate(vol_tags) for b in vol_tags[i + 1:] if _bbox_gap(boxes[a], boxes[b]) <= reach]
    total = len(candidates)
    if budget is not None:
        nfaces = {t: len(gmsh.model.getBoundary([(3, t)], combined=False, oriented=False, recursive=False))
                  for t in {t for p in candidates for t in p}}
        candidates.sort(key=lambda p: (nfaces[p[0]] + nfaces[p[1]], p))
    elif len(candidates) > MAX_INTERFERENCE_PAIRS:
        warnings.append(f"Interface detection checked the first {MAX_INTERFERENCE_PAIRS} of {len(candidates)} candidate body pairs.")
    candidates = candidates[:MAX_INTERFERENCE_PAIRS]
    deadline = time.monotonic() + budget if budget is not None else math.inf
    checked = 0
    pairs: list[dict[str, Any]] = []
    partners: dict[int, list[int]] = {}
    trash: list[tuple[int, int]] | None = [] if budget is not None else None
    existing = {d: set(gmsh.model.occ.getEntities(d)) for d in range(4)} if trash is not None else {}
    for a, b in candidates:
        if time.monotonic() > deadline:
            break
        checked += 1
        overlap, region = 0.0, []
        if _bbox_gap(boxes[a], boxes[b]) < -touch:
            out = _boolean("intersect", a, [b], trash)
            region = [fp for fp in out if fp[0] > 0]
            overlap = sum(fp[0] for fp in region)
        if overlap > max(1e-12 * diag ** 3, 1e-6 * min(volumes[a], volumes[b])):
            pairs.append({"kind": "overlap", "a": a, "b": b, "volume": overlap, "region": region})
            partners.setdefault(a, []).append(b)
            partners.setdefault(b, []).append(a)
            continue
        try:
            dist, x1, y1, z1, x2, y2, z2 = gmsh.model.occ.getDistance(3, a, 3, b)
        except Exception:  # pragma: no cover - depends on the geometry
            continue
        if dist <= touch:
            pairs.append({"kind": "contact", "a": a, "b": b})
        elif dist <= healing.gap_tolerance:
            pairs.append({"kind": "gap", "a": a, "b": b, "distance": dist, "point_a": [x1, y1, z1], "point_b": [x2, y2, z2]})
    if budget is not None and checked < total:
        warnings.append(f"Interface detection checked {checked} of {total} candidate body pairs (large-assembly mode: "
                        f"{budget:g} s budget, pairs with the fewest faces first). Overlaps, contacts and gaps of the "
                        "other pairs are not listed; turn on full interface detection in Healing & units to check them all.")
    bodies = {}
    for t in sorted({p[k] for p in pairs for k in ("a", "b")}):
        full = [volumes[t], *_occ_center(t)]
        cut = _boolean("cut", t, partners[t], trash) if t in partners and pieces else []
        bodies[t] = {"full": full, "pieces": [fp for fp in cut if fp[0] > 0]}
    if trash:
        for d in (3, 2, 1, 0):
            new = [e for e in gmsh.model.occ.getEntities(d) if e not in existing[d]]
            if new:
                gmsh.model.occ.remove(new, recursive=False)
    gmsh.model.occ.synchronize()
    return {"pairs": pairs, "bodies": bodies}


def _boolean(op: str, obj: int, tools: list[int], trash: list[tuple[int, int]] | None = None) -> list[list[float]]:
    """Fingerprints [volume, cx, cy, cz] of the solids of a boolean whose inputs are kept; the result is removed, or
    appended to trash for the caller to remove."""
    try:
        fn = gmsh.model.occ.intersect if op == "intersect" else gmsh.model.occ.cut
        out, _ = fn([(3, obj)], [(3, t) for t in tools], removeObject=False, removeTool=False)
    except Exception:  # pragma: no cover - boolean failures depend on the geometry
        return []
    fps = [[_occ_mass(3, t), *_occ_center(t)] for d, t in out if d == 3]
    if out and trash is not None:
        trash.extend(out)
    elif out:
        gmsh.model.occ.remove(out, recursive=True)
    return fps


def _occ_center(tag: int) -> list[float]:
    try:
        return [float(v) for v in gmsh.model.occ.getCenterOfMass(3, tag)]
    except Exception:
        return [0.0, 0.0, 0.0]


def _occ_mass(dim: int, tag: int) -> float:
    try:
        return float(gmsh.model.occ.getMass(dim, tag))
    except Exception:
        return 0.0


def _remove_stray_entities() -> None:
    for dim in (2, 1, 0):
        stray = []
        for d, t in gmsh.model.getEntities(dim):
            up, _ = gmsh.model.getAdjacencies(d, t)
            if len(up) == 0 and len(gmsh.model.getEntities(dim + 1)) > 0:
                stray.append((d, t))
        if stray:
            try:
                gmsh.model.removeEntities(stray, recursive=False)
            except Exception:
                pass


# STEP length units: SI prefixes on METRE and the names of the common conversion-based units. Values are mm per unit.
_SI_PREFIX_MM = {"": 1000.0, "KILO": 1e6, "DECI": 100.0, "CENTI": 10.0, "MILLI": 1.0, "MICRO": 1e-3, "NANO": 1e-6}
_CONVERSION_MM = {"INCH": 25.4, "FOOT": 304.8, "FEET": 304.8, "YARD": 914.4, "MILE": 1609344.0, "MIL": 0.0254,
                  "THOU": 0.0254, "MILLIMETRE": 1.0, "MILLIMETER": 1.0, "CENTIMETRE": 10.0, "CENTIMETER": 10.0,
                  "METRE": 1000.0, "METER": 1000.0, "MICRON": 1e-3}

_GUAC = re.compile(r"GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\s*\(([^)]*)\)", re.I)
_SI_LEN = re.compile(r"SI_UNIT\s*\(\s*(?:\.(\w+)\.|\$)\s*,\s*\.METRE\.\s*\)", re.I)
_CONV = re.compile(r"CONVERSION_BASED_UNIT\s*\(\s*'([^']*)'\s*,\s*#(\d+)", re.I)
_MEASURE = re.compile(r"\(\s*([-+0-9.EeDd]+)\s*\)\s*,\s*#(\d+)")
_LENGTH_UNIT = re.compile(r"\bLENGTH_UNIT\s*\(", re.I)


class _StepEntities:
    """Looks up STEP entity instances (#n = ...;) by number without parsing the whole file."""

    def __init__(self, text: str):
        self.text = text
        self.cache: dict[int, str | None] = {}

    def get(self, ref: int) -> str | None:
        if ref not in self.cache:
            # an instance ends at the first ';' outside a string
            m = re.search(rf"(?<![\w#])#{ref}\s*=\s*((?:'(?:[^']|'')*'|[^;'])*);", self.text)
            self.cache[ref] = m.group(1) if m else None
        return self.cache[ref]


def unit_name(mm: float) -> str | None:
    """Name in UNIT_MM of a length unit given in mm per unit (None when it is not one of them)."""
    for name, v in UNIT_MM.items():
        if abs(v - mm) <= 1e-6 * v:
            return name
    return None


def _length_unit_mm(ent: _StepEntities, ref: int, depth: int = 0) -> float | None:
    """mm per unit of the length unit instance #ref (an SI or a conversion-based unit), None when it is not one."""
    text = ent.get(ref)
    if text is None or depth > 4:
        return None
    # Conversion-based first: an INCH unit is defined through a SI_UNIT(.MILLI.,.METRE.) instance, which a
    # complex instance may also carry inline.
    m = _CONV.search(text)
    if m:
        named = _CONVERSION_MM.get(m.group(1).strip().upper())
        if named is not None:
            return named
        mwu = ent.get(int(m.group(2))) or ""  # LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#352)
        mm = _MEASURE.search(mwu)
        if mm:
            base = _length_unit_mm(ent, int(mm.group(2)), depth + 1)
            if base is not None:
                try:
                    return float(mm.group(1).replace("D", "E").replace("d", "e")) * base
                except ValueError:
                    return None
        return None
    m = _SI_LEN.search(text)
    if m:
        return _SI_PREFIX_MM.get((m.group(1) or "").upper())
    return None


def parse_step_length_unit(text: str) -> float | None:
    """mm per unit of the length unit a STEP file's geometry is declared in (None when none is declared).

    Follows GLOBAL_UNIT_ASSIGNED_CONTEXT to its LENGTH_UNIT instance. Matching unit patterns anywhere in the file is
    wrong: the INCH conversion-based unit is defined through a SI_UNIT(.MILLI.,.METRE.) instance (F-5)."""
    ent = _StepEntities(text)
    for g in _GUAC.finditer(text):
        for r in re.findall(r"#(\d+)", g.group(1)):
            u = ent.get(int(r)) or ""
            if _LENGTH_UNIT.search(u):
                v = _length_unit_mm(ent, int(r))
                if v is not None:
                    return v
    # No context to follow (truncated or unusual file): any length unit instance, conversion-based ones first.
    for pat in (_CONV, _SI_LEN):
        for m in pat.finditer(text):
            heads = re.findall(r"#(\d+)\s*=", text[max(0, m.start() - 4000):m.start()])
            num = heads[-1] if heads else None
            if num and _LENGTH_UNIT.search(ent.get(int(num)) or ""):
                v = _length_unit_mm(ent, int(num))
                if v is not None:
                    return v
    return None


def detect_step_units(path: str) -> str | None:
    """Read the length unit declared in a STEP file (gmsh exposes no API for it): a UNIT_MM name, "other" for a
    declared unit outside that table, None when the file declares none."""
    try:
        with open(path, "rb") as f:
            text = f.read().decode("latin-1")
    except OSError:
        return None
    mm = parse_step_length_unit(text)
    if mm is None:
        return None
    return unit_name(mm) or "other"


def model_bbox() -> tuple[list[float], float]:
    try:
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
    except Exception:
        x0 = y0 = z0 = 0.0
        x1 = y1 = z1 = 1.0
    diag = math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) or 1.0
    return [x0, y0, z0, x1, y1, z1], diag


def entity_name(dim: int, tag: int, fallback: str) -> str:
    try:
        name = gmsh.model.getEntityName(dim, tag) or ""
    except Exception:
        name = ""
    name = name.split("/")[-1].strip()
    if not name or name.lower().startswith("open cascade step translator") or name in OCC_SHAPE_TYPES:
        return fallback
    return name


# Labels OpenCASCADE gives unnamed shapes (the shape type). Not a name: an unnamed IGES compound's label even lands on
# the solid that sewing creates later (F05).
OCC_SHAPE_TYPES = {"COMPOUND", "COMPSOLID", "SOLID", "SHELL", "FACE", "WIRE", "EDGE", "VERTEX"}


# IGES global section, parameters 14 (units flag) and 15 (units name). Flag 3 means "the name says".
_IGES_UNIT_FLAGS = {1: "in", 2: "mm", 4: "ft", 5: "mi", 6: "m", 7: "km", 8: "mil", 9: "um", 10: "cm", 11: "uin"}
_IGES_UNIT_NAMES = {"IN": "in", "INCH": "in", "MM": "mm", "FT": "ft", "MI": "mi", "M": "m", "KM": "km", "MIL": "mil",
                    "UM": "um", "MICRON": "um", "CM": "cm", "UIN": "uin"}


def _iges_params(g: str) -> list[tuple[str, int, int]] | None:
    """(value, start, end) of each global-section parameter; Hollerith strings (nH...) are unwrapped. The
    parameter and record delimiters are parameters 1 and 2 themselves (',' and ';' when empty)."""
    pd, rd = ",", ";"
    m = re.match(r"\s*1H(.)", g)
    if m:
        pd = m.group(1)
    out: list[tuple[str, int, int]] = []
    i, n = 0, len(g)
    while i <= n:
        start = i
        h = re.match(r"\s*(\d+)H", g[i:])
        if h:
            j = i + h.end()
            k = int(h.group(1))
            if j + k > n:
                return None
            value = g[j:j + k]
            i = j + k
            while i < n and g[i] == " ":
                i += 1
        else:
            j = i
            while i < n and g[i] not in (pd, rd):
                i += 1
            value = g[j:i].strip()
        out.append((value, start, i))
        if len(out) == 2 and value:
            rd = value
        if i >= n or g[i] == rd:
            break
        if g[i] != pd:
            return None  # not where a delimiter should be: not a global section we understand
        i += 1
    return out


def iges_units(data: bytes) -> tuple[bytes | None, str | None, str | None]:
    """Check the IGES global-section units flag. Returns (file rewritten with flag 2 / "MM", declared unit, problem):
    (None, unit, None) for a valid flag, (bytes, None, "units flag ...") for an invalid one, (None, None, None) when
    there is no global section to read.

    OpenCASCADE transfers nothing from a file whose units flag is invalid, and (with import-time ShapeFix) used to
    crash on that empty transfer (F-6). load_geometry rejects such a file unless source_unit names the unit, and
    then imports the rewritten copy (read as mm) and scales it from that unit."""
    text = data.decode("latin-1")
    lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$", text)
    gidx = [k for k, ln in enumerate(lines) if len(ln.rstrip("\r\n")) >= 73 and ln[72] == "G"]
    if not gidx:
        return None, None, None
    g = "".join(lines[k][:72] for k in gidx)
    params = _iges_params(g)
    if params is None or len(params) < 14:
        return None, None, None
    flag_text = params[13][0].strip()
    name = (params[14][0].strip().upper() if len(params) > 14 else "")
    unit: str | None
    try:
        flag = int(float(flag_text)) if flag_text else 1  # empty: the IGES default, inches
    except (ValueError, OverflowError):
        flag = None
    if flag == 3:
        unit = _IGES_UNIT_NAMES.get(name)
    else:
        unit = _IGES_UNIT_FLAGS.get(flag) if flag is not None else None
    if unit is not None:
        return None, unit, None
    shown = flag_text + (f" ('{params[14][0].strip()}')" if name else "")
    # replace parameters 14 and 15 and re-wrap the global section into 72-column records
    end15 = params[14][2] if len(params) > 14 else params[13][2]
    sep = g[params[13][2]] if len(params) > 14 else ""
    g2 = g[:params[13][1]] + "2" + sep + "2HMM" + g[end15:]
    g2 = g2.rstrip(" ")
    recs = [g2[k:k + 72] for k in range(0, len(g2), 72)] or [""]
    nl = "\r\n" if lines[gidx[0]].endswith("\r\n") else "\n"
    new_g = [f"{r:<72}G{k + 1:07d}{nl}" for k, r in enumerate(recs)]
    rest = lines[:gidx[0]] + new_g + lines[gidx[-1] + 1:]
    for k in range(len(rest) - 1, -1, -1):
        ln = rest[k]
        if len(ln) >= 73 and ln[72] == "T":
            rest[k] = re.sub(r"G\s*\d{7}", f"G{len(new_g):07d}", ln, count=1)
            break
    return "".join(rest).encode("latin-1"), None, f"units flag {shown}"

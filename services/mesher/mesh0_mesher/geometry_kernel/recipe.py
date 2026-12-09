"""Prep Recipe v1: the declarative, replayable record of what was done to a geometry before meshing.

Schema and validation only (PR-A1); nothing here executes a step. No OCP import: safe in the FastAPI process.

A recipe is an ordered list of steps. Every step names its targets by signature (what the entity looks like:
type, size, centroid, mean normal, bounding box, adjacency hash; see signature.py), never by tag alone, so the same
recipe replays on revised CAD where the tags are different. A tag may ride along as a hint for the unchanged file.
After a replay every step carries an outcome with numbers; a step whose target is gone says so and is not skipped
silently.

Step kinds of version 1:
  split           cut a body with a plane (today's SplitOperation, worker/operations.py)
  defeature       remove holes, fillets, chamfers, text or picked faces (PR-A4)
  merge_faces     treat groups of faces as one for meshing: virtual topology (PR-A5)
  collapse_edges  suppress short edges (PR-A5)
  instancing      mesh repeated bodies once and copy the mesh; list the copies made unique (PR-A2, PR-A3)
Added in Wave B (still version 1: a recipe without them reads exactly as before, and a server from before Wave B
rejects a recipe that has them by naming the unknown kind, never by half-understanding it):
  partition       cut a body into sweepable blocks with a plane through concave edges (MultiZone-lite, PR-B4)
  hex_method      how bodies are hex-meshed: the method, the source faces, the sweep axis, the layers (PR-B2, PR-B5)
Added in Wave C (still version 1, by the same rule):
  repair          the Mesh-to-Spec contract of the repair loop and what the loop did (schema in PR-C1, run by PR-C2)
  wrap            mesh a watertight wrap of the geometry instead of the geometry (the fallback the user asks for, PR-C4)
Added in Wave D (still version 1, by the same rule):
  midsurface      mesh thin-walled bodies as a shell on their mid-surface: the bodies, the walls found, and what the
                  kernel built with its mass delta (recorded by PR-D1, which builds the surface; meshed from PR-D3 on)
  connections     idealise fasteners as pre-tensioned beam bolts (the fastener bodies leave the mesh) and write the
                  interfaces between bodies as tie or contact (worker/connections.py, PR-D6)
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from ..repair.spec import RepairMode, RepairSpec

RECIPE_SCHEMA = "mesh0.prep-recipe"
RECIPE_VERSION = 1
STEP_KINDS = ("split", "defeature", "merge_faces", "collapse_edges", "instancing", "partition", "hex_method", "repair", "wrap",
              "midsurface", "connections")
HEX_METHODS = ("auto", "sweep", "stacked", "revolve", "blocks", "subdivision", "tet")


class RecipeError(ValueError):
    """The recipe is not a valid Prep Recipe of a version this server reads. The message is written for the user."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _vec(n: int):
    def check(v: list[float]) -> list[float]:
        if len(v) != n:
            raise ValueError(f"needs {n} numbers, got {len(v)}")
        return [float(x) for x in v]
    return check


class Signature(_Strict):
    """What a body, face or edge looks like (signature.py computes it; the fields mirror its dictionaries)."""
    kind: Literal["body", "face", "edge"]
    type: str = ""                       # surface or curve type ("Plane", "Cylinder", "Line", ...), "Solid" for a body
    size: float = Field(ge=0)            # volume, area or length
    centroid: list[float]
    normal: list[float] | None = None    # face: mean outward normal; edge: chord / length (compare up to sign)
    bbox: list[float] | None = None
    adjacency: str = ""                  # digest of what the entity touches (faces, edges)
    shape_key: str = ""                  # body: digest of its rigid-motion invariants
    tag: int | None = Field(default=None, ge=1)   # hint for the unchanged file; never trusted alone

    _c = field_validator("centroid")(_vec(3))

    @field_validator("normal")
    @classmethod
    def _n(cls, v: list[float] | None) -> list[float] | None:
        return None if v is None else _vec(3)(v)

    @field_validator("bbox")
    @classmethod
    def _b(cls, v: list[float] | None) -> list[float] | None:
        return None if v is None else _vec(6)(v)

    @classmethod
    def from_kernel(cls, sig: dict[str, Any], tag: int | None = None) -> "Signature":
        """From a signature.py dictionary (its extra keys, such as index and moments, are left out)."""
        return cls(**{k: sig[k] for k in cls.model_fields if k in sig}, tag=tag)


class StepOutcome(_Strict):
    """What happened when the step was last replayed."""
    status: Literal["applied", "partly_applied", "not_found", "failed", "skipped"]
    message: str = ""
    engine: str = ""                      # "ocp", "gmsh", ...: the engine that did the work ("" when none ran)
    numbers: dict[str, float] = {}        # e.g. faces_removed, volume_before, volume_after, volume_delta_percent
    unresolved: list[Signature] = []      # targets that were not found


class _Step(_Strict):
    id: str = Field(min_length=1)
    name: str = ""
    enabled: bool = True
    scale: float = Field(default=1.0, gt=0)   # scale_applied of the geometry the signatures were taken on
    outcome: StepOutcome | None = None


class SplitStep(_Step):
    kind: Literal["split"] = "split"
    body: Signature
    point: list[float] = [0.0, 0.0, 0.0]
    normal: list[float] = [0.0, 0.0, 1.0]
    keep: Literal["both", "positive", "negative"] = "both"

    _p = field_validator("point", "normal")(_vec(3))


class DefeatureStep(_Step):
    kind: Literal["defeature"] = "defeature"
    # what to remove: recognised features under a size limit, or exactly the listed faces
    feature: Literal["holes", "fillets", "chamfers", "text", "faces"] = "faces"
    max_size: float | None = Field(default=None, gt=0)   # model units; None with feature "faces"
    bodies: list[Signature] = []          # limit to these bodies (empty: every body)
    faces: list[Signature] = []           # the faces to remove (feature "faces"), or faces to keep out of it
    engine: Literal["auto", "ocp", "gmsh"] = "auto"
    max_volume_change_percent: float = Field(default=0.5, ge=0)


class MergeFacesStep(_Step):
    kind: Literal["merge_faces"] = "merge_faces"
    groups: list[list[Signature]] = []    # each group of faces becomes one face for the mesher
    max_width: float | None = Field(default=None, gt=0)   # also merge strips and slivers narrower than this


class CollapseEdgesStep(_Step):
    kind: Literal["collapse_edges"] = "collapse_edges"
    edges: list[Signature] = []
    max_length: float | None = Field(default=None, gt=0)   # also every edge shorter than this


class InstancingStep(_Step):
    kind: Literal["instancing"] = "instancing"
    mode: Literal["auto", "off"] = "auto"
    unique: list[Signature] = []          # copies detached from their prototype ("make unique")


def _direction(v: list[float]) -> list[float]:
    v = _vec(3)(v)
    if not any(abs(x) > 0 for x in v):
        raise ValueError("a direction cannot be the zero vector")
    return v


class PartitionStep(_Step):
    """Cut one body into blocks that can each be swept, all blocks staying one conformal part (schema only in PR-B1;
    PR-B4 executes it). The cut is a plane; `edges` are the concave edges it runs through, so that on revised CAD the
    plane is placed again from the edges it was found at and not from stale coordinates."""
    kind: Literal["partition"] = "partition"
    body: Signature
    point: list[float] = [0.0, 0.0, 0.0]
    normal: list[float] = [0.0, 0.0, 1.0]
    edges: list[Signature] = []           # the concave edges the cut passes through (empty: the plane as given)
    # the blocks must add up to the body: a larger change of the volume fails the step
    max_volume_change_percent: float = Field(default=0.01, ge=0)

    _p = field_validator("point")(_vec(3))
    _n = field_validator("normal")(_direction)

    @field_validator("edges")
    @classmethod
    def _edges(cls, v: list[Signature]) -> list[Signature]:
        if any(e.kind != "edge" for e in v):
            raise ValueError("every entry must be the signature of an edge")
        return v


class HexMethodStep(_Step):
    """How bodies are hex-meshed (schema only in PR-B1; PR-B2 and PR-B5 execute it). "auto": swept where the sweep
    analyser finds a way, tetrahedra otherwise; "sweep" / "stacked" / "revolve" / "blocks": that method or the step
    fails with the reason; "subdivision": the legacy split of tetrahedra; "tet": keep tetrahedra on these bodies."""
    kind: Literal["hex_method"] = "hex_method"
    bodies: list[Signature] = []          # the bodies it applies to (empty: every body)
    method: Literal["auto", "sweep", "stacked", "revolve", "blocks", "subdivision", "tet"] = "auto"
    source_faces: list[Signature] = []    # the faces to mesh with quads and sweep from (empty: the analyser's choice)
    axis: list[float] | None = None       # sweep direction or revolve axis (None: the analyser's choice)
    layers: int | None = Field(default=None, ge=1)   # element layers along the sweep (None: from the element size)

    @field_validator("axis")
    @classmethod
    def _axis(cls, v: list[float] | None) -> list[float] | None:
        return None if v is None else _direction(v)

    @field_validator("bodies")
    @classmethod
    def _bodies(cls, v: list[Signature]) -> list[Signature]:
        if any(b.kind != "body" for b in v):
            raise ValueError("every entry must be the signature of a body")
        return v

    @field_validator("source_faces")
    @classmethod
    def _faces(cls, v: list[Signature]) -> list[Signature]:
        if any(f.kind != "face" for f in v):
            raise ValueError("every entry must be the signature of a face")
        return v


class RepairStep(_Step):
    """The repair stage of the mesh job, with the outcome of the project's latest mesh (`repair_outcome`). Unlike the
    steps above it works on the finished mesh, not on the geometry: it is in the recipe so that a replay on revised
    CAD repairs to the same contract. "auto": whenever the mesh has elements at or below the contract's target;
    "off": never. The contract is validated as in the mesh settings: a target below the quality gate's fail line is
    refused. The outcome's numbers are those of the repair report (failing_before, failing_after, largest_node_move,
    volume_before, volume_after, ...)."""
    kind: Literal["repair"] = "repair"
    mode: RepairMode = "auto"
    contract: RepairSpec = RepairSpec()
    bodies: list[Signature] = []          # the bodies it applies to (empty: every body)

    @field_validator("bodies")
    @classmethod
    def _bodies(cls, v: list[Signature]) -> list[Signature]:
        if any(b.kind != "body" for b in v):
            raise ValueError("every entry must be the signature of a body")
        return v


class WrapStep(_Step):
    """The watertight wrap of the mesh job (worker/wrap_stage.py, PR-C4): the mesh is made of a wrap of the geometry
    as imported, never of the geometry itself, so the step is in the recipe only when the user asked for it, and a
    replay on revised CAD wraps again at the same size. size: the element size of the wrap in recipe units (None:
    the job's automatic size at `fineness`). The outcome's numbers are those of the wrap report: volume,
    reference_volume, volume_delta_percent, distance_max, distance_mean, tetrahedra, thin_walls, faces_not_on_wrap."""
    kind: Literal["wrap"] = "wrap"
    size: float | None = Field(default=None, gt=0)
    fineness: float | None = Field(default=None, ge=0, le=1)
    bodies: list[Signature] = []          # the bodies it applies to (empty: every body)

    @field_validator("bodies")
    @classmethod
    def _bodies(cls, v: list[Signature]) -> list[Signature]:
        if any(b.kind != "body" for b in v):
            raise ValueError("every entry must be the signature of a body")
        return v


def wrap_step(gs: dict[str, Any], report: dict[str, Any] | None = None, scale: float = 1.0) -> WrapStep:
    """The recipe step of a project whose mesh settings ask for a wrap (global_settings as a dict). report: the
    "wrap" block of the project's latest wrapped mesh, recorded as the outcome when given."""
    manual = gs.get("size_mode") == "manual" and gs.get("max_size")
    done = None
    if report:
        numbers = {"volume": report.get("volume"), "reference_volume": report.get("reference_volume"),
                   "volume_delta_percent": report.get("volume_delta_percent"),
                   "distance_max": (report.get("distance") or {}).get("max"), "distance_mean": (report.get("distance") or {}).get("mean"),
                   "tetrahedra": report.get("tetrahedra"), "thin_walls": len(report.get("thin_walls") or []),
                   "faces_not_on_wrap": len((report.get("faces") or {}).get("not_on_wrap") or [])}
        done = StepOutcome(status="applied", message=str(report.get("banner") or ""), engine="mmg",
                           numbers={k: float(v) for k, v in numbers.items() if isinstance(v, (int, float))})
    return WrapStep(id="wrap", name="Wrap and mesh", scale=scale, size=float(gs["max_size"]) if manual else None,
                    fineness=None if manual else float(gs.get("fineness", 0.5)), outcome=done)


class MidsurfaceWall(_Strict):
    """One wall thickness of the mid-surface as it was built when the step was recorded: a replay on revised CAD shows
    next to it what it builds now."""
    thickness: float = Field(gt=0)
    faces: int = Field(ge=0)              # mid-surface faces that carry this thickness
    area: float = Field(ge=0)


class MidsurfaceStep(_Step):
    """Mesh these bodies as a shell on their mid-surface (geometry_kernel/midsurface.py, Wave D). The geometry itself
    is not changed: the kernel builds the mid-surface of each body next to it, and the step records the walls it was
    built from. A replay on revised CAD finds the bodies again by signature and builds again; a body that is no longer
    a sheet is refused by the name of the reason and stays a solid, never a partial shell. The outcome's numbers:
    bodies, shells, faces, free_edges, junction_edges, area, volume, shell_volume and mass_delta_percent (the mass of
    the shells against the mass of the solids they stand for)."""
    kind: Literal["midsurface"] = "midsurface"
    bodies: list[Signature] = Field(min_length=1)   # the bodies to mesh as shells
    walls: list[MidsurfaceWall] = []                # as built when recorded (empty: nothing was built)

    @field_validator("bodies")
    @classmethod
    def _bodies(cls, v: list[Signature]) -> list[Signature]:
        if any(b.kind != "body" for b in v):
            raise ValueError("every entry must be the signature of a body")
        return v


def midsurface_step(step_id: str, name: str, enabled: bool, scale: float, bodies: list[tuple[Signature, str, dict[str, Any] | None]],
                    unresolved: list[Signature] | None = None) -> MidsurfaceStep:
    """The recipe step of one "Shell" choice of the mesh settings. bodies: (signature, name, the body's `thin_wall`
    entry of the topology report or None when the walls were not analysed) for every body the choice still finds;
    unresolved: the bodies it lost. The outcome says what the import built: "applied" when every body has its shell,
    "partly_applied" when some were refused, "failed" when all were, "not_found" when no body is left, "skipped" when
    the walls were not analysed. The refused bodies are named with their reason, which is the report's wording."""
    unresolved = list(unresolved or [])
    built: list[dict[str, Any]] = []
    refused: list[str] = []
    unknown = 0
    for _, label, entry in bodies:
        shell = (entry or {}).get("shell") or {}
        if entry is None or not entry.get("analysed"):
            unknown += 1
        elif shell.get("status") == "shell":
            built.append(shell)
        else:
            refused.append(f"{label}: {(shell.get('reason') or {}).get('text') or 'no shell'}")
    table: dict[float, list[float]] = {}
    for shell in built:
        for row in shell.get("thickness_table") or []:
            got = table.setdefault(float(row["thickness"]), [0, 0.0])
            got[0] += int(row["faces"])
            got[1] += float(row["area"])
    numbers: dict[str, float] = {"bodies": float(len(bodies) + len(unresolved)), "shells": float(len(built))}
    if built:
        volume = sum(float(s["volume"]) for s in built)
        shell_volume = sum(float(s["shell_volume"]) for s in built)
        numbers.update(faces=float(sum(s["face_count"] for s in built)), free_edges=float(sum(s["free_edges"] for s in built)),
                       junction_edges=float(sum(s["junction_edges"] for s in built)), area=sum(float(s["area"]) for s in built),
                       volume=volume, shell_volume=shell_volume,
                       mass_delta_percent=100.0 * (shell_volume - volume) / volume if volume > 0 else 0.0)
    if not bodies:
        status, message = "not_found", "none of the bodies was found in this geometry"
    elif unknown == len(bodies):
        status, message = "skipped", "the walls of this geometry were not analysed"
    elif len(built) == len(bodies) and not unresolved:
        status, message = "applied", ""
    elif built:
        status, message = "partly_applied", "; ".join(refused)
    else:
        status, message = "failed", "; ".join(refused)
    if unresolved and bodies:
        message = "; ".join(x for x in (message, f"{len(unresolved)} bodies not found") if x)
    return MidsurfaceStep(id=step_id, name=name or "Shell on the mid-surface", enabled=enabled, scale=scale, bodies=[b for b, _, _ in bodies] + unresolved,
                          walls=[MidsurfaceWall(thickness=t, faces=int(n), area=a) for t, (n, a) in sorted(table.items())],
                          outcome=StepOutcome(status=status, message=message[:2000], engine="ocp" if built or refused else "", numbers=numbers,
                                              unresolved=unresolved))


class ConnectionFasteners(_Strict):
    """Fasteners idealised together (one row of the Connections panel, usually one size class). bolts: the bolt, screw
    or stud body of each fastener; its washers, nut and insert are found again with it by the fastener analysis of the
    import, so they are not listed. preload: the force in each bolt in newtons (None: the rule of the mesh job, 75 %
    of the proof load of class 8.8 at the bolt's size)."""
    id: str = Field(min_length=1)
    name: str = ""
    enabled: bool = True
    bolts: list[Signature] = Field(min_length=1)
    preload: float | None = Field(default=None, ge=0)

    @field_validator("bolts")
    @classmethod
    def _bolts(cls, v: list[Signature]) -> list[Signature]:
        if any(b.kind != "body" for b in v):
            raise ValueError("every entry must be the signature of a body")
        return v


class ConnectionInterface(_Strict):
    """How the interface between two bodies is written: tied, as contact (penalty, with the friction coefficient given
    or the step's), or not at all."""
    id: str = Field(min_length=1)
    name: str = ""
    enabled: bool = True
    body_a: Signature
    body_b: Signature
    type: Literal["tie", "contact", "none"] = "contact"
    friction: float | None = Field(default=None, ge=0)

    @field_validator("body_a", "body_b")
    @classmethod
    def _body(cls, v: Signature) -> Signature:
        if v.kind != "body":
            raise ValueError("must be the signature of a body")
        return v


class ConnectionsStep(_Step):
    """The connection manager of the mesh job (worker/connections.py, Wave D PR-D6). The geometry is not changed: the
    fastener bodies are left out of the mesh by name and each fastener becomes a pre-tensioned beam bolt between
    reference nodes coupled to its bearing faces; the interfaces are written as *TIE or *CONTACT PAIR. A replay on
    revised CAD finds each bolt body again by signature (a moved bolt by its size and place) and the fastener analysis
    of that import gives its bearing faces; a bolt that is no longer a recognised fastener is named with the reason
    and stays in the mesh as a solid. The outcome's numbers are those of the latest mesh made with the step: bolts,
    couplings, pretension_nodes, bodies_left_out, contact_pairs, ties, preload_total, removed_volume, not_idealised;
    before a mesh: fasteners (bolts asked for) and recognised (those the import's fastener report has a group for)."""
    kind: Literal["connections"] = "connections"
    fasteners: list[ConnectionFasteners] = []
    interfaces: list[ConnectionInterface] = []
    interface_default: Literal["as_imported", "tie", "contact"] = "as_imported"   # for the interfaces not listed
    friction: float = Field(default=0.0, ge=0)                                     # of contact with no coefficient of its own

    @field_validator("fasteners", "interfaces")
    @classmethod
    def _ids(cls, rows: list[Any]) -> list[Any]:
        seen: set[str] = set()
        for row in rows:
            if row.id in seen:
                raise ValueError(f"id '{row.id}' is used twice")
            seen.add(row.id)
        return rows


CONNECTION_NUMBERS = ("bolts", "couplings", "pretension_nodes", "bodies_left_out", "contact_pairs", "ties", "preload_total", "removed_volume",
                      "not_idealised")


def connections_step(scale: float, fasteners: list[ConnectionFasteners], interfaces: list[ConnectionInterface], interface_default: str,
                     friction: float, fastener_report: dict[str, Any] | None = None, mesh_report: dict[str, Any] | None = None,
                     unresolved: list[Signature] | None = None) -> ConnectionsStep:
    """The recipe step of a project's connection choices. fastener_report: `fasteners` of the topology report (which
    bolt bodies the import recognises); mesh_report: `connections` of the summary of the project's latest mesh made
    with connections, recorded as the outcome when given; unresolved: bodies the choices name that this geometry no
    longer has."""
    unresolved = list(unresolved or [])
    asked = [b for f in fasteners if f.enabled for b in f.bolts]
    known = {int(g["bolt"]) for g in (fastener_report or {}).get("groups") or []}
    recognised = sum(1 for b in asked if b.tag is not None and b.tag in known)
    if mesh_report:
        summary = mesh_report.get("summary") or {}
        numbers = {k: float(summary[k]) for k in CONNECTION_NUMBERS if isinstance(summary.get(k), (int, float))}
        reasons = [str(r.get("reason") or "") for r in mesh_report.get("not_idealised") or []] + [str(x) for x in mesh_report.get("not_applied") or []]
        status = "applied" if not reasons and not unresolved else "partly_applied" if numbers.get("bolts") or numbers.get("contact_pairs") or numbers.get("ties") else "failed"
        message = "; ".join(x for x in reasons if x)
        engine = "gmsh"
    else:
        numbers = {"fasteners": float(len(asked)), "recognised": float(recognised)}
        missing = len(asked) - recognised
        if asked and (fastener_report or {}).get("status") != "done":
            status, message = "skipped", "the fasteners of this geometry were not analysed"
        elif missing or unresolved:
            status = "partly_applied" if recognised or interfaces else "not_found" if asked else "partly_applied"
            message = f"{missing} of {len(asked)} bolts are not recognised fasteners in this geometry" if missing else ""
        else:
            status, message = "applied", ""
        engine = "ocp" if asked and fastener_report else ""
    if unresolved:
        message = "; ".join(x for x in (message, f"{len(unresolved)} bodies not found") if x)
    return ConnectionsStep(id="connections", name="Connections", scale=scale, fasteners=fasteners, interfaces=interfaces,
                           interface_default=interface_default, friction=friction,
                           outcome=StepOutcome(status=status, message=message[:2000], engine=engine, numbers=numbers, unresolved=unresolved))


Step = Annotated[Union[SplitStep, DefeatureStep, MergeFacesStep, CollapseEdgesStep, InstancingStep, PartitionStep,
                       HexMethodStep, RepairStep, WrapStep, MidsurfaceStep, ConnectionsStep],
                 Field(discriminator="kind")]


class PrepRecipe(_Strict):
    schema_name: Literal["mesh0.prep-recipe"] = Field(default=RECIPE_SCHEMA, alias="schema")
    version: Literal[1] = RECIPE_VERSION
    units: Literal["mm", "m"] = "mm"      # unit of every length and coordinate in the recipe
    steps: list[Step] = []

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("steps")
    @classmethod
    def _unique_ids(cls, steps: list[Any]) -> list[Any]:
        seen: set[str] = set()
        for s in steps:
            if s.id in seen:
                raise ValueError(f"step id '{s.id}' is used twice")
            seen.add(s.id)
        return steps


_ADAPTER = TypeAdapter(PrepRecipe)


def parse_recipe(data: Any) -> PrepRecipe:
    """Validate a recipe (a dict, or JSON text / bytes). Raises RecipeError naming what is wrong: another schema, a
    version this server does not read, an unknown step kind, an unknown or malformed field."""
    import json

    if isinstance(data, (str, bytes, bytearray)):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as e:
            raise RecipeError(f"The recipe is not valid JSON ({e.msg} at line {e.lineno}).") from None
    if not isinstance(data, dict):
        raise RecipeError("A Prep Recipe is a JSON object with \"schema\", \"version\" and \"steps\".")
    if data.get("schema") != RECIPE_SCHEMA:
        raise RecipeError(f"Not a Prep Recipe: \"schema\" is {data.get('schema')!r}, expected \"{RECIPE_SCHEMA}\".")
    version = data.get("version")
    if version != RECIPE_VERSION:
        newer = isinstance(version, int) and not isinstance(version, bool) and version > RECIPE_VERSION
        raise RecipeError(f"Prep Recipe version {version!r} cannot be read: this server reads version {RECIPE_VERSION}"
                          + (" (the recipe was written by a newer mesh0)." if newer else "."))
    steps = data.get("steps", [])
    if isinstance(steps, list):
        for i, s in enumerate(steps):
            kind = s.get("kind") if isinstance(s, dict) else None
            if kind not in STEP_KINDS:
                raise RecipeError(f"Step {i + 1} has the unknown kind {kind!r}. Version {RECIPE_VERSION} knows: "
                                  f"{', '.join(STEP_KINDS)}.")
    try:
        return _ADAPTER.validate_python(data)
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise RecipeError(f"Invalid Prep Recipe at {where}: {first['msg']}"
                          + (f" (and {e.error_count() - 1} more)" if e.error_count() > 1 else "") + ".") from None


def dump_recipe(recipe: PrepRecipe) -> dict[str, Any]:
    """The recipe as plain JSON data; parse_recipe(dump_recipe(r)) == r."""
    return recipe.model_dump(mode="json", by_alias=True)


def defeature_step(op: dict[str, Any], outcome: dict[str, Any] | None = None) -> DefeatureStep:
    """The Prep Recipe step of a saved defeature operation (MeshSettings.defeature_steps: its faces are {"fingerprint",
    "adjacency"}). outcome: the step's row in the delta report (GeometryTopology.defeature["steps"]), recorded as the
    step's outcome when given. The kernel replays the dumped step as it replays the operation (defeature.plan)."""
    faces = [Signature(kind="face", type=str(fp.get("type") or ""), size=float(fp.get("size") or 0.0), centroid=list(fp["centroid"]),
                       bbox=list(fp["bbox"]) if fp.get("bbox") else None, adjacency=str(f.get("adjacency") or ""), tag=f.get("tag") or None)
             for f in op.get("faces") or [] for fp in [f.get("fingerprint") or {}] if fp.get("centroid")]
    done = None
    if outcome and outcome.get("status") in ("applied", "partly_applied", "not_found", "failed", "skipped"):
        done = StepOutcome(status=outcome["status"], message=str(outcome.get("message") or ""), engine=str(outcome.get("engine") or ""),
                           numbers={k: float(v) for k, v in (outcome.get("numbers") or {}).items() if isinstance(v, (int, float))})
    return DefeatureStep(id=str(op["id"]), name=str(op.get("name") or ""), enabled=bool(op.get("enabled", True)), scale=float(op.get("scale") or 1.0),
                         feature=op.get("feature", "faces"), max_size=op.get("max_size") or None, faces=faces, engine=op.get("engine", "auto"),
                         max_volume_change_percent=float(op.get("max_volume_change_percent", 0.5)), outcome=done)


# status of the repair report (repair/report.py) -> status of the step's outcome
_REPAIR_OUTCOME = {"repaired": "applied", "improved": "partly_applied", "unchanged": "failed", "clean": "skipped",
                   "measured": "skipped", "off": "skipped", "no_tetrahedra": "skipped"}


def repair_outcome(report: dict[str, Any]) -> StepOutcome:
    """The outcome of a `repair` step from the repair report of a mesh job: applied when no element at or below the
    target is left, partly applied when fewer are, failed when no step was kept, skipped when there was nothing to
    repair. The numbers are the report's."""
    before, after = report.get("before") or {}, report.get("after") or {}
    kept = [o for o in report.get("operators") or [] if o.get("kept")]
    numbers: dict[str, float] = {"operators_kept": float(len(kept)), "largest_node_move": float(report.get("largest_node_move") or 0.0)}
    for key, block in (("before", before), ("after", after)):
        if block:
            numbers[f"failing_{key}"] = float(block["failing"])
            numbers[f"tetrahedra_{key}"] = float(block["tetrahedra"])
    v0, v1 = report.get("volume_before"), report.get("volume_after")
    if v0 is not None and v1 is not None:
        numbers.update(volume_before=float(v0), volume_after=float(v1))
        if v0:
            numbers["volume_delta_percent"] = 100.0 * (float(v1) - float(v0)) / float(v0)
    if report.get("curved_only") is not None:
        numbers["curved_only"] = float(report["curved_only"])
    absorbed = report.get("absorbed") or {}
    numbers["faces_absorbed"] = float(len(absorbed.get("faces") or []))
    return StepOutcome(status=_REPAIR_OUTCOME.get(report.get("status", ""), "skipped"), message=report.get("message") or "",
                       engine="mmg" if any(o.get("name") == "mmg" for o in kept) else "mesh0" if kept else "", numbers=numbers)


def recipe_json_schema() -> dict[str, Any]:
    """JSON Schema of version 1 (for the docs and for other tools that write recipes)."""
    return _ADAPTER.json_schema(by_alias=True)

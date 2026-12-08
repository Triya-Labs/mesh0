"""Crash containment for mesh jobs (Wave C, PR-C7).

gmsh's meshers and optimisers can end the process with a signal (SIGSEGV in HXT's boundary recovery on a surface mesh
that crosses itself, in the Netgen optimiser on a mesh it cannot make legal, in the parallel surface mesher). A signal
cannot be caught inside the process, so containment has two forms:

* **Relaunch** (the job manager, jobs.py): every stage that calls a mesher is announced with a fallback; a worker that
  dies inside it is launched again with that fallback. `ladder()` gives the fallback a stage announces, from the
  fallbacks the job has used already: never the same one twice, so the attempts are bounded.

      mesh_2d, mesh_3d   deterministic (one thread, Delaunay)
                         -> a large assembly: isolate (below)
                         -> any other model: other_surface_algorithm (mesh_2d) / no_optimisation (mesh_3d)
      inflation          without_layers
      high_order         straighten / straight (PR-P2, unchanged)

* **Fork** (`in_child`): the risky call runs in a fork of the worker, which holds the whole model already (copy on
  write, no second import). When the fork dies the worker is still there and takes the other path.
  - `high_order.guard_zero_volume` tries the repair pass for flat tetrahedra in a fork first, body by body.
  - `mesh_isolated` (the "isolate" fallback of a large assembly, whose bodies are meshed independently): the bodies
    are meshed in forks, 16 at a time; a batch whose fork dies is halved until the body that kills the mesher is alone.
    That body is reported unmeshed with its reason and the rest of the assembly is delivered. The meshes come back
    as plain arrays and enter the model as one MSH file (as instancing.copy_meshes writes its copies).

A fork is taken only while gmsh runs on one thread (the deterministic settings every fallback after the first one
uses): a fork of a process with a running OpenMP team can hang in its first parallel region.

This module imports gmsh only inside its functions.
"""
from __future__ import annotations

import ctypes
import os
import pickle
import signal
import tempfile
import time
import warnings
from typing import Any, Callable, Iterable

import numpy as np

DETERMINISTIC = "deterministic"
ISOLATE = "isolate"
OTHER_SURFACE = "other_surface_algorithm"
NO_OPTIMISATION = "no_optimisation"
WITHOUT_LAYERS = "without_layers"
WITHOUT_LOCAL_REMESH = "without_local_remesh"   # stage "repair_remesh": the repair loop's last operator (PR-C2)

BATCH = 16                 # bodies per fork in isolated meshing
CHILD_BUDGET_S = 900.0     # one fork of isolated meshing; MESH0_ISOLATE_BUDGET_S overrides
BUDGET_ENV = "MESH0_ISOLATE_BUDGET_S"
REPAIR_BUDGET_S = 120.0    # the repair pass for flat tetrahedra on one body, in its fork


def fallbacks(inp: dict[str, Any]) -> list[dict[str, Any]]:
    """The fallbacks this launch runs with, oldest first: input.json "stage_fallbacks" (PR-C7), or the single
    "stage_fallback" of an older job manager."""
    many = inp.get("stage_fallbacks")
    if many:
        return [dict(f) for f in many]
    one = inp.get("stage_fallback")
    return [dict(one)] if one else []


def used(fbs: Iterable[dict[str, Any]]) -> set[str]:
    return {str(f.get("fallback")) for f in fbs}


def ladder(stage: str, fbs: Iterable[dict[str, Any]], deterministic: bool, large_assembly: bool = False) -> str | None:
    """The fallback the mesh stage `stage` ("mesh_2d", "mesh_3d") announces now, or None when the ladder is used up.
    deterministic: this launch meshes on one thread with Delaunay already (asked for, forced, or a fallback)."""
    done = used(fbs)
    if not deterministic and DETERMINISTIC not in done:
        return DETERMINISTIC
    if large_assembly:
        return ISOLATE if ISOLATE not in done and can_fork() else None
    last = OTHER_SURFACE if stage == "mesh_2d" else NO_OPTIMISATION
    return last if last not in done else None


def can_fork() -> bool:
    return hasattr(os, "fork") and os.environ.get("MESH0_CRASH_GUARD_FORK", "1") != "0"


def _flush() -> None:
    """Empty Python's and C's output buffers: gmsh prints through C stdio, and what a buffer holds at the fork would be
    printed by both processes."""
    import sys

    try:
        sys.stdout.flush()
        sys.stderr.flush()
        ctypes.CDLL(None).fflush(None)
    except Exception:  # noqa: BLE001 - losing a log line is not worth failing for
        pass


def _die_with_parent(parent: int) -> None:
    """In a fork: be killed when the worker is (a cancelled job, the job's time limit), so no fork outlives its job.
    Linux only (prctl PR_SET_PDEATHSIG); elsewhere the fork ends with its own work."""
    try:
        ctypes.CDLL(None).prctl(1, int(signal.SIGKILL), 0, 0, 0)
        if os.getppid() != parent:   # the worker went away between the fork and the call
            os._exit(1)
    except Exception:  # noqa: BLE001
        pass


class Outcome:
    """How a fork ended: status "ok" (value = what fn returned), "error" (fn raised: error), "signal" (signal = its
    number), "timeout" (killed at its budget)."""

    def __init__(self, status: str, value: Any = None, error: str | None = None, sig: int | None = None, seconds: float = 0.0):
        self.status, self.value, self.error, self.signal, self.seconds = status, value, error, sig, seconds

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def why(self) -> str:
        """The reason in the words the user reads."""
        if self.status == "signal":
            return f"the meshing engine crashed on it (signal {self.signal})"
        if self.status == "timeout":
            return f"meshing it did not end within {self.seconds:.0f} s"
        return str(self.error or "meshing it failed")


def in_child(fn: Callable[[], Any], budget_s: float | None = None, scratch: str | None = None) -> Outcome:
    """Run fn() in a fork of this process and return how it ended. What fn returns travels back pickled (plain data
    and numpy arrays). The fork never returns into the caller's code: it leaves with os._exit."""
    t0 = time.monotonic()
    fd, path = tempfile.mkstemp(suffix=".pkl", prefix="mesh0_guard_", dir=scratch)
    os.close(fd)
    _flush()
    with warnings.catch_warnings():
        # Python warns that a fork of a process with threads can deadlock: the fork runs the mesher on one thread
        # (_one_thread) or optimisers that open no parallel region, and its time budget bounds it in any case
        warnings.simplefilter("ignore", DeprecationWarning)
        parent = os.getpid()
        pid = os.fork()
    if pid == 0:
        code = 1
        try:
            _die_with_parent(parent)
            try:
                answer = {"value": fn()}
                code = 0
            except BaseException as e:  # noqa: BLE001 - whatever stopped fn is the answer
                answer = {"error": f"{e}"[:500] or type(e).__name__}
                code = 3
            with open(path + ".tmp", "wb") as fh:
                pickle.dump(answer, fh, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(path + ".tmp", path)
            _flush()
        finally:
            os._exit(code)
    try:
        status = None
        end = None if budget_s is None else t0 + float(budget_s)
        while status is None:
            done, st = os.waitpid(pid, os.WNOHANG if end is not None else 0)
            if done:
                status = st
            elif time.monotonic() >= end:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                return Outcome("timeout", seconds=time.monotonic() - t0)
            else:
                time.sleep(0.01)
        seconds = time.monotonic() - t0
        if os.WIFSIGNALED(status):
            return Outcome("signal", sig=os.WTERMSIG(status), seconds=seconds)
        try:
            with open(path, "rb") as fh:
                answer = pickle.load(fh)
        except Exception:  # noqa: BLE001 - a fork that left without an answer
            return Outcome("error", error=f"the meshing engine stopped without a result (exit {os.WEXITSTATUS(status)})", seconds=seconds)
        if "error" in answer:
            return Outcome("error", error=answer["error"], seconds=seconds)
        return Outcome("ok", value=answer["value"], seconds=seconds)
    finally:
        for f in (path, path + ".tmp"):
            try:
                os.unlink(f)
            except OSError:
                pass


# ---------------------------------------------------------------------------------------------------------------
# isolated meshing of a large assembly
# ---------------------------------------------------------------------------------------------------------------
def components(bodies: Iterable[int]) -> list[list[int]]:
    """The bodies grouped by what they share: bodies with a common face, edge or vertex (share-topology groups) are
    meshed together or not at all; every other body is its own group. Ascending, by smallest body."""
    import gmsh

    bodies = sorted(int(b) for b in bodies)
    parent = {b: b for b in bodies}

    def find(b: int) -> int:
        while parent[b] != b:
            parent[b] = parent[parent[b]]
            b = parent[b]
        return b

    owner: dict[tuple[int, int], int] = {}
    for b in bodies:
        for d, t in gmsh.model.getBoundary([(3, b)], combined=False, oriented=False, recursive=True):
            first = owner.setdefault((int(d), abs(int(t))), b)
            if first != b:
                parent[find(b)] = find(first)
    groups: dict[int, list[int]] = {}
    for b in bodies:
        groups.setdefault(find(b), []).append(b)
    return sorted(groups.values(), key=lambda g: g[0])


def _entities(bodies: Iterable[int]) -> list[tuple[int, int]]:
    """Every entity of these bodies, vertices first."""
    import gmsh

    level = {(3, int(b)) for b in bodies}
    ents = set(level)
    while level:   # faces of the bodies, edges of the faces, vertices of the edges
        level = {(int(d), abs(int(t))) for d, t in gmsh.model.getBoundary(sorted(level), combined=False, oriented=False, recursive=False)}
        ents |= level
    return sorted(ents)


def _extract(bodies: list[int]) -> dict[str, Any]:
    """The mesh on the entities of these bodies as plain arrays (in the fork that made it)."""
    import gmsh

    nodes, elements = [], []
    for dim, tag in _entities(bodies):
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
    return {"bodies": list(bodies), "nodes": nodes, "elements": elements}


def _one_thread() -> None:
    """In a fork: the mesher on one thread. The threads of an earlier parallel mesh do not exist in a fork, and a
    parallel region that asks for them never returns; a region of one thread does not touch them."""
    import gmsh

    for key in ("General.NumThreads", "Mesh.MaxNumThreads1D", "Mesh.MaxNumThreads2D", "Mesh.MaxNumThreads3D"):
        gmsh.option.setNumber(key, 1)
    if int(gmsh.option.getNumber("Mesh.Algorithm3D")) == 10:   # HXT is the parallel mesher: Delaunay, as a deterministic job
        gmsh.option.setNumber("Mesh.Algorithm3D", 1)


def _mesh_batch(groups: list[list[int]], want_volume: bool, check_crossing: bool, edges_first: bool = False) -> dict[str, Any]:
    """In a fork: surface-mesh and volume-mesh these groups of bodies, alone in the model. A single body whose surface
    mesh crosses itself is not volume-meshed and comes back under "crossing" (as mesh_worker leaves it out).
    edges_first: the model holds meshes of other bodies. gmsh then meshes no curve in generate(2) (it reads the model
    as past that step), so the curves are meshed first; that step empties the faces and volumes of every other body,
    which the fork can afford."""
    import gmsh

    from . import intersect

    bodies = [b for g in groups for b in g]
    _one_thread()
    gmsh.model.setVisibility(gmsh.model.getEntities(), 0)
    gmsh.model.setVisibility([(3, b) for b in bodies], 1, recursive=True)
    gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
    if edges_first:
        gmsh.model.mesh.generate(1)
    gmsh.model.mesh.generate(2)
    crossing: dict[int, dict[str, Any]] = {}
    if want_volume:
        if check_crossing:
            alone = {g[0] for g in groups if len(g) == 1}
            crossing = {int(b): info for b, info in intersect.crossing_bodies().items() if int(b) in alone}
            if crossing:
                gmsh.model.setVisibility([(3, b) for b in crossing], 0, recursive=True)
        gmsh.model.mesh.generate(3)
        empty = [b for b in bodies if b not in crossing and len(gmsh.model.mesh.getElements(3, b)[0]) == 0]
        if empty:
            raise RuntimeError(f"volume{'s' if len(empty) > 1 else ''} {', '.join(map(str, empty))} produced no elements "
                               "(open shell or failed boundary recovery)")
    return {"mesh": _extract([b for b in bodies if b not in crossing]), "crossing": crossing}


def _clear(bodies: Iterable[int]) -> None:
    """Empty the mesh on every entity of these bodies, volumes first (gmsh keeps the mesh of an entity under a meshed
    entity of higher dimension)."""
    import gmsh

    ents = _entities(bodies)
    for dim in (3, 2, 1, 0):
        part = [e for e in ents if e[0] == dim]
        if part:
            gmsh.model.mesh.clear(part)


def _merge(meshes: list[dict[str, Any]], scratch: str | None = None, replace: list[int] | None = None) -> tuple[list[int], int, int]:
    """Write meshes that came back from forks into the model with one MSH 4.1 merge. replace None: the model holds no
    mesh yet (everything in it is emptied first); else the bodies whose present mesh these replace. Returns (the bodies
    written, nodes, elements)."""
    import gmsh

    from .instancing import _msh_block, merge_msh

    # one MSH file for everything that was meshed: node and element tags continue after the model's
    first_node = next_node = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    first_elem = next_elem = int(gmsh.model.mesh.getMaxElementTag()) + 1
    node_blocks: list[bytes] = []
    elem_blocks: list[bytes] = []
    meshed: list[int] = []
    for m in meshes:
        own = np.sort(np.concatenate([n[2] for n in m["nodes"]])) if m["nodes"] else np.zeros(0, dtype=np.int64)
        for dim, tag, nt, xyz, par in m["nodes"]:
            pos = np.hstack([xyz, par.reshape(len(nt), dim)]) if len(par) else xyz
            node_blocks.append(_msh_block((dim, tag, 1 if len(par) else 0), len(nt),
                                          np.searchsorted(own, nt).astype(np.uint64) + np.uint64(next_node), np.ascontiguousarray(pos)))
        for dim, tag, et, n, nd in m["elements"]:
            rank = np.searchsorted(own, nd)
            if not len(own) or not np.array_equal(own[np.clip(rank, 0, len(own) - 1)], nd):
                raise RuntimeError("Isolated meshing: elements use nodes that were not returned with their bodies.")
            rows = np.empty((n, len(nd) // n + 1), dtype=np.uint64)
            rows[:, 0] = np.arange(next_elem, next_elem + n, dtype=np.uint64)
            rows[:, 1:] = rank.astype(np.uint64).reshape(n, -1) + np.uint64(next_node)
            elem_blocks.append(_msh_block((dim, tag, et), n, rows))
            next_elem += n
        next_node += len(own)
        meshed += m["bodies"]
    nodes, elements = next_node - first_node, next_elem - first_elem
    if nodes:
        # the model gives every vertex its node as soon as anything is meshed or read: empty what will be written
        # (replace: only the entities of the bodies whose mesh this one replaces)
        if replace is None:
            gmsh.model.mesh.clear()
        else:
            _clear(replace)
        fd, path = tempfile.mkstemp(suffix=".msh", prefix="mesh0_isolated_", dir=scratch)
        os.close(fd)
        try:
            merge_msh(path, node_blocks, elem_blocks, nodes, elements, first_node, first_elem, "Isolated meshing")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    return meshed, int(nodes), int(elements)


def mesh_isolated(bodies: Iterable[int], want_volume: bool, log: Callable[..., None], scratch: str | None = None,
                  check_crossing: bool = True, batch: int = BATCH, budget_s: float | None = None,
                  progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
    """Mesh the bodies in forks of this process and write their meshes into the model (which must hold no mesh on
    them yet). Returns {"meshed": [bodies], "failed": {body: reason}, "crossing": {body: info}, "forks", "crashes",
    "seconds", "nodes", "elements"}. A group of bodies that share entities fails as one."""
    t0 = time.monotonic()
    if budget_s is None:
        budget_s = float(os.environ.get(BUDGET_ENV, CHILD_BUDGET_S))
    groups = components(bodies)
    total = len(groups)
    queue: list[list[list[int]]] = [groups[i:i + max(1, batch)] for i in range(0, len(groups), max(1, batch))]
    meshes: list[dict[str, Any]] = []
    failed: dict[int, str] = {}
    crossing: dict[int, dict[str, Any]] = {}
    forks = crashes = done = 0
    while queue:
        part = queue.pop(0)
        out = in_child(lambda part=part: _mesh_batch(part, want_volume, check_crossing), budget_s, scratch)
        forks += 1
        if out.ok:
            meshes.append(out.value["mesh"])
            crossing.update({int(b): v for b, v in out.value["crossing"].items()})
            done += len(part)
            if progress:
                progress(done, total)
            continue
        crashes += out.status != "error"
        names = ", ".join(str(b) for g in part for b in g)
        if len(part) > 1:
            log(f"Isolated meshing: a fork with {len(part)} bodies failed ({out.why()}); meshing its halves "
                f"(bodies {names[:120]}{' ...' if len(names) > 120 else ''})", "warning")
            half = len(part) // 2
            queue[:0] = [part[:half], part[half:]]
            continue
        log(f"Isolated meshing: bod{'y' if len(part[0]) == 1 else 'ies'} {names} left without a mesh: {out.why()}", "warning")
        for b in part[0]:
            failed[int(b)] = out.why()
        done += 1
        if progress:
            progress(done, total)
    meshed, nodes, elements = _merge(meshes, scratch)
    seconds = time.monotonic() - t0
    log(f"Isolated meshing: {len(meshed):,} bodies meshed in {forks:,} forks ({crashes} ended by a signal or their time "
        f"budget), {len(failed)} left without a mesh, {nodes:,} nodes, {elements:,} elements of all dimensions ({seconds:.1f} s)")
    return {"meshed": sorted(meshed), "failed": failed, "crossing": crossing, "forks": forks, "crashes": int(crashes),
            "seconds": seconds, "nodes": int(nodes), "elements": int(elements)}


def _remesh(body: int, verify: Callable[[int], str | None] | None) -> dict[str, Any]:
    """In a fork: the body's mesh thrown away and made again with nothing else in the mesher's view. verify(body)
    returns what is still wrong with the new mesh (it may improve it first), or None."""
    _clear([body])
    _mesh_batch([[body]], True, False, edges_first=True)
    problem = verify(body) if verify is not None else None
    if problem:
        raise RuntimeError(problem)
    return _extract([body])


def remesh_alone(bodies: Iterable[int], verify: Callable[[int], str | None] | None, log: Callable[..., None],
                 scratch: str | None = None, budget_s: float | None = None) -> dict[str, Any]:
    """The second try for bodies of a large assembly whose mesh from the job is not usable (flat tetrahedra the repair
    pass could not remove): each is meshed again on its own in a fork, surface and volume, and when the fork returns a
    mesh that passes verify it replaces the body's mesh in the model. A body that shares a face with another body is
    not tried (its faces are not its own). Returns {"meshed": [bodies], "failed": {body: reason}, "seconds"}."""
    import gmsh

    t0 = time.monotonic()
    if budget_s is None:
        budget_s = float(os.environ.get(BUDGET_ENV, CHILD_BUDGET_S))
    meshed: list[int] = []
    failed: dict[int, str] = {}
    for b in sorted(int(b) for b in bodies):
        faces = [abs(int(t)) for _, t in gmsh.model.getBoundary([(3, b)], combined=False, oriented=False, recursive=False)]
        if any(len(gmsh.model.getAdjacencies(2, f)[0]) > 1 for f in faces):
            failed[b] = "it shares a face with another body"
            continue
        out = in_child(lambda b=b: _remesh(b, verify), budget_s, scratch)
        if out.ok:
            _merge([out.value], scratch, replace=[b])
            meshed.append(b)
            log(f"Volume {b} meshed again on its own in a fork ({out.seconds:.1f} s): its new mesh replaces the first")
        else:
            failed[b] = out.why()
            log(f"Volume {b} meshed again on its own in a fork: {out.why()}", "warning")
    return {"meshed": meshed, "failed": failed, "seconds": time.monotonic() - t0}


def unmeshed_gate_row(count: int) -> dict[str, Any]:
    """The verdict row of a mesh that leaves bodies out because the meshing engine failed on them: any such body makes
    the verdict FAIL (quality.gate_summary: a fail-level row with a count)."""
    return {"id": "unmeshed_bodies", "label": "Body left without a mesh (the meshing engine failed on it)", "level": "fail",
            "count": int(count), "unit": "bodies"}

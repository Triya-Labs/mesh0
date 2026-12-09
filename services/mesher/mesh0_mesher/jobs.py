"""Job manager: one subprocess per gmsh job, JSON-lines IPC, live log + progress, cancellation."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import settings
from .models import Job, JobLogLine, utcnow
from .worker import part_cap
from .worker.diagnostics import diagnose

GMSH_LINE = re.compile(r"^(Info|Warning|Error|Debug)\s*:\s*(.*)$")
PCT = re.compile(r"\[\s*(\d+)%\]")

# gmsh phases -> (progress start, progress end); the worker's own events take over after meshing
PHASES = [
    ("Meshing 1D", 10, 14, "Meshing edges"),
    ("Meshing 2D", 14, 26, "Meshing surfaces"),
    ("Meshing 3D", 26, 56, "Meshing volume"),
    ("Optimizing mesh", 56, 62, "Optimizing"),
    ("Meshing order 2", 62, 68, "Adding mid-side nodes"),
    ("Subdividing", 60, 66, "Subdividing into hexahedra"),
    ("Optimizing high order", 66, 72, "Optimizing curved elements"),
]


def scrub_paths(text: str) -> str:
    """Never leak server-side paths into user-facing logs or errors: keep the basename only."""
    return re.sub(r"(?<![\w])/(?:[\w.\-]+/)+([\w.\-]+)", r"\1", text)



def exit_message(kind: str, rc: int) -> str:
    """What to tell the user when a worker died without reporting an error. A negative code is the signal that killed
    the process: the geometry kernel (OpenCASCADE / gmsh) crashed rather than rejecting the input (F-6)."""
    if rc < 0:
        if kind == "geometry":
            return (f"The geometry kernel crashed while reading the file (signal {-rc}). The file may be corrupt or use "
                    "a variant mesh0 cannot read; try exporting it again, preferably as STEP.")
        return f"The meshing engine crashed (signal {-rc}). Try other mesh settings, or simplify the geometry."
    return f"Worker exited with code {rc}"


# M3-N1: gmsh's Blossom quad recombination segfaults on some faces. A worker that reported Blossom recombination and
# then died on a signal is relaunched once with simple recombination (input.json "recombination_fallback").
BLOSSOM_RETRY_LOG = ("The meshing engine crashed during Blossom quad recombination (signal {sig}); retrying once with "
                     "simple quad recombination.")


def blossom_failed_message(rc: int) -> str:
    return (f"The meshing engine crashed during quad recombination (signal {-rc}), with the Blossom algorithm and again "
            "with simple recombination. Try triangles (surface triangle elements), a different fineness, or set the "
            "curvature angle back to automatic.")


# PR-P2: the worker announces risky stages ({"event": "stage", "stage", "fallback", "budget_s"}). A worker that dies on a
# signal inside such a stage, or overruns the stage's budget (killed here), is relaunched once with input.json
# "stage_fallback" = {"stage", "fallback", "reason"}: high_order -> straighten only (or straight mid-side nodes),
# mesh_2d / mesh_3d of a non-deterministic run -> deterministic. Blossom recombination keeps its own flag (M3-N1).
# PR-C7 (crash containment): a job may be relaunched more than once, each time with a fallback it has not used yet (the
# worker's ladder, worker/crash_guard.py): mesh_2d / mesh_3d -> deterministic -> isolate (a large assembly: every body
# meshed in a child process, the one that still crashes reported unmeshed by name) or other_surface_algorithm /
# no_optimisation (any other model); inflation -> without_layers. input.json "stage_fallbacks" lists every fallback of the
# launch, oldest first ("stage_fallback" stays the newest). At most MAX_RELAUNCHES relaunches: never a loop.
MAX_RELAUNCHES = 3
STAGE_LABELS = {"mesh_2d": "surface meshing", "mesh_3d": "volume meshing", "high_order": "quadratic element curving",
                "display_tessellation": "the display tessellation", "inflation": "the inflation layers",
                "repair_remesh": "the repair loop's re-mesh with a finer local size", "wrap": "the watertight wrap"}
FALLBACK_LABELS = {"straighten": "curved mid-side nodes and the invalid elements straightened (no optimiser)",
                   "straight": "straight mid-side nodes", "deterministic": "deterministic meshing (one thread, Delaunay)",
                   "single_thread": "surface meshing on one thread",
                   "isolate": "every body meshed on its own in a child process (a body that still fails is left out by name)",
                   "other_surface_algorithm": "another surface algorithm (MeshAdapt)",
                   "no_optimisation": "no optimisation of the volume mesh", "without_layers": "no inflation layers",
                   "without_local_remesh": "the repair loop without its re-mesh"}
STAGE_RETRY_LOG = "The meshing engine {what} during {stage}; retrying once with {fallback}."


def stage_retry_log(stage: str, fallback: str, rc: int, overrun: float | None) -> str:
    what = f"ran over its {overrun:g} s budget" if overrun else f"crashed (signal {-rc})"
    return STAGE_RETRY_LOG.format(what=what, stage=STAGE_LABELS.get(stage, stage), fallback=FALLBACK_LABELS.get(fallback, fallback))


def stage_failed_message(stage: str, rc: int, retries: int = 1) -> str:
    again = "the automatic retry" if retries <= 1 else f"{retries} automatic retries"
    return (f"The meshing engine crashed (signal {-rc}) during {STAGE_LABELS.get(stage, stage)}, and again after {again}. "
            "Try linear elements, another fineness, or simplify the geometry around the failing region.")


# Wave C PR-C4: a failed volume mesh may be offered the watertight wrap ("Wrap and mesh"). The offer is made here, on
# the failure diagnostics, and nowhere else: a wrap never runs unless a later job asks for it (global_settings.wrap).
WRAP_OFFER_CATEGORIES = ("intersection", "boundary_recovery", "empty_volume", "slivers", "volume")
WRAP_OFFER_TEXT = ("Wrap and mesh: mesh a watertight wrap of this geometry instead of the geometry itself. It closes "
                   "holes and overlaps, rounds sharp edges at about the element size, and reports how far the wrap is "
                   "from the source (volume delta, largest distance).")
NO_VOLUME_MARK = "has no volume to fill"   # worker/mesh_worker.no_volume_message


def wrap_offer(error: str | None, diagnostics: dict[str, Any], payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """The offer for a failed mesh job, or None: a solid mesh was asked, the job did not wrap already, and either the
    volume mesher failed (crossing or overlapping faces, boundary recovery, an open volume) or a mesh file has no
    closed surface. Not for a part over its cap, and not for failures of the surface or curve mesh. Not either when the
    job meshes thin bodies that can be shells (PR-D4, finding C8-6: a wrap of a thin wall keeps a fraction of its
    volume): shell_offer makes the offer then."""
    gs = ((payload or {}).get("settings") or {}).get("global_settings") or {}
    if (payload or {}).get("mode", "mesh") != "mesh" or gs.get("wrap") or gs.get("element_type", "tetrahedral") not in ("tetrahedral", "hexahedral"):
        return None
    if shell_candidates(payload):
        return None
    if error and NO_VOLUME_MARK in error:
        return {"offered": True, "reason": "open_surface", "text": WRAP_OFFER_TEXT}
    if diagnostics.get("category") in WRAP_OFFER_CATEGORIES:
        return {"offered": True, "reason": "volume_mesh_failed", "text": WRAP_OFFER_TEXT}
    return None


# PR-D4 (finding C8-6): a failed volume mesh of a model with thin bodies is offered shells for those bodies, not the
# wrap. The mesh payload names the bodies the import offers a mid-surface for (routers/meshes._payload, "shell_offered"
# from the wall report); the offer lists those that the job meshes as solids.
SHELL_OFFER_TEXT = ("Mesh the thin bodies as shells: {names} {are} thin-walled, and a shell on the mid-surface of the walls "
                    "needs no volume mesh there. The other bodies stay solids, tied to the shells where they touch. A wrap "
                    "is not offered: it cannot keep walls thinner than two elements.")


def shell_candidates(payload: dict[str, Any] | None) -> list[int]:
    """Bodies of the job that the import offers as shells and that the job meshes as solids."""
    p = payload or {}
    offered = [int(t) for t in p.get("shell_offered") or []]
    if not offered:
        return []
    st = p.get("settings") or {}
    chosen: dict[int, str] = {}
    for c in st.get("body_methods") or []:
        if c.get("enabled") is False:
            continue
        for e in c.get("bodies") or []:
            if int(e.get("dim", 3)) == 3:
                chosen[int(e["tag"])] = str(c.get("method"))
    meshed = {int(t) for t in st.get("bodies") or []}
    return [t for t in offered if chosen.get(t) != "shell" and (not meshed or t in meshed)]


def shell_offer(error: str | None, diagnostics: dict[str, Any], payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """The shell offer for a failed mesh job, or None: the failures the wrap is offered for, on a job that meshes
    bodies the import offers as shells as solids."""
    gs = ((payload or {}).get("settings") or {}).get("global_settings") or {}
    if (payload or {}).get("mode", "mesh") != "mesh" or gs.get("wrap") or gs.get("element_type", "tetrahedral") not in ("tetrahedral", "hexahedral"):
        return None
    bodies = shell_candidates(payload)
    if not bodies:
        return None
    if error and NO_VOLUME_MARK in error:
        reason = "open_surface"
    elif diagnostics.get("category") in WRAP_OFFER_CATEGORIES:
        reason = "volume_mesh_failed"
    else:
        return None
    names = (payload or {}).get("body_names") or {}
    shown = [names.get(str(t), f"Body {t}") for t in bodies]
    listed = ", ".join(f"'{n}'" for n in shown[:6]) + (f" and {len(shown) - 6} more" if len(shown) > 6 else "")
    return {"offered": True, "reason": reason, "bodies": bodies,
            "text": SHELL_OFFER_TEXT.format(names=listed, are="is" if len(bodies) == 1 else "are")}


# PR-D7: the bodies of the file overlap and came in unmerged (geometry_io.merge_refused_warning, which the worker
# logs when it loads such a geometry). A volume mesh that then fails on crossing faces fails for that reason, and the
# hint says so instead of the general one.
MERGE_REFUSED_MARK = "overlap in a way the conformal merge cannot resolve"
OVERLAP_HINT_CATEGORIES = ("intersection", "boundary_recovery")
OVERLAP_HINT = ("The bodies of this file overlap (see the first warning of the import), so their surfaces cross where "
                "they do. Remove the overlap in CAD, mesh the bodies one at a time, or use Wrap and mesh.")


# Wave D decision D5 (b): the job time limit. 30 minutes (settings.job_timeout_s) for a part and for every job that is
# not instanced; an instanced job (a large assembly meshed prototype by prototype) gets 4 s more per distinct body,
# at most 2 hours in all: krc_actuator, 313 distinct bodies, needs 17 to 24 minutes per attempt and the limit covers a
# relaunch (30 min + 313 x 4 s = 50.9 min). MESH0_JOB_TIMEOUT_S, when set, is the limit of every job as before.
JOB_LIMIT_PER_DISTINCT_BODY_S = 4
JOB_LIMIT_CAP_S = 7200


def job_time_limit(distinct_bodies: int | None = None) -> int:
    """Seconds a job may take: settings.job_timeout_s, plus JOB_LIMIT_PER_DISTINCT_BODY_S per distinct body of an
    instanced job up to JOB_LIMIT_CAP_S. A limit set through the environment (or on the settings object) is taken as
    it is."""
    base = int(settings.job_timeout_s)
    if "job_timeout_s" in settings.model_fields_set or not distinct_bodies or int(distinct_bodies) <= 0:
        return base
    return max(base, min(JOB_LIMIT_CAP_S, base + JOB_LIMIT_PER_DISTINCT_BODY_S * int(distinct_bodies)))


def distinct_bodies(topology: dict[str, Any] | None) -> int | None:
    """Distinct bodies (prototypes) of an instanced import from its topology report, None for any other geometry."""
    inst = (topology or {}).get("instancing") or {}
    return int(inst["prototypes"]) if inst.get("enabled") and inst.get("prototypes") else None


class JobManager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.versions: dict[str, int] = {}
        self.procs: dict[str, subprocess.Popen] = {}
        self.callbacks: dict[str, Callable[[Job], None]] = {}
        self.ready_callbacks: dict[str, Callable[[Job], None]] = {}  # geometry jobs: output usable before the job ends
        self.watchdogs: dict[str, threading.Timer] = {}
        self.stderr_readers: dict[str, threading.Thread] = {}
        self.timed_out: set[str] = set()
        self.cancelling: set[str] = set()
        self.log_base: dict[str, int] = {}  # lines dropped from the front of job.log
        self.launches: dict[str, tuple[str, Path, dict[str, Any]]] = {}  # module, job dir, payload (for a relaunch)
        self.blossom: set[str] = set()  # the running attempt recombines quads with Blossom (M3-N1)
        self.fallback: set[str] = set()  # the job was relaunched with simple recombination
        self.stage: dict[str, dict[str, Any]] = {}  # risky stage the running attempt is in (PR-P2 crash guard)
        self.stage_timers: dict[str, threading.Timer] = {}
        self.overrun: dict[str, float] = {}  # job killed for overrunning its stage budget (budget in s)
        self.relaunched: dict[str, list[dict[str, Any]]] = {}  # job -> the fallbacks of its crash-guard relaunches
        self.limits: dict[str, int] = {}  # job -> its time limit in s (job_time_limit; decision D5 b of Wave D)
        self.lock = threading.RLock()

    # ---- public ------------------------------------------------------------------------------
    def create(self, job: Job) -> Job:
        with self.lock:
            self.jobs[job.id] = job
            self.versions[job.id] = 0
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def running(self, project_id: str, kind: str | None = None) -> list[Job]:
        return [j for j in self.jobs.values() if j.project_id == project_id and j.status in ("queued", "running") and (kind is None or j.kind == kind)]

    def list(self, project_id: str | None = None) -> list[Job]:
        jobs = list(self.jobs.values())
        if project_id:
            jobs = [j for j in jobs if j.project_id == project_id]
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs

    def start(self, job: Job, module: str, job_dir: Path, payload: dict[str, Any], on_done: Callable[[Job], None] | None = None,
              on_ready: Callable[[Job], None] | None = None, time_limit_s: int | None = None) -> Job:
        """time_limit_s: the job's time limit (job_time_limit); default settings.job_timeout_s.

        on_ready (Wave A PR-A2): called once, from the pump thread, when the worker sends a "ready" event: its output
        can be used although the job goes on (a large assembly's geometry is ready, the interface checks follow). It
        gets a copy of the job whose result is the event's payload; afterwards job.result carries that payload with
        "geometry_ready": true until the final result replaces it."""
        job_dir.mkdir(parents=True, exist_ok=True)
        limit = int(time_limit_s or settings.job_timeout_s)
        with self.lock:
            self.limits[job.id] = limit
        proc = self._spawn(job, module, job_dir, payload)
        self._evict()
        with self.lock:
            self.launches[job.id] = (module, job_dir, payload)
            if on_done:
                self.callbacks[job.id] = on_done
            if on_ready:
                self.ready_callbacks[job.id] = on_ready
            job.status = "running"
            job.started_at = utcnow()
            job.phase = "starting"
            job.message = "Starting worker"
            self._bump(job)
        threading.Thread(target=self._pump, args=(job, proc, job_dir), daemon=True).start()
        # watchdog: a worker that stops talking (e.g. stuck in a native call) is killed at the time limit; the limit
        # covers the whole job, a relaunch included
        watchdog = threading.Timer(limit, self._timeout, args=(job,))
        watchdog.daemon = True
        watchdog.start()
        self.watchdogs[job.id] = watchdog
        return job

    def _spawn(self, job: Job, module: str, job_dir: Path, payload: dict[str, Any]) -> subprocess.Popen:
        """Write input.json and launch one worker attempt with its stderr reader."""
        (job_dir / "input.json").write_text(json.dumps(payload, default=str))
        env = dict(os.environ)
        env["OMP_NUM_THREADS"] = str(job.cpu_cores)
        env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-m", module, str(job_dir)],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1, env=env, start_new_session=True,
        )
        with self.lock:
            self.procs[job.id] = proc
            reader = threading.Thread(target=self._drain_stderr, args=(job, proc, job_dir), daemon=True)
            self.stderr_readers[job.id] = reader
        reader.start()
        return proc

    def _blossom_relaunch(self, job: Job, rc: int) -> subprocess.Popen | None:
        """M3-N1: relaunch a job whose worker died on a signal during Blossom quad recombination, once, with simple
        recombination. Called with the lock held; returns the new process or None when the job is not retried."""
        if rc >= 0 or job.id not in self.blossom or job.id in self.fallback or job.id in self.cancelling or job.status == "cancelled":
            return None
        launch = self.launches.get(job.id)
        if not launch:
            return None
        module, job_dir, payload = launch
        self.blossom.discard(job.id)
        self.fallback.add(job.id)
        self._log(job, BLOSSOM_RETRY_LOG.format(sig=-rc), "warning")
        job.error = None
        job.result = None
        job.phase = "retrying"
        job.message = "Retrying with simple quad recombination"
        self._bump(job)
        return self._spawn(job, module, job_dir, {**payload, "recombination_fallback": True})

    def _stage_relaunch(self, job: Job, rc: int) -> subprocess.Popen | None:
        """PR-P2: relaunch a worker that died on a signal (or was killed for overrunning its stage budget) inside an
        announced stage with a fallback. PR-C7: again for a later crash, as long as the stage announces a fallback the
        job has not used yet, at most MAX_RELAUNCHES times. Called with the lock held; returns the new process or None."""
        st = self.stage.get(job.id)
        done = self.relaunched.get(job.id, [])
        if (rc >= 0 or not st or not st.get("fallback") or len(done) >= MAX_RELAUNCHES
                or any(d["fallback"] == st["fallback"] for d in done) or job.id in self.fallback
                or job.id in self.cancelling or job.status == "cancelled"):
            return None
        launch = self.launches.get(job.id)
        if not launch:
            return None
        module, job_dir, payload = launch
        overrun = self.overrun.pop(job.id, None)
        self._clear_stage(job.id)
        reason = "overrun" if overrun else f"signal {-rc}"
        done = done + [{"stage": st["stage"], "fallback": st["fallback"], "reason": reason}]
        self.relaunched[job.id] = done
        self._log(job, stage_retry_log(st["stage"], st["fallback"], rc, overrun), "warning")
        job.error = None
        job.result = None
        job.phase = "retrying"
        job.message = f"Retrying with {FALLBACK_LABELS.get(st['fallback'], st['fallback'])}"
        self._bump(job)
        return self._spawn(job, module, job_dir, {**payload, "stage_fallback": done[-1], "stage_fallbacks": done})

    def _clear_stage(self, job_id: str) -> None:
        self.stage.pop(job_id, None)
        t = self.stage_timers.pop(job_id, None)
        if t:
            t.cancel()

    def _stage_overrun(self, job: Job, token: object, budget: float) -> None:
        """Kill the worker when it is still in the same announced stage after its budget (a native call that never
        returns, e.g. gmsh's high-order optimiser); the pump then relaunches it with the stage fallback."""
        with self.lock:
            st = self.stage.get(job.id)
            if not st or st.get("token") is not token:
                return
            proc = self.procs.get(job.id)
            if proc is None or proc.poll() is not None:
                return
            self.overrun[job.id] = budget
            self._log(job, f"{STAGE_LABELS.get(st['stage'], st['stage']).capitalize()} exceeded its {budget:g} s budget; stopping the worker", "warning")
        try:
            os.killpg(proc.pid, 9)
        except Exception:
            proc.kill()

    def _timeout(self, job: Job) -> None:
        proc = self.procs.get(job.id)
        if proc is not None and proc.poll() is None:
            with self.lock:
                self.timed_out.add(job.id)
            try:
                os.killpg(proc.pid, 9)
            except Exception:
                proc.kill()

    def cancel(self, job_id: str) -> Job | None:
        job = self.jobs.get(job_id)
        proc = self.procs.get(job_id)
        if not job:
            return None
        with self.lock:
            # record the intent first so the pump thread finalises the job as cancelled, not failed
            if job.status in ("queued", "running"):
                self.cancelling.add(job.id)
                job.status = "cancelled"
                job.finished_at = utcnow()
                job.message = "Cancelled"
                self._log(job, "Job cancelled", "warning")
                self._bump(job)
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        return job

    def forget(self, project_id: str) -> None:
        """Cancel and drop every job of a project (project deleted)."""
        for j in list(self.jobs.values()):
            if j.project_id == project_id:
                self.cancel(j.id)
                with self.lock:
                    self.jobs.pop(j.id, None)
                    self.versions.pop(j.id, None)
                    self.log_base.pop(j.id, None)

    def shutdown(self) -> None:
        for job_id, proc in list(self.procs.items()):
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, 15)
                except Exception:
                    proc.kill()
            j = self.jobs.get(job_id)
            if j and j.status in ("queued", "running"):
                j.status = "failed"
                j.error = "Service shut down while the job was running"

    def _evict(self, keep: int = 300) -> None:
        """Keep memory bounded: drop the oldest finished jobs beyond `keep` (their job.json stays on disk)."""
        with self.lock:
            done = [j for j in self.jobs.values() if j.status in ("succeeded", "failed", "cancelled")]
            done.sort(key=lambda j: j.created_at)
            for j in done[: max(0, len(done) - keep)]:
                self.jobs.pop(j.id, None)
                self.versions.pop(j.id, None)
                self.log_base.pop(j.id, None)

    def log_offset(self, job_id: str) -> int:
        return self.log_base.get(job_id, 0)

    def log_since(self, job: Job, since: int) -> tuple[list[JobLogLine], int]:
        """Lines appended after absolute index `since`, plus the absolute total."""
        base = self.log_base.get(job.id, 0)
        return job.log[max(0, since - base):], base + len(job.log)

    def version(self, job_id: str) -> int:
        return self.versions.get(job_id, 0)

    # ---- internals ---------------------------------------------------------------------------
    def _bump(self, job: Job) -> None:
        self.versions[job.id] = self.versions.get(job.id, 0) + 1

    def _log(self, job: Job, text: str, level: str = "info") -> None:
        job.log.append(JobLogLine(t=time.time(), level=level, text=scrub_paths(text)))
        if len(job.log) > 4000:
            drop = len(job.log) - 4000
            del job.log[:drop]
            self.log_base[job.id] = self.log_base.get(job.id, 0) + drop

    def _drain_stderr(self, job: Job, proc: subprocess.Popen, job_dir: Path) -> None:
        tail: list[str] = []
        assert proc.stderr is not None
        for line in proc.stderr:
            # gmsh writes its warnings and errors to stderr: they belong in the job log (and the diagnostics)
            if GMSH_LINE.match(line.rstrip()):
                with self.lock:
                    self._handle_gmsh_line(job, line.rstrip())
                    self._bump(job)
            tail.append(line.rstrip())
            if len(tail) > 60:
                tail.pop(0)
        (job_dir / "stderr.txt").write_text("\n".join(tail))
        job.result = job.result or {}
        if tail and job.status == "failed" and not job.error:
            job.error = "\n".join(tail[-5:])

    def _pump(self, job: Job, proc: subprocess.Popen, job_dir: Path) -> None:
        start = time.time()
        timed_out = False
        limit = self.limits.get(job.id, settings.job_timeout_s)
        while True:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.rstrip("\n")
                if not line:
                    continue
                ready = None
                with self.lock:
                    if line.startswith("{"):
                        try:
                            ev = json.loads(line)
                        except json.JSONDecodeError:
                            self._log(job, line)
                            self._bump(job)
                            continue
                        self._handle_event(job, ev)
                        if ev.get("event") == "ready":
                            ready = ev
                    else:
                        self._handle_gmsh_line(job, line)
                    self._bump(job)
                if ready is not None:
                    self._ready(job, ready)
                if time.time() - start > limit and proc.poll() is None:
                    timed_out = True
                    proc.kill()
            rc = proc.wait()
            reader = self.stderr_readers.pop(job.id, None)
            if reader:
                reader.join(timeout=5)  # the last gmsh errors arrive on stderr
            with self.lock:
                retry = None
                if not (timed_out or job.id in self.timed_out):
                    retry = self._blossom_relaunch(job, rc) or self._stage_relaunch(job, rc)
            if retry is None:
                break
            proc = retry
        with self.lock:
            fell_back = job.id in self.fallback
            self.blossom.discard(job.id)
            self.fallback.discard(job.id)
            relaunches = self.relaunched.pop(job.id, None) or []
            failed_stage = relaunches[-1]["stage"] if relaunches else None
            self.overrun.pop(job.id, None)
            self._clear_stage(job.id)
            launch = self.launches.pop(job.id, None)
            self.limits.pop(job.id, None)
            wd = self.watchdogs.pop(job.id, None)
            if wd:
                wd.cancel()
            timed_out = timed_out or job.id in self.timed_out
            self.timed_out.discard(job.id)
            cancelled = job.id in self.cancelling or job.status == "cancelled"
            self.cancelling.discard(job.id)
            job.finished_at = utcnow()
            job.wall_seconds = round(time.time() - start, 3)
            if cancelled:
                job.status = "cancelled"
                job.message = "Cancelled"
            elif timed_out:
                job.status = "failed"
                job.error = f"Job exceeded the {limit}s time limit"
                job.message = "Timed out"
            elif rc != 0 or job.error:
                job.status = "failed"
                if not job.error and rc < 0 and fell_back:
                    job.error = blossom_failed_message(rc)
                elif not job.error and rc < 0 and failed_stage:
                    job.error = stage_failed_message(failed_stage, rc, len(relaunches))
                job.error = job.error or exit_message(job.kind, rc)
                job.message = "Failed"
                self._log(job, job.error, "error")
                if job.kind == "mesh":
                    # a failed mesh: say which entities failed and what to try, from gmsh's log
                    diag = part_cap.diagnostics(job.error) if part_cap.is_cap_error(job.error) else \
                        diagnose(job.error, [(l.level, l.text) for l in job.log])
                    offer = wrap_offer(job.error, diag, launch[2] if launch else None)
                    if offer:
                        diag = {**diag, "wrap": offer}
                    shells = shell_offer(job.error, diag, launch[2] if launch else None)
                    if shells:
                        diag = {**diag, "shell": shells}
                    if diag.get("category") in OVERLAP_HINT_CATEGORIES and any(MERGE_REFUSED_MARK in l.text for l in job.log):
                        diag = {**diag, "hint": OVERLAP_HINT, "overlapping_bodies": True}
                    job.result = {**(job.result or {}), "diagnostics": diag}
            else:
                job.status = "succeeded"
                job.progress = 100.0
                job.phase = "done"
            cb = self.callbacks.pop(job.id, None)
            self.ready_callbacks.pop(job.id, None)
            self.procs.pop(job.id, None)
            final = job.status
            if cb and final == "succeeded":
                # pollers must not see "succeeded" before the callback has published the job's output (topology,
                # mesh record), or they read the previous state
                job.status = "running"
                job.phase = "finalizing"
            else:
                self._bump(job)
        if cb:
            error = None
            view = job.model_copy(update={"status": final, "phase": "done" if final == "succeeded" else job.phase})
            try:
                cb(view)  # callbacks may rewrite result / credits on the job they get
            except Exception as e:  # pragma: no cover
                error = e
            with self.lock:
                for name in ("result", "error", "message", "estimate_credits", "cost_credits"):
                    setattr(job, name, getattr(view, name))
                if error is not None:
                    job.status = "failed"
                    job.error = f"Post-processing failed: {error}"
                    self._log(job, job.error, "error")
                else:
                    job.status = final
                    if final == "succeeded":
                        job.phase = "done"
                self._bump(job)
        try:
            (job_dir / "job.json").write_text(job.model_dump_json())
        except Exception:
            pass

    def _ready(self, job: Job, ev: dict[str, Any]) -> None:
        """The worker's output is usable before the job ends: run the job's on_ready callback (outside the lock: it
        publishes files and writes the project), then show it on the job."""
        with self.lock:
            cb = self.ready_callbacks.pop(job.id, None)
            if job.id in self.cancelling or job.status == "cancelled":
                return
        payload = {k: v for k, v in ev.items() if k not in ("event", "t")}
        if cb:
            try:
                cb(job.model_copy(update={"result": payload}))
            except Exception as e:  # the job goes on; its on_done callback publishes the final output
                with self.lock:
                    self._log(job, f"Publishing the geometry early failed: {e}", "warning")
                    self._bump(job)
                return
        with self.lock:
            job.result = {**payload, "geometry_ready": True}
            self._bump(job)

    def _handle_event(self, job: Job, ev: dict[str, Any]) -> None:
        kind = ev.get("event")
        if kind == "progress":
            job.progress = max(job.progress, float(ev.get("progress", job.progress)))
            job.phase = ev.get("phase", job.phase)
            job.message = ev.get("message", job.message)
            if job.message:
                self._log(job, job.message)
        elif kind == "log":
            self._log(job, str(ev.get("text", "")), ev.get("level", "info"))
        elif kind == "recombination":
            if ev.get("algorithm") == "blossom":
                self.blossom.add(job.id)
        elif kind == "stage":
            self._clear_stage(job.id)
            if ev.get("stage"):
                token = object()
                self.stage[job.id] = {"stage": ev["stage"], "fallback": ev.get("fallback"), "token": token}
                budget = ev.get("budget_s")
                if budget and ev.get("fallback"):
                    t = threading.Timer(float(budget), self._stage_overrun, args=(job, token, float(budget)))
                    t.daemon = True
                    t.start()
                    self.stage_timers[job.id] = t
        elif kind == "result":
            job.result = {k: v for k, v in ev.items() if k not in ("event", "t")}
        elif kind == "error":
            job.error = scrub_paths(str(ev.get("error")))
            tb = ev.get("traceback")
            if tb:
                for l in str(tb).splitlines()[-12:]:
                    self._log(job, l, "debug")
            self._log(job, job.error, "error")

    def _handle_gmsh_line(self, job: Job, line: str) -> None:
        m = GMSH_LINE.match(line)
        if not m:
            self._log(job, line, "debug")
            return
        level = {"Info": "info", "Warning": "warning", "Error": "error", "Debug": "debug"}[m.group(1)]
        text = scrub_paths(m.group(2))
        self._log(job, text, level)
        for key, lo, hi, label in PHASES:
            if text.startswith(key) and job.progress < hi:
                pm = PCT.search(text)
                frac = int(pm.group(1)) / 100.0 if pm else 0.0
                job.progress = max(job.progress, lo + (hi - lo) * frac)
                job.phase = key.lower().replace(" ", "_")
                job.message = label
                break
        else:
            pm = PCT.search(text)
            if pm and job.phase in {p[0].lower().replace(" ", "_") for p in PHASES}:
                for key, lo, hi, _ in PHASES:
                    if key.lower().replace(" ", "_") == job.phase:
                        job.progress = max(job.progress, lo + (hi - lo) * int(pm.group(1)) / 100.0)
                        break
        if text.startswith("Done meshing 3D"):
            job.progress = max(job.progress, 56)
        if text.startswith("Done meshing order 2"):
            job.progress = max(job.progress, 68)


manager = JobManager()

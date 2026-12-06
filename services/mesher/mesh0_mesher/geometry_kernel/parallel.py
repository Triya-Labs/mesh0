"""Run kernel work in forked child processes. No OCP import here.

OCP holds Python's global lock during every OpenCASCADE call, so threads do not help; a forked child shares the
shapes the parent has read (copy on write) and sends plain results back through a pipe. Rules:

* Fork before the process has run any multi-threaded OpenCASCADE operation (BRepMesh in parallel): a thread pool does
  not survive a fork. The instanced import forks first and tessellates afterwards, or in a child.
* A child never writes to stdout (the worker's JSON-lines channel) and leaves with os._exit.
* Whatever goes wrong in a child (crash, no fork on this platform), the parent computes that part itself: the result
  is the same, only slower.
"""
from __future__ import annotations

import os
import pickle
from typing import Any, Callable


def can_fork() -> bool:
    return hasattr(os, "fork") and os.environ.get("MESH0_KERNEL_FORK", "1") != "0"


class Background:
    """fn() running in a forked child; result() waits for it (and runs fn here when the child failed)."""

    def __init__(self, fn: Callable[[], Any]):
        self.fn = fn
        self.pid = 0
        self.fd = -1
        self.forked = False
        self.child_failed = False   # the child crashed or sent nothing: result() computed fn here
        if not can_fork():
            return
        try:
            r, w = os.pipe()
            pid = os.fork()
        except OSError:
            return
        if pid == 0:
            code = 1
            try:
                os.close(r)
                data = pickle.dumps(fn(), protocol=pickle.HIGHEST_PROTOCOL)
                with os.fdopen(w, "wb") as fh:
                    fh.write(data)
                code = 0
            except BaseException:
                pass
            finally:
                os._exit(code)
        os.close(w)
        self.pid, self.fd, self.forked = pid, r, True

    def result(self) -> Any:
        if self.forked:
            with os.fdopen(self.fd, "rb") as fh:
                data = fh.read()
            _, status = os.waitpid(self.pid, 0)
            self.forked = False
            if status == 0 and data:
                try:
                    return pickle.loads(data)
                except Exception:
                    pass
            self.child_failed = True
        return self.fn()


def fork_map(fn: Callable[[int], Any], n: int, workers: int, min_items: int = 64) -> list[Any]:
    """[fn(0), ..., fn(n - 1)], computed in up to `workers` forked children (interleaved indices, so heavy items
    spread). Serial for few items, one worker, or when fork is not available."""
    workers = max(1, min(int(workers), n))
    if workers <= 1 or n < min_items or not can_fork():
        return [fn(i) for i in range(n)]
    jobs = [Background(lambda chunk=range(k, n, workers): [fn(i) for i in chunk]) for k in range(workers)]
    out: list[Any] = [None] * n
    for k, job in enumerate(jobs):
        for i, value in zip(range(k, n, workers), job.result()):
            out[i] = value
    return out

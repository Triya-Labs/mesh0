"""The repair report: what every mesh job says about the repair stage in its summary (`summary["repair"]`), in the
web app's types as RepairReport. One format for every status, so nothing a repair does is silent: counts before and
after, the operators that ran, the largest node move and the volume before and after.

status:
  "off"            the job ran with repair "off": nothing was measured
  "no_tetrahedra"  the stage saw no tetrahedra (a surface mesh, swept or legacy hexahedra)
  "clean"          no element at or below the contract's target: nothing to do, the mesh is untouched
  "measured"       elements at or below the target were counted by cause; no operator ran (API 1 has none)
Later versions add the statuses of a repair that ran; `operators` then holds one row per operator tried, in order,
each built with `operator_row`.
"""
from __future__ import annotations

from typing import Any

from . import REPAIR_API
from .patch import CAUSES
from .spec import RepairSpec

STATUSES = ("off", "no_tetrahedra", "clean", "measured")
_COUNT_KEYS = ("tetrahedra", "failing", "min_sicn", "by_cause")
_OPERATOR_KEYS = ("name", "cause", "elements_touched", "failing_before", "failing_after", "largest_node_move",
                  "volume_before", "volume_after", "kept", "seconds", "note")


def counts(tetrahedra: int, failing: int, min_sicn: float | None, by_cause: dict[str, int] | None = None) -> dict[str, Any]:
    """The `before` / `after` block: elements, how many are at or below the contract's target, the worst, by cause."""
    cause = {c: 0 for c in CAUSES}
    cause.update(by_cause or {})
    return {"tetrahedra": int(tetrahedra), "failing": int(failing),
            "min_sicn": None if min_sicn is None else float(min_sicn), "by_cause": {k: int(v) for k, v in cause.items()}}


def operator_row(name: str, cause: str, elements_touched: int, failing_before: int, failing_after: int,
                 largest_node_move: float, volume_before: float, volume_after: float, kept: bool, seconds: float,
                 note: str = "") -> dict[str, Any]:
    """One operator tried by the loop (kept or not): what it touched and what it cost."""
    return {"name": name, "cause": cause, "elements_touched": int(elements_touched), "failing_before": int(failing_before),
            "failing_after": int(failing_after), "largest_node_move": float(largest_node_move),
            "volume_before": float(volume_before), "volume_after": float(volume_after), "kept": bool(kept),
            "seconds": float(seconds), "note": note}


def build(mode: str, spec: RepairSpec, status: str, before: dict[str, Any] | None = None, after: dict[str, Any] | None = None,
          operators: list[dict[str, Any]] | None = None, volume_before: float | None = None, volume_after: float | None = None,
          largest_node_move: float = 0.0, patches: dict[str, int] | None = None, bodies: list[dict[str, Any]] | None = None,
          seconds: float = 0.0, message: str = "") -> dict[str, Any]:
    report = {
        "api": REPAIR_API, "mode": mode, "status": status, "contract": spec.model_dump(mode="json"),
        "changed": False,                     # True once an operator's result was kept
        "before": before, "after": after if after is not None else before,
        "operators": list(operators or []),
        "largest_node_move": float(largest_node_move),
        "volume_before": volume_before, "volume_after": volume_after if volume_after is not None else volume_before,
        # elements of the finished mesh that fail only once their edges are curved (None for a linear mesh)
        "curved_only": None,
        "patches": patches, "bodies": list(bodies or []),
        "seconds": round(float(seconds), 3), "message": message,
    }
    report["changed"] = any(o.get("kept") for o in report["operators"])
    return validate(report)


def validate(report: dict[str, Any]) -> dict[str, Any]:
    """Raise ValueError when the report is not in the format above; returns the report."""
    need = ("api", "mode", "status", "contract", "changed", "before", "after", "operators", "largest_node_move",
            "volume_before", "volume_after", "curved_only", "patches", "bodies", "seconds", "message")
    missing = [k for k in need if k not in report]
    if missing:
        raise ValueError(f"repair report without {', '.join(missing)}")
    if report["api"] != REPAIR_API or report["mode"] not in ("auto", "off") or report["status"] not in STATUSES:
        raise ValueError(f"repair report with api {report['api']!r}, mode {report['mode']!r}, status {report['status']!r}")
    RepairSpec.model_validate(report["contract"])
    for key in ("before", "after"):
        block = report[key]
        if block is None:
            if report["status"] in ("clean", "measured"):
                raise ValueError(f"repair report with status {report['status']} needs '{key}'")
            continue
        if any(k not in block for k in _COUNT_KEYS) or set(block["by_cause"]) != set(CAUSES):
            raise ValueError(f"repair report: '{key}' needs {', '.join(_COUNT_KEYS)} with every cause")
        if sum(block["by_cause"].values()) != block["failing"]:
            raise ValueError(f"repair report: the causes of '{key}' do not add up to its failing elements")
    for row in report["operators"]:
        if any(k not in row for k in _OPERATOR_KEYS):
            raise ValueError("repair report: an operator row is incomplete")
    if not report["operators"] and (report["changed"] or report["largest_node_move"] != 0
                                    or report["after"] != report["before"] or report["volume_after"] != report["volume_before"]):
        raise ValueError("repair report: a change without an operator")
    return report

"""The repair report: what every mesh job says about the repair stage in its summary (`summary["repair"]`), in the
web app's types as RepairReport. One format for every status, so nothing a repair does is silent: counts before and
after, the operators that ran, the largest node move and the volume before and after.

status:
  "off"            the job ran with repair "off": nothing was measured
  "no_tetrahedra"  the stage saw no tetrahedra (a surface mesh, swept or legacy hexahedra)
  "clean"          no element at or below the contract's target: nothing to do, the mesh is untouched
  "measured"       elements at or below the target were counted by cause; no operator could run (a mesh with
                   inflation layers is quadratic at this stage: the loop works on linear tetrahedra)
  "repaired"       operators ran and no element at or below the target is left
  "improved"       operators ran and fewer elements at or below the target are left (`after` says which)
  "unchanged"      operators were tried and nothing was kept: the mesh is the mesh of repair "off"
`operators` holds one row per operator tried, in order, each built with `operator_row` (plus "steps": how many
single steps of it were kept). `absorbed` names the CAD faces and curves that lost every element to the repair, with
the named selections that pointed at them; `regions` says where elements were rewritten (centre and radius), for the
viewer; `left` says why the remaining targets were refused.
"""
from __future__ import annotations

from typing import Any

from . import REPAIR_API
from .patch import CAUSES
from .spec import RepairSpec

STATUSES = ("off", "no_tetrahedra", "clean", "measured", "repaired", "improved", "unchanged")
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
          seconds: float = 0.0, message: str = "", absorbed: dict[str, Any] | None = None,
          regions: list[dict[str, Any]] | None = None, left: dict[str, int] | None = None) -> dict[str, Any]:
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
        "absorbed": absorbed or {"faces": [], "curves": [], "selections": []},
        "regions": list(regions or []), "left": dict(left or {}),
        "seconds": round(float(seconds), 3), "message": message,
    }
    report["changed"] = any(o.get("kept") for o in report["operators"])
    return validate(report)


def validate(report: dict[str, Any]) -> dict[str, Any]:
    """Raise ValueError when the report is not in the format above; returns the report."""
    need = ("api", "mode", "status", "contract", "changed", "before", "after", "operators", "largest_node_move",
            "volume_before", "volume_after", "curved_only", "patches", "bodies", "absorbed", "regions", "left", "seconds",
            "message")
    missing = [k for k in need if k not in report]
    if missing:
        raise ValueError(f"repair report without {', '.join(missing)}")
    if report["api"] != REPAIR_API or report["mode"] not in ("auto", "off") or report["status"] not in STATUSES:
        raise ValueError(f"repair report with api {report['api']!r}, mode {report['mode']!r}, status {report['status']!r}")
    RepairSpec.model_validate(report["contract"])
    for key in ("before", "after"):
        block = report[key]
        if block is None:
            if report["status"] not in ("off", "no_tetrahedra"):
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
    status, before, after = report["status"], report["before"], report["after"]
    if status in ("repaired", "improved"):
        if not report["changed"] or not before["failing"] > after["failing"] or (status == "repaired") != (after["failing"] == 0):
            raise ValueError(f"repair report: status {status} does not fit its counts")
    if status == "clean" and before["failing"]:
        raise ValueError("repair report: status clean with elements at or below the target")
    if status in ("measured", "unchanged") and (after != before or report["volume_after"] != report["volume_before"]):
        raise ValueError(f"repair report: status {status} with a changed mesh")
    if set(report["absorbed"]) != {"faces", "curves", "selections"}:
        raise ValueError("repair report: 'absorbed' needs faces, curves and selections")
    return report


# ---- "never worse" (Wave D plan, decision D4) -----------------------------------------------------------------------
VERDICT_ORDER = ("pass", "warn", "fail")
REMESH_OPERATOR = "local_size"      # the loop's last operator: one re-mesh with a finer size around the targets left


def remesh_kept(report: dict[str, Any] | None) -> bool:
    """Whether the repair kept its re-mesh with a finer local size (the only operator that may trade warnings)."""
    return any(o.get("name") == REMESH_OPERATOR and o.get("kept") for o in (report or {}).get("operators") or [])


def never_worse(off: dict[str, Any], auto: dict[str, Any], report: dict[str, Any] | None = None) -> dict[str, bool]:
    """Grade one deterministic pair of the same job, `off` without repair and `auto` with it, each {"failed", "warned",
    "verdict"} (the summary's gate counts; verdict "pass", "warn" or "fail"); report: the repair report of `auto`.

    As worded in decision D4 of the Wave D plan, "ok" is all of:
      failing            the failing count is not higher with repair
      failing_or_warned  failing plus warned is not higher with repair, except (remesh_exception) where the finer
                         re-mesh was kept and takes the mesh from verdict FAIL to not FAIL
      verdict            the verdict is not worse
    "as_first_worded" is the Wave C plan's row, reported beside it: failing not higher and warned not higher (false
    whenever a rescued element becomes a warned one)."""
    f0, w0, f1, w1 = int(off["failed"]), int(off["warned"]), int(auto["failed"]), int(auto["warned"])
    v0, v1 = VERDICT_ORDER.index(off["verdict"]), VERDICT_ORDER.index(auto["verdict"])
    failing = f1 <= f0
    total = f1 + w1 <= f0 + w0
    exception = not total and remesh_kept(report) and off["verdict"] == "fail" and auto["verdict"] != "fail"
    verdict = v1 <= v0
    return {"failing": failing, "failing_or_warned": total or exception, "remesh_exception": exception, "verdict": verdict,
            "ok": failing and (total or exception) and verdict, "as_first_worded": failing and w1 <= w0}

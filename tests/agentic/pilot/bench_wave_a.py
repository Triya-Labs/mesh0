#!/usr/bin/env python3
"""Wave A benchmarks (docs/qa-audit/WAVE_A_PLAN.md section 6), one sub-command per benchmark.

    python3 tests/agentic/pilot/bench_wave_a.py imp pilot-models/mit-corpus/impeller_gmn50.step --out <dir> --baseline
    python3 tests/agentic/pilot/bench_wave_a.py krc pilot-models/mit-corpus/krc_actuator.step --out <dir>

    python3 tests/agentic/pilot/bench_wave_a.py imp-defeature pilot-models/mit-corpus/impeller_gmn50.step --out <dir>

`imp`: B-IMP, the virtual-topology rows (PR-A5, bench_imp.py). `imp-defeature`: B-IMP, the defeaturing rows (PR-A4,
bench_imp_defeature.py: volume change, selections surviving, default mesh before and after).
`krc`: B-KRC, the instanced import of a large assembly (PR-A2, bench_krc.py): cold geometry jobs, time to geometry
ready, instances, every body checked against the file, memory.
`krcmesh`: mesh jobs on an instanced import with and without instanced meshing (PR-A3, bench_instmesh.py).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

BENCHMARKS = {"imp": "bench_imp", "imp-defeature": "bench_imp_defeature", "krc": "bench_krc", "krcmesh": "bench_instmesh"}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in BENCHMARKS:
        print(__doc__)
        print("benchmarks:", ", ".join(sorted(BENCHMARKS)))
        return 2
    return __import__(BENCHMARKS[argv[0]]).main(argv[1:])


if __name__ == "__main__":
    sys.exit(main())

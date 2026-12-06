"""Service configuration (environment-overridable)."""
from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MESH0_", extra="ignore")

    # storage
    data_dir: Path = SERVICE_ROOT / "data"
    samples_dir: Path = SERVICE_ROOT / "samples"
    max_upload_mb: int = 200

    # workers
    worker_python: str = os.environ.get("MESH0_WORKER_PYTHON", "python3")
    default_threads: int = max(1, min(4, (os.cpu_count() or 2) - 1))
    max_threads: int = max(1, os.cpu_count() or 2)
    job_timeout_s: int = 1800
    # Hard guard: refuse to start a mesh whose estimate exceeds this many elements
    max_elements: int = 12_000_000
    # Per-part cap (pilot hardening plan 2.4): linear tetrahedra per body, 500k for the beta. The worker clamps it to
    # the hard ceiling of 1,000,000 (worker/part_cap.py) whatever MESH0_MAX_TETS_PER_PART says; the node cap is derived
    # (1.45 x for quadratic tets, 0.27 x for linear ones), see max_nodes_per_part.
    max_tets_per_part: int = 500_000

    # transparent pricing (published constants; see pricing.py and docs/DECISIONS.md)
    credit_usd: float = 0.01                      # 1 credit = $0.01 -> prices read "X credits ($Y)"
    mesh_credits_per_core_second: float = 12 / 3600  # 12 credits per core-hour = $0.12/core-hour (~2.7x AWS on-demand)
    mesh_min_credits: float = 1.0                 # floor per job (covers worker spin-up)
    storage_credits_per_gb_month: float = 25.0    # $0.25 per GB-month
    free_credits_per_month: float = 500.0         # ~40 core-hours of meshing
    demo_balance_credits: float = 5000.0          # $50 demo workspace

    # CORS
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:4173"]


def max_tets_per_part() -> int:
    """The per-part tet cap the worker applies (the setting, clamped to 1..1,000,000)."""
    from .worker.part_cap import tet_cap

    return tet_cap(settings.max_tets_per_part)


def max_nodes_per_part(order: int = 2, element_type: str = "tetrahedral") -> int:
    """Nodes per part derived from the tet cap: 1.45 x for C3D10, 0.27 x for C3D4; for a hex job from its 4 x as many
    hexahedra (worker/part_cap.py NODES_PER_HEX)."""
    from .worker.part_cap import node_cap

    return node_cap(max_tets_per_part(), order, element_type)


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)

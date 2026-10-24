"""Transparent pricing: every number here is published to the UI through /api/pricing.

Meshing is billed on actual compute: wall-clock seconds x cores x a fixed rate, with a small
per-job floor. Estimates shown before a run use the same formula on a predicted duration.
"""
from __future__ import annotations

import math
from typing import Any

from .config import settings

# empirical throughput (elements per second per core) measured on gmsh 4.15 for linear tets
THROUGHPUT = {"hxt": 14_000.0, "delaunay": 9_000.0, "frontal": 4_000.0}


def rates() -> dict[str, Any]:
    return {
        "credit_usd": settings.credit_usd,
        "mesh_credits_per_core_second": round(settings.mesh_credits_per_core_second, 6),
        "mesh_credits_per_core_hour": round(settings.mesh_credits_per_core_second * 3600, 3),
        "mesh_usd_per_core_hour": round(settings.mesh_credits_per_core_second * 3600 * settings.credit_usd, 4),
        "mesh_min_credits": settings.mesh_min_credits,
        "storage_credits_per_gb_month": settings.storage_credits_per_gb_month,
        "free_credits_per_month": settings.free_credits_per_month,
        "formula": "credits = max(min_credits, wall_seconds x cores x credits_per_core_second)",
        "billing_charter": [
            "One published rate card; every price is shown as credits and dollars.",
            "Meshing is metered from worker start to result upload; queueing is never billed.",
            "The pre-run estimate uses the same formula as the bill.",
            "Every job has a receipt with seconds, cores and the rate used.",
            "Deleting data stops its storage charge immediately.",
        ],
    }


def credits_for(seconds: float, cores: int) -> float:
    raw = max(0.0, seconds) * max(1, cores) * settings.mesh_credits_per_core_second
    return round(max(settings.mesh_min_credits, raw), 4)


def usd(credits: float) -> float:
    return round(credits * settings.credit_usd, 4)


def predict_seconds(elements: int, cores: int, algorithm_3d: str, order: int, element_type: str, surface_elements: int = 0) -> dict[str, Any]:
    """Predicted wall-clock for a mesh job. Parallel efficiency of gmsh's HXT is good; others are mostly serial."""
    base = 2.0  # process start, geometry import, export
    rate = THROUGHPUT.get(algorithm_3d, 9000.0)
    eff_cores = 1 + 0.75 * (cores - 1) if algorithm_3d == "hxt" else 1 + 0.15 * (cores - 1)
    gen = elements / (rate * eff_cores)
    quality = elements / 400_000.0
    order2 = elements / 60_000.0 if order == 2 else 0.0
    hexes = elements / 150_000.0 if element_type == "hexahedral" else 0.0
    export = elements / 120_000.0 * (1.6 if order == 2 else 1.0)
    total = base + gen + quality + order2 + hexes + export
    return {
        "seconds": round(total, 1),
        "breakdown": {"startup": base, "generation": round(gen, 1), "quality": round(quality, 1), "second_order": round(order2, 1),
                      "hex_subdivision": round(hexes, 1), "export": round(export, 1)},
    }


def estimate(elements: int, nodes: int, surface_elements: int, cores: int, algorithm_3d: str, order: int, element_type: str,
             warnings: list[str] | None = None) -> dict[str, Any]:
    pred = predict_seconds(elements, cores, algorithm_3d, order, element_type, surface_elements)
    credits = credits_for(pred["seconds"], cores)
    too_large = elements > settings.max_elements
    w = list(warnings or [])
    if too_large:
        w.append(f"Estimated {elements:,} elements exceeds the {settings.max_elements:,} element limit of this workspace.")
    elif elements > 3_000_000:
        w.append("Large mesh: consider coarsening the global size or restricting refinement to the regions that matter.")
    return {
        "elements": int(elements), "nodes": int(nodes), "surface_elements": int(surface_elements), "seconds": pred["seconds"],
        "cores": cores, "credits": credits, "usd": usd(credits),
        "breakdown": {**pred["breakdown"], "rate_credits_per_core_second": round(settings.mesh_credits_per_core_second, 6),
                      # measured RSS growth: ~200 B/tet (HXT), ~600 B/tet (Delaunay/Frontal) + export buffers + 2nd-order nodes
                      "memory_gb": round(0.25 + elements * ((0.25 if algorithm_3d == "hxt" else 0.65) + (0.2 if order == 2 else 0.0)) / 1e6, 2)},
        "warnings": w, "too_large": too_large,
    }

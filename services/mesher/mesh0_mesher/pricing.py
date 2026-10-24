"""Transparent pricing: every number here is published to the UI through /api/pricing.

Meshing is billed on actual compute: wall-clock seconds x cores x a fixed rate, with a small
per-job floor. Estimates shown before a run use the same formula on a predicted duration.
"""
from __future__ import annotations

import math
from typing import Any

from .config import settings

# whole-job cost per element in seconds on 4 cores (import, gmsh, quality, skin, inp + msh export, buffers),
# measured on the bundled samples at 17k-1.85M elements; generation itself is a small part of it
JOB_SECONDS_PER_ELEMENT = {1: 11e-6, 2: 40e-6}
GEN_FACTOR = {"hxt": 1.0, "delaunay": 1.6, "frontal": 2.5}


def rates() -> dict[str, Any]:
    return {
        "credit_usd": settings.credit_usd,
        "mesh_credits_per_core_second": round(settings.mesh_credits_per_core_second, 6),
        "mesh_credits_per_core_hour": round(settings.mesh_credits_per_core_second * 3600, 3),
        "mesh_usd_per_core_hour": round(settings.mesh_credits_per_core_second * 3600 * settings.credit_usd, 4),
        "mesh_min_credits": settings.mesh_min_credits,
        "storage_credits_per_gb_month": settings.storage_credits_per_gb_month,
        "free_credits_per_month": settings.free_credits_per_month,
        "implemented": {"meshing": True, "storage": False, "free_credits": False},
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


def metered_credits(seconds: float, cores: int) -> float:
    """The un-floored metered amount, shown next to the charge so receipts can be recomputed."""
    return round(max(0.0, seconds) * max(1, cores) * settings.mesh_credits_per_core_second, 4)


def usd(credits: float) -> float:
    return round(credits * settings.credit_usd, 4)


def predict_seconds(elements: int, cores: int, algorithm_3d: str, order: int, element_type: str, surface_elements: int = 0) -> dict[str, Any]:
    """Predicted wall-clock for a mesh job (fitted per element; only the gmsh part scales with cores)."""
    base = 2.0  # process start, geometry import
    per_el = JOB_SECONDS_PER_ELEMENT.get(order, 11e-6)
    core_scale = (4.0 / max(1, cores)) ** 0.3  # most of the job is single-threaded numpy / writers
    gen = elements * per_el * 0.25 * GEN_FACTOR.get(algorithm_3d, 1.0) * (4.0 / max(1, cores)) ** 0.8
    post = elements * per_el * 0.75 * core_scale
    hexes = elements / 150_000.0 if element_type == "hexahedral" else 0.0
    total = base + gen + post + hexes
    return {
        "seconds": round(total, 1),
        "breakdown": {"startup": base, "generation": round(gen, 1), "quality_skin_export": round(post, 1), "hex_subdivision": round(hexes, 1)},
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
                      # measured worker peak RSS: ~1.0 KB/element (linear), ~1.6 KB/element (quadratic)
                      "memory_gb": round(0.25 + elements * (1.0 if order == 1 else 1.6) / 1e6, 2)},
        "warnings": w, "too_large": too_large,
    }

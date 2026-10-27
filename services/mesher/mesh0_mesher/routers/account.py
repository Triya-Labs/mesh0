"""Account, credits ledger and published pricing."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from .. import pricing, store

router = APIRouter(prefix="/api", tags=["account"])


@router.get("/account")
def account() -> Any:
    acc = store.get_account()
    projects = store.list_projects()
    storage = sum(store.storage_bytes(p.id) for p in projects)
    return {**acc.model_dump(), "storage_bytes": storage, "projects": len(projects), "pricing": pricing.rates()}


@router.get("/pricing")
def rates() -> Any:
    r = pricing.rates()
    examples = []
    for n, label in ((100_000, "100k elements"), (1_000_000, "1M elements"), (5_000_000, "5M elements")):
        e = pricing.estimate(n, int(n * 1.4), int(n ** (2 / 3) * 6), 4, "hxt", 2, "tetrahedral")
        examples.append({"label": label, "seconds": e["seconds"], "credits": e["credits"], "usd": e["usd"]})
    return {**r, "examples": examples}

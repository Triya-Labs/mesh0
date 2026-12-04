"""Controls scoped by a named selection (twin of apps/web/src/engine/scopedControls.ts).

A sizing or inflation control may name a saved selection in `named_selection`. Every job resolves it here, so any API
client gets the same result as the web UI: the control takes that set's current entities of the dimension it accepts
(sizing by its kind, inflation faces, or bodies for a body-scoped inflation control). A control whose set was deleted
keeps its last entities and is unlinked.
"""
from __future__ import annotations

from ..models import EntityRef, MeshSettings

# dimension a sizing control accepts, by kind
SIZING_DIM = {"body": 3, "face": 2, "edge": 1, "vertex": 0}


def resolve_scoped_controls(settings: MeshSettings) -> MeshSettings:
    """The settings with every scoped control's entities taken from its named selection (pure; returns the same object
    when nothing is scoped)."""
    if not any(c.named_selection for c in settings.sizing_controls) and not any(c.named_selection for c in settings.inflation_controls):
        return settings
    sets = {n.id: n for n in settings.named_selections}

    def pick(sel_id: str, dim: int, fallback: list[EntityRef]) -> list[EntityRef]:
        n = sets.get(sel_id)
        return [e.model_copy() for e in n.entities if e.dim == dim] if n is not None else fallback

    def resolve(c, dim: int):
        if not c.named_selection:
            return c
        return c.model_copy(update={
            "entities": pick(c.named_selection, dim, c.entities),
            "named_selection": c.named_selection if c.named_selection in sets else None,
        })

    return settings.model_copy(update={
        "sizing_controls": [resolve(c, SIZING_DIM[c.kind]) for c in settings.sizing_controls],
        "inflation_controls": [resolve(c, 3 if c.scope == "body" else 2) for c in settings.inflation_controls],
    })

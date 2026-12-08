"""The Mesh-to-Spec contract of the repair loop: what a repaired mesh must meet and how far the loop may move the
surface to get there. Schema and validation only: no numpy, no gmsh, safe in the FastAPI process.

The defaults are the gate constants of worker/quality.py (copied here because that module imports gmsh; a test keeps
the two equal). A contract can be stricter than the gate, never looser: a target below the gate's fail line is refused.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# worker/quality.py: SICN_FAIL and ASPECT_HARD (tests/test_wc1_repair_foundation.py pins them to that module)
GATE_SICN_FAIL = 0.01
GATE_EDGE_RATIO_HARD = 30.0
# decision D1 of the Wave C plan: a node moves at most a fifth of the local element size and 0.5 % of the body diagonal
DEFAULT_MOVE_SIZE_FRACTION = 0.2
DEFAULT_MOVE_DIAGONAL_FRACTION = 0.005
# gate C-REPAIR: the volume of a body changes by less than this through a repair
DEFAULT_VOLUME_CHANGE_PERCENT = 0.5

RepairMode = Literal["auto", "off"]
REPAIR_MODES = ("auto", "off")


class RepairSpec(BaseModel):
    """What "repaired" means for a job. With the defaults the loop looks only at elements the gate fails."""
    model_config = ConfigDict(extra="forbid")

    # an element whose SICN is at or below this is a target of the loop; the gate's fail line by default. Above the
    # fail line the loop also works on elements the gate only warns about
    min_sicn: float = Field(default=GATE_SICN_FAIL, lt=1.0)
    # an element whose edge ratio (longest / shortest edge) is above this is a target too. None: the edge ratio is
    # not a target (the gate only warns about it)
    max_edge_ratio: float | None = Field(default=None, gt=1.0)
    # the mesh may not grow beyond this many elements through a repair. None: the job's own part cap
    max_elements: int | None = Field(default=None, ge=1)
    # allowed deviation from the CAD: a boundary node moves at most this fraction of the local element size and this
    # fraction of the body's diagonal, whichever is smaller. 0 in either switches every surface-moving operator off
    max_move_size_fraction: float = Field(default=DEFAULT_MOVE_SIZE_FRACTION, ge=0.0, le=1.0)
    max_move_diagonal_fraction: float = Field(default=DEFAULT_MOVE_DIAGONAL_FRACTION, ge=0.0, le=0.05)
    # a repair that changes a body's volume by more than this is not kept
    max_volume_change_percent: float = Field(default=DEFAULT_VOLUME_CHANGE_PERCENT, ge=0.0, le=5.0)
    # the last operator, when elements are still at or below the target: one new mesh of the job with a finer size
    # around them, kept only if fewer are left. False: the mesh away from the repaired patches stays the mesh of
    # repair "off", node for node
    local_remesh: bool = True

    @field_validator("min_sicn")
    @classmethod
    def _not_below_the_gate(cls, v: float) -> float:
        if v < GATE_SICN_FAIL:
            raise ValueError(f"the target minimum SICN {v:g} is below the quality gate's fail line {GATE_SICN_FAIL:g}: "
                             "a contract can be stricter than the gate, never looser")
        return v

    @field_validator("max_edge_ratio")
    @classmethod
    def _not_above_the_gate(cls, v: float | None) -> float | None:
        if v is not None and v > GATE_EDGE_RATIO_HARD:
            raise ValueError(f"the target maximum edge ratio {v:g} is above the quality gate's hard limit "
                             f"{GATE_EDGE_RATIO_HARD:g}: a contract can be stricter than the gate, never looser")
        return v

    @property
    def failing_only(self) -> bool:
        """True when the loop works on nothing but the elements the gate fails (the default contract)."""
        return self.min_sicn == GATE_SICN_FAIL and self.max_edge_ratio is None

    @property
    def surface_may_move(self) -> bool:
        return self.max_move_size_fraction > 0 and self.max_move_diagonal_fraction > 0

    def allowed_move(self, local_size: float, diagonal: float) -> float:
        """The largest distance a boundary node may move, in model units."""
        return min(self.max_move_size_fraction * local_size, self.max_move_diagonal_fraction * diagonal)

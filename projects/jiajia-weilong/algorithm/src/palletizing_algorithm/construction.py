"""Per-pallet construction frontier, independent of GUI and path scoring."""
from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable

from .models import Placement


EPSILON = 1e-7
HEIGHT_RULE = "top_ge_max_bottom_v2"


class SeedPolicy(IntEnum):
    """Private shape diversity, NOT alternative production height rules.

    LAYERED reserves one complete seed for regular elevated platforms. Its
    extra template restriction never relaxes the common top-height hard gate.
    An enum keeps candidate caches separate from ordinary strict=True calls.
    """
    LAYERED = 2


def allows_landing(bottom, height, search_pallet, policy):
    if not policy:
        return True
    if bottom + height + EPSILON < search_pallet._construction_floor:
        return False
    if policy == SeedPolicy.LAYERED:
        return bottom + EPSILON >= search_pallet._layered_seed_floor
    return True


@dataclass
class ConstructionFrontier:
    highest_top: float = 0.0
    bottom: float = 0.0

    def allows(self, top: float) -> bool:
        return top + EPSILON >= self.bottom

    def add(self, bottom: float, top: float) -> None:
        self.highest_top = max(self.highest_top, top)
        self.bottom = max(self.bottom, bottom)

    @classmethod
    def from_placements(cls, placements: Iterable[Placement]) -> "ConstructionFrontier":
        boxes = tuple(placements)
        top = max((b.top for b in boxes), default=0.0)
        bottom = max((b.z for b in boxes), default=0.0)
        return cls(top, bottom)


def construction_height_errors(placements: Iterable[Placement], pallet_id: int) -> list[str]:
    frontier = ConstructionFrontier()
    errors = []
    for box in sorted(placements, key=lambda b: b.sequence):
        if not frontier.allows(box.top):
            errors.append(f"垛 {pallet_id} 第 {box.sequence} 箱违反严格施工高度："
                          f"箱顶 {box.top:g} mm 低于已放箱最高底面 {frontier.bottom:g} mm。")
        frontier.add(box.z, box.top)
    return errors

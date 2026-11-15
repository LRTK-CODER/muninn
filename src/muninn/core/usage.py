from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class UsageWindow:
    """How much of a subscription's allowance one rolling window has used."""

    minutes: int
    used_ratio: float
    resets_at: datetime


type Usage = tuple[UsageWindow, ...]

"""Lanes: one interface (base) plus scripted fakes (fake).

Adapters for real AIs live in their own modules and are imported by
the registry only when their lane is enabled, so this package stays
cheap and importable with nothing installed.
"""

from .base import (
    COST_CLASSES,
    EVENT_KINDS,
    Health,
    Lane,
    LaneError,
    LaneEvent,
    PaidLaneRefused,
    task_client_id,
    task_field,
)
from .fake import FakeTalkLane, FakeWorkLane

__all__ = [
    "COST_CLASSES",
    "EVENT_KINDS",
    "FakeTalkLane",
    "FakeWorkLane",
    "Health",
    "Lane",
    "LaneError",
    "LaneEvent",
    "PaidLaneRefused",
    "task_client_id",
    "task_field",
]

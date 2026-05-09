from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


LOCAL_INTENT_CONFIDENCE_THRESHOLD = 0.85


class IntentRoute(str, Enum):
    LOCAL = "local"
    CLOUD = "cloud"
    REJECT = "reject"


@dataclass(slots=True)
class IntentResult:
    name: str
    confidence: float
    slots: dict[str, Any] = field(default_factory=dict)
    route: IntentRoute = IntentRoute.CLOUD
    text: str = ""

    @property
    def is_local_ready(self) -> bool:
        return self.route == IntentRoute.LOCAL and self.confidence >= LOCAL_INTENT_CONFIDENCE_THRESHOLD

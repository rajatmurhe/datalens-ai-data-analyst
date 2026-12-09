"""Events streamed to the UI over SSE. Both planners emit the same events."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Event:
    type: str  # step | sql | table | chart | anomalies | forecast | token | done | error
    data: dict[str, Any] = field(default_factory=dict)

    def sse(self) -> str:
        return f"event: {self.type}\ndata: {json.dumps(self.data, default=str)}\n\n"


def step(kind: str, text: str = "", **extra: Any) -> Event:
    return Event("step", {"kind": kind, "text": text, **extra})

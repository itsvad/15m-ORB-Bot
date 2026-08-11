from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Decision:
    kind: str
    ts: datetime
    message: str
    data: dict[str, Any] = field(default_factory=dict)

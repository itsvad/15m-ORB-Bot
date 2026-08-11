from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime


@dataclass
class NewsEvent:
    title: str
    time: datetime  # tz-aware
    source: str  # "manual" | "financial_juice"

    @property
    def id(self) -> str:
        """Stable id so the same event isn't re-triggered twice (e.g. if it appears in both
        the manual calendar and a live-scraped refresh)."""
        raw = f"{self.title.strip().lower()}|{self.time.isoformat()}"
        return hashlib.sha1(raw.encode()).hexdigest()[:12]


def matches_keywords(title: str, keywords: list[str]) -> bool:
    t = title.lower()
    return any(kw.strip().lower() in t for kw in keywords if kw.strip())

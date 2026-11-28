"""Data passed between pipeline stages. Everything is plain JSON-serialisable."""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field


@dataclass
class Candidate:
    """One news item found by the collector."""

    title: str
    url: str
    source: str                      # feed name, e.g. "OpenAI"
    tier: str                        # Official | Press | Community
    published: str | None            # ISO 8601 with timezone, or None when unknown
    summary: str = ""                # feed description, plain text, shortened
    discussion_url: str | None = None  # e.g. the Hacker News thread
    points: int = 0                  # community signal (HN points)
    comments: int = 0
    forced_topic: str | None = None  # e.g. "hiring" for a hiring-only feed
    always: bool = False             # official feed: keep without keyword hit
    base: int = 0
    title_from_slug: bool = False
    window_days: int | None = None   # per-source date window (papers, engineering blogs)
    topics: list[str] = field(default_factory=list)
    score: int = 0
    corroborated_by: list[dict] = field(default_factory=list)  # [{source, url, tier}]

    @property
    def id(self) -> str:
        return "c" + hashlib.sha1(self.url.encode()).hexdigest()[:8]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["id"] = self.id
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Candidate":
        d = {k: v for k, v in d.items() if k != "id"}
        return cls(**d)

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AsrResult:
    text: str
    language: str | None = None
    language_probability: float | None = None
    confidence: float | None = None
    duration_seconds: float | None = None
    source: str = "unknown"

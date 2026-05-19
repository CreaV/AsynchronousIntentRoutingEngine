from __future__ import annotations

import os

from air_engine.cloud.agent.gemini_planner import GeminiPlanner
from air_engine.cloud.agent.planner import MockPlanner, Planner


def create_planner() -> Planner:
    backend = os.getenv("AIR_PLANNER_BACKEND", "mock").strip().lower()
    if backend == "mock":
        return MockPlanner()
    if backend in {"gemini", "gemini_text"}:
        return GeminiPlanner.from_env()
    raise ValueError(f"Unsupported AIR_PLANNER_BACKEND: {backend}")

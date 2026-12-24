"""Typed progress events emitted by `pipeline.run_compliance`."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PipelineStage = Literal[
    "parser",
    "classifier",
    "checkers",
    "aggregator",
    "precedents",
    "editor",
    "verify_and_score",
    "done",
]


class PipelineEvent(BaseModel):
    """Immutable progress update emitted during a compliance pipeline run."""

    model_config = ConfigDict(frozen=True)

    stage: PipelineStage
    status: Literal["started", "progress", "completed"]
    message: str
    progress_pct: int = Field(..., ge=0, le=100)
    elapsed_s: float = Field(..., ge=0.0)
    detail: dict[str, Any] = Field(default_factory=dict)


ProgressCallback = Callable[[PipelineEvent], Awaitable[None] | None]

__all__ = ["PipelineEvent", "PipelineStage", "ProgressCallback"]

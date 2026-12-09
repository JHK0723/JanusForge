"""Server-side hyperparameter search strategies."""

from __future__ import annotations

from Backend.search.random import RandomStrategy
from Backend.search.types import SearchStrategy, StudyView, TrialSpec, TrialView


def create_strategy(strategy_type: str) -> SearchStrategy:
    """Return a SearchStrategy instance for the given strategy_type."""
    if strategy_type == "random":
        return RandomStrategy()
    if strategy_type in {"tpe", "llm"}:
        raise NotImplementedError(f"Strategy {strategy_type!r} is not implemented yet")
    raise ValueError(f"Unknown strategy type: {strategy_type!r}")


__all__ = [
    "RandomStrategy",
    "SearchStrategy",
    "StudyView",
    "TrialSpec",
    "TrialView",
    "create_strategy",
]

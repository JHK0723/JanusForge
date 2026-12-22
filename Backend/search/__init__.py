"""Server-side hyperparameter search strategies."""

from __future__ import annotations

from Backend.search.random_search import RandomStrategy
from Backend.search.tpe_search import TPEStrategy
from Backend.search.types import SearchStrategy, StudyView, TrialSpec, TrialView
from Backend.search.validation import validate_search_space, validate_strategy_config


def create_strategy(strategy_type: str) -> SearchStrategy:
    """Return a SearchStrategy instance for the given strategy_type."""
    if strategy_type == "random":
        return RandomStrategy()
    if strategy_type == "tpe":
        return TPEStrategy()
    if strategy_type == "llm":
        raise NotImplementedError(f"Strategy {strategy_type!r} is not implemented yet")
    raise ValueError(f"Unknown strategy type: {strategy_type!r}")


__all__ = [
    "RandomStrategy",
    "SearchStrategy",
    "StudyView",
    "TPEStrategy",
    "TrialSpec",
    "TrialView",
    "create_strategy",
    "validate_search_space",
    "validate_strategy_config",
]

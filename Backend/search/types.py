"""Read-only view types and SearchStrategy protocol (Contract.md section 9)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, TypedDict, runtime_checkable


class TrialSpec(TypedDict):
    """A single proposed trial's hyperparameters and deterministic seed."""

    params: dict[str, Any]
    seed: int


@dataclass(frozen=True)
class StudyView:
    """Read-only view of a study passed by the control plane to SearchStrategy."""

    study_id: str
    direction: str
    search_space: Mapping[str, Mapping[str, Any]]
    strategy_type: str = "random"
    strategy_config: Mapping[str, Any] = field(default_factory=dict)
    seed: int = 0


@dataclass(frozen=True)
class TrialView:
    """Read-only view of a past or queued trial passed to SearchStrategy."""

    trial_id: str
    params: Mapping[str, Any]
    seed: int
    status: str
    metric: float | None = None


@runtime_checkable
class SearchStrategy(Protocol):
    """Stateless hyperparameter search strategy interface."""

    def propose(
        self, study: StudyView, history: Sequence[TrialView], n: int
    ) -> list[TrialSpec]: ...

"""Unit tests for Backend/search types, validation, and RandomStrategy (Task B4)."""

from __future__ import annotations

from typing import Any

import pytest

from Backend.search import (
    RandomStrategy,
    SearchStrategy,
    StudyView,
    TrialView,
    create_strategy,
    validate_search_space,
)


def _sample_study(seed: int = 42) -> StudyView:
    return StudyView(
        study_id="study-1",
        direction="maximize",
        seed=seed,
        search_space={
            "lr": {"type": "float", "low": 1e-4, "high": 5e-2, "log": True},
            "dropout": {"type": "float", "low": 0.0, "high": 0.5, "step": 0.1},
            "epochs": {"type": "int", "low": 10, "high": 50, "step": 5},
            "batch_size": {"type": "categorical", "choices": [8, 16, 32]},
        },
    )


def test_random_strategy_satisfies_protocol() -> None:
    strategy = create_strategy("random")
    assert isinstance(strategy, SearchStrategy)
    assert isinstance(strategy, RandomStrategy)


def test_propose_is_deterministic_for_same_seed_and_history() -> None:
    strategy = RandomStrategy()
    study = _sample_study(seed=123)
    history = [
        TrialView(
            trial_id="t-1",
            params={"lr": 0.001, "dropout": 0.2, "epochs": 20, "batch_size": 16},
            seed=99,
            status="SUCCEEDED",
            metric=0.91,
        )
    ]

    first = strategy.propose(study, history, n=5)
    second = strategy.propose(study, history, n=5)

    assert first == second
    assert len(first) == 5


def test_propose_varies_with_seed_and_history_length() -> None:
    strategy = RandomStrategy()
    study_a = _sample_study(seed=1)
    study_b = _sample_study(seed=2)

    p_a0 = strategy.propose(study_a, [], n=3)
    p_b0 = strategy.propose(study_b, [], n=3)
    p_a1 = strategy.propose(
        study_a,
        [TrialView(trial_id="t-1", params={}, seed=1, status="SUCCEEDED", metric=0.5)],
        n=3,
    )

    assert p_a0 != p_b0
    assert p_a0 != p_a1


def test_proposals_stay_within_search_space() -> None:
    strategy = RandomStrategy()
    study = _sample_study(seed=7)

    proposals = strategy.propose(study, [], n=50)

    assert len(proposals) == 50
    for spec in proposals:
        params = spec["params"]
        assert 1e-4 <= params["lr"] <= 5e-2
        assert 0.0 <= params["dropout"] <= 0.5
        assert 10 <= params["epochs"] <= 50
        assert (params["epochs"] - 10) % 5 == 0
        assert params["batch_size"] in {8, 16, 32}
        assert isinstance(spec["seed"], int)
        assert spec["seed"] >= 0


def test_float_step_reaches_upper_bound_without_float_drift() -> None:
    strategy = RandomStrategy()
    study = StudyView(
        study_id="step-grid",
        direction="maximize",
        seed=9,
        search_space={"x": {"type": "float", "low": 0.0, "high": 0.3, "step": 0.1}},
    )

    values = {spec["params"]["x"] for spec in strategy.propose(study, [], n=200)}
    assert values == {0.0, 0.1, 0.2, 0.3}


def test_int_with_null_step_uses_default_step_one() -> None:
    strategy = RandomStrategy()
    study = StudyView(
        study_id="null-step",
        direction="maximize",
        seed=5,
        search_space={
            "layers": {"type": "int", "low": 1, "high": 3, "step": None},
            "log_units": {"type": "int", "low": 2, "high": 16, "log": True, "step": None},
        },
    )
    validate_search_space(study.search_space)
    proposals = strategy.propose(study, [], n=30)
    assert all(1 <= spec["params"]["layers"] <= 3 for spec in proposals)
    assert all(2 <= spec["params"]["log_units"] <= 16 for spec in proposals)


def test_propose_zero_returns_empty_and_negative_raises() -> None:
    strategy = RandomStrategy()
    study = _sample_study()

    assert strategy.propose(study, [], n=0) == []
    with pytest.raises(ValueError, match="n must be >= 0"):
        strategy.propose(study, [], n=-1)


@pytest.mark.parametrize(
    "bad_space",
    [
        {},
        {"": {"type": "int", "low": 1, "high": 2}},
        {"x": {"type": "float", "low": 1.0, "high": 0.5}},
        {"x": {"type": "float", "low": 0.0, "high": 1.0, "log": True}},
        {"x": {"type": "float", "low": 0.1, "high": 1.0, "log": "false"}},
        {"x": {"type": "float", "low": 0.0, "high": float("nan")}},
        {"x": {"type": "float", "low": 0.0, "high": 1.0, "step": 0}},
        {"x": {"type": "int", "low": 0, "high": 10, "log": True}},
        {"x": {"type": "int", "low": 1, "high": 10, "log": 1}},
        {"x": {"type": "int", "low": 1, "high": 10, "step": 0}},
        {"x": {"type": "int", "low": True, "high": 10}},
        {"x": {"type": "categorical", "choices": []}},
        {"x": {"type": "categorical", "choices": "abc"}},
        {"x": {"type": "unknown"}},
    ],
)
def test_invalid_search_space_raises(bad_space: dict[str, Any]) -> None:
    strategy = RandomStrategy()
    with pytest.raises(ValueError):
        validate_search_space(bad_space)

    study = StudyView(study_id="bad", direction="maximize", search_space=bad_space)
    with pytest.raises(ValueError):
        strategy.propose(study, [], n=1)

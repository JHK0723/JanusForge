"""Unit tests for Task B12 Optuna TPE search strategy."""

from __future__ import annotations

import pytest

from Backend.search import (
    RandomStrategy,
    SearchStrategy,
    StudyView,
    TPEStrategy,
    TrialView,
    create_strategy,
    validate_strategy_config,
)


def _sample_space() -> dict[str, dict[str, object]]:
    return {
        "lr": {"type": "float", "low": 1e-4, "high": 1e-1, "log": True},
        "dropout": {"type": "float", "low": 0.0, "high": 0.5, "step": 0.1},
        "layers": {"type": "int", "low": 1, "high": 5},
        "batch_size": {"type": "int", "low": 8, "high": 64, "log": True},
        "optimizer": {"type": "categorical", "choices": ["adam", "sgd", "adamw"]},
    }


def test_tpe_strategy_satisfies_protocol_and_factory() -> None:
    strategy = create_strategy("tpe")
    assert isinstance(strategy, TPEStrategy)
    assert isinstance(strategy, SearchStrategy)


def test_tpe_propose_is_deterministic_and_within_bounds() -> None:
    strategy = TPEStrategy()
    study = StudyView(
        study_id="study-tpe-1",
        direction="maximize",
        search_space=_sample_space(),
        strategy_type="tpe",
        seed=123,
    )
    history = [
        TrialView(
            trial_id="t-1",
            params={
                "lr": 0.01,
                "dropout": 0.2,
                "layers": 3,
                "batch_size": 32,
                "optimizer": "adam",
            },
            seed=11,
            status="SUCCEEDED",
            metric=0.82,
        ),
        TrialView(
            trial_id="t-2",
            params={
                "lr": 0.05,
                "dropout": 0.4,
                "layers": 2,
                "batch_size": 16,
                "optimizer": "sgd",
            },
            seed=22,
            status="FAILED",
            metric=None,
        ),
    ]

    p1 = strategy.propose(study, history, 4)
    p2 = strategy.propose(study, history, 4)
    assert p1 == p2
    assert len(p1) == 4

    for spec in p1:
        params = spec["params"]
        assert 1e-4 <= params["lr"] <= 1e-1
        assert 0.0 <= params["dropout"] <= 0.5
        assert isinstance(params["layers"], int) and 1 <= params["layers"] <= 5
        assert isinstance(params["batch_size"], int) and 8 <= params["batch_size"] <= 64
        assert params["optimizer"] in {"adam", "sgd", "adamw"}
        assert isinstance(spec["seed"], int) and 0 <= spec["seed"] < 2**31


def test_tpe_propose_zero_and_negative_n() -> None:
    strategy = TPEStrategy()
    study = StudyView(
        study_id="study-tpe-0",
        direction="minimize",
        search_space=_sample_space(),
        strategy_type="tpe",
        seed=7,
    )
    assert strategy.propose(study, [], 0) == []
    with pytest.raises(ValueError, match="n must be >= 0"):
        strategy.propose(study, [], -1)


def _toy_objective(params: dict[str, object]) -> float:
    """Smooth 2D quadratic with unique optimum near (x=2.5, y=-1.5)."""
    x = float(params["x"])  # type: ignore[arg-type]
    y = float(params["y"])  # type: ignore[arg-type]
    return (x - 2.5) ** 2 + (y + 1.5) ** 2


def _run_sequential(strategy: SearchStrategy, seed: int, steps: int) -> float:
    study = StudyView(
        study_id=f"bench-{seed}",
        direction="minimize",
        search_space={
            "x": {"type": "float", "low": -10.0, "high": 10.0},
            "y": {"type": "float", "low": -10.0, "high": 10.0},
        },
        strategy_type="tpe" if isinstance(strategy, TPEStrategy) else "random",
        strategy_config={"n_startup_trials": 8},
        seed=seed,
    )
    history: list[TrialView] = []
    best = float("inf")
    for idx in range(steps):
        [spec] = strategy.propose(study, history, 1)
        score = _toy_objective(spec["params"])
        best = min(best, score)
        history.append(
            TrialView(
                trial_id=f"trial-{idx}",
                params=spec["params"],
                seed=spec["seed"],
                status="SUCCEEDED",
                metric=score,
            )
        )
    return best


def test_tpe_beats_random_on_average_for_toy_objective() -> None:
    seeds = list(range(10, 18))
    steps = 30
    tpe_scores = [_run_sequential(TPEStrategy(), s, steps) for s in seeds]
    rand_scores = [_run_sequential(RandomStrategy(), s, steps) for s in seeds]

    tpe_mean = sum(tpe_scores) / len(tpe_scores)
    rand_mean = sum(rand_scores) / len(rand_scores)
    assert tpe_mean < rand_mean


def test_tpe_replays_in_flight_trials_and_validates_strategy_config() -> None:
    validate_strategy_config("tpe", {"n_startup_trials": 5})
    validate_strategy_config("tpe", {})
    validate_strategy_config("tpe", None)

    with pytest.raises(ValueError, match="n_startup_trials"):
        validate_strategy_config("tpe", {"n_startup_trials": "abc"})
    with pytest.raises(ValueError, match="n_startup_trials"):
        validate_strategy_config("tpe", {"n_startup_trials": 0})
    with pytest.raises(ValueError, match="n_startup_trials"):
        validate_strategy_config("tpe", {"n_startup_trials": True})

    strategy = TPEStrategy()
    study = StudyView(
        study_id="study-in-flight",
        direction="minimize",
        search_space=_sample_space(),
        strategy_type="tpe",
        strategy_config={"n_startup_trials": 2},
        seed=99,
    )
    in_flight = [
        TrialView(
            trial_id=f"q-{i}",
            params={
                "lr": 0.001,
                "dropout": 0.1,
                "layers": 2,
                "batch_size": 16,
                "optimizer": "adam",
            },
            seed=i,
            status="QUEUED" if i % 2 == 0 else "RUNNING",
            metric=None,
        )
        for i in range(4)
    ]
    proposals = strategy.propose(study, in_flight, 3)
    assert len(proposals) == 3

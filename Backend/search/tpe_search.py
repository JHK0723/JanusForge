"""Optuna Tree-structured Parzen Estimator (TPE) search strategy (Task B12)."""

from __future__ import annotations

import hashlib
import math
import random
from collections.abc import Mapping, Sequence
from typing import Any, Literal

import optuna
from optuna.distributions import (
    BaseDistribution,
    CategoricalDistribution,
    FloatDistribution,
    IntDistribution,
)
from optuna.trial import TrialState

from Backend.search.types import StudyView, TrialSpec, TrialView
from Backend.search.validation import validate_search_space, validate_strategy_config

optuna.logging.set_verbosity(optuna.logging.WARNING)


def _derive_seed(study_seed: int, history_len: int) -> int:
    digest = hashlib.sha256(f"tpe:{study_seed}:{history_len}".encode()).digest()
    return int.from_bytes(digest[:8], "big") % (2**31)


def _derive_rng(study_seed: int, history_len: int) -> random.Random:
    digest = hashlib.sha256(f"tpe-rng:{study_seed}:{history_len}".encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))  # noqa: S311


def _build_distributions(
    search_space: Mapping[str, Mapping[str, Any]],
) -> dict[str, BaseDistribution]:
    distributions: dict[str, BaseDistribution] = {}
    for name, spec in search_space.items():
        param_type = spec.get("type")
        if param_type == "float":
            step_raw = spec.get("step")
            distributions[name] = FloatDistribution(
                low=float(spec["low"]),
                high=float(spec["high"]),
                log=bool(spec.get("log", False)),
                step=float(step_raw) if step_raw is not None else None,
            )
        elif param_type == "int":
            step_raw = spec.get("step")
            distributions[name] = IntDistribution(
                low=int(spec["low"]),
                high=int(spec["high"]),
                log=bool(spec.get("log", False)),
                step=int(step_raw) if step_raw is not None else 1,
            )
        elif param_type == "categorical":
            distributions[name] = CategoricalDistribution(choices=tuple(spec["choices"]))
        else:
            raise ValueError(f"Parameter {name!r}: unsupported type {param_type!r}")
    return distributions


def _coerce_historical_params(
    params: Mapping[str, Any],
    distributions: Mapping[str, BaseDistribution],
) -> dict[str, Any] | None:
    coerced: dict[str, Any] = {}
    for name, dist in distributions.items():
        if name not in params:
            return None
        val = params[name]
        if isinstance(dist, FloatDistribution):
            fval = float(val)
            if not math.isfinite(fval) or fval < dist.low or fval > dist.high:
                return None
            coerced[name] = fval
        elif isinstance(dist, IntDistribution):
            ival = int(val)
            if ival < dist.low or ival > dist.high:
                return None
            coerced[name] = ival
        elif isinstance(dist, CategoricalDistribution):
            if val not in dist.choices:
                return None
            coerced[name] = val
    return coerced


class TPEStrategy:
    """Stateless Optuna TPE search strategy over a study's search_space."""

    def propose(self, study: StudyView, history: Sequence[TrialView], n: int) -> list[TrialSpec]:
        if n < 0:
            raise ValueError(f"n must be >= 0, got {n}")
        if study.direction == "maximize":
            optuna_direction: Literal["minimize", "maximize"] = "maximize"
        elif study.direction == "minimize":
            optuna_direction = "minimize"
        else:
            raise ValueError(f"Unsupported direction: {study.direction!r}")
        validate_search_space(study.search_space)
        validate_strategy_config(study.strategy_type, study.strategy_config)
        if n == 0:
            return []

        distributions = _build_distributions(study.search_space)
        n_startup_raw = study.strategy_config.get("n_startup_trials", 10)
        n_startup = max(1, int(n_startup_raw))

        sampler = optuna.samplers.TPESampler(
            seed=_derive_seed(study.seed, len(history)),
            n_startup_trials=n_startup,
            multivariate=True,
            constant_liar=True,
        )
        optuna_study = optuna.create_study(
            direction=optuna_direction,
            sampler=sampler,
        )

        for past in history:
            params = _coerce_historical_params(past.params, distributions)
            if params is None:
                continue
            if (
                past.status == "SUCCEEDED"
                and past.metric is not None
                and math.isfinite(float(past.metric))
            ):
                optuna_study.add_trial(
                    optuna.trial.create_trial(
                        params=params,
                        distributions=distributions,
                        value=float(past.metric),
                        state=TrialState.COMPLETE,
                    )
                )
            elif past.status == "FAILED":
                optuna_study.add_trial(
                    optuna.trial.create_trial(
                        params=params,
                        distributions=distributions,
                        state=TrialState.FAIL,
                    )
                )
            elif past.status in {"QUEUED", "RUNNING"}:
                optuna_study.add_trial(
                    optuna.trial.create_trial(
                        params=params,
                        distributions=distributions,
                        state=TrialState.RUNNING,
                    )
                )

        seed_rng = _derive_rng(study.seed, len(history))
        proposals: list[TrialSpec] = []
        for _ in range(n):
            asked = optuna_study.ask(distributions)
            proposed_params = {name: asked.params[name] for name in study.search_space}
            proposals.append(TrialSpec(params=proposed_params, seed=seed_rng.randrange(0, 2**31)))
        return proposals

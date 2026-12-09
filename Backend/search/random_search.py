"""Deterministic seeded random search strategy."""

from __future__ import annotations

import hashlib
import math
import random
from collections.abc import Mapping, Sequence
from typing import Any

from Backend.search.types import StudyView, TrialSpec, TrialView
from Backend.search.validation import validate_search_space


def _derive_rng(study_seed: int, history_len: int) -> random.Random:
    """Derive a deterministic RNG from the study seed and history length."""
    digest = hashlib.sha256(f"{study_seed}:{history_len}".encode()).digest()
    # Non-cryptographic RNG is intentional for deterministic hyperparameter search.
    return random.Random(int.from_bytes(digest[:8], "big"))  # noqa: S311


def _sample_float(rng: random.Random, spec: Mapping[str, Any]) -> float:
    low = float(spec["low"])
    high = float(spec["high"])
    is_log = bool(spec.get("log", False))
    step = spec.get("step")

    if is_log:
        val = math.exp(rng.uniform(math.log(low), math.log(high)))
        return min(max(val, low), high)

    if step is not None:
        step_f = float(step)
        count = math.floor((high - low) / step_f + 1e-9)
        val = round(low + rng.randint(0, count) * step_f, 12)
        return min(max(val, low), high)

    return rng.uniform(low, high)


def _sample_int(rng: random.Random, spec: Mapping[str, Any]) -> int:
    low = int(spec["low"])
    high = int(spec["high"])
    is_log = bool(spec.get("log", False))
    raw_step = spec.get("step")
    step = 1 if raw_step is None else int(raw_step)

    if is_log:
        val = round(math.exp(rng.uniform(math.log(low), math.log(high))))
        return min(max(int(val), low), high)

    return rng.randrange(low, high + 1, step)


def _sample_categorical(rng: random.Random, spec: Mapping[str, Any]) -> Any:
    return rng.choice(list(spec["choices"]))


def _sample_param(rng: random.Random, name: str, spec: Mapping[str, Any]) -> Any:
    param_type = spec.get("type")
    if param_type == "float":
        return _sample_float(rng, spec)
    if param_type == "int":
        return _sample_int(rng, spec)
    if param_type == "categorical":
        return _sample_categorical(rng, spec)
    raise ValueError(f"Parameter {name!r}: unsupported type {param_type!r}")


class RandomStrategy:
    """Stateless, deterministic random search over a study's search_space."""

    def propose(self, study: StudyView, history: Sequence[TrialView], n: int) -> list[TrialSpec]:
        if n < 0:
            raise ValueError(f"n must be >= 0, got {n}")
        validate_search_space(study.search_space)
        if n == 0:
            return []

        rng = _derive_rng(study.seed, len(history))
        proposals: list[TrialSpec] = []
        for _ in range(n):
            params = {
                name: _sample_param(rng, name, spec) for name, spec in study.search_space.items()
            }
            proposals.append(TrialSpec(params=params, seed=rng.randrange(0, 2**31)))
        return proposals

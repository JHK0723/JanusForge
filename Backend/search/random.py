"""Deterministic seeded random search strategy."""

from __future__ import annotations

import hashlib
import math
import random
from collections.abc import Mapping, Sequence
from typing import Any

from Backend.search.types import StudyView, TrialSpec, TrialView


def _derive_rng(study_seed: int, history_len: int) -> random.Random:
    """Derive a deterministic RNG from the study seed and history length."""
    digest = hashlib.sha256(f"{study_seed}:{history_len}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _sample_float(rng: random.Random, name: str, spec: Mapping[str, Any]) -> float:
    low = float(spec["low"])
    high = float(spec["high"])
    if low > high:
        raise ValueError(f"Parameter {name!r}: low ({low}) > high ({high})")

    is_log = bool(spec.get("log", False))
    step = spec.get("step")

    if is_log:
        if low <= 0:
            raise ValueError(f"Parameter {name!r}: log scale requires low > 0")
        if step is not None:
            raise ValueError(f"Parameter {name!r}: step is not supported with log=True")
        val = math.exp(rng.uniform(math.log(low), math.log(high)))
        return min(max(val, low), high)

    if step is not None:
        step_f = float(step)
        if step_f <= 0:
            raise ValueError(f"Parameter {name!r}: step must be > 0")
        count = math.floor((high - low) / step_f)
        val = low + rng.randint(0, count) * step_f
        return min(max(val, low), high)

    return rng.uniform(low, high)


def _sample_int(rng: random.Random, name: str, spec: Mapping[str, Any]) -> int:
    low = int(spec["low"])
    high = int(spec["high"])
    if low > high:
        raise ValueError(f"Parameter {name!r}: low ({low}) > high ({high})")

    is_log = bool(spec.get("log", False))
    step = int(spec.get("step", 1))
    if step < 1:
        raise ValueError(f"Parameter {name!r}: int step must be >= 1")

    if is_log:
        if low < 1:
            raise ValueError(f"Parameter {name!r}: log int requires low >= 1")
        if step != 1:
            raise ValueError(f"Parameter {name!r}: step is not supported with log=True")
        val = round(math.exp(rng.uniform(math.log(low), math.log(high))))
        return min(max(int(val), low), high)

    return rng.randrange(low, high + 1, step)


def _sample_categorical(rng: random.Random, name: str, spec: Mapping[str, Any]) -> Any:
    choices = list(spec.get("choices") or [])
    if not choices:
        raise ValueError(f"Parameter {name!r}: categorical choices must be non-empty")
    return rng.choice(choices)


def _sample_param(rng: random.Random, name: str, spec: Mapping[str, Any]) -> Any:
    param_type = spec.get("type")
    if param_type == "float":
        return _sample_float(rng, name, spec)
    if param_type == "int":
        return _sample_int(rng, name, spec)
    if param_type == "categorical":
        return _sample_categorical(rng, name, spec)
    raise ValueError(f"Parameter {name!r}: unsupported type {param_type!r}")


class RandomStrategy:
    """Stateless, deterministic random search over a study's search_space."""

    def propose(
        self, study: StudyView, history: Sequence[TrialView], n: int
    ) -> list[TrialSpec]:
        if n < 0:
            raise ValueError(f"n must be >= 0, got {n}")
        if n == 0:
            return []

        rng = _derive_rng(study.seed, len(history))
        proposals: list[TrialSpec] = []
        for _ in range(n):
            params = {
                name: _sample_param(rng, name, spec)
                for name, spec in study.search_space.items()
            }
            proposals.append(
                TrialSpec(params=params, seed=rng.randrange(0, 2**31))
            )
        return proposals

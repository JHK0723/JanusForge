"""Validation for study search_space definitions (Contract.md section 8)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

_MAX_FLOAT_MAGNITUDE = 1e100
_MAX_INT_MAGNITUDE = 10**18


def _require_float(value: Any, param: str, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"Parameter {param!r}: {field} must be a number, got {value!r}")
    try:
        num = float(value)
    except OverflowError as exc:
        raise ValueError(
            f"Parameter {param!r}: {field} overflows float range, got {value!r}"
        ) from exc
    if not math.isfinite(num):
        raise ValueError(f"Parameter {param!r}: {field} must be finite, got {value!r}")
    if abs(num) > _MAX_FLOAT_MAGNITUDE:
        raise ValueError(f"Parameter {param!r}: {field} magnitude exceeds {_MAX_FLOAT_MAGNITUDE:g}")
    return num


def _require_int(value: Any, param: str, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Parameter {param!r}: {field} must be an int, got {value!r}")
    num = int(value)
    if abs(num) > _MAX_INT_MAGNITUDE:
        raise ValueError(f"Parameter {param!r}: {field} magnitude exceeds {_MAX_INT_MAGNITUDE}")
    return num


def _require_log_flag(spec: Mapping[str, Any], param: str) -> bool:
    raw = spec.get("log")
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise ValueError(f"Parameter {param!r}: log must be a bool, got {raw!r}")
    return raw


def _validate_float_spec(name: str, spec: Mapping[str, Any]) -> None:
    if "low" not in spec or "high" not in spec:
        raise ValueError(f"Parameter {name!r}: float spec requires 'low' and 'high'")
    low = _require_float(spec["low"], name, "low")
    high = _require_float(spec["high"], name, "high")
    if low > high:
        raise ValueError(f"Parameter {name!r}: low ({low}) > high ({high})")
    try:
        span = high - low
    except OverflowError as exc:
        raise ValueError(f"Parameter {name!r}: range overflows float") from exc
    if not math.isfinite(span):
        raise ValueError(f"Parameter {name!r}: range must be finite")

    is_log = _require_log_flag(spec, name)
    step = spec.get("step")

    if is_log:
        if low <= 0:
            raise ValueError(f"Parameter {name!r}: log scale requires low > 0")
        try:
            math.log(low)
            math.log(high)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"Parameter {name!r}: invalid log bounds") from exc
        if step is not None:
            raise ValueError(f"Parameter {name!r}: step is not supported with log=True")
    elif step is not None:
        step_f = _require_float(step, name, "step")
        if step_f <= 0:
            raise ValueError(f"Parameter {name!r}: step must be > 0")


def _validate_int_spec(name: str, spec: Mapping[str, Any]) -> None:
    if "low" not in spec or "high" not in spec:
        raise ValueError(f"Parameter {name!r}: int spec requires 'low' and 'high'")
    low = _require_int(spec["low"], name, "low")
    high = _require_int(spec["high"], name, "high")
    if low > high:
        raise ValueError(f"Parameter {name!r}: low ({low}) > high ({high})")

    is_log = _require_log_flag(spec, name)
    raw_step = spec.get("step")
    step = 1 if raw_step is None else _require_int(raw_step, name, "step")
    if step < 1:
        raise ValueError(f"Parameter {name!r}: int step must be >= 1")

    if is_log:
        if low < 1:
            raise ValueError(f"Parameter {name!r}: log int requires low >= 1")
        if raw_step is not None and step != 1:
            raise ValueError(f"Parameter {name!r}: step is not supported with log=True")


def _validate_categorical_spec(name: str, spec: Mapping[str, Any]) -> None:
    choices = spec.get("choices")
    if isinstance(choices, str | bytes) or not isinstance(choices, Sequence) or len(choices) == 0:
        raise ValueError(f"Parameter {name!r}: categorical choices must be a non-empty sequence")


def validate_search_space(search_space: Mapping[str, Mapping[str, Any]]) -> None:
    """Validate a study's search_space definition.

    Raises ValueError with a descriptive message if any parameter specification
    is malformed or out of bounds.
    """
    if not isinstance(search_space, Mapping) or not search_space:
        raise ValueError("search_space must be a non-empty mapping")

    for name, spec in search_space.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Parameter name must be a non-empty string, got {name!r}")
        if not isinstance(spec, Mapping):
            raise ValueError(f"Parameter {name!r}: spec must be a mapping")

        param_type = spec.get("type")
        if param_type == "float":
            _validate_float_spec(name, spec)
        elif param_type == "int":
            _validate_int_spec(name, spec)
        elif param_type == "categorical":
            _validate_categorical_spec(name, spec)
        else:
            raise ValueError(f"Parameter {name!r}: unsupported type {param_type!r}")

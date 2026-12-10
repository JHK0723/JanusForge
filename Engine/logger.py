"""Minimal worker logging helper (replaced by shared logger in B19)."""

from __future__ import annotations


def log(component: str, worker: str, message: str) -> None:
    print(f"[{component} {worker}] {message}")

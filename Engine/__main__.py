"""Allow running the worker with `python -m Engine`."""

from __future__ import annotations

from Engine.worker_loop import start_worker

if __name__ == "__main__":
    start_worker()

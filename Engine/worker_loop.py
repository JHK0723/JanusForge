"""CLI loop wrapper for running the JanusForge worker."""

from __future__ import annotations

import time

from Engine.worker_service import WorkerService


def start_worker() -> None:
    service = WorkerService()
    service.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        service.stop()

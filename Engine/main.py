"""CLI entrypoint for the JanusForge worker (`janus-worker`)."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from Engine.config import WorkerSettings, load_settings
from Engine.worker_service import WorkerService


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for `janus-worker`."""
    parser = argparse.ArgumentParser(
        prog="janus-worker",
        description="Register and run a JanusForge worker against the control plane.",
    )
    parser.add_argument(
        "--api-url",
        default=None,
        help="Control-plane base URL (defaults to JANUS_API_URL or http://localhost:8000).",
    )
    parser.add_argument(
        "--enrolment-token",
        default=None,
        help="One-time/team enrolment token for automatic worker registration.",
    )
    parser.add_argument(
        "--worker-token",
        default=None,
        help="Existing worker bearer token (defaults to JANUS_WORKER_TOKEN).",
    )
    parser.add_argument(
        "--workspace-dir",
        type=Path,
        default=None,
        help=(
            "Directory for worker identity and trial workspaces (defaults to JANUS_WORKSPACE_DIR)."
        ),
    )
    parser.add_argument(
        "--max-slots",
        type=int,
        default=None,
        help="Maximum concurrent trial slots (defaults to JANUS_MAX_SLOTS or hardware-derived).",
    )
    parser.add_argument(
        "--name",
        default=None,
        help="Human-readable worker name (defaults to machine hostname).",
    )
    parser.add_argument(
        "--register-only",
        action="store_true",
        help="Register the worker, persist its credentials, print worker_id, and exit.",
    )
    return parser


def settings_from_args(args: argparse.Namespace) -> WorkerSettings:
    """Merge CLI flags over environment-backed WorkerSettings."""
    base = load_settings()
    api_url = str(args.api_url).strip().rstrip("/") if args.api_url is not None else base.api_url
    if not api_url:
        raise ValueError("JANUS_API_URL / --api-url must not be empty")
    max_slots = base.max_slots if args.max_slots is None else int(args.max_slots)
    if max_slots < 1:
        raise ValueError(f"--max-slots must be >= 1, got {max_slots}")
    return WorkerSettings(
        api_url=api_url,
        enrolment_token=(
            args.enrolment_token if args.enrolment_token is not None else base.enrolment_token
        ),
        worker_token=(args.worker_token if args.worker_token is not None else base.worker_token),
        workspace_dir=(
            args.workspace_dir if args.workspace_dir is not None else base.workspace_dir
        ),
        max_slots=max_slots,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `janus-worker` CLI."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    settings = settings_from_args(args)
    service = WorkerService(settings=settings, worker_name=args.name)

    if args.register_only:
        worker_id, _ = service.register()
        print(worker_id)
        return 0

    stop_requested = threading.Event()

    def _request_stop(_signum: int, _frame: object) -> None:
        stop_requested.set()

    signal.signal(signal.SIGINT, _request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _request_stop)

    service.start()
    try:
        while not stop_requested.wait(1.0):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())

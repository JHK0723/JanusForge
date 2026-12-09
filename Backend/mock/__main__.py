"""Run the mock worker API: ``python -m Backend.mock [--host 127.0.0.1] [--port 8000]``."""

from __future__ import annotations

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="JanusForge mock worker API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run("Backend.mock.worker_api:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()

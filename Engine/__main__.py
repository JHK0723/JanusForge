"""Allow running the worker with `python -m Engine`."""

from __future__ import annotations

import sys

from Engine.main import main

if __name__ == "__main__":
    sys.exit(main())

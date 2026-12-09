"""Write docs/api/openapi.json from the FastAPI app, or check that it is up to date.

python -m Backend.tools.export_openapi          # write the file
python -m Backend.tools.export_openapi --check  # exit 1 if the file is stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from Backend.mock.worker_api import create_app

SPEC_PATH = Path(__file__).resolve().parents[2] / "docs" / "api" / "openapi.json"


def render_spec() -> str:
    return json.dumps(create_app().openapi(), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the committed spec is stale")
    args = parser.parse_args()

    spec = render_spec()
    if args.check:
        current = SPEC_PATH.read_text(encoding="utf-8") if SPEC_PATH.exists() else ""
        if current != spec:
            print(f"{SPEC_PATH} is out of date: run python -m Backend.tools.export_openapi")
            return 1
        print(f"{SPEC_PATH} is up to date")
        return 0

    SPEC_PATH.parent.mkdir(parents=True, exist_ok=True)
    SPEC_PATH.write_text(spec, encoding="utf-8", newline="\n")
    print(f"wrote {SPEC_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

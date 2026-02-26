import json
from pathlib import Path


SESSION_DIR = Path.home() / ".janusforge"
WORKER_SESSION_PATH = SESSION_DIR / "worker_session.json"


def load_worker_session() -> dict:
    if not WORKER_SESSION_PATH.exists():
        return {}

    try:
        data = json.loads(WORKER_SESSION_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}

    if not isinstance(data, dict):
        return {}
    return data


def save_worker_session(email: str, password: str, backend_url: str) -> None:
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "email": email.strip(),
        "password": password,
        "backend_url": backend_url.strip(),
    }
    WORKER_SESSION_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def clear_worker_session() -> None:
    try:
        WORKER_SESSION_PATH.unlink()
    except FileNotFoundError:
        return

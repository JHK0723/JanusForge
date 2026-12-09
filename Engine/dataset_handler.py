"""Dataset download and safe archive extraction into a trial workspace."""

from __future__ import annotations

import hashlib
import os
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

_DOWNLOAD_TIMEOUT_S = (10.0, 60.0)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_extract_zip(archive_path: Path, dest_dir: Path) -> None:
    resolved_dest = dest_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        for member in zf.infolist():
            target = (resolved_dest / member.filename).resolve()
            if target != resolved_dest and resolved_dest not in target.parents:
                raise ValueError(f"Unsafe zip entry path: {member.filename!r}")
        zf.extractall(resolved_dest)


def prepare_dataset(
    dataset_ref: Mapping[str, Any] | None,
    workspace: Path,
    *,
    session: requests.Session | None = None,
) -> str:
    """Fetch dataset_ref into workspace and return its SHA-256 hex digest."""
    if not dataset_ref:
        return hashlib.sha256(b"").hexdigest()

    kind = dataset_ref.get("kind")
    if kind != "url":
        raise ValueError(f"Unsupported dataset_ref kind: {kind!r}")

    url = str(dataset_ref.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid dataset URL: {url!r}")

    workspace.mkdir(parents=True, exist_ok=True)
    filename = os.path.basename(parsed.path) or "dataset.bin"
    dest_path = workspace / filename

    http = session or requests.Session()
    resp = http.get(url, stream=True, timeout=_DOWNLOAD_TIMEOUT_S)
    resp.raise_for_status()
    with dest_path.open("wb") as handle:
        for chunk in resp.iter_content(chunk_size=65536):
            if chunk:
                handle.write(chunk)

    digest = _sha256_file(dest_path)
    if zipfile.is_zipfile(dest_path):
        _safe_extract_zip(dest_path, workspace)
    return digest

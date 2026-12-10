"""Dataset download and safe archive extraction into workspace/data/."""

from __future__ import annotations

import contextlib
import hashlib
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

_DOWNLOAD_TIMEOUT_S = (10.0, 60.0)
DEFAULT_MAX_DATASET_BYTES = 500 * 1024 * 1024
DEFAULT_MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024


def _safe_extract_zip(
    archive_path: Path,
    dest_dir: Path,
    *,
    max_extract_bytes: int,
) -> None:
    resolved_dest = dest_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        total_uncompressed = 0
        for member in zf.infolist():
            if member.file_size < 0:
                raise ValueError(f"Invalid zip entry size for {member.filename!r}")
            total_uncompressed += member.file_size
            if total_uncompressed > max_extract_bytes:
                raise ValueError(
                    f"Dataset archive uncompressed size exceeds limit of {max_extract_bytes} bytes"
                )
            target = (resolved_dest / member.filename).resolve()
            if target != resolved_dest and resolved_dest not in target.parents:
                raise ValueError(f"Unsafe zip entry path: {member.filename!r}")
        zf.extractall(resolved_dest)


def prepare_dataset(
    dataset_ref: Mapping[str, Any] | None,
    workspace: Path,
    *,
    session: requests.Session | None = None,
    max_download_bytes: int = DEFAULT_MAX_DATASET_BYTES,
    max_extract_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
) -> str:
    """Fetch dataset_ref into workspace/data/ and return its SHA-256 hex digest."""
    if max_download_bytes < 1:
        raise ValueError("max_download_bytes must be >= 1")
    if max_extract_bytes < 1:
        raise ValueError("max_extract_bytes must be >= 1")

    data_dir = workspace / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    if not dataset_ref:
        return hashlib.sha256(b"").hexdigest()

    kind = dataset_ref.get("kind")
    if kind != "url":
        raise ValueError(f"Unsupported dataset_ref kind: {kind!r}")

    url = str(dataset_ref.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid dataset URL: {url!r}")

    raw_name = Path(parsed.path).name
    filename = raw_name if raw_name not in {"", ".", ".."} else "dataset.bin"
    dest_path = data_dir / filename

    http = session or requests.Session()
    resp = http.get(url, stream=True, timeout=_DOWNLOAD_TIMEOUT_S)
    resp.raise_for_status()

    content_length = getattr(resp, "headers", {}).get("Content-Length")
    if content_length is not None:
        parsed_length: int | None = None
        with contextlib.suppress(ValueError):
            parsed_length = int(content_length)
        if parsed_length is not None and parsed_length > max_download_bytes:
            raise ValueError(
                f"Dataset Content-Length ({content_length} bytes) exceeds "
                f"limit of {max_download_bytes} bytes"
            )

    digest = hashlib.sha256()
    bytes_written = 0
    try:
        with dest_path.open("wb") as handle:
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                bytes_written += len(chunk)
                if bytes_written > max_download_bytes:
                    raise ValueError(
                        f"Dataset download exceeds limit of {max_download_bytes} bytes"
                    )
                digest.update(chunk)
                handle.write(chunk)
    except Exception:
        with contextlib.suppress(OSError):
            dest_path.unlink()
        raise

    if zipfile.is_zipfile(dest_path):
        _safe_extract_zip(dest_path, data_dir, max_extract_bytes=max_extract_bytes)
    return digest.hexdigest()

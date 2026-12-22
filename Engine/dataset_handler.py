"""Dataset download and safe archive extraction into workspace/data/."""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import socket
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

_DOWNLOAD_TIMEOUT_S = (10.0, 60.0)
_MAX_REDIRECTS = 5
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
DEFAULT_MAX_DATASET_BYTES = 500 * 1024 * 1024
DEFAULT_MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024


def _is_disallowed_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _validate_public_url(url: str, *, allow_unresolved: bool = False) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid dataset URL: {url!r}")

    hostname = parsed.hostname.strip().lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise ValueError(f"Disallowed dataset host (loopback/local): {hostname!r}")

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise ValueError(f"Disallowed dataset IP address: {hostname!r}")
        return

    try:
        infos = socket.getaddrinfo(hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if allow_unresolved:
            return
        raise ValueError(f"Could not resolve dataset host {hostname!r}: {exc}") from exc

    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_disallowed_ip(resolved_ip):
            raise ValueError(f"Disallowed dataset host {hostname!r} resolving to {ip_str!r}")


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
    _validate_public_url(url, allow_unresolved=session is not None)

    http = session or requests.Session()
    current_url = url
    resp: requests.Response | None = None
    for _ in range(_MAX_REDIRECTS + 1):
        _validate_public_url(current_url, allow_unresolved=session is not None)
        resp = http.get(
            current_url,
            stream=True,
            timeout=_DOWNLOAD_TIMEOUT_S,
            allow_redirects=False,
        )
        if getattr(resp, "status_code", None) in _REDIRECT_STATUS_CODES:
            location = resp.headers.get("Location")
            resp.close()
            if not location:
                raise ValueError(f"Redirect response ({resp.status_code}) missing Location header")
            current_url = urljoin(current_url, location)
            resp = None
            continue
        break

    if resp is None:
        raise ValueError(f"Too many redirects (>{_MAX_REDIRECTS}) while fetching dataset")

    parsed = urlparse(current_url)
    raw_name = Path(parsed.path).name
    filename = raw_name if raw_name not in {"", ".", ".."} else "dataset.bin"
    dest_path = data_dir / filename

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

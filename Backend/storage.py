"""Where workers upload trial artifacts (Contract.md section 6, upload-url).

The API never receives artifact bytes through the worker API itself: it hands
the worker a short-lived signed URL. ``ArtifactStore`` is that signer.

``DevArtifactStore`` is the stand-in until task A17 (Supabase Storage signed
uploads). It signs URLs that point back at this API (``PUT /v1/dev-storage``),
with a key that exists only in this process, and writes the bytes under a
private folder on the API host. It is for local development and tests only.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

UPLOAD_URL_SECONDS = 300


class ArtifactStore(Protocol):
    def sign_upload(self, base_url: str, path: str, size_bytes: int) -> tuple[str, datetime]:
        """Return a URL the worker can PUT exactly ``size_bytes`` to, and when it expires."""
        ...


class UploadRejectedError(Exception):
    """A dev-storage PUT that does not match its signature."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class DevArtifactStore:
    """Signed uploads to a local folder. Not for production (see module docstring)."""

    route_prefix = "/v1/dev-storage"

    def __init__(self, root: Path | None = None, *, ttl_s: int = UPLOAD_URL_SECONDS) -> None:
        self.root = (root or Path(tempfile.gettempdir()) / "janusforge-artifacts").resolve()
        self.ttl_s = ttl_s
        self._key = secrets.token_bytes(32)

    def _signature(self, path: str, expires: int, size_bytes: int) -> str:
        message = f"{path}\n{expires}\n{size_bytes}".encode()
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def sign_upload(self, base_url: str, path: str, size_bytes: int) -> tuple[str, datetime]:
        expires = int(time.time()) + self.ttl_s
        sig = self._signature(path, expires, size_bytes)
        url = (
            f"{base_url.rstrip('/')}{self.route_prefix}/{quote(path)}"
            f"?expires={expires}&size={size_bytes}&sig={sig}"
        )
        return url, datetime.fromtimestamp(expires, UTC)

    def check_upload(self, path: str, expires: int, size_bytes: int, sig: str) -> Path:
        """Verify a PUT against its signature; return the file to write."""
        if not hmac.compare_digest(sig, self._signature(path, expires, size_bytes)):
            raise UploadRejectedError(401, "invalid upload signature")
        if expires < int(time.time()):
            raise UploadRejectedError(401, "upload URL has expired")
        target = (self.root / path).resolve()
        if not target.is_relative_to(self.root):
            raise UploadRejectedError(401, "invalid upload path")
        return target

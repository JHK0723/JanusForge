"""HTTP client for the JanusForge v1 Worker API (Contract.md section 6)."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from Engine.config import WorkerSettings, load_settings
from Engine.hardware import HardwareInfo

_CONNECT_TIMEOUT_S = 10.0
_READ_TIMEOUT_S = 75.0
_HTTP_RETRIES = 3


class WorkerApiError(RuntimeError):
    """Error returned by the JanusForge control plane API."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        request_id: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.request_id = request_id
        detail = f"[{status_code} {code}] {message}"
        if request_id:
            detail += f" (request_id={request_id})"
        super().__init__(detail)


class FencingError(WorkerApiError):
    """Raised when the API rejects a call because the attempt or lease is no longer valid."""


class StaleAttemptError(FencingError):
    """Raised on 409 stale_attempt."""


class LeaseLostError(FencingError):
    """Raised on 409 lease_lost."""


class UnauthorizedError(WorkerApiError):
    """Raised on 401 unauthorized."""


class ForbiddenError(WorkerApiError):
    """Raised on 403 forbidden."""


class NotFoundError(WorkerApiError):
    """Raised on 404 not_found."""


class UploadError(RuntimeError):
    """Raised when uploading an artifact to a signed URL fails."""


def _build_session() -> requests.Session:
    retry = Retry(
        total=_HTTP_RETRIES,
        connect=_HTTP_RETRIES,
        read=_HTTP_RETRIES,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST", "PUT"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _raise_for_error_response(response: requests.Response) -> None:
    if response.status_code < 400:
        return

    request_id = response.headers.get("X-Request-ID")
    code = "http_error"
    message = response.text or f"HTTP {response.status_code}"

    try:
        payload = response.json()
    except ValueError:
        payload = None

    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        err = payload["error"]
        code = str(err.get("code") or code)
        message = str(err.get("message") or message)
        request_id = str(err.get("request_id") or request_id or "") or None

    status = response.status_code
    if status == 409 and code == "stale_attempt":
        raise StaleAttemptError(status, code, message, request_id)
    if status == 409 and code == "lease_lost":
        raise LeaseLostError(status, code, message, request_id)
    if status == 401:
        raise UnauthorizedError(status, code, message, request_id)
    if status == 403:
        raise ForbiddenError(status, code, message, request_id)
    if status == 404:
        raise NotFoundError(status, code, message, request_id)
    raise WorkerApiError(status, code, message, request_id)


class BackendClient:
    """Client for /v1/workers/* and /v1/trials/* endpoints."""

    def __init__(
        self,
        settings: WorkerSettings | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.api_url = self.settings.api_url
        self.timeout = (_CONNECT_TIMEOUT_S, _READ_TIMEOUT_S)
        self.session = session or _build_session()
        self.enrolment_token = self.settings.enrolment_token
        self.worker_token = self.settings.worker_token
        self.worker_id: str | None = None

    def _bearer_headers(self, token: str | None, env_var: str) -> dict[str, str]:
        if not token:
            raise RuntimeError(f"{env_var} is not configured")
        return {"Authorization": f"Bearer {token}"}

    def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None,
        env_var: str = "JANUS_WORKER_TOKEN",
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
    ) -> requests.Response:
        response = self.session.request(
            method=method.upper(),
            url=f"{self.api_url}{path}",
            headers=self._bearer_headers(token, env_var),
            params=params,
            json=json_body,
            timeout=self.timeout,
        )
        _raise_for_error_response(response)
        return response

    def register_worker(
        self,
        name: str,
        hardware: HardwareInfo | Mapping[str, Any],
        slots: int,
        labels: Mapping[str, str] | None = None,
    ) -> tuple[str, str]:
        """POST /v1/workers/register using the team enrolment token."""
        response = self._request(
            "POST",
            "/v1/workers/register",
            token=self.enrolment_token,
            env_var="JANUS_ENROLMENT_TOKEN",
            json_body={
                "name": name,
                "hardware": dict(hardware),
                "slots": slots,
                "labels": dict(labels or {}),
            },
        )
        data = response.json()
        self.worker_id = str(data["worker_id"])
        self.worker_token = str(data["worker_token"])
        return self.worker_id, self.worker_token

    def worker_heartbeat(
        self,
        slots_free: int,
        hardware: HardwareInfo | Mapping[str, Any] | None = None,
    ) -> None:
        """POST /v1/workers/heartbeat."""
        if not self.worker_id:
            raise RuntimeError("worker_id is not set; call register_worker first")
        body: dict[str, Any] = {
            "worker_id": self.worker_id,
            "slots_free": slots_free,
        }
        if hardware is not None:
            body["hardware"] = dict(hardware)
        self._request(
            "POST",
            "/v1/workers/heartbeat",
            token=self.worker_token,
            json_body=body,
        )

    def claim_trial(self, slots_free: int, wait: int = 0) -> dict[str, Any] | None:
        """POST /v1/trials/claim?wait=<seconds>. Returns assignment dict or None on 204."""
        response = self._request(
            "POST",
            "/v1/trials/claim",
            token=self.worker_token,
            params={"wait": wait},
            json_body={"slots_free": slots_free},
        )
        if response.status_code == 204 or not response.content:
            return None
        data: dict[str, Any] = response.json()
        return data

    def trial_heartbeat(self, trial_id: str, attempt: int) -> str:
        """POST /v1/trials/{trial_id}/heartbeat. Returns new lease_expires_at."""
        response = self._request(
            "POST",
            f"/v1/trials/{trial_id}/heartbeat",
            token=self.worker_token,
            json_body={"attempt": attempt},
        )
        return str(response.json()["lease_expires_at"])

    def request_upload_url(
        self, trial_id: str, attempt: int, name: str, size_bytes: int
    ) -> dict[str, Any]:
        """POST /v1/trials/{trial_id}/upload-url."""
        response = self._request(
            "POST",
            f"/v1/trials/{trial_id}/upload-url",
            token=self.worker_token,
            json_body={"attempt": attempt, "name": name, "size_bytes": size_bytes},
        )
        data: dict[str, Any] = response.json()
        return data

    def upload_artifact(self, trial_id: str, attempt: int, file_path: Path) -> str:
        """Request a signed upload URL and PUT file bytes to it. Returns storage path."""
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        try:
            lst = os.lstat(file_path)
        except OSError as exc:
            raise UploadError(f"Cannot stat artifact {file_path.name}: {exc}") from exc

        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode) or lst.st_nlink > 1:
            raise UploadError(f"Refusing non-regular or hardlinked artifact {file_path.name}")
        if reparse_flag and ((getattr(lst, "st_file_attributes", 0) or 0) & reparse_flag):
            raise UploadError(f"Refusing reparse-point artifact {file_path.name}")

        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(file_path, flags)
        except OSError as exc:
            raise UploadError(f"Cannot open artifact {file_path.name}: {exc}") from exc

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
                raise UploadError(f"Refusing non-regular or hardlinked artifact {file_path.name}")
            if lst.st_ino and lst.st_dev and (st.st_ino != lst.st_ino or st.st_dev != lst.st_dev):
                raise UploadError(f"Artifact changed or linked during open: {file_path.name}")
            if reparse_flag and ((getattr(st, "st_file_attributes", 0) or 0) & reparse_flag):
                raise UploadError(f"Refusing reparse-point artifact {file_path.name}")
            size_bytes = st.st_size
            upload_meta = self.request_upload_url(
                trial_id=trial_id,
                attempt=attempt,
                name=file_path.name,
                size_bytes=size_bytes,
            )
            url = str(upload_meta["url"])
            storage_path = str(upload_meta["path"])
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                put_response = self.session.put(
                    url,
                    data=handle,
                    headers={"Content-Type": "application/octet-stream"},
                    timeout=self.timeout,
                )
        except requests.RequestException as exc:
            raise UploadError(f"Failed uploading {file_path.name}: {exc}") from exc
        finally:
            if fd != -1:
                os.close(fd)

        if put_response.status_code >= 400:
            raise UploadError(f"Failed uploading {file_path.name}: HTTP {put_response.status_code}")
        return storage_path

    def report_result(
        self,
        trial_id: str,
        *,
        attempt: int,
        status: Literal["SUCCEEDED", "FAILED"],
        metric: float | None = None,
        error: str | None = None,
        bundle: Mapping[str, Any] | None = None,
        gpu_seconds: float = 0.0,
        artifacts: list[str] | None = None,
    ) -> None:
        """POST /v1/trials/{trial_id}/result."""
        body: dict[str, Any] = {
            "attempt": attempt,
            "status": status,
            "metric": metric,
            "error": error,
            "bundle": dict(bundle) if bundle is not None else None,
            "gpu_seconds": gpu_seconds,
            "artifacts": artifacts or [],
        }
        self._request(
            "POST",
            f"/v1/trials/{trial_id}/result",
            token=self.worker_token,
            json_body=body,
        )

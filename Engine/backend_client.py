import os
import requests
from supabase import create_client
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

load_dotenv()


class BackendClient:
    def __init__(self):
        self.backend_url = os.getenv(
            "BACKEND_URL", "https://janusforge.zapdos.me"
        ).rstrip("/")
        self.connect_timeout = float(os.getenv("BACKEND_CONNECT_TIMEOUT", "10"))
        self.read_timeout = float(os.getenv("BACKEND_READ_TIMEOUT", "45"))
        self.timeout = (self.connect_timeout, self.read_timeout)

        retry_total = int(os.getenv("BACKEND_HTTP_RETRIES", "3"))
        retry = Retry(
            total=retry_total,
            connect=retry_total,
            read=retry_total,
            backoff_factor=0.8,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=None,
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        self.session = requests.Session()
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

        supabase_url = os.getenv("SUPABASE_URL")
        supabase_anon_key = os.getenv("SUPABASE_ANON_KEY")

        if not supabase_url or not supabase_anon_key:
            raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY are required")

        self.worker_email = os.getenv("WORKER_EMAIL")
        self.worker_password = os.getenv("WORKER_PASSWORD")

        if not self.worker_email or not self.worker_password:
            raise ValueError("WORKER_EMAIL and WORKER_PASSWORD are required")

        self.supabase = create_client(supabase_url, supabase_anon_key)
        self.token = None
        self.worker_id = None

    def login_worker(self):
        response = self.supabase.auth.sign_in_with_password(
            {
                "email": self.worker_email,
                "password": self.worker_password,
            }
        )

        if not response or not response.session or not response.user:
            raise RuntimeError("Worker Supabase login failed")

        self.token = response.session.access_token
        self.worker_id = response.user.id
        return self.worker_id

    def _headers(self):
        if not self.token:
            raise RuntimeError("Worker not authenticated")
        return {"Authorization": f"Bearer {self.token}"}

    def _request(self, method, path, *, params=None, json=None, data=None, files=None):
        response = self.session.request(
            method=method.upper(),
            url=f"{self.backend_url}{path}",
            headers=self._headers(),
            params=params,
            json=json,
            data=data,
            files=files,
            timeout=self.timeout,
        )
        response.raise_for_status()
        if response.content:
            return response.json()
        return {}

    def register_worker(self, hw):
        payload = {
            "worker_id": self.worker_id,
            "cpu_cores": hw["cpu_count"],
            "ram_gb": int(hw["ram_gb"]),
            "gpu_available": bool(hw["gpu_available"]),
            "vram_gb": int(hw.get("vram_gb", 0)),
        }
        return self._request("post", "/register_worker", json=payload)

    def get_job(self, vram_gb):
        payload = self._request(
            "get",
            "/get_job",
            params={"worker_id": self.worker_id, "vram_gb": int(vram_gb)},
        )
        return payload.get("job")

    def heartbeat(self, job_id):
        return self._request(
            "post",
            "/heartbeat",
            json={"worker_id": self.worker_id, "job_id": job_id},
        )

    def complete_job(self, job_id):
        return self._request(
            "post",
            "/complete_job",
            json={"worker_id": self.worker_id, "job_id": job_id},
        )

    def fail_job(self, job_id, error_message):
        return self._request(
            "post",
            "/fail_job",
            json={
                "worker_id": self.worker_id,
                "job_id": job_id,
                "error_message": error_message,
            },
        )

    def upload_job_result(self, job_id, metric=None, summary=None, artifact_paths=None):
        files = []
        handles = []

        artifact_paths = artifact_paths or []
        for path in artifact_paths:
            if not path:
                continue
            filename = os.path.basename(path)
            content_type = _guess_content_type(filename)
            handle = open(path, "rb")
            handles.append(handle)
            files.append(("files", (filename, handle, content_type)))

        data = {
            "job_id": job_id,
            "worker_id": self.worker_id,
        }
        if metric is not None:
            data["metric"] = str(metric)
        if summary:
            data["summary"] = summary

        try:
            return self._request(
                "post",
                "/job_result",
                data=data,
                files=files,
            )
        finally:
            for handle in handles:
                try:
                    handle.close()
                except Exception:
                    pass

    def worker_presence(self, participating, current_job_id=None, online=True, hw=None):
        payload = {
            "worker_id": self.worker_id,
            "participating": bool(participating),
            "current_job_id": current_job_id,
            "online": bool(online),
        }

        if hw:
            payload["cpu_cores"] = hw.get("cpu_count")
            payload["ram_gb"] = int(hw.get("ram_gb", 0))
            payload["gpu_available"] = bool(hw.get("gpu_available", False))
            payload["vram_gb"] = int(hw.get("vram_gb", 0))

        return self._request(
            "post",
            "/worker_presence",
            json=payload,
        )


def _guess_content_type(filename: str) -> str:
    name = filename.lower()
    if name.endswith(".png"):
        return "image/png"
    if name.endswith(".jpg") or name.endswith(".jpeg"):
        return "image/jpeg"
    if name.endswith(".svg"):
        return "image/svg+xml"
    if name.endswith(".gif"):
        return "image/gif"
    if name.endswith(".webp"):
        return "image/webp"
    if name.endswith(".log") or name.endswith(".txt"):
        return "text/plain"
    return "application/octet-stream"

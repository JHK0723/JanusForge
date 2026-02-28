import os
import requests
from supabase import create_client
from dotenv import load_dotenv

load_dotenv()


class BackendClient:
    def __init__(self):
        self.backend_url = os.getenv(
            "BACKEND_URL", "https://janusforge.zapdos.me"
        ).rstrip("/")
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

    def register_worker(self, hw):
        payload = {
            "worker_id": self.worker_id,
            "cpu_cores": hw["cpu_count"],
            "ram_gb": int(hw["ram_gb"]),
            "gpu_available": bool(hw["gpu_available"]),
            "vram_gb": int(hw.get("vram_gb", 0)),
        }
        r = requests.post(
            f"{self.backend_url}/register_worker",
            headers=self._headers(),
            json=payload,
            timeout=15,
        )
        r.raise_for_status()
        return r.json()

    def get_job(self, vram_gb):
        r = requests.get(
            f"{self.backend_url}/get_job",
            headers=self._headers(),
            params={"worker_id": self.worker_id, "vram_gb": int(vram_gb)},
            timeout=20,
        )
        r.raise_for_status()
        return r.json().get("job")

    def heartbeat(self, job_id):
        r = requests.post(
            f"{self.backend_url}/heartbeat",
            headers=self._headers(),
            json={"worker_id": self.worker_id, "job_id": job_id},
            timeout=15,
        )
        r.raise_for_status()
        return r.json()

    def complete_job(self, job_id):
        r = requests.post(
            f"{self.backend_url}/complete_job",
            headers=self._headers(),
            json={"worker_id": self.worker_id, "job_id": job_id},
            timeout=20,
        )
        r.raise_for_status()
        return r.json()

    def fail_job(self, job_id, error_message):
        r = requests.post(
            f"{self.backend_url}/fail_job",
            headers=self._headers(),
            json={
                "worker_id": self.worker_id,
                "job_id": job_id,
                "error_message": error_message,
            },
            timeout=20,
        )
        r.raise_for_status()
        return r.json()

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
            r = requests.post(
                f"{self.backend_url}/job_result",
                headers=self._headers(),
                data=data,
                files=files,
                timeout=60,
            )
            r.raise_for_status()
            return r.json()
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

        r = requests.post(
            f"{self.backend_url}/worker_presence",
            headers=self._headers(),
            json=payload,
            timeout=15,
        )
        r.raise_for_status()
        return r.json()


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

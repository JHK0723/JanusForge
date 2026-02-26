import uuid
import google.generativeai as genai
import re
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Depends, UploadFile, File, Form
from pydantic import BaseModel

from database import supabase
from config import GEMINI_API_KEY
from auth import get_current_user

from datetime import datetime, timedelta, timezone


# =====================================================
# Startup Validation
# =====================================================

if not GEMINI_API_KEY:
    raise Exception("GEMINI_API_KEY missing")


# =====================================================
# App Initialization
# =====================================================

app = FastAPI(title="JanusForge Backend", version="1.0")

genai.configure(api_key=GEMINI_API_KEY)

JOB_RESULTS_BUCKET = "job-results"
_bucket_checked = False


def ensure_results_bucket():
    global _bucket_checked
    if _bucket_checked:
        return

    try:
        buckets = supabase.storage.list_buckets()
        if not any(b.get("name") == JOB_RESULTS_BUCKET for b in buckets):
            supabase.storage.create_bucket(JOB_RESULTS_BUCKET, {"public": True})
    except Exception:
        # Defer to upload errors if storage is unavailable
        pass

    _bucket_checked = True



# =====================================================
# Request Models
# =====================================================


class JobRequest(BaseModel):
    code_string: str
    dataset_url: str
    dataset_size: int


class WorkerRegisterRequest(BaseModel):
    worker_id: str
    cpu_cores: int
    ram_gb: int
    gpu_available: bool
    vram_gb: int


class HeartbeatRequest(BaseModel):
    worker_id: str
    job_id: str


class CompleteJobRequest(BaseModel):
    worker_id: str
    job_id: str


class FailJobRequest(BaseModel):
    worker_id: str
    job_id: str
    error_message: str | None = None


class WorkerPresenceRequest(BaseModel):
    worker_id: str
    participating: bool
    current_job_id: str | None = None
    online: bool = True
    cpu_cores: int | None = None
    ram_gb: int | None = None
    gpu_available: bool | None = None
    vram_gb: int | None = None


# =====================================================
# Health Endpoint
# =====================================================


@app.get("/health")
def health():
    return {"status": "ok"}


# =====================================================
# Heartbeat Endpoint
# =====================================================


@app.post("/heartbeat")
def heartbeat(request: HeartbeatRequest, user=Depends(get_current_user)):

    if request.worker_id != user["id"]:
        raise HTTPException(status_code=403, detail="Unauthorized heartbeat")

    supabase.table("jobs").update({"last_heartbeat": datetime.utcnow().isoformat()}).eq(
        "id", request.job_id
    ).eq("assigned_to", request.worker_id).execute()

    return {"status": "alive"}


# =====================================================
# Gemini Security Analysis
# =====================================================


def analyze_code_security(code: str):

    model = genai.GenerativeModel(model_name="gemini-2.5-flash")

    prompt = f"""
You are a strict classifier.

Analyze this Python code and classify it.

Code:
{code}

Respond ONLY in this format:

SAFE: YES
VRAM: LOW

SAFE: YES
VRAM: HIGH

SAFE: NO
VRAM: LOW

SAFE: NO
VRAM: HIGH
"""

    response = model.generate_content(prompt)

    text = response.text.strip().upper()

    safe = "SAFE: YES" in text
    vram = "HIGH" if "VRAM: HIGH" in text else "LOW"

    return safe, vram


def is_google_drive_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False

    host = (parsed.netloc or "").lower()
    return host == "drive.google.com" or host == "docs.google.com"


def parse_iso(ts: str | None):
    if not ts:
        return None

    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)

    value = str(ts).strip()
    if not value:
        return None

    if value.endswith("Z"):
        value = value[:-1] + "+00:00"

    if re.search(r"[+-]\d{4}$", value):
        value = value[:-5] + value[-5:-2] + ":" + value[-2:]

    frac_match = re.search(r"\.(\d+)(?=([+-]\d{2}:\d{2})$)", value)
    if frac_match and len(frac_match.group(1)) > 6:
        value = value.replace(frac_match.group(1), frac_match.group(1)[:6], 1)

    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        pass

    fallback_formats = [
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%d %H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ]

    for fmt in fallback_formats:
        try:
            parsed = datetime.strptime(value, fmt)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    return None


# =====================================================
# Submit Job Endpoint
# =====================================================


@app.post("/submit_job")
def submit_job(request: JobRequest, user=Depends(get_current_user)):
    if not is_google_drive_url(request.dataset_url):
        raise HTTPException(
            status_code=400, detail="Only Google Drive dataset URLs are allowed"
        )

    safe, vram = analyze_code_security(request.code_string)

    if not safe:
        raise HTTPException(status_code=403, detail="Malicious code detected")

    job_id = str(uuid.uuid4())

    supabase.table("jobs").insert(
        {
            "id": job_id,
            "researcher_id": user["id"],
            "code_string": request.code_string,
            "dataset_url": request.dataset_url,
            "dataset_size": request.dataset_size,
            "vram_tag": vram,
            "optuna_study": f"job_{job_id}_study",
            "status": "PENDING",
            "retry_count": 0,
            "last_error": None,
        }
    ).execute()

    return {"job_id": job_id, "vram_tag": vram, "status": "submitted"}


# =====================================================
# Register Worker Endpoint
# =====================================================


@app.post("/register_worker")
def register_worker(request: WorkerRegisterRequest, user=Depends(get_current_user)):

    if request.worker_id != user["id"]:
        raise HTTPException(status_code=403, detail="Worker ID mismatch")

    existing = (
        supabase.table("users").select("*").eq("username", request.worker_id).execute()
    )

    if not existing.data:
        supabase.table("users").insert(
            {
                "username": request.worker_id,
                "credits": 0,
                "total_jobs_run": 0,
                "is_online": True,
                "is_participating": False,
                "last_seen": datetime.utcnow().isoformat(),
                "cpu_cores": request.cpu_cores,
                "ram_gb": request.ram_gb,
                "gpu_available": request.gpu_available,
                "vram_gb": request.vram_gb,
            }
        ).execute()
    else:
        supabase.table("users").update(
            {
                "is_online": True,
                "last_seen": datetime.utcnow().isoformat(),
                "cpu_cores": request.cpu_cores,
                "ram_gb": request.ram_gb,
                "gpu_available": request.gpu_available,
                "vram_gb": request.vram_gb,
            }
        ).eq("username", request.worker_id).execute()

    return {"status": "registered", "worker_id": request.worker_id}


# =====================================================
# Get Job Endpoint
# =====================================================


@app.get("/get_job")
def get_job(worker_id: str, vram_gb: int, user=Depends(get_current_user)):

    if worker_id != user["id"]:
        raise HTTPException(status_code=403, detail="Unauthorized worker access")

    if vram_gb >= 6:
        result = (
            supabase.table("jobs")
            .select("*")
            .eq("status", "PENDING")
            .in_("vram_tag", ["LOW", "HIGH"])
            .order("created_at", desc=False)
            .limit(1)
            .execute()
        )

    else:
        result = (
            supabase.table("jobs")
            .select("*")
            .eq("status", "PENDING")
            .eq("vram_tag", "LOW")
            .order("created_at", desc=False)
            .limit(1)
            .execute()
        )

    if not result.data:
        return {"job": None}

    job = result.data[0]

    update = (
        supabase.table("jobs")
        .update(
            {
                "status": "IN_PROGRESS",
                "assigned_to": worker_id,
                "last_heartbeat": datetime.utcnow().isoformat(),
            }
        )
        .eq("id", job["id"])
        .eq("status", "PENDING")
        .execute()
    )

    if not update.data:
        return {"job": None}

    return {"job": job}


# =====================================================
# Complete Job Endpoint
# =====================================================


@app.post("/complete_job")
def complete_job(request: CompleteJobRequest, user=Depends(get_current_user)):

    if request.worker_id != user["id"]:
        raise HTTPException(status_code=403, detail="Unauthorized completion attempt")

    job_check = (
        supabase.table("jobs")
        .select("*")
        .eq("id", request.job_id)
        .eq("assigned_to", request.worker_id)
        .eq("status", "IN_PROGRESS")
        .execute()
    )

    if not job_check.data:
        raise HTTPException(status_code=400, detail="Invalid job completion")

    supabase.table("jobs").update(
        {"status": "COMPLETED", "completed_at": datetime.utcnow().isoformat()}
    ).eq("id", request.job_id).execute()

    supabase.table("users").update(
        {"current_job_id": None, "last_seen": datetime.utcnow().isoformat()}
    ).eq("username", request.worker_id).execute()

    user_data = (
        supabase.table("users")
        .select("credits,total_jobs_run")
        .eq("username", request.worker_id)
        .execute()
    )

    if not user_data.data:
        raise HTTPException(status_code=404, detail="Worker not found")

    new_credits = user_data.data[0]["credits"] + 15
    new_total_jobs = user_data.data[0]["total_jobs_run"] + 1

    supabase.table("users").update(
        {"credits": new_credits, "total_jobs_run": new_total_jobs}
    ).eq("username", request.worker_id).execute()

    return {"status": "completed", "credits_awarded": 15}


# =====================================================
# Fail Job Endpoint (Protected)
# =====================================================


@app.post("/fail_job")
def fail_job(request: FailJobRequest, user=Depends(get_current_user)):
    if request.worker_id != user["id"]:
        raise HTTPException(status_code=403, detail="Unauthorized failure attempt")

    job_check = (
        supabase.table("jobs")
        .select("id,retry_count")
        .eq("id", request.job_id)
        .eq("assigned_to", request.worker_id)
        .eq("status", "IN_PROGRESS")
        .execute()
    )

    if not job_check.data:
        raise HTTPException(status_code=400, detail="Invalid job failure report")

    retry_count = job_check.data[0].get("retry_count") or 0
    next_retry = retry_count + 1
    max_retries = 3

    if next_retry >= max_retries:
        status = "FAILED"
        assigned_to = request.worker_id
    else:
        status = "PENDING"
        assigned_to = None

    supabase.table("jobs").update(
        {
            "status": status,
            "assigned_to": assigned_to,
            "retry_count": next_retry,
            "last_error": request.error_message,
        }
    ).eq("id", request.job_id).execute()

    supabase.table("users").update(
        {"current_job_id": None, "last_seen": datetime.utcnow().isoformat()}
    ).eq("username", request.worker_id).execute()

    return {"status": status, "retry_count": next_retry, "max_retries": max_retries}


# =====================================================
# Worker Presence Endpoint (Protected)
# =====================================================


@app.post("/worker_presence")
def worker_presence(request: WorkerPresenceRequest, user=Depends(get_current_user)):
    if request.worker_id != user["id"]:
        raise HTTPException(
            status_code=403, detail="Unauthorized worker presence update"
        )

    payload = {
        "is_online": request.online,
        "is_participating": request.participating,
        "current_job_id": request.current_job_id,
        "last_seen": datetime.utcnow().isoformat(),
    }

    if request.cpu_cores is not None:
        payload["cpu_cores"] = request.cpu_cores
    if request.ram_gb is not None:
        payload["ram_gb"] = request.ram_gb
    if request.gpu_available is not None:
        payload["gpu_available"] = request.gpu_available
    if request.vram_gb is not None:
        payload["vram_gb"] = request.vram_gb

    supabase.table("users").update(payload).eq("username", request.worker_id).execute()

    return {"status": "ok"}


# =====================================================
# Recover Jobs Endpoint (Protected)
# =====================================================


@app.post("/recover_jobs")
def recover_jobs(user=Depends(get_current_user)):

    cutoff = datetime.utcnow() - timedelta(minutes=2)

    jobs = supabase.table("jobs").select("*").eq("status", "IN_PROGRESS").execute()

    recovered = []

    for job in jobs.data:
        if job["last_heartbeat"] is None:
            continue

        last = datetime.fromisoformat(job["last_heartbeat"].replace("Z", ""))

        if last < cutoff:
            supabase.table("jobs").update(
                {"status": "PENDING", "assigned_to": None}
            ).eq("id", job["id"]).execute()

            recovered.append(job["id"])

    return {"recovered_jobs": recovered}


# =====================================================
# Job Status Endpoint
# =====================================================


@app.get("/job_status")
def job_status(user=Depends(get_current_user)):

    jobs = supabase.table("jobs").select("*").execute()

    return {"jobs": jobs.data}


# =====================================================
# Worker Status Endpoint (Protected)
# =====================================================


@app.get("/worker_status")
def worker_status(worker_id: str, user=Depends(get_current_user)):

    if worker_id != user["id"]:
        raise HTTPException(status_code=403, detail="Unauthorized access")

    job = (
        supabase.table("jobs")
        .select("*")
        .eq("assigned_to", worker_id)
        .eq("status", "IN_PROGRESS")
        .execute()
    )

    if not job.data:
        return {"job": None}

    return {"job": job.data[0]}


# =====================================================
# Dashboard Endpoints (Open)
# =====================================================


@app.get("/dashboard/jobs")
def dashboard_jobs():
    jobs = (
        supabase.table("jobs")
        .select(
            "id,researcher_id,status,assigned_to,retry_count,last_error,dataset_size,vram_tag,created_at,last_heartbeat,optuna_study,result_metric,result_summary,result_artifacts,completed_at"
        )
        .order("created_at", desc=True)
        .execute()
    )
    return {"jobs": jobs.data}


# =====================================================
# Job Result Upload Endpoint (Protected)
# =====================================================


@app.post("/job_result")
async def job_result(
    job_id: str = Form(...),
    worker_id: str = Form(...),
    metric: float | None = Form(None),
    summary: str | None = Form(None),
    files: list[UploadFile] = File(default=[]),
    user=Depends(get_current_user),
):
    if worker_id != user["id"]:
        raise HTTPException(status_code=403, detail="Unauthorized result upload")

    job_check = (
        supabase.table("jobs")
        .select("id,assigned_to,status,result_artifacts")
        .eq("id", job_id)
        .execute()
    )

    if not job_check.data:
        raise HTTPException(status_code=404, detail="Job not found")

    job = job_check.data[0]
    if job.get("assigned_to") != worker_id:
        raise HTTPException(status_code=403, detail="Job not assigned to this worker")

    if job.get("status") not in {"IN_PROGRESS", "COMPLETED"}:
        raise HTTPException(status_code=400, detail="Job not in a result-eligible state")

    artifacts = job.get("result_artifacts") or []

    uploaded = []
    ensure_results_bucket()
    for file in files or []:
        filename = (file.filename or "").strip()
        if not filename:
            continue

        content = await file.read()
        if not content:
            continue

        safe_name = filename.replace("\\", "/").split("/")[-1]
        storage_path = f"{job_id}/{safe_name}"
        file_options = {"content-type": file.content_type or "application/octet-stream", "x-upsert": "true"}

        try:
            supabase.storage.from_(JOB_RESULTS_BUCKET).upload(storage_path, content, file_options)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Storage upload failed: {exc}")

        public_url = supabase.storage.from_(JOB_RESULTS_BUCKET).get_public_url(storage_path)
        uploaded.append(
            {
                "name": safe_name,
                "content_type": file.content_type or "application/octet-stream",
                "url": public_url,
            }
        )

    if uploaded:
        artifacts = artifacts + uploaded

    update_payload = {}
    if metric is not None:
        update_payload["result_metric"] = metric
    if summary is not None:
        update_payload["result_summary"] = summary
    if uploaded:
        update_payload["result_artifacts"] = artifacts

    if update_payload:
        supabase.table("jobs").update(update_payload).eq("id", job_id).execute()

    return {"status": "ok", "artifacts": uploaded}


@app.get("/dashboard/workers")
def dashboard_workers():
    users = (
        supabase.table("users")
        .select(
            "username,credits,total_jobs_run,is_online,is_participating,last_seen,cpu_cores,ram_gb,gpu_available,vram_gb,current_job_id"
        )
        .order("username", desc=False)
        .execute()
    )

    now = datetime.now(timezone.utc)
    workers = []

    for u in users.data:
        last_seen = parse_iso(u.get("last_seen"))
        stale = (last_seen is None) or ((now - last_seen) > timedelta(seconds=20))
        online = bool(u.get("is_online")) and not stale
        participating = bool(u.get("is_participating"))
        current_job_id = u.get("current_job_id")

        if not online:
            state = "OFFLINE"
        elif participating and current_job_id:
            state = "BUSY"
        elif participating:
            state = "IDLE"
        else:
            state = "PAUSED"

        workers.append(
            {
                "worker_id": u["username"],
                "state": state,
                "online": online,
                "participating": participating,
                "current_job_id": current_job_id,
                "credits": u.get("credits"),
                "total_jobs_run": u.get("total_jobs_run"),
                "last_seen": u.get("last_seen"),
                "cpu_cores": u.get("cpu_cores"),
                "ram_gb": u.get("ram_gb"),
                "gpu_available": u.get("gpu_available"),
                "vram_gb": u.get("vram_gb"),
            }
        )

    return {"workers": workers}

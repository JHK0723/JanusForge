import uuid
import google.generativeai as genai
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel

from database import supabase
from config import GEMINI_API_KEY
from auth import get_current_user

from datetime import datetime, timedelta


# =====================================================
# Startup Validation
# =====================================================

if not GEMINI_API_KEY:
    raise Exception("GEMINI_API_KEY missing")


# =====================================================
# App Initialization
# =====================================================

app = FastAPI(
    title="JanusForge Backend",
    version="1.0"
)

genai.configure(api_key=GEMINI_API_KEY)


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
def heartbeat(
    request: HeartbeatRequest,
    user=Depends(get_current_user)
):

    if request.worker_id != user["id"]:
        raise HTTPException(
            status_code=403,
            detail="Unauthorized heartbeat"
        )

    supabase.table("jobs").update(
        {
            "last_heartbeat": datetime.utcnow().isoformat()
        }
    ).eq("id", request.job_id).eq("assigned_to", request.worker_id).execute()

    return {"status": "alive"}


# =====================================================
# Gemini Security Analysis
# =====================================================

def analyze_code_security(code: str):

    model = genai.GenerativeModel(
        model_name="gemini-2.5-flash"
    )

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


# =====================================================
# Submit Job Endpoint
# =====================================================

@app.post("/submit_job")
def submit_job(
    request: JobRequest,
    user=Depends(get_current_user)
):
    if not is_google_drive_url(request.dataset_url):
        raise HTTPException(
            status_code=400,
            detail="Only Google Drive dataset URLs are allowed"
        )

    safe, vram = analyze_code_security(request.code_string)

    if not safe:
        raise HTTPException(
            status_code=403,
            detail="Malicious code detected"
        )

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
            "last_error": None
        }
    ).execute()

    return {
        "job_id": job_id,
        "vram_tag": vram,
        "status": "submitted"
    }


# =====================================================
# Register Worker Endpoint
# =====================================================

@app.post("/register_worker")
def register_worker(
    request: WorkerRegisterRequest,
    user=Depends(get_current_user)
):

    if request.worker_id != user["id"]:
        raise HTTPException(
            status_code=403,
            detail="Worker ID mismatch"
        )

    existing = supabase.table("users") \
        .select("*") \
        .eq("username", request.worker_id) \
        .execute()

    if not existing.data:

        supabase.table("users").insert(
            {
                "username": request.worker_id,
                "credits": 0,
                "total_jobs_run": 0
            }
        ).execute()

    return {
        "status": "registered",
        "worker_id": request.worker_id
    }


# =====================================================
# Get Job Endpoint
# =====================================================

@app.get("/get_job")
def get_job(
    worker_id: str,
    vram_gb: int,
    user=Depends(get_current_user)
):

    if worker_id != user["id"]:
        raise HTTPException(
            status_code=403,
            detail="Unauthorized worker access"
        )

    if vram_gb >= 6:

        result = supabase.table("jobs") \
            .select("*") \
            .eq("status", "PENDING") \
            .in_("vram_tag", ["LOW", "HIGH"]) \
            .order("created_at", desc=False) \
            .limit(1) \
            .execute()

    else:

        result = supabase.table("jobs") \
            .select("*") \
            .eq("status", "PENDING") \
            .eq("vram_tag", "LOW") \
            .order("created_at", desc=False) \
            .limit(1) \
            .execute()

    if not result.data:
        return {"job": None}

    job = result.data[0]

    update = supabase.table("jobs").update(
        {
            "status": "IN_PROGRESS",
            "assigned_to": worker_id,
            "last_heartbeat": datetime.utcnow().isoformat()
        }
    ).eq("id", job["id"]).eq("status", "PENDING").execute()

    if not update.data:
        return {"job": None}

    return {"job": job}


# =====================================================
# Complete Job Endpoint
# =====================================================

@app.post("/complete_job")
def complete_job(
    request: CompleteJobRequest,
    user=Depends(get_current_user)
):

    if request.worker_id != user["id"]:
        raise HTTPException(
            status_code=403,
            detail="Unauthorized completion attempt"
        )

    job_check = supabase.table("jobs") \
        .select("*") \
        .eq("id", request.job_id) \
        .eq("assigned_to", request.worker_id) \
        .eq("status", "IN_PROGRESS") \
        .execute()

    if not job_check.data:
        raise HTTPException(
            status_code=400,
            detail="Invalid job completion"
        )

    supabase.table("jobs").update(
        {"status": "COMPLETED"}
    ).eq("id", request.job_id).execute()

    user_data = supabase.table("users") \
        .select("credits,total_jobs_run") \
        .eq("username", request.worker_id) \
        .execute()

    if not user_data.data:
        raise HTTPException(
            status_code=404,
            detail="Worker not found"
        )

    new_credits = user_data.data[0]["credits"] + 15
    new_total_jobs = user_data.data[0]["total_jobs_run"] + 1

    supabase.table("users").update(
        {
            "credits": new_credits,
            "total_jobs_run": new_total_jobs
        }
    ).eq("username", request.worker_id).execute()

    return {
        "status": "completed",
        "credits_awarded": 15
    }


# =====================================================
# Fail Job Endpoint (Protected)
# =====================================================

@app.post("/fail_job")
def fail_job(
    request: FailJobRequest,
    user=Depends(get_current_user)
):
    if request.worker_id != user["id"]:
        raise HTTPException(
            status_code=403,
            detail="Unauthorized failure attempt"
        )

    job_check = supabase.table("jobs") \
        .select("id,retry_count") \
        .eq("id", request.job_id) \
        .eq("assigned_to", request.worker_id) \
        .eq("status", "IN_PROGRESS") \
        .execute()

    if not job_check.data:
        raise HTTPException(
            status_code=400,
            detail="Invalid job failure report"
        )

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
            "last_error": request.error_message
        }
    ).eq("id", request.job_id).execute()

    return {
        "status": status,
        "retry_count": next_retry,
        "max_retries": max_retries
    }


# =====================================================
# Recover Jobs Endpoint (Protected)
# =====================================================

@app.post("/recover_jobs")
def recover_jobs(user=Depends(get_current_user)):

    cutoff = datetime.utcnow() - timedelta(minutes=2)

    jobs = supabase.table("jobs") \
        .select("*") \
        .eq("status", "IN_PROGRESS") \
        .execute()

    recovered = []

    for job in jobs.data:

        if job["last_heartbeat"] is None:
            continue

        last = datetime.fromisoformat(job["last_heartbeat"].replace("Z", ""))

        if last < cutoff:

            supabase.table("jobs").update(
                {
                    "status": "PENDING",
                    "assigned_to": None
                }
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
def worker_status(
    worker_id: str,
    user=Depends(get_current_user)
):

    if worker_id != user["id"]:
        raise HTTPException(
            status_code=403,
            detail="Unauthorized access"
        )

    job = supabase.table("jobs") \
        .select("*") \
        .eq("assigned_to", worker_id) \
        .eq("status", "IN_PROGRESS") \
        .execute()

    if not job.data:
        return {"job": None}

    return {"job": job.data[0]}

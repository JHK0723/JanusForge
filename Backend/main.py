import uuid
import google.generativeai as genai

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from database import supabase
from config import GEMINI_API_KEY

from datetime import datetime, timedelta

from auth import get_current_user
from fastapi import Depends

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
    researcher_id: str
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


# =====================================================
# Health & Heartbeat Endpoints
# =====================================================

@app.get("/health")
def health():
    return {
        "status": "ok"
    }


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

    print(f"Heartbeat received from worker: {request.worker_id}")

    supabase.table("jobs").update(
        {
            "last_heartbeat": datetime.utcnow().isoformat(),
        }
    ).eq("id", request.job_id).eq("assigned_to", request.worker_id).execute()

    return {
        "status": "alive"
    }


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

You MUST respond in EXACTLY this format and nothing else:

SAFE: YES
VRAM: LOW

OR

SAFE: YES
VRAM: HIGH

OR

SAFE: NO
VRAM: LOW

OR

SAFE: NO
VRAM: HIGH

Do NOT include explanations.
Do NOT include extra text.
Only output SAFE and VRAM fields.
"""

    response = model.generate_content(prompt)

    text = response.text.strip().upper()

    print("Gemini raw response:", text)

    safe = False
    vram = "LOW"

    if "SAFE: YES" in text:
        safe = True

    if "VRAM: HIGH" in text:
        vram = "HIGH"

    return safe, vram


# =====================================================
# Job Submission Endpoint
# =====================================================

@app.post("/submit_job")
def submit_job(
    request: JobRequest,
    user=Depends(get_current_user)
):

    try:

        print("\nReceived job submission")

        safe, vram = analyze_code_security(request.code_string)

        print("Security result:", safe, vram)

        if not safe:
            raise HTTPException(
                status_code=403,
                detail="Malicious code detected"
            )

        job_id = str(uuid.uuid4())
        study_name = f"job_{job_id}_study"

        print("Inserting job into Supabase...")

        result = supabase.table("jobs").insert(
            {
                "id": job_id,
                "researcher_id": user["id"],
                "code_string": request.code_string,
                "dataset_url": request.dataset_url,
                "dataset_size": request.dataset_size,
                "vram_tag": vram,
                "optuna_study": study_name,
                "status": "PENDING"
            }
        ).execute()

        print("Insert successful")

        return {
            "job_id": job_id,
            "vram_tag": vram,
            "status": "submitted"
        }

    except Exception as e:

        print("ERROR:", str(e))

        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


# =====================================================
# Worker Registration Endpoint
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

    print("Worker registered:", request.worker_id)
    

    return {
        "status": "registered",
        "worker_id": request.worker_id
    }


# =====================================================
# Job Dispatch Endpoint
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

    try:

        print(f"\nWorker polling: {worker_id}")
        print(f"Worker VRAM: {vram_gb} GB")

        # HIGH VRAM worker
        if vram_gb >= 6:

            print("Worker classified as HIGH VRAM")

            result = (
                supabase.table("jobs")
                .select("*")
                .eq("status", "PENDING")
                .in_("vram_tag", ["LOW", "HIGH"])
                .order("created_at", desc=False)
                .limit(1)
                .execute()
            )

        # LOW VRAM worker
        else:

            print("Worker classified as LOW VRAM")

            result = (
                supabase.table("jobs")
                .select("*")
                .eq("status", "PENDING")
                .eq("vram_tag", "LOW")
                .order("created_at", desc=False)
                .limit(1)
                .execute()
            )

        # No jobs available
        if not result.data or len(result.data) == 0:

            print("No compatible jobs found")

            return {
                "job": None
            }

        job = result.data[0]
        job_id = job["id"]

        print(f"Found job: {job_id}")
        print("Attempting to assign job...")

        update_result = supabase.table("jobs").update(
            {
                "status": "IN_PROGRESS",
                "assigned_to": worker_id
            }
        ).eq("id", job_id).eq("status", "PENDING").execute()

        if not update_result.data or len(update_result.data) == 0:

            print("Job assignment failed (already taken by another worker)")

            return {
                "job": None
            }

        print(f"Job successfully assigned: {job_id}")

        return {
            "job": job
        }

    except Exception as e:

        print("Error in get_job:", str(e))

        return {
            "job": None,
            "error": str(e)
        }


# =====================================================
# Job Completion Endpoint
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

    print("Completing job:", request.job_id)

    supabase.table("jobs").update(
        {
            "status": "COMPLETED"
        }
    ).eq("id", request.job_id).eq("assigned_to", request.worker_id).execute()

    # Add credits to worker
    supabase.table("users").update(
        {
            "credits": supabase.table("users")
            .select("credits")
            .eq("username", request.worker_id)
            .execute()
            .data[0]["credits"] + 15
        }
    ).eq("username", request.worker_id).execute()

    return {
        "status": "completed",
        "credits_awarded": 15
    }


# =====================================================
# Job Recovery Endpoint
# =====================================================

@app.post("/recover_jobs")
def recover_jobs():

    print("Checking for abandoned jobs...")

    timeout_minutes = 2
    cutoff_time = datetime.utcnow() - timedelta(minutes=timeout_minutes)

    result = (
        supabase.table("jobs")
        .select("*")
        .eq("status", "IN_PROGRESS")
        .execute()
    )

    recovered_jobs = []

    for job in result.data:

        if job["last_heartbeat"] is None:
            continue

        heartbeat_time = datetime.fromisoformat(
            job["last_heartbeat"].replace("Z", "")
        )

        if heartbeat_time < cutoff_time:

            supabase.table("jobs").update(
                {
                    "status": "PENDING",
                    "assigned_to": None
                }
            ).eq("id", job["id"]).execute()

            recovered_jobs.append(job["id"])

    print("Recovered jobs:", recovered_jobs)

    return {
        "recovered_jobs": recovered_jobs
    }


# =====================================================
# Monitoring Endpoints
# =====================================================

@app.get("/job_status")
def job_status():

    result = supabase.table("jobs").select("*").execute()

    return {
        "jobs": result.data
    }


@app.get("/worker_status")
def worker_status(worker_id: str):

    result = (
        supabase.table("jobs")
        .select("*")
        .eq("assigned_to", worker_id)
        .eq("status", "IN_PROGRESS")
        .execute()
    )

    if not result.data:

        return {
            "job": None
        }

    return {
        "job": result.data[0]
    }

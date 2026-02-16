import uuid
import google.generativeai as genai

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from database import supabase
from config import GEMINI_API_KEY


app = FastAPI(
    title="JanusForge Backend",
    version="1.0"
)

genai.configure(api_key=GEMINI_API_KEY)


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

@app.post("/heartbeat")
def heartbeat(request: HeartbeatRequest):

    supabase.table("jobs").update({

        "last_heartbeat": "now()"

    }).eq("id", request.job_id).execute()

    return {"status": "alive"}


@app.get("/health")
def health():
    return {
        "status": "ok"
    }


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



@app.post("/submit_job")
def submit_job(request: JobRequest):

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

        result = supabase.table("jobs").insert({

            "id": job_id,
            "researcher_id": request.researcher_id,
            "code_string": request.code_string,
            "dataset_url": request.dataset_url,
            "dataset_size": request.dataset_size,
            "vram_tag": vram,
            "optuna_study": study_name,
            "status": "PENDING"

        }).execute()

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

@app.post("/register_worker")
def register_worker(request: WorkerRegisterRequest):

    print("Worker registered:", request.worker_id)

    return {

        "status": "registered",
        "worker_id": request.worker_id

    }

@app.get("/get_job")
def get_job(worker_id: str, vram_gb: int):

    try:

        print(f"\nWorker polling: {worker_id}")
        print(f"Worker VRAM: {vram_gb} GB")

        # Determine worker capability
        if vram_gb >= 6:
            print("Worker classified as HIGH VRAM")

            # HIGH VRAM workers can run HIGH and LOW jobs
            result = supabase.table("jobs") \
                .select("*") \
                .eq("status", "PENDING") \
                .in_("vram_tag", ["LOW", "HIGH"]) \
                .order("created_at", desc=False) \
                .limit(1) \
                .execute()

        else:
            print("Worker classified as LOW VRAM")

            # LOW VRAM workers can only run LOW jobs
            result = supabase.table("jobs") \
                .select("*") \
                .eq("status", "PENDING") \
                .eq("vram_tag", "LOW") \
                .order("created_at", desc=False) \
                .limit(1) \
                .execute()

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

        # Assign job atomically
        update_result = supabase.table("jobs").update({

            "status": "IN_PROGRESS",
            "assigned_to": worker_id

        }).eq("id", job_id).eq("status", "PENDING").execute()

        # Verify assignment success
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


@app.post("/complete_job")
def complete_job(request: CompleteJobRequest):

    supabase.table("jobs").update({

        "status": "COMPLETED"

    }).eq("id", request.job_id).execute()

    print("Job completed:", request.job_id)

    return {"status": "completed"}
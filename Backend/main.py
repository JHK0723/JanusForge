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


import os
from dotenv import load_dotenv
from supabase import create_client
from pathlib import Path

env_path = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(dotenv_path=env_path)


supabase = create_client(
    os.getenv("SUPABASE_URL"),
    os.getenv("SUPABASE_KEY")
)


def fetch_jobs():
    return supabase.table("jobs").select("*").neq("status","COMPLETED").execute().data

def lock_job(job_id,worker):
    res=supabase.table("jobs").update({
        "status":"IN_PROGRESS",
        "assigned_to":worker
    }).eq("id",job_id).eq("status","PENDING").execute()
    return len(res.data)>0

def heartbeat(job_id,worker):
    supabase.table("jobs").update({
        "last_heartbeat":"now()"
    }).eq("id",job_id).eq("assigned_to",worker).execute()

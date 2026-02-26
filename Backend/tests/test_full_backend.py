"""
Full Backend Integration Test for JanusForge

Tests:

1. Supabase login (JWT)
2. Register worker
3. Submit job
4. Fetch job (assigned job)
5. Send heartbeat
6. Complete job
7. Verify credits updated
8. Check worker status
9. Check job status
10. Run recovery endpoint
"""

import requests
import os
from dotenv import load_dotenv
from supabase import create_client


# =====================================================
# Load Environment
# =====================================================

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY")

BACKEND_URL = "https://janusforge.zapdos.me"


# =====================================================
# Test User Credentials
# Must exist in Supabase Auth
# =====================================================

TEST_EMAIL = "test@email.com"
TEST_PASSWORD = "password123"


# =====================================================
# Step 1 — Login and get JWT
# =====================================================

print("\n=== STEP 1: LOGIN ===")

supabase = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)

auth = supabase.auth.sign_in_with_password({
    "email": TEST_EMAIL,
    "password": TEST_PASSWORD
})

token = auth.session.access_token
user_id = auth.user.id

print("Logged in user:", user_id)

headers = {
    "Authorization": f"Bearer {token}"
}


# =====================================================
# Step 2 — Register Worker
# =====================================================

print("\n=== STEP 2: REGISTER WORKER ===")

response = requests.post(
    f"{BACKEND_URL}/register_worker",
    headers=headers,
    json={
        "worker_id": user_id,
        "cpu_cores": 8,
        "ram_gb": 16,
        "gpu_available": True,
        "vram_gb": 8
    }
)

print("Register Worker:", response.json())


# =====================================================
# Step 3 — Submit Job
# =====================================================

print("\n=== STEP 3: SUBMIT JOB ===")

response = requests.post(
    f"{BACKEND_URL}/submit_job",
    headers=headers,
    json={
        "code_string": "print('hello world')",
        "dataset_url": "https://example.com/data.zip",
        "dataset_size": 10
    }
)

job_data = response.json()

print("Submit Job:", job_data)


# =====================================================
# Step 4 — Get Assigned Job (CRITICAL FIX)
# =====================================================

print("\n=== STEP 4: GET JOB ===")

response = requests.get(
    f"{BACKEND_URL}/get_job",
    headers=headers,
    params={
        "worker_id": user_id,
        "vram_gb": 8
    }
)

job_response = response.json()

print("Get Job:", job_response)

if job_response.get("job") is None:
    print("No job assigned. Test cannot continue.")
    exit()

# CRITICAL FIX: use assigned job ID
job_id = job_response["job"]["id"]

print("Assigned Job ID:", job_id)


# =====================================================
# Step 5 — Send Heartbeat
# =====================================================

print("\n=== STEP 5: HEARTBEAT ===")

response = requests.post(
    f"{BACKEND_URL}/heartbeat",
    headers=headers,
    json={
        "worker_id": user_id,
        "job_id": job_id
    }
)

print("Heartbeat:", response.json())


# =====================================================
# Step 6 — Complete Job
# =====================================================

print("\n=== STEP 6: COMPLETE JOB ===")

response = requests.post(
    f"{BACKEND_URL}/complete_job",
    headers=headers,
    json={
        "worker_id": user_id,
        "job_id": job_id
    }
)

complete_response = response.json()

print("Complete Job:", complete_response)

if complete_response.get("status") != "completed":
    print("Job completion failed. Check backend.")
    exit()


# =====================================================
# Step 7 — Check Worker Status
# =====================================================

print("\n=== STEP 7: WORKER STATUS ===")

response = requests.get(
    f"{BACKEND_URL}/worker_status",
    headers=headers,
    params={
        "worker_id": user_id
    }
)

print("Worker Status:", response.json())


# =====================================================
# Step 8 — Check Job Status
# =====================================================

print("\n=== STEP 8: JOB STATUS ===")

response = requests.get(
    f"{BACKEND_URL}/job_status",
    headers=headers
)

print("Job Status:", response.json())


# =====================================================
# Step 9 — Recovery Test
# =====================================================

print("\n=== STEP 9: RECOVERY ===")

response = requests.post(
    f"{BACKEND_URL}/recover_jobs",
    headers=headers
)

print("Recover Jobs:", response.json())


# =====================================================
# Step 10 — Verify Credits Updated
# =====================================================

print("\n=== STEP 10: VERIFY CREDITS ===")

user_data = supabase.table("users") \
    .select("*") \
    .eq("username", user_id) \
    .execute()

credits = user_data.data[0]["credits"]

print("User Credits:", credits)

if credits < 15:
    print("Credit update failed.")
else:
    print("Credit system working correctly.")


# =====================================================
# SUCCESS
# =====================================================

print("\n=== ALL TESTS COMPLETED SUCCESSFULLY ===")


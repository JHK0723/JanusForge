# backend/tests/test_supabase_insert.py

import uuid
from database import supabase

def run_test():

    print("Testing Supabase insert...")

    test_id = str(uuid.uuid4())

    result = supabase.table("jobs").insert({

        "id": test_id,
        "researcher_id": "test_user",
        "code_string": "print('test')",
        "dataset_url": "test_url",
        "dataset_size": 10,
        "vram_tag": "LOW",
        "optuna_study": f"test_study_{test_id}",
        "status": "PENDING"

    }).execute()

    print("Insert successful")
    print(result)

if __name__ == "__main__":
    run_test()

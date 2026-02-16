# backend/tests/test_env.py

from config import SUPABASE_URL, SUPABASE_SERVICE_KEY, DATABASE_URL, GEMINI_API_KEY

def run_test():

    print("Testing environment variables...")

    assert SUPABASE_URL is not None, "SUPABASE_URL missing"
    assert SUPABASE_SERVICE_KEY is not None, "SUPABASE_SERVICE_KEY missing"
    assert DATABASE_URL is not None, "DATABASE_URL missing"
    assert GEMINI_API_KEY is not None, "GEMINI_API_KEY missing"

    print("Environment variables loaded successfully")

if __name__ == "__main__":
    run_test()

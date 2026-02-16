# backend/tests/test_database.py

from database import supabase

def run_test():

    print("Testing Supabase connection...")

    response = supabase.table("jobs").select("*").limit(1).execute()

    print("Connection successful")
    print("Response:", response)

if __name__ == "__main__":
    run_test()

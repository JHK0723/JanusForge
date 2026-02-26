#!/usr/bin/env python
import argparse
import os
import textwrap
import requests
from supabase import create_client
from dotenv import load_dotenv

load_dotenv()

DEFAULT_CODE = textwrap.dedent(
    """
    import os
    import random

    data_path = os.getenv("DATA_PATH")
    print(f"Using data path: {data_path}")
    score = 0.7 + random.random() * 0.2
    print(f"METRIC={score:.6f}")
    """
).strip()


def login_researcher():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_anon_key = os.getenv("SUPABASE_ANON_KEY")
    email = os.getenv("RESEARCHER_EMAIL")
    password = os.getenv("RESEARCHER_PASSWORD")

    if not supabase_url or not supabase_anon_key:
        raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY are required")
    if not email or not password:
        raise ValueError("RESEARCHER_EMAIL and RESEARCHER_PASSWORD are required")

    client = create_client(supabase_url, supabase_anon_key)
    auth = client.auth.sign_in_with_password(
        {"email": email, "password": password}
    )

    if not auth or not auth.session:
        raise RuntimeError("Researcher login failed")

    return auth.session.access_token


def main():
    parser = argparse.ArgumentParser(description="Submit a demo job to JanusForge backend.")
    parser.add_argument("--backend-url", default=os.getenv("BACKEND_URL", "https://janusforge.zapdos.me"))
    parser.add_argument("--dataset-url", default=os.getenv("DEMO_DATASET_URL"))
    parser.add_argument("--dataset-size", type=int, default=1)
    parser.add_argument("--code-file", help="Path to Python file to submit as code_string.")
    args = parser.parse_args()

    if not args.dataset_url:
        raise ValueError("Provide --dataset-url or set DEMO_DATASET_URL")

    if args.code_file:
        with open(args.code_file, "r") as f:
            code_string = f.read()
    else:
        code_string = DEFAULT_CODE

    token = login_researcher()

    resp = requests.post(
        f"{args.backend_url.rstrip('/')}/submit_job",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "code_string": code_string,
            "dataset_url": args.dataset_url,
            "dataset_size": args.dataset_size,
        },
        timeout=30,
    )
    resp.raise_for_status()
    print(resp.json())


if __name__ == "__main__":
    main()


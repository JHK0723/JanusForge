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
    import json
    import math

    data_path = os.getenv("DATA_PATH")
    trial_params = json.loads(os.getenv("JANUS_TRIAL_PARAMS", "{}"))
    lr = float(trial_params.get("lr", 0.01))
    epochs = int(trial_params.get("epochs", 90))
    hidden_dim = int(trial_params.get("hidden_dim", 8))
    batch_size = int(trial_params.get("batch_size", 8))

    lr_score = max(0.0, 1.0 - abs(math.log10(max(lr, 1e-6)) + 2.0) * 0.35)
    epoch_score = max(0.0, 1.0 - abs(epochs - 100) / 120.0)
    hidden_score = max(0.0, 1.0 - abs(hidden_dim - 16) / 24.0)
    batch_score = max(0.0, 1.0 - abs(batch_size - 8) / 12.0)
    score = 0.15 + 0.35 * lr_score + 0.25 * epoch_score + 0.15 * hidden_score + 0.10 * batch_score
    score = max(0.0, min(1.0, score))

    print(f"Using data path: {data_path}")
    print(f"TRIAL_PARAMS={trial_params}")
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
    auth = client.auth.sign_in_with_password({"email": email, "password": password})

    if not auth or not auth.session:
        raise RuntimeError("Researcher login failed")

    return auth.session.access_token


def main():
    parser = argparse.ArgumentParser(
        description="Submit a demo job to JanusForge backend."
    )
    parser.add_argument(
        "--backend-url",
        default=os.getenv("BACKEND_URL", "https://janusforge.zapdos.me"),
    )
    parser.add_argument("--dataset-url", default=os.getenv("DEMO_DATASET_URL"))
    parser.add_argument("--dataset-size", type=int, default=1)
    parser.add_argument(
        "--hpo-trials",
        type=int,
        default=1,
        help="Total trial jobs to run in distributed HPO mode.",
    )
    parser.add_argument(
        "--hpo-direction", choices=["maximize", "minimize"], default="maximize"
    )
    parser.add_argument(
        "--code-file", help="Path to Python file to submit as code_string."
    )
    args = parser.parse_args()

    if not args.dataset_url:
        raise ValueError("Provide --dataset-url or set DEMO_DATASET_URL")

    if args.code_file:
        with open(args.code_file, "r") as f:
            code_string = f.read()
    else:
        code_string = DEFAULT_CODE

    if args.hpo_trials < 1:
        raise ValueError("--hpo-trials must be >= 1")

    token = login_researcher()

    resp = requests.post(
        f"{args.backend_url.rstrip('/')}/submit_job",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "code_string": code_string,
            "dataset_url": args.dataset_url,
            "dataset_size": args.dataset_size,
            "hpo_enabled": args.hpo_trials > 1,
            "hpo_n_trials": args.hpo_trials,
            "hpo_direction": args.hpo_direction,
        },
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    print(payload)
    if payload.get("job_kind") == "HPO_PARENT":
        print(
            f"Submitted distributed HPO study={payload.get('study_name')} "
            f"trials={payload.get('hpo_n_trials')}"
        )


if __name__ == "__main__":
    main()

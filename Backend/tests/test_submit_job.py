import sys
import os
import requests
import uuid
import json

# Fix import path (important)
sys.path.append(os.path.dirname(os.path.dirname(__file__)))

BACKEND_URL = "https://janusforge.zapdos.me"


def run_test():

    print("\nTesting /submit_job endpoint...\n")

    test_code = """
x = 10
y = 20
print(x + y)
"""


    payload = {

        "researcher_id": "test_researcher",

        "code_string": test_code,

        "dataset_url": "https://example.com/dataset.zip",

        "dataset_size": 100

    }

    try:

        response = requests.post(
            f"{BACKEND_URL}/submit_job",
            json=payload,
            timeout=30
        )

    except Exception as e:

        print("Backend connection failed")
        print(e)
        return


    print("Status Code:", response.status_code)

    if response.status_code != 200:

        print("Request failed")
        print(response.text)
        return


    data = response.json()

    print("\nResponse received:")
    print(json.dumps(data, indent=4))


    # Validate response fields

    assert "job_id" in data, "job_id missing"
    assert "vram_tag" in data, "vram_tag missing"
    assert data["status"] == "submitted", "status incorrect"

    print("\nTest PASSED")
    print("Job created successfully")


if __name__ == "__main__":

    run_test()


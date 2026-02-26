import requests
import uuid

BASE = "https://janusforge.zapdos.me"

worker_id = str(uuid.uuid4())

def run():

    print("Register worker")

    requests.post(f"{BASE}/register_worker", json={

        "worker_id": worker_id,
        "cpu_cores": 8,
        "ram_gb": 16,
        "gpu_available": True,
        "vram_gb": 8

    })

    print("Poll job")

    response = requests.get(

        f"{BASE}/get_job",
        params={
            "worker_id": worker_id,
            "vram_gb": 8
        }

    )

    print(response.json())

if __name__ == "__main__":
    run()


import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)
from Engine.hardware import detect_hardware
from Engine.job_watcher import JobWatcher
from Engine.backend_client import BackendClient

WORKER_NAME = "worker"

def start_worker():
    client = BackendClient()
    worker_id = client.login_worker()

    hw = detect_hardware()

    client.register_worker(hw)

    watcher = JobWatcher(hw, f"{WORKER_NAME}:{worker_id[:8]}", client)
    watcher.watch()

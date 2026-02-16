import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)
from Engine.hardware import detect_hardware,calculate_slots
from Engine.job_watcher import JobWatcher

WORKER_NAME="worker_c"

def start_worker():

    hw=detect_hardware()
    slots=calculate_slots(hw)

    watcher=JobWatcher(hw,slots,WORKER_NAME)
    watcher.watch()

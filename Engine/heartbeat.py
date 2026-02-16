import time

import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)
from Engine.job_manager import heartbeat

def start_heartbeat(job_id,worker):

    while True:
        try:
            heartbeat(job_id,worker)
        except Exception as e:
            print("[HEARTBEAT ERROR]",e)

        time.sleep(10)

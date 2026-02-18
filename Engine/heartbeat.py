import time
import threading

import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)
def start_heartbeat(client, job_id, stop_event, on_heartbeat=None):
    while not stop_event.is_set():
        try:
            client.heartbeat(job_id)
            if on_heartbeat:
                on_heartbeat()
        except Exception as e:
            print("[HEARTBEAT ERROR]", e)

        stop_event.wait(10)


def spawn_heartbeat_thread(client, job_id, on_heartbeat=None):
    stop_event = threading.Event()
    thread = threading.Thread(
        target=start_heartbeat,
        args=(client, job_id, stop_event, on_heartbeat),
        daemon=True
    )
    thread.start()
    return thread, stop_event

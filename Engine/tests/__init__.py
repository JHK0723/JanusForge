import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)
from Engine.worker_loop import start_worker
if __name__=="__main__":
    start_worker()


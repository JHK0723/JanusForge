import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)
from Engine.job_manager import fetch_jobs
print(fetch_jobs())

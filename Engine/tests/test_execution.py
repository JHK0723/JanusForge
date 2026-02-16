import sys
import os

# Add project root (JanusForge) to Python path
sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))
)
from Engine.trial_runner import run_trials
run_trials("test","print('hello')","./workspace/job_test")

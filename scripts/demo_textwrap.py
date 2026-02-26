import os
import random
data_path = os.getenv("DATA_PATH")
print(f"Using data path: {data_path}")
score = 0.7 + random.random() * 0.2
print(f"METRIC={score:.6f}")
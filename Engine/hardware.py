import subprocess
import torch
import psutil

def detect_hardware():
    gpu = torch.cuda.is_available()
    gpu_name = None
    vram_gb = 0
    gpu_detected = False
    gpu_reason = None

    if gpu:
        props = torch.cuda.get_device_properties(0)
        gpu_name = torch.cuda.get_device_name(0)
        vram_gb = round(props.total_memory / (1024 ** 3), 2)
        gpu_detected = True
    else:
        try:
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                first = result.stdout.strip().splitlines()[0]
                parts = [p.strip() for p in first.split(",")]
                if parts:
                    gpu_name = parts[0]
                if len(parts) > 1:
                    try:
                        vram_gb = round(float(parts[1]) / 1024, 2)
                    except ValueError:
                        vram_gb = 0
                gpu_detected = True
                gpu_reason = "GPU detected but CUDA is not available in PyTorch"
        except Exception:
            pass
    hw = {
        "gpu_available": gpu,
        "gpu_detected": gpu_detected,
        "gpu_name": gpu_name,
        "gpu_reason": gpu_reason,
        "cpu_count": psutil.cpu_count(),
        "ram_gb": round(psutil.virtual_memory().total / (1024**3), 2),
        "vram_gb": vram_gb,
    }
    return hw

def calculate_slots(hw):
    return 2 if hw["gpu_available"] else 1

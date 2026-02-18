import torch, psutil

def detect_hardware():
    gpu = torch.cuda.is_available()
    hw = {
        "gpu_available": gpu,
        "cpu_count":psutil.cpu_count(),
        "ram_gb":round(psutil.virtual_memory().total/(1024**3),2)
    }
    if gpu:
        props = torch.cuda.get_device_properties(0)
        hw["gpu_name"] = torch.cuda.get_device_name(0)
        hw["vram_gb"] = round(props.total_memory / (1024 ** 3), 2)
    else:
        hw["vram_gb"] = 0
    return hw

def calculate_slots(hw):
    return 2 if hw["gpu_available"] else 1

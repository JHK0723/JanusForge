import os
import json
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import matplotlib.pyplot as plt
from torch.utils.data import DataLoader, TensorDataset


def _resolve_dataset_file() -> Path:
    data_root = Path(os.getenv("DATA_PATH", ".")).resolve()
    if not data_root.exists():
        raise FileNotFoundError(f"DATA_PATH does not exist: {data_root}")

    preferred_names = [
        "Xor_Dataset.csv",
        "xor_dataset.csv",
        "dataset",
    ]
    for name in preferred_names:
        preferred = data_root / name
        if preferred.exists() and preferred.is_file():
            return preferred

    candidates = sorted(data_root.rglob("*.csv"))
    if not candidates:
        raise FileNotFoundError(
            f"No CSV dataset found under DATA_PATH={data_root}. "
            "Expected Xor_Dataset.csv, dataset, or at least one .csv file."
        )
    return candidates[0]


class XORNet(nn.Module):
    def __init__(self, hidden_dim: int):
        super().__init__()
        self.fc1 = nn.Linear(2, hidden_dim)
        self.fc2 = nn.Linear(hidden_dim, 1)
        self.sigmoid = nn.Sigmoid()

    def forward(self, x):
        x = self.sigmoid(self.fc1(x))
        x = self.sigmoid(self.fc2(x))
        return x


def _load_trial_params() -> dict:
    defaults = {
        "lr": 0.005,
        "epochs": 120,
        "hidden_dim": 8,
        "batch_size": 8,
    }

    raw = os.getenv("JANUS_TRIAL_PARAMS", "").strip()
    if not raw:
        return defaults

    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return defaults
    except Exception:
        return defaults

    params = dict(defaults)
    try:
        params["lr"] = float(parsed.get("lr", params["lr"]))
    except Exception:
        pass
    try:
        params["epochs"] = int(parsed.get("epochs", params["epochs"]))
    except Exception:
        pass
    try:
        params["hidden_dim"] = int(parsed.get("hidden_dim", params["hidden_dim"]))
    except Exception:
        pass
    try:
        params["batch_size"] = int(parsed.get("batch_size", params["batch_size"]))
    except Exception:
        pass

    params["lr"] = max(1e-5, min(0.2, params["lr"]))
    params["epochs"] = max(20, min(300, params["epochs"]))
    params["hidden_dim"] = max(2, min(64, params["hidden_dim"]))
    params["batch_size"] = max(1, min(64, params["batch_size"]))
    return params


def main():
    dataset_file = _resolve_dataset_file()
    print(f"Using dataset: {dataset_file}")
    trial_params = _load_trial_params()
    print(f"TRIAL_PARAMS={trial_params}")
    output_dir = Path(os.getenv("OUTPUT_DIR", ".")).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    data = np.loadtxt(dataset_file, delimiter=",", skiprows=1)
    if data.shape[1] < 3:
        raise ValueError("Dataset must have at least 3 columns: x1,x2,label")

    x = data[:, :2]
    y = data[:, 2:3]

    x_t = torch.tensor(x, dtype=torch.float32)
    y_t = torch.tensor(y, dtype=torch.float32)

    np.random.seed(42)
    torch.manual_seed(42)

    hidden_dim = trial_params["hidden_dim"]
    w1 = np.random.randn(2, hidden_dim)
    b1 = np.zeros((1, hidden_dim))
    w2 = np.random.randn(hidden_dim, 1)
    b2 = np.zeros((1, 1))

    model = XORNet(hidden_dim=hidden_dim)
    with torch.no_grad():
        model.fc1.weight.copy_(torch.tensor(w1.T, dtype=torch.float32))
        model.fc1.bias.copy_(torch.tensor(b1.flatten(), dtype=torch.float32))
        model.fc2.weight.copy_(torch.tensor(w2.T, dtype=torch.float32))
        model.fc2.bias.copy_(torch.tensor(b2.flatten(), dtype=torch.float32))

    criterion = nn.MSELoss()
    optimizer = torch.optim.SGD(model.parameters(), lr=trial_params["lr"])

    dataset = TensorDataset(x_t, y_t)
    loader = DataLoader(dataset, batch_size=trial_params["batch_size"], shuffle=True)

    epochs = trial_params["epochs"]
    losses = []
    for _ in range(epochs):
        batch_losses = []
        for xb, yb in loader:
            y_hat = model(xb)
            loss = criterion(y_hat, yb)
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
            batch_losses.append(loss.item())
        losses.append(float(np.mean(batch_losses)) if batch_losses else 0.0)

    with torch.no_grad():
        y_hat = model(x_t)
        preds = (y_hat > 0.5).float()
        accuracy = (preds == y_t).float().mean().item()

    plt.figure(figsize=(6, 4))
    plt.plot(losses, color="#0F5EF6", linewidth=2)
    plt.title("Training Loss")
    plt.xlabel("Epoch")
    plt.ylabel("MSE Loss")
    plt.tight_layout()
    plt.savefig(output_dir / "loss_curve.png", dpi=140)
    plt.close()

    plt.figure(figsize=(6, 4))
    colors = ["#0F5EF6" if val > 0.5 else "#B42318" for val in preds.numpy().flatten()]
    plt.scatter(x[:, 0], x[:, 1], c=colors)
    plt.title("Predicted XOR Classes")
    plt.xlabel("x1")
    plt.ylabel("x2")
    plt.tight_layout()
    plt.savefig(output_dir / "predictions.png", dpi=140)
    plt.close()

    with open(output_dir / "summary.txt", "w", encoding="utf-8") as f:
        f.write(f"Training accuracy: {accuracy:.6f}\n")
        f.write(f"Trial params: {trial_params}\n")

    print(f"Training accuracy: {accuracy:.6f}")
    print(f"METRIC={accuracy:.6f}")


if __name__ == "__main__":
    main()

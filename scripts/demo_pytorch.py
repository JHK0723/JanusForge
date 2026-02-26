import os
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn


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
    def __init__(self):
        super().__init__()
        self.fc1 = nn.Linear(2, 2)
        self.fc2 = nn.Linear(2, 1)
        self.sigmoid = nn.Sigmoid()

    def forward(self, x):
        x = self.sigmoid(self.fc1(x))
        x = self.sigmoid(self.fc2(x))
        return x


def main():
    dataset_file = _resolve_dataset_file()
    print(f"Using dataset: {dataset_file}")

    data = np.loadtxt(dataset_file, delimiter=",", skiprows=1)
    if data.shape[1] < 3:
        raise ValueError("Dataset must have at least 3 columns: x1,x2,label")

    x = data[:, :2]
    y = data[:, 2:3]

    x_t = torch.tensor(x, dtype=torch.float32)
    y_t = torch.tensor(y, dtype=torch.float32)

    np.random.seed(42)
    torch.manual_seed(42)

    w1 = np.random.randn(2, 2)
    b1 = np.zeros((1, 2))
    w2 = np.random.randn(2, 1)
    b2 = np.zeros((1, 1))

    model = XORNet()
    with torch.no_grad():
        model.fc1.weight.copy_(torch.tensor(w1.T, dtype=torch.float32))
        model.fc1.bias.copy_(torch.tensor(b1.flatten(), dtype=torch.float32))
        model.fc2.weight.copy_(torch.tensor(w2.T, dtype=torch.float32))
        model.fc2.bias.copy_(torch.tensor(b2.flatten(), dtype=torch.float32))

    criterion = nn.MSELoss()
    optimizer = torch.optim.SGD(model.parameters(), lr=0.005)

    epochs = 200
    for _ in range(epochs):
        y_hat = model(x_t)
        loss = criterion(y_hat, y_t)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()

    with torch.no_grad():
        y_hat = model(x_t)
        preds = (y_hat > 0.5).float()
        accuracy = (preds == y_t).float().mean().item()

    print(f"Training accuracy: {accuracy:.6f}")
    print(f"METRIC={accuracy:.6f}")


if __name__ == "__main__":
    main()

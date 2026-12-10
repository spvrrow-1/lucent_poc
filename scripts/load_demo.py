# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Copy the synthetic sample data into the data directory (default ./data).

    python scripts/load_demo.py
"""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402

SRC = Path(__file__).resolve().parents[1] / "sample_data"

for sub in ("receipts", "statements"):
    target = Path(config.DATA_DIR) / sub
    target.mkdir(parents=True, exist_ok=True)
    for f in sorted((SRC / sub).iterdir()):
        if f.is_file():
            shutil.copy2(f, target / f.name)
print(f"sample data copied to {config.DATA_DIR}")

# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Copy the synthetic sample data into the data directory (default ./data).

    python scripts/load_demo.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config    # noqa: E402
import pipeline  # noqa: E402

count = pipeline.load_demo_data(config.DATA_DIR)
print(f"{count} sample files copied to {config.DATA_DIR}")

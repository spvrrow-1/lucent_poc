# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
import shutil
from pathlib import Path

import pytest

import config

SAMPLE = Path(__file__).resolve().parents[1] / "sample_data"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """A private copy of the synthetic sample data, wired into config."""
    for sub in ("receipts", "statements"):
        shutil.copytree(SAMPLE / sub, tmp_path / sub)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "RECEIPTS_DIR", tmp_path / "receipts")
    monkeypatch.setattr(config, "STATEMENTS_DIR", tmp_path / "statements")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "REPORT_FILE", tmp_path / "reconciliation.json")
    monkeypatch.setattr(config, "DI_ENDPOINT", "")
    return tmp_path

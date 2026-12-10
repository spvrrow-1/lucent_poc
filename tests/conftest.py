# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
import shutil
from pathlib import Path

import pytest

import config

SAMPLE = Path(__file__).resolve().parents[1] / "sample_data"


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    """Every test starts from the demo defaults, whatever the shell exports."""
    monkeypatch.setattr(config, "ACCESS_TOKEN", "")
    monkeypatch.setattr(config, "DATA_KEY", "")
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", 60)
    monkeypatch.setattr(config, "LOGIN_LIMIT_PER_MIN", 10)
    from webapp import main
    main.sessions.clear()
    main.write_limiter.reset()
    main.login_limiter.reset()
    yield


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

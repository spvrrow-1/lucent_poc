# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Local web API: happy path and the local-only guards."""
import pytest
from fastapi.testclient import TestClient

from webapp.main import app


@pytest.fixture
def client(data_dir):
    return TestClient(app, base_url="http://127.0.0.1")


def test_health_reports_demo_mode(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["extraction"] == "demo"


def test_run_then_review(client, data_dir):
    rep = client.post("/api/run").json()
    assert rep["summary"]["missing"] == 3
    row = next(r for r in rep["rows"] if r["status"] == "needs-review")
    r = client.post(f"/api/review/{row['id']}", json={"decision": "confirmed", "note": "tip"})
    assert r.status_code == 200
    again = client.get("/api/report").json()
    assert next(x for x in again["rows"] if x["id"] == row["id"])["review"]["decision"] == "confirmed"


def test_review_rejects_bad_input(client):
    assert client.post("/api/review/not-an-id", json={"decision": "confirmed"}).status_code == 400
    assert client.post("/api/review/0123456789ab", json={"decision": "maybe"}).status_code == 422


def test_non_local_host_header_is_refused(data_dir):
    c = TestClient(app, base_url="http://evil.example")
    assert c.get("/api/health").status_code == 403


def test_cross_origin_post_is_refused(client):
    r = client.post("/api/run", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_upload_checks_type_and_strips_path(client, data_dir):
    r = client.post("/api/receipts", files={"file": ("../../evil.pdf", b"%PDF-1.4 x", "application/pdf")})
    assert r.status_code == 200 and r.json()["stored"] == "evil.pdf"
    assert (data_dir / "receipts" / "evil.pdf").is_file()
    assert client.post("/api/receipts", files={"file": ("x.pdf", b"MZ...", "application/pdf")}).status_code == 400
    assert client.post("/api/statements", files={"file": ("x.exe", b"1", "text/plain")}).status_code == 400


def test_security_headers_on_ui(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]

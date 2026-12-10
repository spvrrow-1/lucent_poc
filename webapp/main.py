# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Local web UI and JSON API for the reconciliation pass.

Single user, single machine. Requests to /api/ are refused unless they come
from the loopback interface, address the app by a local host name, and (when
a browser sends an Origin header) come from the same origin. That blocks other
machines on the network, DNS rebinding and cross-site form posts.

    uvicorn webapp.main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config      # noqa: E402
import pipeline    # noqa: E402

log = logging.getLogger("lucent")
STATIC = Path(__file__).resolve().parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
LOOPBACK_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]")

app = FastAPI(title="Lucent PoC", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def local_only(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        client = (getattr(request.client, "host", "") or "").lower()
        if client not in LOOPBACK_CLIENTS or (request.url.hostname or "") not in LOCAL_HOSTS:
            return JSONResponse({"detail": "Use the local app address."}, status_code=403)
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.url.netloc:
            return JSONResponse({"detail": "Cross-origin requests are not allowed."}, status_code=403)
    try:
        response = await call_next(request)
    except Exception:                                   # no stack traces to the client
        log.exception("request failed: %s", request.url.path)
        return JSONResponse({"detail": "Internal error, see the server log."}, status_code=500)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; style-src 'self'; script-src 'self'")
    return response


# ------------------------------------------------------------------ helpers

def _reviews_file() -> Path:
    return Path(config.DATA_DIR) / "reviews.json"


def _load_reviews() -> dict:
    path = _reviews_file()
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _with_reviews(report: dict) -> dict:
    reviews = _load_reviews()
    for row in report.get("rows", []):
        row["review"] = reviews.get(row["id"])
    return report


def _safe_filename(name: str, allowed: tuple[str, ...]) -> str:
    """Basename only, conservative character set, known extension."""
    base = Path((name or "").replace("\\", "/")).name
    base = _SAFE_NAME.sub("_", base).strip(" .")
    if not base or not base.lower().endswith(allowed):
        raise HTTPException(400, f"Allowed file types: {', '.join(allowed)}")
    return base[:120]


# ------------------------------------------------------------------ API

@app.get("/api/health")
def health():
    return {"ok": True, "extraction": "azure" if config.azure_enabled() else "demo",
            "data_dir": str(config.DATA_DIR)}


@app.post("/api/run")
def run_pass():
    report = pipeline.run(config.DATA_DIR)
    pipeline.save(report)
    return _with_reviews(report)


@app.get("/api/report")
def get_report():
    path = Path(config.REPORT_FILE)
    if not path.is_file():
        raise HTTPException(404, "No report yet. Start a run first.")
    return _with_reviews(json.loads(path.read_text(encoding="utf-8")))


class Review(BaseModel):
    decision: str = Field(pattern="^(confirmed|rejected)$")
    note: str = Field(default="", max_length=500)


@app.post("/api/review/{row_id}")
def review(row_id: str, body: Review):
    """A human confirms or rejects a proposed match. Stored next to the report;
    a later run keeps the decision because row ids are derived from the charge."""
    if not re.fullmatch(r"[0-9a-f]{12}", row_id):
        raise HTTPException(400, "Invalid row id")
    reviews = _load_reviews()
    reviews[row_id] = {"decision": body.decision, "note": body.note}
    path = _reviews_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(reviews, indent=2), encoding="utf-8")
    return {"id": row_id, **reviews[row_id]}


async def _store_upload(file: UploadFile, folder: Path, allowed: tuple[str, ...]) -> dict:
    name = _safe_filename(file.filename, allowed)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File too large")
    if name.lower().endswith(".pdf") and not data.startswith(b"%PDF-"):
        raise HTTPException(400, "Not a PDF file")
    folder.mkdir(parents=True, exist_ok=True)
    target = (folder / name).resolve()
    if target.parent != folder.resolve():
        raise HTTPException(400, "Invalid file name")
    target.write_bytes(data)
    return {"stored": name, "bytes": len(data)}


@app.post("/api/receipts")
async def upload_receipt(file: UploadFile = File(...)):
    return await _store_upload(file, Path(config.RECEIPTS_DIR), (".pdf", ".json"))


@app.post("/api/statements")
async def upload_statement(file: UploadFile = File(...)):
    return await _store_upload(file, Path(config.STATEMENTS_DIR), (".csv",))


# ------------------------------------------------------------------ UI

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")

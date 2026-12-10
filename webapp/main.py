# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Local web UI and JSON API for the reconciliation pass.

Single machine. Requests to /api/ are refused unless they come from the
loopback interface, address the app by a local host name, and (when a browser
sends an Origin header) come from the same origin. That blocks other machines
on the network, DNS rebinding and cross-site form posts.

Optional, from the environment:
  LUCENT_TOKEN      every /api/ call needs this token (browser: sign in once,
                    scripts: "Authorization: Bearer <token>")
  LUCENT_DATA_KEY   report, review decisions and cache are encrypted on disk
Endpoints that write or do work are rate limited per client.

    uvicorn webapp.main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import csv
import io
import logging
import re
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config      # noqa: E402
import pipeline    # noqa: E402
import storage     # noqa: E402
from bookkeeping.money import german_amount  # noqa: E402
from webapp import security  # noqa: E402

log = logging.getLogger("lucent")
STATIC = Path(__file__).resolve().parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
LOOPBACK_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_REQUEST = MAX_UPLOAD_BYTES + 64 * 1024        # file plus multipart overhead
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]")

# Paths that work without a token, so the browser can find out it has to sign in.
PUBLIC_API = {"/api/session", "/api/login", "/api/logout"}
UPLOAD_PATHS = {"/api/receipts", "/api/statements"}

sessions = security.Sessions()
write_limiter = security.RateLimiter(lambda: config.RATE_LIMIT_PER_MIN)
login_limiter = security.RateLimiter(lambda: config.LOGIN_LIMIT_PER_MIN)
_reviews_lock = threading.Lock()


@asynccontextmanager
async def lifespan(_app):
    security.validate_settings()
    yield


app = FastAPI(title="Lucent PoC", docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=lifespan)


def _limiter_for(request: Request):
    if request.method != "POST":
        return None
    return login_limiter if request.url.path == "/api/login" else write_limiter


def _origin(value: str) -> str:
    p = urlparse(value)
    return f"{p.scheme}://{p.netloc}"


def _authenticated(request: Request) -> bool:
    if not security.token_required():
        return True
    if security.token_matches(security.bearer_token(request.headers.get("authorization"))):
        return True
    return sessions.valid(request.cookies.get(security.SESSION_COOKIE))


def _secure_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; style-src 'self'; script-src 'self'; "
                                "frame-ancestors 'none'; form-action 'self'")
    if response.headers.get("content-type", "").startswith("application/json"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def _refuse(status: int, detail: str, headers=None):
    return _secure_headers(JSONResponse({"detail": detail}, status_code=status, headers=headers))


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/"):
        client = (getattr(request.client, "host", "") or "").lower()
        if client not in LOOPBACK_CLIENTS or (request.url.hostname or "") not in LOCAL_HOSTS:
            return _refuse(403, "Use the local app address.")
        origin = request.headers.get("origin")
        if origin and _origin(origin) != f"{request.url.scheme}://{request.url.netloc}":
            return _refuse(403, "Cross-origin requests are not allowed.")
        limiter = _limiter_for(request)
        if limiter is not None:
            wait = limiter.hit(client)
            if wait is not None:
                return _refuse(429, "Too many requests, try again shortly.",
                               {"Retry-After": str(int(wait) + 1)})
        if path not in PUBLIC_API and not _authenticated(request):
            return _refuse(401, "Sign in first.")
        if path in UPLOAD_PATHS:
            try:
                length = int(request.headers.get("content-length") or 0)
            except ValueError:
                return _refuse(400, "Invalid Content-Length")
            if length > MAX_UPLOAD_REQUEST:
                return _refuse(413, "File too large")
    try:
        response = await call_next(request)
    except Exception:                                   # no stack traces to the client
        log.exception("request failed: %s", path)
        return _refuse(500, "Internal error, see the server log.")
    return _secure_headers(response)


@app.exception_handler(storage.StorageError)
async def storage_error(_request: Request, exc: storage.StorageError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


# ------------------------------------------------------------------ helpers

def _reviews_file() -> Path:
    return Path(config.DATA_DIR) / "reviews.json"


def _load_reviews() -> dict:
    """Stored decisions. A file that cannot be read raises StorageError instead
    of being treated as empty, so the next write cannot wipe it."""
    data = storage.read_json(_reviews_file(), default={})
    if not isinstance(data, dict):
        raise storage.StorageError("reviews.json has an unexpected format.")
    return data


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
    if len(base) > 120:
        stem, dot, ext = base.rpartition(".")
        base = stem[:120 - len(ext) - 1] + dot + ext
    return base


def _csv_cell(value) -> str:
    """Text for a CSV cell that a spreadsheet will not run as a formula."""
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    if text and text[0] in "=+-@\t|%":
        text = "'" + text
    return text


# ------------------------------------------------------------------ session

class Login(BaseModel):
    token: str = Field(min_length=1, max_length=512)


@app.get("/api/session")
def session_state(request: Request):
    return {"auth_required": security.token_required(),
            "authenticated": _authenticated(request)}


@app.post("/api/login")
def login(body: Login, response: Response):
    if not security.token_required():
        raise HTTPException(400, "No access token is configured.")
    if not security.token_matches(body.token):
        raise HTTPException(401, "Wrong token.")
    response.set_cookie(security.SESSION_COOKIE, sessions.create(), httponly=True,
                        samesite="strict", path="/",
                        max_age=int(config.SESSION_HOURS * 3600))
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    sessions.drop(request.cookies.get(security.SESSION_COOKIE))
    response.delete_cookie(security.SESSION_COOKIE, path="/", httponly=True, samesite="strict")
    return {"ok": True}


# ------------------------------------------------------------------ API

@app.get("/api/health")
def health():
    return {"ok": True, "extraction": "azure" if config.azure_enabled() else "demo",
            "encryption": storage.encryption_enabled(),
            "auth": security.token_required(),
            "data_dir": str(config.DATA_DIR)}


@app.post("/api/demo")
def load_demo():
    """Copy the synthetic sample month into the data directory. Refused when
    the directory already holds other files, so demo receipts never mix with
    real ones."""
    other = pipeline.foreign_files(config.DATA_DIR)
    if other:
        raise HTTPException(409, f"The data directory already holds {len(other)} other "
                                 "file(s). Demo data only goes into an empty one.")
    return {"copied": pipeline.load_demo_data(config.DATA_DIR)}


@app.post("/api/run")
def run_pass():
    report = pipeline.run(config.DATA_DIR)
    pipeline.save(report)
    return _with_reviews(report)


@app.get("/api/report")
def get_report():
    report = pipeline.load(config.REPORT_FILE)
    if not isinstance(report, dict):
        raise HTTPException(404, "No report yet. Start a run first.")
    return _with_reviews(report)


EXPORT_COLUMNS = ["status", "date", "account", "amount_eur", "vendor", "descriptor",
                  "receipts", "suggested_names", "notes", "review", "review_note"]


@app.get("/api/export.csv")
def export_csv():
    """The charges of the last run as CSV (semicolon, UTF-8 with BOM, German
    decimal comma), the way a German spreadsheet opens it without import steps."""
    report = pipeline.load(config.REPORT_FILE)
    if not isinstance(report, dict):
        raise HTTPException(404, "No report yet. Start a run first.")
    report = _with_reviews(report)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(EXPORT_COLUMNS)
    for r in report.get("rows", []):
        review = r.get("review") or {}
        w.writerow([_csv_cell(r.get("status")), _csv_cell(r.get("date")),
                    _csv_cell(r.get("bucket")), german_amount(float(r.get("amount") or 0)),
                    _csv_cell(r.get("vendor")), _csv_cell(r.get("descriptor")),
                    _csv_cell(", ".join(r.get("files") or [])),
                    _csv_cell(", ".join(r.get("suggested_names") or [])),
                    _csv_cell(r.get("notes")), _csv_cell(review.get("decision")),
                    _csv_cell(review.get("note"))])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="lucent-report.csv"',
                             "Cache-Control": "no-store"})


class Review(BaseModel):
    decision: str = Field(pattern="^(confirmed|rejected)$")
    note: str = Field(default="", max_length=500)


@app.post("/api/review/{row_id}")
def review(row_id: str, body: Review):
    """A human confirms or rejects a proposed match. Stored next to the report;
    a later run keeps the decision because row ids are derived from the charge."""
    if not re.fullmatch(r"[0-9a-f]{12}", row_id):
        raise HTTPException(400, "Invalid row id")
    with _reviews_lock:
        reviews = _load_reviews()
        reviews[row_id] = {"decision": body.decision, "note": body.note}
        storage.write_json(_reviews_file(), reviews)
    return {"id": row_id, **reviews[row_id]}


async def _store_upload(file: UploadFile, folder: Path, allowed: tuple[str, ...]) -> dict:
    name = _safe_filename(file.filename, allowed)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File too large")
    if not data:
        raise HTTPException(400, "Empty file")
    if name.lower().endswith(".pdf") and not data.startswith(b"%PDF-"):
        raise HTTPException(400, "Not a PDF file")
    if name.lower().endswith(".json"):
        try:
            storage.decode(data, key="")
        except storage.StorageError:
            raise HTTPException(400, "Not a JSON file") from None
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

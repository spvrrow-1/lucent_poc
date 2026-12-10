# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Central configuration. Everything comes from environment variables.

No secrets are stored in the code or in the repository. Copy .env.example to
.env (ignored by git) or export the variables in your shell.
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# --- Data locations ---
# All runtime data (receipts, statement exports, the extraction cache, the
# reconciliation report) lives under one directory. Default: ./data
DATA_DIR = Path(os.environ.get("LUCENT_DATA_DIR") or (ROOT / "data")).resolve()
RECEIPTS_DIR = DATA_DIR / "receipts"        # PDFs, or *.json extraction results
STATEMENTS_DIR = DATA_DIR / "statements"    # bank / card CSV exports
CACHE_DIR = DATA_DIR / "cache"              # cached Document Intelligence results
REPORT_FILE = DATA_DIR / "reconciliation.json"

# Alias and ignore rules. Defaults are the small fictional seed lists in ./seeds.
VENDOR_ALIASES_CSV = Path(os.environ.get("LUCENT_VENDOR_ALIASES")
                          or (ROOT / "seeds" / "vendor_aliases.csv"))
IGNORE_RULES_CSV = Path(os.environ.get("LUCENT_IGNORE_RULES")
                        or (ROOT / "seeds" / "ignore_rules.csv"))

# --- Azure AI Document Intelligence (optional) ---
# Without an endpoint the app runs in demo mode: receipts are read from
# pre-extracted JSON files next to the PDFs (see sample_data/receipts).
DI_ENDPOINT = os.environ.get("DI_ENDPOINT", "")   # e.g. https://<resource>.cognitiveservices.azure.com/
DI_KEY = os.environ.get("DI_KEY", "")            # optional; Entra ID token is used when empty
DI_API_VERSION = os.environ.get("DI_API_VERSION", "2024-11-30")


def azure_enabled() -> bool:
    return bool(DI_ENDPOINT)


# --- Matching behaviour ---
# Extraction confidence below this marks a match "needs-review".
CONFIDENCE_THRESHOLD = float(os.environ.get("CONFIDENCE_THRESHOLD", "0.85"))

# A charge whose descriptor contains one of these words is treated as an employee
# REIMBURSEMENT (one transfer covering several receipts). The engine then bundles the
# unmatched receipts that name the same person and whose amounts SUM to the charge.
REIMBURSEMENT_KEYWORDS = [
    "trip expense", "trip expenses", "expense", "expenses", "spesen", "reisekosten",
    "auslagen", "erstattung", "reimburs", "travel expense",
]

# Names under which YOUR company issues invoices. A document that names one of
# these as the seller is an outgoing invoice and never enters the matching pool.
OWN_COMPANY_NAMES = [n.strip().lower() for n in
                     os.environ.get("LUCENT_OWN_COMPANY", "Example Consulting GmbH").split(",")
                     if n.strip()]

# --- Web server ---
HOST = os.environ.get("LUCENT_HOST", "127.0.0.1")
PORT = int(os.environ.get("LUCENT_PORT", "8000"))

# Optional access token. Empty (the default) keeps the demo open on 127.0.0.1.
# When set, every /api/ call needs it: the browser signs in once and gets a
# session cookie, scripts send "Authorization: Bearer <token>".
ACCESS_TOKEN = os.environ.get("LUCENT_TOKEN", "")
MIN_TOKEN_LENGTH = 16
SESSION_HOURS = float(os.environ.get("LUCENT_SESSION_HOURS", "12"))

# Requests per minute and client for the endpoints that write or do work
# (run, review, uploads, demo). Sign-in attempts have their own, lower limit.
RATE_LIMIT_PER_MIN = int(os.environ.get("LUCENT_RATE_LIMIT_PER_MIN", "60"))
LOGIN_LIMIT_PER_MIN = int(os.environ.get("LUCENT_LOGIN_LIMIT_PER_MIN", "10"))

# Optional encryption at rest for what the app writes itself: the extraction
# cache, the report and the review decisions. A Fernet key, see README.
DATA_KEY = os.environ.get("LUCENT_DATA_KEY", "")

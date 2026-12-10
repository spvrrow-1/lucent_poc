# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Receipt extraction: Azure AI Document Intelligence, or a local demo mode.

Azure mode (DI_ENDPOINT set): a thin REST wrapper around the prebuilt-invoice
model. Submit bytes, poll, pull the fields the matcher relies on:
  amount = InvoiceTotal ONLY (never AmountDue),
  vendor = VendorName -> fallback VendorAddressRecipient,
  date   = InvoiceDate (tie-breaker), id = InvoiceId.
Results are cached by content hash under DATA_DIR/cache, so a receipt that
waits a month for its statement is not sent to the service again.

Demo mode (no DI_ENDPOINT): nothing leaves the machine.
  1. A JSON file next to the PDF (same name, .json) is read as the service's
     analyzeResult. sample_data/receipts ships such pre-extracted examples.
  2. Otherwise the PDF text layer is read with pypdf and a small regex
     fallback guesses vendor, date and total. Its confidence is set low on
     purpose, so every match built on it lands in needs-review.
"""

import hashlib
import json
import re
import time
from pathlib import Path

import config
from matcher import Invoice

_cred = None


def _di_headers(extra=None):
    """Prefer an Entra ID token (no stored secret). Falls back to an API key
    only if DI_KEY is explicitly set in the environment."""
    h = {}
    if config.DI_KEY:
        h["Ocp-Apim-Subscription-Key"] = config.DI_KEY
    else:
        global _cred
        if _cred is None:
            # Imported lazily: azure-identity is only needed in Azure mode.
            from azure.identity import DefaultAzureCredential
            _cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)
        tok = _cred.get_token("https://cognitiveservices.azure.com/.default")
        h["Authorization"] = f"Bearer {tok.token}"
    if extra:
        h.update(extra)
    return h


def _text_tokens(text: str):
    """Lower-cased alphabetic words (>=4 chars) from the invoice text, used to link a
    receipt to a reimbursement transfer by the employee name printed on it.
    Capped to keep the cache small."""
    return sorted({w for w in re.findall(r"[a-zäöüß]{4,}", (text or "").lower())})[:120]


def _ref_tokens(text: str):
    """Distinctive tokens from the invoice text (invoice numbers, references) used
    for reference-based matching. Keep tokens that look like document numbers: at
    least 7 alphanumerics, containing BOTH a letter and a digit (so dates, tax IDs
    and pure-digit noise are excluded). e.g. 'INV-2026-0042', 'RE2026000017'."""
    toks = set()
    for m in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/]{5,}", text or ""):
        alnum = re.sub(r"[^A-Za-z0-9]", "", m)
        if len(alnum) >= 7 and any(c.isdigit() for c in alnum) and any(c.isalpha() for c in alnum):
            toks.add(m)
    return sorted(toks)


def _parse_money(tok: str):
    """Parse a money token in either German (1.234,56 / 11,49) or English
    (1,234.56 / 11.49) format -> float."""
    s = tok.strip().replace(" ", "")
    if not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:[.,]\d{3})+)[.,]\d{2}", s):
        return None
    if "," in s and "." in s:
        # the LAST separator is the decimal point
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    # else: only '.' present -> already a decimal point
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def _eur_amounts(text: str):
    """EUR money amounts in the invoice text, explicitly tagged EUR or €, accepting
    BOTH German (11,49) and English (€11.49) decimals. Used to match/disambiguate when
    Document Intelligence can't read the total (some receipts write '€11.49' with a dot). Requires a 2-decimal number with an EUR/€ tag, so plain unit
    prices and foreign-currency totals are excluded. Returns positive amounts."""
    num = r"\d{1,3}(?:[.\s]\d{3})*[.,]\d{2}|\d+[.,]\d{2}"
    out = set()
    for m in re.findall(rf"(?:EUR|€)\s*({num})|({num})\s*(?:EUR|€)", text or "", re.I):
        v = _parse_money(m[0] or m[1])
        if v and v > 0:
            out.add(v)
    return sorted(out)


def _doc_pages(doc: dict):
    """1-based page numbers a single detected document spans. Prefer the
    document-level boundingRegions; fall back to scanning its fields'
    boundingRegions; returns sorted unique page numbers ([] if none found)."""
    pages = set()
    for br in doc.get("boundingRegions") or []:
        pn = br.get("pageNumber")
        if isinstance(pn, int):
            pages.add(pn)
    if not pages:
        def scan(o):
            if isinstance(o, dict):
                for br in o.get("boundingRegions") or []:
                    pn = br.get("pageNumber")
                    if isinstance(pn, int):
                        pages.add(pn)
                for v in o.values():
                    scan(v)
            elif isinstance(o, list):
                for v in o:
                    scan(v)
        scan(doc.get("fields", {}))
    return sorted(pages)


def _field_currency(fields: dict, name: str):
    """The ISO currency code for a money field, or "" if absent."""
    f = fields.get(name) or {}
    return (f.get("valueCurrency") or {}).get("currencyCode", "") or ""


def _field_value_and_conf(fields: dict, name: str):
    f = fields.get(name)
    if not f:
        return None, 0.0
    conf = f.get("confidence", 0.0)
    if "valueCurrency" in f:
        # The currency code is read separately by _field_currency(), so a
        # foreign-currency total is never compared against a EUR charge.
        return f["valueCurrency"].get("amount"), conf
    if "valueDate" in f:
        return f.get("valueDate"), conf
    if "valueString" in f:
        return f.get("valueString"), conf
    return f.get("content"), conf


def _analyze_remote(file_bytes: bytes, source_file: str) -> dict:
    """The raw analyzeResult from prebuilt-invoice."""
    import requests                      # only needed in Azure mode
    base = config.DI_ENDPOINT.rstrip("/")
    url = (f"{base}/documentintelligence/documentModels/"
           f"prebuilt-invoice:analyze?api-version={config.DI_API_VERSION}")
    resp = requests.post(url, headers=_di_headers({"Content-Type": "application/octet-stream"}),
                         data=file_bytes, timeout=60)
    resp.raise_for_status()
    op_location = resp.headers["Operation-Location"]

    poll_headers = _di_headers()
    for _ in range(30):
        time.sleep(2)
        pr = requests.get(op_location, headers=poll_headers, timeout=30)
        pr.raise_for_status()
        body = pr.json()
        status = body.get("status")
        if status == "succeeded":
            return body.get("analyzeResult", {})
        if status == "failed":
            raise RuntimeError(f"DI analysis failed for {source_file}")
    raise TimeoutError(f"DI analysis timed out for {source_file}")


def _cached_remote(file_bytes: bytes, source_file: str) -> dict:
    """Azure result, cached by SHA-256 of the file bytes."""
    digest = hashlib.sha256(file_bytes).hexdigest()
    path = Path(config.CACHE_DIR) / f"{digest}.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    result = _analyze_remote(file_bytes, source_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result), encoding="utf-8")
    return result


# ------------------------------------------------------------------ demo mode

_DATE_PATTERNS = [
    (r"\b(\d{4})-(\d{2})-(\d{2})\b", ("y", "m", "d")),
    (r"\b(\d{2})\.(\d{2})\.(\d{4})\b", ("d", "m", "y")),
]
_TOTAL_RE = re.compile(
    r"(?:gesamtbetrag|gesamt|summe|total|zu zahlen|betrag)\D{0,20}?"
    r"(\d{1,3}(?:[.\s]\d{3})*[.,]\d{2}|\d+[.,]\d{2})", re.I)


def _local_analyze(file_bytes: bytes) -> dict:
    """Very small offline fallback: PDF text layer + regex. Returns an
    analyzeResult-shaped dict with deliberately low confidence."""
    import io
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(file_bytes))
    text = "\n".join((p.extract_text() or "") for p in reader.pages)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    fields = {}
    if lines:
        fields["VendorName"] = {"valueString": lines[0], "confidence": 0.5}
    for rx, order in _DATE_PATTERNS:
        m = re.search(rx, text)
        if m:
            parts = dict(zip(order, m.groups()))
            fields["InvoiceDate"] = {"valueDate": f"{parts['y']}-{parts['m']}-{parts['d']}",
                                     "confidence": 0.5}
            break
    m = _TOTAL_RE.search(text)
    if m:
        amount = _parse_money(m.group(1))
        if amount is not None:
            fields["InvoiceTotal"] = {"valueCurrency": {"amount": amount, "currencyCode": "EUR"},
                                      "confidence": 0.5}
    return {"content": text, "pages": [{}] * len(reader.pages),
            "documents": [{"fields": fields}] if fields else []}


def analyze_raw(file_bytes: bytes, source_file: str, sidecar: Path = None) -> dict:
    """analyzeResult for one file: sidecar JSON, Azure, or the local fallback."""
    if sidecar is not None and Path(sidecar).is_file():
        data = json.loads(Path(sidecar).read_text(encoding="utf-8"))
        return data.get("analyzeResult", data)
    if config.azure_enabled():
        return _cached_remote(file_bytes, source_file)
    return _local_analyze(file_bytes)


def analyze_invoices(file_bytes: bytes, source_file: str, sidecar: Path = None):
    """Extract the invoice fields from the raw analysis."""
    return invoices_from_analyze(analyze_raw(file_bytes, source_file, sidecar), source_file)


def invoices_from_analyze(analyze: dict, source_file: str):
    """Parse cached or new service output without changing matching field semantics."""
    docs = analyze.get("documents", [])
    total_pages = len(analyze.get("pages", [])) or 1
    content = analyze.get("content", "") or ""
    ref_tokens = _ref_tokens(content)
    eur_amounts = _eur_amounts(content)
    text_tokens = _text_tokens(content)
    all_pages = list(range(1, total_pages + 1))

    def _mk(doc, pages, doc_index, doc_count):
        fields = doc.get("fields", {}) if doc else {}
        total, total_conf = _field_value_and_conf(fields, "InvoiceTotal")
        vendor, vendor_conf = _field_value_and_conf(fields, "VendorName")
        if not vendor:
            vendor, vendor_conf = _field_value_and_conf(fields, "VendorAddressRecipient")
        inv_date, _ = _field_value_and_conf(fields, "InvoiceDate")
        inv_id, _ = _field_value_and_conf(fields, "InvoiceId")
        return Invoice(
            source_file=source_file, vendor=vendor or "",
            currency=_field_currency(fields, "InvoiceTotal"),
            amount=round(float(total), 2) if total is not None else None,
            invoice_date=(inv_date or ""),
            confidence=min(total_conf or 0.0, vendor_conf or 0.0),
            invoice_id=(inv_id or ""), pages=pages, doc_index=doc_index,
            doc_count=doc_count, source_pages_total=total_pages,
            ref_tokens=ref_tokens, amount_candidates=eur_amounts, text_tokens=text_tokens)

    # Only treat the file as a multi-invoice stack when 2+ detected documents EACH
    # have their own InvoiceTotal. A single invoice that DI happens to segment across
    # pages (total on p2, customer no. on p3 - common for telecom bills) has only one total, so
    # it is kept WHOLE (doc_count=1, all pages) and never page-split -> no lost pages.
    docs_with_total = [d for d in docs
                       if _field_value_and_conf(d.get("fields", {}), "InvoiceTotal")[0] is not None]
    if len(docs_with_total) >= 2:
        return [_mk(doc, _doc_pages(doc) or all_pages, idx, len(docs_with_total))
                for idx, doc in enumerate(docs_with_total)]
    # Several receipts on ONE physical page - either an IMAGE (scan/photo) or a
    # SINGLE-PAGE PDF - where DI detected 2+ documents. Emit one entry per detected
    # document, INCLUDING any DI could not total, so each receipt matches its own
    # charge (by an exact EUR amount read from the page text, or vendor name) instead
    # of the no-total ones being discarded (two café receipts scanned on one page,
    # where only one got an InvoiceTotal and the other was dropped). The
    # whole page is filed per match (no cropping). A MULTI-PAGE PDF is NOT expanded
    # here - a single invoice DI segments across pages must stay
    # whole, so it keeps the single-document collapse below.
    is_pdf = (source_file or "").lower().endswith(".pdf")
    if len(docs) >= 2 and (not is_pdf or total_pages == 1):
        return [_mk(doc, all_pages, idx, len(docs)) for idx, doc in enumerate(docs)]
    # single invoice (possibly multi-page): file the whole document, no split
    only = docs_with_total[0] if docs_with_total else (docs[0] if docs else {})
    return [_mk(only, all_pages, 0, 1)]


def analyze_invoice(file_bytes: bytes, source_file: str) -> Invoice:
    """Backwards-compatible single-invoice helper: returns the first detected
    invoice (or an empty Invoice if none). Prefer analyze_invoices()."""
    invs = analyze_invoices(file_bytes, source_file)
    return invs[0] if invs else Invoice(source_file=source_file, vendor="", amount=None, invoice_date="")

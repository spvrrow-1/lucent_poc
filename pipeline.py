# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""One reconciliation pass over a data directory.

    receipts/   *.pdf (optionally with a same-named *.json extraction result)
                *.json on their own (pre-extracted receipts, demo mode)
    statements/ *.csv bank or card exports (Amex, Visa, Giro layouts)

Steps: extract receipts -> drop non-invoices (classifier gate) -> parse
statement lines -> drop lines covered by an ignore rule -> name vendors by
alias -> match charges to receipts -> report what is found, what needs a
human, and which charges have no receipt at all.

Nothing is moved or renamed. The report suggests a filename per match; a human
decides. Run:  python pipeline.py --data-dir sample_data
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import config
import di_client
import storage
from bookkeeping.classifier import classify
from charges_parser import parse_any
from ignore_rules import from_record, reason_for
from matcher import match
from naming import build_filename, resolve_collision


# ------------------------------------------------------------------ rule lists

def load_aliases(path=None):
    """(keyword_lower, canonical, expense_type, needs_receipt) rows."""
    rows = []
    with open(path or config.VENDOR_ALIASES_CSV, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            kw = (r.get("DescriptorKeyword") or "").strip().lower()
            if kw:
                rows.append((kw, r.get("CanonicalName", ""), r.get("ExpenseType", ""),
                             r.get("NeedsReceipt", "Yes")))
    return rows


def load_ignore_rules(path=None):
    with open(path or config.IGNORE_RULES_CSV, encoding="utf-8-sig", newline="") as f:
        return [from_record(r) for r in csv.DictReader(f)]


# ------------------------------------------------------------------ inputs

def _receipt_files(receipts_dir: Path):
    """(source_name, bytes_or_None, sidecar_json_or_None) per receipt."""
    if not receipts_dir.is_dir():
        return []
    out = []
    pdfs = sorted(p for p in receipts_dir.iterdir() if p.suffix.lower() == ".pdf")
    for pdf in pdfs:
        sidecar = pdf.with_suffix(".json")
        out.append((pdf.name, pdf.read_bytes(), sidecar if sidecar.is_file() else None))
    pdf_stems = {p.stem for p in pdfs}
    for js in sorted(p for p in receipts_dir.iterdir() if p.suffix.lower() == ".json"):
        if js.stem not in pdf_stems:
            out.append((js.name, None, js))
    return out


def load_receipts(receipts_dir: Path, summary: dict):
    """Extract every receipt and keep only documents that look like invoices."""
    pool = []
    for name, data, sidecar in _receipt_files(receipts_dir):
        try:
            if data is None:
                raw = json.loads(sidecar.read_text(encoding="utf-8"))
                invs = di_client.invoices_from_analyze(raw.get("analyzeResult", raw), name)
            else:
                invs = di_client.analyze_invoices(data, name, sidecar)
        except Exception as e:                       # one bad file must not stop the pass
            summary["errors"].append({"file": name, "error": str(e)[:200]})
            continue
        for inv in invs:
            if inv.amount is None and not inv.ref_tokens and len((inv.vendor or "").strip()) <= 3:
                summary["errors"].append({"file": name, "error": "nothing to match on"})
                continue
            cls = classify(filename=name, text=" ".join(inv.text_tokens or []),
                           di_vendor=inv.vendor, di_total=inv.amount,
                           di_invoice_id=inv.invoice_id)
            if not cls.enters_pool:
                summary["gated"].append({"file": name, "type": cls.doc_type.value,
                                         "confidence": cls.confidence, "why": cls.reasons})
                continue
            pool.append(inv)
    return pool


def _statement_month(parsed):
    """Modal 'YYYY-MM' of one export, so 1st/2nd-of-month spillover charges stay
    with the statement they were billed on."""
    months = Counter(c.charge_date[:7] for c in parsed)
    return months.most_common(1)[0][0] if months else ""


def load_charges(statements_dir: Path, rules, summary: dict):
    charges, ignored = [], []
    if not statements_dir.is_dir():
        return charges, ignored
    for path in sorted(statements_dir.glob("*.csv")):
        parsed = parse_any(str(path))
        if not parsed:
            summary["errors"].append({"file": path.name, "error": "unknown CSV format or no charges"})
            continue
        month = _statement_month(parsed)
        for c in parsed:
            c.statement_month = month
            reason = reason_for(c, rules)
            if reason:
                ignored.append({"date": c.charge_date, "bucket": c.bucket, "amount": c.amount,
                                "descriptor": c.descriptor, "reason": reason})
            else:
                charges.append(c)
    return charges, ignored


# ------------------------------------------------------------------ the pass

def _row_id(c) -> str:
    key = f"{c.bucket}|{c.charge_date}|{c.amount:.2f}|{c.descriptor}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def run(data_dir=None, aliases_csv=None, ignore_csv=None) -> dict:
    data_dir = Path(data_dir or config.DATA_DIR)
    summary = {"errors": [], "gated": []}
    aliases = load_aliases(aliases_csv)
    rules = load_ignore_rules(ignore_csv)

    invoices = load_receipts(data_dir / "receipts", summary)
    charges, ignored = load_charges(data_dir / "statements", rules, summary)
    results = match(charges, invoices, aliases, config.CONFIDENCE_THRESHOLD)

    rows, names = [], set()
    for r in results:
        c = r.charge
        bundle = r.invoices or ([r.invoice] if r.invoice else [])
        suggested = []
        for inv in bundle:
            amount = c.amount if len(bundle) == 1 else (inv.amount or 0.0)
            fname = resolve_collision(build_filename(c.charge_date, r.canonical_vendor, amount), names)
            names.add(fname)
            suggested.append(fname)
        rows.append({
            "id": _row_id(c), "date": c.charge_date, "bucket": c.bucket,
            "statement_month": c.statement_month, "amount": c.amount,
            "descriptor": c.descriptor, "vendor": r.canonical_vendor,
            "expense_type": r.expense_type, "status": r.status,
            "files": [i.source_file for i in bundle], "suggested_names": suggested,
            "notes": r.notes,
        })

    unmatched = [{"file": i.source_file, "vendor": i.vendor, "amount": i.amount,
                  "date": i.invoice_date} for i in invoices if not i.used]
    counts = Counter(row["status"] for row in rows)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "extraction": "azure" if config.azure_enabled() else "demo",
        "summary": {"receipts": len(invoices), "charges": len(charges),
                    "ignored": len(ignored), "found": counts.get("found", 0),
                    "needs_review": counts.get("needs-review", 0),
                    "missing": counts.get("missing", 0),
                    "unmatched_receipts": len(unmatched)},
        "rows": rows,
        "missing_invoices": [row for row in rows if row["status"] == "missing"],
        "unmatched_receipts": unmatched,
        "ignored": ignored,
        "gated": summary["gated"],
        "errors": summary["errors"],
    }
    return report


def save(report: dict, path=None) -> Path:
    """Write the report. Encrypted when LUCENT_DATA_KEY is set (see storage.py)."""
    return storage.write_json(Path(path or config.REPORT_FILE), report)


def load(path=None):
    """The last saved report, or None if there is none yet."""
    return storage.read_json(Path(path or config.REPORT_FILE))


# ------------------------------------------------------------------ demo data

SAMPLE_DIR = Path(__file__).resolve().parent / "sample_data"


def load_demo_data(data_dir=None) -> int:
    """Copy the synthetic sample receipts and statements into the data
    directory. Returns the number of files copied."""
    data_dir = Path(data_dir or config.DATA_DIR)
    copied = 0
    for sub in ("receipts", "statements"):
        target = data_dir / sub
        target.mkdir(parents=True, exist_ok=True)
        for f in sorted((SAMPLE_DIR / sub).iterdir()):
            if f.is_file():
                shutil.copy2(f, target / f.name)
                copied += 1
    return copied


def foreign_files(data_dir=None) -> list:
    """Files in receipts/ and statements/ that are not part of the sample set."""
    data_dir = Path(data_dir or config.DATA_DIR)
    out = []
    for sub in ("receipts", "statements"):
        sample = {f.name for f in (SAMPLE_DIR / sub).iterdir()}
        folder = data_dir / sub
        if folder.is_dir():
            out.extend(f"{sub}/{f.name}" for f in sorted(folder.iterdir())
                       if f.is_file() and f.name not in sample)
    return out


def _print(report: dict):
    s = report["summary"]
    print(f"extraction: {report['extraction']}")
    print("receipts {receipts} | charges {charges} | ignored {ignored} | found {found} | "
          "needs-review {needs_review} | missing {missing} | unmatched receipts "
          "{unmatched_receipts}".format(**s))
    for row in report["rows"]:
        target = ", ".join(row["suggested_names"]) or "-"
        print(f"  {row['status']:<13} {row['date']}  {row['amount']:>9.2f}  "
              f"{row['vendor'][:28]:<28} {target}")
    if report["missing_invoices"]:
        print("\nMissing invoices:")
        for row in report["missing_invoices"]:
            print(f"  {row['date']}  EUR {row['amount']:.2f}  {row['descriptor']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", default=None, help="defaults to LUCENT_DATA_DIR or ./data")
    ap.add_argument("--out", default=None, help="where to write the JSON report")
    args = ap.parse_args()
    rep = run(args.data_dir)
    _print(rep)
    print(f"\nreport: {save(rep, args.out)}")

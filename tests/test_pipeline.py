# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""End-to-end pass over the synthetic sample data (demo mode, no network)."""
import io

from reportlab.pdfgen import canvas

import di_client
import pipeline


def _by_vendor(report):
    out = {}
    for row in report["rows"]:
        out.setdefault(row["vendor"], []).append(row)
    return out


def test_sample_month_end_to_end(data_dir):
    rep = pipeline.run(data_dir)
    s = rep["summary"]
    assert rep["extraction"] == "demo"
    assert (s["receipts"], s["charges"], s["ignored"]) == (10, 11, 2)
    assert (s["found"], s["needs_review"], s["missing"]) == (7, 1, 3)

    rows = _by_vendor(rep)
    assert rows["Trattoria Sole"][0]["status"] == "needs-review"
    assert {r["files"][0] for r in rows["Kaffeebar Bohne"]} == {
        "07_kaffeebar_bohne_amex.pdf", "08_kaffeebar_bohne_visa.pdf"}
    assert rows["Max Muster (contractor)"][0]["files"] == ["03_max_muster_2026-02.pdf"]
    assert len(rows["Anna Probst Reisekosten"][0]["files"]) == 2

    missing = {r["vendor"] for r in rep["missing_invoices"]}
    assert missing == {"Tankstelle Nord", "Stadtwerke Musterstadt", "DevTools Example Inc"}
    assert [u["file"] for u in rep["unmatched_receipts"]] == ["04_max_muster_2026-03.pdf"]
    assert rows["Beispiel Telekom AG"][0]["suggested_names"] == [
        "2026.03.05_Beispiel Telekom AG_IN_EUR 49,99.pdf"]


def test_report_is_written(data_dir):
    path = pipeline.save(pipeline.run(data_dir))
    assert path.is_file() and path.parent == data_dir


def _pdf_bytes(lines):
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 800
    for line in lines:
        c.drawString(40, y, line)
        y -= 16
    c.save()
    return buf.getvalue()


def test_offline_fallback_reads_pdf_text_with_low_confidence(data_dir):
    data = _pdf_bytes(["Papier & Co KG", "Rechnung 07.03.2026", "Gesamtbetrag 18,50 EUR"])
    inv = di_client.analyze_invoices(data, "papier.pdf")[0]
    assert (inv.vendor, inv.amount, inv.invoice_date) == ("Papier & Co KG", 18.50, "2026-03-07")
    assert inv.confidence < 0.85          # always needs a human


def test_unreadable_receipt_is_reported_not_fatal(data_dir):
    (data_dir / "receipts" / "broken.pdf").write_bytes(b"%PDF-1.4 not really a pdf")
    rep = pipeline.run(data_dir)
    assert any(e["file"] == "broken.pdf" for e in rep["errors"])
    assert rep["summary"]["found"] == 7


def test_azure_mode_is_called_once_per_file_then_cached(data_dir, monkeypatch):
    import config
    calls = []
    fake = {"content": "Rechnung Gesamtbetrag", "pages": [{}], "documents": [{"fields": {
        "VendorName": {"valueString": "CloudHost Example Ltd", "confidence": 0.99},
        "InvoiceTotal": {"valueCurrency": {"amount": 29.0, "currencyCode": "EUR"}, "confidence": 0.99}}}]}
    monkeypatch.setattr(config, "DI_ENDPOINT", "https://example.invalid/")
    monkeypatch.setattr(di_client, "_analyze_remote", lambda data, name: calls.append(name) or fake)
    for _ in range(2):
        inv = di_client.analyze_invoices(b"%PDF-1.4 bytes", "cloudhost.pdf")[0]
    assert calls == ["cloudhost.pdf"]
    assert (inv.vendor, inv.amount, inv.currency) == ("CloudHost Example Ltd", 29.0, "EUR")
    assert any((data_dir / "cache").iterdir())

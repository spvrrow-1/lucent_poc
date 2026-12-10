# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Offline fallback: dates, totals, vendor and invoice number from PDF text.

The cases are generated from a few lists so every format is checked against
many values. All names and amounts are invented.
"""
import io
import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from reportlab.pdfgen import canvas

import config
import di_client
import offline_extract as ox
import pipeline

SAMPLE = Path(__file__).resolve().parents[1] / "sample_data"

# ------------------------------------------------------------------ dates

DATES = [date(2026, 1, 1), date(2026, 1, 31), date(2026, 2, 28), date(2024, 2, 29),
         date(2026, 3, 7), date(2026, 4, 30), date(2026, 5, 15), date(2026, 6, 1),
         date(2026, 7, 4), date(2026, 8, 31), date(2026, 9, 9), date(2026, 10, 10),
         date(2026, 11, 11), date(2026, 12, 24), date(2026, 12, 31), date(2025, 3, 3),
         date(2027, 6, 30), date(2030, 1, 2), date(2001, 10, 5), date(2099, 12, 31),
         date(2026, 1, 12), date(2026, 12, 1), date(2026, 5, 6), date(2026, 6, 5)]
DE_MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember"]
EN_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December"]
DATE_FORMATS = {
    "iso": lambda d: d.isoformat(),
    "de": lambda d: d.strftime("%d.%m.%Y"),
    "de_unpadded": lambda d: f"{d.day}.{d.month}.{d.year}",
    "de_short_year": lambda d: d.strftime("%d.%m.%y"),
    "slash_dmy": lambda d: d.strftime("%d/%m/%Y"),
    "de_month_name": lambda d: f"{d.day}. {DE_MONTHS[d.month - 1]} {d.year}",
    "en_day_month": lambda d: f"{d.day} {EN_MONTHS[d.month - 1][:3]} {d.year}",
    "en_month_day": lambda d: f"{EN_MONTHS[d.month - 1]} {d.day}, {d.year}",
}
DATE_CASES = [pytest.param(fmt(d), d.isoformat(), id=f"{name}-{d.isoformat()}")
              for name, fmt in DATE_FORMATS.items() for d in DATES]


@pytest.mark.parametrize("printed,expected", DATE_CASES)
def test_date_formats(printed, expected):
    text = f"Beispiel Laden GmbH\nRechnungsdatum: {printed}\nGesamtbetrag 12,34 EUR"
    assert ox.find_date(text) == expected


@pytest.mark.parametrize("printed", [
    "31.02.2026", "30.02.2026", "00.01.2026", "32.12.2026", "15.13.2026", "2026-13-01",
    "2026-00-10", "29.02.2025", "01.01.1899", "31/04/2026", "31. April 2026", "Feb 30, 2026",
])
def test_impossible_dates_are_dropped(printed):
    assert ox.find_date(f"Rechnungsdatum {printed}") is None


@pytest.mark.parametrize("text,expected", [
    ("Fällig am 30.04.2026\nRechnungsdatum 01.04.2026", "2026-04-01"),
    ("Zahlbar bis 15.05.2026\nDatum: 02.05.2026", "2026-05-02"),
    ("Leistungszeitraum 01.03.2026 - 31.03.2026\nRechnungsdatum 05.04.2026", "2026-04-05"),
    ("Due date: 2026-07-31\nInvoice date: 2026-07-01", "2026-07-01"),
    ("Kassenbon\n12.03.2026 09:14\nTotal 4,20 EUR", "2026-03-12"),
    ("Lieferdatum 03.03.2026\n04.03.2026", "2026-03-04"),
    ("Fällig am 30.04.2026", "2026-04-30"),
    ("Service period March 2026\nDate 7 Mar 2026", "2026-03-07"),
    ("Gültig bis 31.12.2027\nBeleg 01.02.2026", "2026-02-01"),
    ("Version 1.2.3\nRechnungsdatum 03.02.2026", "2026-02-03"),
])
def test_invoice_date_beats_due_and_period_dates(text, expected):
    assert ox.find_date(text) == expected


@pytest.mark.parametrize("text", ["", "Rechnung", "Total 12,50 EUR", "Kundennummer 100200",
                                  "Tel. 089 1234567", "Betrag 1.234,56"])
def test_no_date_means_none(text):
    assert ox.find_date(text) is None


# ------------------------------------------------------------------ amounts

VALUES = [0.01, 0.99, 1.0, 4.2, 9.99, 12.8, 18.5, 23.4, 46.0, 49.99, 65.3, 84.9, 99.99, 100.0,
          120.0, 999.99, 1000.0, 1234.56, 2400.0, 9999.99, 10000.01, 12345.67, 99999.0,
          123456.78, 999999.99, 5000.5, 7.07, 300.03, 1001.1, 47.87]


def _fmt(value, style):
    whole, cents = f"{value:.2f}".split(".")
    groups = f"{int(whole):,}".split(",")
    if style == "de":
        return ".".join(groups) + "," + cents
    if style == "en":
        return ",".join(groups) + "." + cents
    if style == "ch":
        return "'".join(groups) + "." + cents
    if style == "space":
        return " ".join(groups) + "," + cents
    if style == "plain_de":
        return whole + "," + cents
    return whole + "." + cents                     # plain_en


AMOUNT_STYLES = ["de", "en", "ch", "space", "plain_de", "plain_en"]
AMOUNT_CASES = sorted({(_fmt(v, s), v) for v in VALUES for s in AMOUNT_STYLES})


@pytest.mark.parametrize("token,expected", [pytest.param(t, v, id=t) for t, v in AMOUNT_CASES])
def test_parse_amount_formats(token, expected):
    assert ox.parse_amount(token) == expected


@pytest.mark.parametrize("token", [
    "", "abc", "12", "12,5", "12.505", "1,234,56", "1.234.56,00x", "-12,50", "12,50-",
    "1.23,45", "12 34", "1,2345.00", "EUR", "1.000.000", "١٢٫٥٠", "12,,50", ",50", ".50",
    "1.234,5", "1'23.45",
])
def test_parse_amount_rejects(token):
    assert ox.parse_amount(token) is None


CURRENCIES = [("EUR", "{} EUR", "de"), ("EUR", "€ {}", "de"), ("CHF", "CHF {}", "de"),
              ("USD", "${}", "en"), ("GBP", "£{}", "en")]
TOTAL_VALUES = [4.2, 12.8, 46.0, 49.99, 65.3, 84.9, 120.0, 999.99, 1234.56, 2400.0,
                10000.01, 123456.78]


def _doc(layout, value, cur_fmt, style):
    money = lambda v: cur_fmt.format(_fmt(v, style))      # noqa: E731
    sub, tax = round(value / 1.19, 2), round(value - value / 1.19, 2)
    head = ["Beispiel Handel GmbH", "Rechnung R-1001", "Datum 07.03.2026"]
    if layout == "same_line":
        body = [f"Zwischensumme {money(sub)}", f"MwSt 19% {money(tax)}",
                f"Gesamtbetrag {money(value)}", f"Gegeben {money(value + 50)}",
                f"Rückgeld {money(50)}"]
    elif layout == "next_line":
        body = [f"Netto {money(sub)}", f"USt {money(tax)}", "Summe", money(value)]
    else:                                                   # label with colon, tip after
        body = [f"Subtotal: {money(sub)}", f"Tax: {money(tax)}", f"Total: {money(value)}",
                f"Tip: {money(5)}"]
    return "\n".join(head + body)


TOTAL_CASES = [pytest.param(layout, v, code, cf, style, id=f"{layout}-{code}-{cf.split()[0]}-{v}")
               for layout in ("same_line", "next_line", "colon_tip")
               for code, cf, style in CURRENCIES for v in TOTAL_VALUES]


@pytest.mark.parametrize("layout,value,code,cur_fmt,style", TOTAL_CASES)
def test_total_with_distractors(layout, value, code, cur_fmt, style):
    amount, currency, conf = ox.find_total(_doc(layout, value, cur_fmt, style))
    assert (amount, currency) == (value, code)
    assert conf == ox.CONFIDENCE


@pytest.mark.parametrize("text,expected", [
    ("Summe 40,00 EUR\nGesamtbetrag 46,00 EUR", 46.0),          # stronger keyword wins
    ("Gesamtbetrag 46,00 EUR\nBetrag erhalten 50,00 EUR", 46.0),
    ("Total 46,00 EUR\nTotal net 38,66 EUR", 46.0),
    ("Total excl. VAT 40,00 EUR\nTotal incl. VAT 47,60 EUR", 47.6),
    ("Gesamtbetrag inkl. MwSt 84,90 EUR", 84.9),
    ("Summe MwSt 13,56 EUR\nSumme 84,90 EUR", 84.9),
    ("Rabatt 5,00 EUR\nZu zahlen 45,00 EUR", 45.0),
    ("Trinkgeld 4,00 EUR\nTotal 46,00 EUR", 46.0),
    ("Gesamtbetrag 84,90 EUR (davon MwSt 13,56 EUR)", 84.9),
    ("Fahrpreis 23,40 EUR\nMwSt 7% enthalten", 23.4),
    ("Endbetrag EUR 1.234,56", 1234.56),
    ("Bereits bezahlt 100,00 EUR\nRechnungsbetrag 250,00 EUR", 250.0),
    ("Total -5,00 EUR\nTotal 12,00 EUR", 12.0),
    ("Total 0,00 EUR\nSumme 9,90 EUR", 9.9),
    ("Grand total: $1,234.56\nAmount due: $0.00", 1234.56),
])
def test_total_selection_rules(text, expected):
    assert ox.find_total(text)[0] == expected


def test_total_without_keyword_is_a_weak_guess():
    amount, currency, conf = ox.find_total("Kaffee 3,20 EUR\nKuchen 4,10 EUR")
    assert (amount, currency) == (4.1, "EUR") and conf < ox.CONFIDENCE


@pytest.mark.parametrize("text", ["", "Rechnung", "Kaffee 3,20\nKuchen 4,10",
                                  "Zwischensumme 40,00 EUR", "Rückgeld 5,00 EUR"])
def test_no_total(text):
    assert ox.find_total(text) is None


@pytest.mark.parametrize("token,code", [("EUR", "EUR"), ("€", "EUR"), ("euro", "EUR"),
                                        ("CHF", "CHF"), ("Fr.", "CHF"), ("SFr.", "CHF"),
                                        ("USD", "USD"), ("$", "USD"), ("US$", "USD"),
                                        ("GBP", "GBP"), ("£", "GBP"), ("", ""), ("XYZ", "")])
def test_currency_codes(token, code):
    assert ox.currency_code(token) == code


def test_currency_defaults_to_the_documents_main_currency():
    text = "Fondue Stube Beispiel\nPreise in CHF\nTotal 45,00\nKartenzahlung"
    assert ox.find_total(text)[:2] == (45.0, "CHF")
    assert ox.find_total("Total 45,00")[:2] == (45.0, "EUR")


# ------------------------------------------------------------------ vendor

OWN = ["example consulting gmbh"]


@pytest.mark.parametrize("text,expected", [
    ("Muster Buerobedarf GmbH\nRechnung RE-1", "Muster Buerobedarf GmbH"),
    ("RECHNUNG\nPapier & Co KG\nDatum 01.03.2026", "Papier & Co KG"),
    ("Rechnung\nKaffeehaus Lindenblatt\nBeleg-Nr 12", "Kaffeehaus Lindenblatt"),
    ("Example Consulting GmbH\nMusterweg 1\nRechnung von\nBeispiel Druck GmbH", "Beispiel Druck GmbH"),
    ("Muster GmbH · Musterstraße 1 · 12345 Musterstadt\nRechnung", "Muster GmbH"),
    ("Quittung\n12.03.2026\nTaxi Zentrale Beispiel", "Taxi Zentrale Beispiel"),
    ("Invoice\nCloudHost Example Ltd\nInvoice No. INV-7", "CloudHost Example Ltd"),
    ("www.beispiel.example\nTel. 0123 4567\nBistro am Hafen", "Bistro am Hafen"),
    ("Seite 1 von 2\nDruckerei Beispiel e.K.", "Druckerei Beispiel e.K."),
    ("Kaffeebar Bohne Beleg\n19.03.2026", "Kaffeebar Bohne"),
    ("Hotel Beispielhof AG - Rechnung\nZimmer 12", "Hotel Beispielhof AG"),
    ("Bill to: Example Consulting GmbH\nDevTools Example Inc.", "DevTools Example Inc."),
    ("Kassenbon\nBäckerei Körner\nMühlenweg 3", "Bäckerei Körner"),
    ("Kundennummer 100200\nStadtwerke Musterstadt", "Stadtwerke Musterstadt"),
    ("Rechnung an: Example Consulting GmbH\nLieferant Beispiel UG", "Lieferant Beispiel UG"),
    ("Tax Invoice\nSample Software LLC\nOrder 12345", "Sample Software LLC"),
    ("SYNTHETIC SAMPLE\nPizzeria Beispiel", "Pizzeria Beispiel"),
    ("info@beispiel.example\nIBAN DE00 0000\nBlumen Beispiel", "Blumen Beispiel"),
    ("Restaurant Quittung Nr 518\nTrattoria Beispiel", "Trattoria Beispiel"),
    ("  \n\nFondue Stube Beispiel\n14.03.2026 20:15", "Fondue Stube Beispiel"),
])
def test_vendor(text, expected):
    assert ox.find_vendor(text, OWN) == expected


@pytest.mark.parametrize("text", ["", "12,50 EUR\n12.03.2026", "Rechnung\nSeite 1",
                                  "Example Consulting GmbH", "Tel 0123\nwww.x.example"])
def test_no_vendor(text):
    assert ox.find_vendor(text, OWN) is None


# ------------------------------------------------------------------ invoice number

@pytest.mark.parametrize("text,expected", [
    ("Rechnung RE-2026-0311", "RE-2026-0311"),
    ("Rechnungsnummer: 2026-0042", "2026-0042"),
    ("Rechnungs-Nr. 4711", "4711"),
    ("Invoice No. INV-77", "INV-77"),
    ("Invoice #A1234", "A1234"),
    ("Quittung Nr 518", "518"),
    ("Receipt No: 2231-7", "2231-7"),
    ("Beleg-Nr 12", None),
    ("Rechnung 07.03.2026", None),
    ("Rechnung 03/2026", None),
    ("Rechnungsdatum 01.03.2026", None),
    ("Invoice date 28.02.2026", None),
    ("Rechnung an Example Consulting", None),
    ("", None),
    ("Rechnung 12,50 EUR", None),
])
def test_invoice_number(text, expected):
    assert ox.find_invoice_id(text) == expected


# ------------------------------------------------------------------ property checks

@settings(max_examples=300, deadline=None)
@given(st.integers(min_value=1, max_value=99_999_999), st.sampled_from(AMOUNT_STYLES))
def test_parse_amount_round_trip(cents, style):
    value = cents / 100
    assert ox.parse_amount(_fmt(value, style)) == round(value, 2)


@settings(max_examples=300, deadline=None)
@given(st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 31)),
       st.sampled_from(sorted(DATE_FORMATS)))
def test_date_round_trip(d, name):
    assert ox.find_date(f"Datum {DATE_FORMATS[name](d)}") == d.isoformat()


@settings(max_examples=300, deadline=None)
@given(st.text(max_size=400))
def test_never_crashes_on_arbitrary_text(text):
    fields = ox.extract_fields(text, OWN)
    for f in fields.values():
        assert f["confidence"] <= ox.CONFIDENCE
    total = fields.get("InvoiceTotal")
    if total:
        assert total["valueCurrency"]["amount"] > 0


# ------------------------------------------------------------------ through the PDF layer

def _pdf(lines):
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 800
    for line in lines:
        c.drawString(40, y, line)
        y -= 16
    c.save()
    return buf.getvalue()


def _sidecar_fields(name):
    doc = json.loads((SAMPLE / "receipts" / f"{name}.json").read_text(encoding="utf-8"))
    f = doc["analyzeResult"]["documents"][0]["fields"]
    return (f["VendorName"]["valueString"], f["InvoiceTotal"]["valueCurrency"]["amount"],
            f["InvoiceTotal"]["valueCurrency"]["currencyCode"], f["InvoiceDate"]["valueDate"])


SAMPLE_PDFS = sorted(p.stem for p in (SAMPLE / "receipts").glob("*.pdf"))


@pytest.mark.parametrize("name", SAMPLE_PDFS)
def test_fallback_reads_each_sample_receipt_like_the_sidecar(name):
    """Without the JSON sidecar, the PDF text alone gives the same vendor, total
    and currency. The date too, wherever the receipt prints one."""
    pdf = (SAMPLE / "receipts" / f"{name}.pdf").read_bytes()
    inv = di_client.analyze_invoices(pdf, f"{name}.pdf")[0]
    vendor, amount, currency, when = _sidecar_fields(name)
    assert (inv.vendor, inv.amount, inv.currency) == (vendor, amount, currency)
    assert inv.invoice_date in (when, "")
    assert inv.offline and inv.confidence <= ox.CONFIDENCE


def test_upload_example_is_read_offline():
    pdf = (SAMPLE / "upload_example" / "tankstelle_nord_2026-03-04.pdf").read_bytes()
    inv = di_client.analyze_invoices(pdf, "tankstelle.pdf")[0]
    assert (inv.vendor, inv.amount, inv.currency, inv.invoice_date) == (
        "Tankstelle Nord GmbH", 65.30, "EUR", "2026-03-04")


@pytest.mark.parametrize("lines,expected", [
    (["Papier & Co KG", "Rechnung 07.03.2026", "Gesamtbetrag 18,50 EUR"],
     ("Papier & Co KG", 18.50, "2026-03-07", "EUR")),
    (["RECHNUNG", "Beispiel Werkzeug GmbH", "Rechnungsnummer 2026-118", "Datum: 2. Maerz 2026",
      "Netto 100,00 EUR", "USt 19% 19,00 EUR", "Rechnungsbetrag 119,00 EUR"],
     ("Beispiel Werkzeug GmbH", 119.00, "2026-03-02", "EUR")),
    (["Invoice", "Sample Hosting Ltd", "Invoice date: March 3, 2026", "Subtotal: $80.00",
      "Tax: $0.00", "Total: $80.00"], ("Sample Hosting Ltd", 80.00, "2026-03-03", "USD")),
    (["Bergbahn Beispiel AG", "Quittung Nr 77", "09.02.26", "Total CHF 72.40"],
     ("Bergbahn Beispiel AG", 72.40, "2026-02-09", "CHF")),
])
def test_fallback_on_generated_pdfs(lines, expected):
    inv = di_client.analyze_invoices(_pdf(lines), "x.pdf")[0]
    assert (inv.vendor, inv.amount, inv.invoice_date, inv.currency) == expected
    assert inv.confidence <= ox.CONFIDENCE


# ------------------------------------------------------------------ end to end

@pytest.fixture
def pdf_only(tmp_path_factory, monkeypatch):
    """Sample month with the JSON sidecars removed: every receipt goes through
    the offline fallback."""
    tmp_path = tmp_path_factory.mktemp("pdf_only")
    (tmp_path / "receipts").mkdir()
    for pdf in (SAMPLE / "receipts").glob("*.pdf"):
        shutil.copy(pdf, tmp_path / "receipts" / pdf.name)
    shutil.copytree(SAMPLE / "statements", tmp_path / "statements")
    monkeypatch.setattr(config, "DI_ENDPOINT", "")
    return tmp_path


def _pairs(report):
    return {(r["date"], r["amount"]): tuple(r["files"]) for r in report["rows"] if r["files"]}


def test_offline_month_pairs_like_the_sidecars_but_never_says_found(pdf_only, data_dir):
    with_sidecars = pipeline.run(data_dir)
    offline = pipeline.run(pdf_only)
    assert _pairs(offline) == _pairs(with_sidecars)
    s = offline["summary"]
    assert (s["found"], s["needs_review"], s["missing"]) == (0, 8, 3)
    assert all("offline text extraction" in r["notes"] for r in offline["rows"] if r["files"])


@pytest.mark.parametrize("threshold", [0.0, 0.1, 0.3, 0.5, 0.85, 1.0])
def test_offline_matches_need_review_at_any_threshold(pdf_only, monkeypatch, threshold):
    monkeypatch.setattr(config, "CONFIDENCE_THRESHOLD", threshold)
    assert pipeline.run(pdf_only)["summary"]["found"] == 0


def test_uploaded_example_turns_a_missing_charge_into_review(data_dir):
    shutil.copy(SAMPLE / "upload_example" / "tankstelle_nord_2026-03-04.pdf",
                data_dir / "receipts")
    s = pipeline.run(data_dir)["summary"]
    assert (s["found"], s["needs_review"], s["missing"]) == (7, 2, 2)

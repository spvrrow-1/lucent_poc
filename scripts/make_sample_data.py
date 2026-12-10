# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Generate the synthetic demo data in sample_data/.

Every company, person, amount and number below is invented. The JSON files
mimic the shape of an Azure Document Intelligence prebuilt-invoice
analyzeResult, so the demo runs without an Azure resource.

    python scripts/make_sample_data.py
"""

import json
from pathlib import Path

from reportlab.lib.pagesizes import A5
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1] / "sample_data"
RECEIPTS = ROOT / "receipts"
STATEMENTS = ROOT / "statements"
UPLOAD = ROOT / "upload_example"

# (file stem, vendor, date, total, currency, invoice id, confidence, body lines)
RECEIPT_SPECS = [
    ("01_muster_buerobedarf", "Muster Buerobedarf GmbH", "2026-03-01", 84.90, "EUR",
     "RE-2026-0311", 0.97,
     ["Rechnung RE-2026-0311", "Rechnungsdatum 01.03.2026", "Kopierpapier, Ordner, Toner",
      "Netto 71,34 EUR", "MwSt 19% 13,56 EUR", "Gesamtbetrag 84,90 EUR"]),
    ("02_beispiel_telekom", "Beispiel Telekom AG", "2026-03-01", 49.99, "EUR",
     "TK-100200-0326", 0.96,
     ["Rechnung TK-100200-0326", "Kundennummer 100200", "Mobilfunk Business Tarif",
      "Netto 42,01 EUR", "MwSt 19% 7,98 EUR", "Gesamtbetrag 49,99 EUR"]),
    ("03_max_muster_2026-02", "Max Muster", "2026-02-28", 2400.00, "EUR",
     "INV-MM-2026-02", 0.95,
     ["Invoice INV-MM-2026-02", "Invoice date 28.02.2026", "Software development, February",
      "Total 2.400,00 EUR", "No VAT: reverse charge"]),
    ("04_max_muster_2026-03", "Max Muster", "2026-03-31", 2400.00, "EUR",
     "INV-MM-2026-03", 0.95,
     ["Invoice INV-MM-2026-03", "Invoice date 31.03.2026", "Software development, March",
      "Total 2.400,00 EUR", "No VAT: reverse charge"]),
    ("05_fondue_stube_zuerich", "Fondue Stube Beispiel", "2026-03-14", 45.00, "CHF",
     "", 0.93,
     ["Restaurant Quittung Nr 518", "14.03.2026 20:15", "Fondue fuer 1, Mineralwasser",
      "Total 45,00 CHF", "MWST 8.1% inbegriffen", "Kartenzahlung VISA"]),
    ("06_trattoria_sole", "Trattoria Sole", "2026-03-18", 46.00, "EUR",
     "", 0.94,
     ["Restaurant Beleg Nr 2231", "18.03.2026 13:05", "Pasta, Salat, Wasser",
      "Total 46,00 EUR", "MwSt 7% enthalten", "Kartenzahlung VISA"]),
    ("07_kaffeebar_bohne_amex", "Kaffeebar Bohne", "2026-03-19", 12.80, "EUR",
     "", 0.95,
     ["Kaffeebar Bohne Beleg", "19.03.2026 09:12", "2x Cappuccino, Croissant",
      "Total 12,80 EUR", "MwSt 7% enthalten", "Kartenzahlung AMEX"]),
    ("08_kaffeebar_bohne_visa", "Kaffeebar Bohne", "2026-03-20", 12.80, "EUR",
     "", 0.95,
     ["Kaffeebar Bohne Beleg", "20.03.2026 09:40", "2x Cappuccino, Croissant",
      "Total 12,80 EUR", "MwSt 7% enthalten", "Kartenzahlung VISA"]),
    ("09_taxi_probst", "Taxi Zentrale Beispiel", "2026-03-24", 23.40, "EUR",
     "", 0.92,
     ["Taxi Quittung", "24.03.2026", "Fahrgast: Anna Probst", "Fahrpreis 23,40 EUR",
      "MwSt 7% enthalten"]),
    ("10_bistro_probst", "Bistro am Hafen", "2026-03-25", 38.00, "EUR",
     "", 0.92,
     ["Bistro am Hafen Beleg", "25.03.2026", "Bewirtung, bezahlt von Anna Probst",
      "Total 38,00 EUR", "MwSt 7% enthalten"]),
]


def _analyze_result(vendor, date, total, currency, invoice_id, conf, body):
    content = "\n".join([vendor] + body)
    fields = {
        "VendorName": {"type": "string", "valueString": vendor, "confidence": conf},
        "InvoiceDate": {"type": "date", "valueDate": date, "confidence": conf},
        "InvoiceTotal": {"type": "currency", "confidence": conf,
                         "valueCurrency": {"amount": total, "currencyCode": currency}},
    }
    if invoice_id:
        fields["InvoiceId"] = {"type": "string", "valueString": invoice_id, "confidence": conf}
    return {
        "_note": "Synthetic demo data in the shape of a Document Intelligence analyzeResult.",
        "analyzeResult": {
            "modelId": "prebuilt-invoice",
            "content": content,
            "pages": [{"pageNumber": 1}],
            "documents": [{"docType": "invoice", "confidence": conf, "fields": fields,
                           "boundingRegions": [{"pageNumber": 1}]}],
        },
    }


def _pdf(path, vendor, body):
    c = canvas.Canvas(str(path), pagesize=A5, invariant=1)   # invariant: reproducible bytes
    c.setTitle(f"Synthetic receipt - {vendor}")
    c.setFont("Helvetica-Bold", 13)
    y = 540
    c.drawString(40, y, vendor)
    c.setFont("Helvetica", 10)
    for line in body:
        y -= 18
        c.drawString(40, y, line)
    c.setFont("Helvetica-Oblique", 7)
    c.drawString(40, 40, "SYNTHETIC SAMPLE - not a real document")
    c.save()


def _write_statements():
    STATEMENTS.mkdir(parents=True, exist_ok=True)

    amex = [
        "Datum,Beschreibung,Betrag",
        '04/03/2026,TANKSTELLE NORD,"65,30"',
        '10/03/2026,ZAHLUNG ERHALTEN - DANKE,"-500,00"',
        '19/03/2026,KAFFEEBAR BOHNE,"12,80"',
    ]
    (STATEMENTS / "amex_2026-03.csv").write_text("\n".join(amex) + "\n", encoding="utf-8")

    giro = [
        "Buchungstag;Valutadatum;Beguenstigter/Zahlungspflichtiger;Verwendungszweck;Buchungstext;Betrag;Auszugsnummer",
        "03.03.2026;03.03.2026;Muster Buerobedarf GmbH;RE-2026-0311 Bueromaterial;Lastschrift;-84,90;3",
        "05.03.2026;05.03.2026;Beispiel Telekom AG;Kd-Nr 100200 Rechnung 03/2026;Folgelastschrift;-49,99;3",
        "10.03.2026;10.03.2026;Max Muster;Ueberweisung Online 1/MAX MUSTER Ref.: Honorar Februar 2026;Ueberweisung;-2.400,00;3",
        "12.03.2026;12.03.2026;Stadtwerke Musterstadt;Abschlag Strom Vertrag 55501;Lastschrift;-120,00;3",
        "15.03.2026;15.03.2026;Musterbank;Kontofuehrung 03/2026;Entgelt;-9,90;3",
        "20.03.2026;20.03.2026;Kunde Beispiel AG;Rechnung OUT-2026-02-01;Gutschrift;5.000,00;3",
        "25.03.2026;25.03.2026;Finanzamt Musterstadt;UST-Vorauszahlung 02/2026;Ueberweisung;-1.234,56;3",
        "28.03.2026;28.03.2026;Anna Probst;Reisekosten Erstattung Kundentermin;Ueberweisung;-61,40;3",
    ]
    (STATEMENTS / "giro_2026-03.csv").write_text("﻿" + "\n".join(giro) + "\n", encoding="utf-8")

    head = ["Umsatz getaetigt von", "Belegdatum", "Buchungsdatum", "Originalbetrag",
            "Originalwaehrung", "Umrechnungskurs", "Buchungsbetrag", "Buchungswaehrung",
            "Transaktionsbeschreibung", "Transaktionsbeschreibung Zusatz", "Buchungsreferenz",
            "Gebuehrenschluessel", "Laenderkennzeichen", "BAR-Entgelt+Buchungsreferenz",
            "AEE+Buchungsreferenz", "Abrechnungskennzeichen"]
    card = "XXXX XXXX XXXX 0000"
    rows = [
        [card, "14.03.26", "16.03.26", "45,00", "CHF", "0,94000", "-47,87", "EUR",
         "FONDUE STUBE BEISPIEL", "ZUERICH CHF 45,00 0,94000", "100001", "", "CH", "", "", ""],
        [card, "18.03.26", "19.03.26", "52,00", "EUR", "", "-52,00", "EUR",
         "TRATTORIA SOLE", "MUENCHEN", "100002", "", "DE", "", "", ""],
        [card, "20.03.26", "21.03.26", "12,80", "EUR", "", "-12,80", "EUR",
         "KAFFEEBAR BOHNE", "MUENCHEN", "100003", "", "DE", "", "", ""],
        [card, "22.03.26", "23.03.26", "19,99", "EUR", "", "-19,99", "EUR",
         "DEVTOOLS EXAMPLE INC", "ONLINE", "100004", "", "US", "", "", ""],
        [card, "31.03.26", "31.03.26", "132,66", "EUR", "", "125,89", "EUR",
         "AUSGLEICH KARTENKONTO", "", "100005", "", "DE", "", "", ""],
    ]
    lines = [";".join(f'"{h}"' for h in head)] + [";".join(f'"{v}"' for v in r) for r in rows]
    (STATEMENTS / "visa_2026-03.csv").write_bytes(("\n".join(lines) + "\n").encode("iso-8859-1"))


# A receipt for one of the "missing" demo charges, WITHOUT a JSON sidecar.
# Uploading it in the web UI shows the offline fallback at work: it reads the
# PDF text, pairs the receipt with the Amex charge and leaves it for review.
UPLOAD_EXAMPLE = ("tankstelle_nord_2026-03-04", "Tankstelle Nord GmbH",
                  ["Nordring 12, 12345 Musterstadt", "Quittung Nr 4471", "04.03.2026 08:12",
                   "Super E10 38,50 l x 1,696", "Netto 54,87 EUR", "MwSt 19% 10,43 EUR",
                   "Summe 65,30 EUR", "Kartenzahlung AMEX"])


def main():
    UPLOAD.mkdir(parents=True, exist_ok=True)
    stem, vendor, body = UPLOAD_EXAMPLE
    _pdf(UPLOAD / f"{stem}.pdf", vendor, body)
    RECEIPTS.mkdir(parents=True, exist_ok=True)
    for stem, vendor, date, total, cur, inv_id, conf, body in RECEIPT_SPECS:
        _pdf(RECEIPTS / f"{stem}.pdf", vendor, body)
        (RECEIPTS / f"{stem}.json").write_text(
            json.dumps(_analyze_result(vendor, date, total, cur, inv_id, conf, body),
                       indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    _write_statements()
    print(f"wrote {len(RECEIPT_SPECS)} receipts, 3 statement exports and an upload example "
          f"to {ROOT}")


if __name__ == "__main__":
    main()

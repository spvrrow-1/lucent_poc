# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Deterministic statement-CSV parser for the reconciliation engine.

No OCR, no fuzzy guessing: CSV structure, German number normalization and
sign handling. Three export layouts are supported (German bank exports):

  - Amex activity CSV (CC_AMEX):  positive Betrag = a charge (KEEP);
                                  negative = payment/refund (IGNORE).
  - Giro account CSV (DEBIT_GIRO): negative Betrag = money going OUT = expense
                                  (KEEP, stored as positive magnitude);
                                  positive = incoming revenue/refund (IGNORE).
  - Visa card CSV (CC_VISA):      NEGATIVE Buchungsbetrag = charge (KEEP);
                                  positive = payment / settlement (IGNORE).
                                  Same sign convention as the Giro export,
                                  opposite to the Amex export.
"""

from dataclasses import dataclass
from datetime import datetime
import re


@dataclass
class Charge:
    bucket: str          # CC_AMEX / DEBIT_GIRO / CC_VISA
    charge_date: str     # ISO YYYY-MM-DD (statement transaction date) -> used in the FILENAME
    amount: float        # positive magnitude in EUR
    descriptor: str      # raw vendor/usage text (for alias + ignore matching)
    raw_amount: float    # signed, as it appeared (for auditing)
    statement_month: str = ""  # 'YYYY-MM' statement-period label -> used for the OUTPUT FOLDER.
                               # Statements close ~the 2nd of the next month, so charges dated the
                               # 1st-2nd belong to the PRIOR month. The pipeline tags the
                               # whole batch with its modal month.


def _read_text(path: str) -> str:
    """Decode robustly: strip BOM, try utf-8, fall back to cp1252 (AMEX exports
    are inconsistent: 'MUENCHEN' vs the mojibake 'MÃ¼nchen')."""
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


from bookkeeping.money import parse_german_amount as _de_amount


def _split_csv_line(line: str, delim: str):
    """Tiny CSV splitter honoring double-quotes (AMEX quotes its amounts)."""
    out, cur, in_q = [], [], False
    for ch in line:
        if ch == '"':
            in_q = not in_q
        elif ch == delim and not in_q:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [c.strip() for c in out]


def parse_amex(path: str):
    """AMEX activity export: Datum,Beschreibung,Betrag (comma-delimited)."""
    text = _read_text(path)
    charges = []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for line in lines[1:]:  # skip header
        cols = _split_csv_line(line, ",")
        if len(cols) < 3:
            continue
        datum, beschreibung, betrag = cols[0], cols[1], cols[2]
        amount = _de_amount(betrag)
        if amount is None or amount <= 0:   # ignore payments/refunds (<=0)
            continue
        try:
            dt = datetime.strptime(datum.strip(), "%d/%m/%Y")
        except ValueError:
            continue
        charges.append(Charge(
            bucket="CC_AMEX",
            charge_date=dt.strftime("%Y-%m-%d"),
            amount=amount,
            descriptor=" ".join(beschreibung.split()),
            raw_amount=amount,
        ))
    return charges


def parse_giro(path: str):
    """Giro account export (';'-delimited, UTF-8 BOM):
    Buchung;Valuta;Beguenstigter/Zahler;Verwendungszweck;Zahlungsart;Betrag;Auszugsnummer
    Keep only outgoing (negative) lines, stored as positive magnitude."""
    text = _read_text(path)
    charges = []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for line in lines[1:]:  # skip header
        cols = _split_csv_line(line, ";")
        if len(cols) < 6:
            continue
        buchung, payee, zweck, betrag = cols[0], cols[2], cols[3], cols[5]
        raw = _de_amount(betrag)
        if raw is None or raw >= 0:   # ignore incoming (revenue/refunds)
            continue
        try:
            dt = datetime.strptime(buchung.strip(), "%d.%m.%Y")
        except ValueError:
            continue
        descriptor = " ".join((payee + " " + zweck).split())
        charges.append(Charge(
            bucket="DEBIT_GIRO",
            charge_date=dt.strftime("%Y-%m-%d"),
            amount=abs(raw),
            descriptor=descriptor,
            raw_amount=raw,
        ))
    return charges


def _parse_visa_date(s: str):
    """Belegdatum is DD.MM.YY (2-digit year, e.g. 28.05.26). Accept 4-digit too."""
    s = s.strip()
    for fmt in ("%d.%m.%y", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def parse_visa(path: str):
    """Visa card export -> CC_VISA.

    ISO-8859-1, ';'-delimited, every field double-quoted, 16 columns:
      [0] card (masked PAN)   [1] Belegdatum (DD.MM.YY) <- transaction date
      [2] Buchungsdatum   [3] Originalbetrag   [4] Originalwaehrung   [5] Umrechnungskurs
      [6] Buchungsbetrag (signed EUR)   [7] Buchungswaehrung
      [8] Transaktionsbeschreibung (vendor)   [9] ...Zusatz (city/extra)   [10..15] refs

    SIGN: a NEGATIVE Buchungsbetrag is a charge (KEEP, stored as positive
    magnitude); a POSITIVE value is a payment / settlement (IGNORE).
    """
    text = _read_text(path)
    charges = []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for line in lines[1:]:  # skip header
        cols = _split_csv_line(line, ";")
        if len(cols) < 9:
            continue
        beleg = cols[1]
        betrag = cols[6]
        desc1 = cols[8]
        desc2 = cols[9] if len(cols) > 9 else ""
        raw = _de_amount(betrag)
        if raw is None or raw >= 0:   # ignore payments / Abrechnung settlement / zero
            continue
        dt = _parse_visa_date(beleg)
        if dt is None:
            continue
        descriptor = " ".join((desc1 + " " + desc2).split())
        charges.append(Charge(
            bucket="CC_VISA",
            charge_date=dt.strftime("%Y-%m-%d"),
            amount=abs(raw),
            descriptor=descriptor,
            raw_amount=raw,
        ))
    return charges


# Header signatures -> bucket. Filenames overlap (both the Visa and the Debit
# exports are named '*umsatz*'), so the statement type is identified from the
# CSV HEADER, which is unambiguous.
def sniff_bucket(path: str):
    """Return the bucket key by inspecting the CSV header line, or None."""
    text = _read_text(path)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    header = lines[0].lower()
    if "belegdatum" in header and "buchungsbetrag" in header:
        return "CC_VISA"               # Visa card export
    if "verwendungszweck" in header and "buchung" in header:
        return "DEBIT_GIRO"            # Giro account export
    if "beschreibung" in header and "betrag" in header and "," in header:
        return "CC_AMEX"          # Amex activity export
    return None



PARSERS = {"CC_AMEX": parse_amex, "DEBIT_GIRO": parse_giro, "CC_VISA": parse_visa}


def parse_any(path: str):
    """Sniff the export type from its header and parse it. [] if unknown."""
    bucket = sniff_bucket(path)
    return PARSERS[bucket](path) if bucket else []

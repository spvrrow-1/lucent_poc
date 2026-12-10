# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Offline fallback: guess vendor, date, total and invoice number from the
text layer of a PDF, without any network call.

This is plain pattern matching and it gets things wrong. The fields it returns
carry a low confidence, and the matcher sends every match built on them to
"needs review", whatever the configured threshold is.

What it handles:
  dates    2026-03-07, 07.03.2026, 7.3.26, 07/03/2026, 7. März 2026,
           7 Mar 2026, March 7, 2026. Impossible dates are dropped. A date on a
           line about due dates or service periods only counts if nothing else is
           there; a date next to "Rechnungsdatum", "Datum" or "Date" wins.
  totals   German and English number formats (1.234,56 / 1,234.56 / 1 234,56),
           currency before or after the number (EUR, €, CHF, USD, $, GBP, £).
           Lines with a total keyword are ranked (Gesamtbetrag over Summe over
           Betrag); net, subtotal, tax, change and tip lines are skipped. The
           amount may also sit on the line below the keyword.
  vendor   first line within the header that carries a legal form (GmbH, AG,
           Ltd, ...), else the first line that is not a document title, date,
           amount, address or contact line. Your own company name is skipped.
  number   "Rechnungsnummer", "Rechnung Nr", "Invoice No", "Beleg-Nr" and similar,
           only if the value contains a digit.
"""

from __future__ import annotations

import re
from datetime import date

CONFIDENCE = 0.5            # a keyword-backed field
WEAK_CONFIDENCE = 0.3       # a guess without a keyword (e.g. largest amount)

# ------------------------------------------------------------------ money

_CURRENCY_TOKENS = [
    (r"EUR|€|Euro", "EUR"),
    (r"CHF|SFr\.?|Fr\.", "CHF"),
    (r"USD|US\$|\$", "USD"),
    (r"GBP|£", "GBP"),
]
_CUR_RX = "|".join(f"(?:{rx})" for rx, _ in _CURRENCY_TOKENS)
_NUM = r"(?<![\d.,'’])-?\d{1,3}(?:[.,\s '’]\d{3})+[.,]\d{2}(?![\d])|(?<![\d.,'’])-?\d+[.,]\d{2}(?![\d.,]?\d)"
_AMOUNT_RE = re.compile(
    rf"(?:(?P<pre>{_CUR_RX})\s?)?(?P<num>{_NUM})(?:\s?(?P<post>{_CUR_RX}))?", re.I)


def currency_code(token: str | None) -> str:
    if not token:
        return ""
    for rx, code in _CURRENCY_TOKENS:
        if re.fullmatch(rx, token.strip(), re.I):
            return code
    return ""


def parse_amount(token: str):
    """'1.234,56' / '1,234.56' / "1'234.56" / '1 234,56' / '18,50' -> float.
    The separator before the last two digits is the decimal point. Returns None
    for anything else, for a thousands separator that equals the decimal
    separator, and for negative numbers."""
    s = (token or "").strip().replace(" ", " ")
    if not s or s.startswith("-"):
        return None
    m = re.fullmatch(r"(\d{1,3}(?:([.,\s'’])\d{3})*|\d+)([.,])(\d{2})", s)
    if not m:
        return None
    whole, thousands, dec, cents = m.group(1), m.group(2), m.group(3), m.group(4)
    if thousands:
        seps = set(re.findall(r"[.,\s'’]", whole))
        if len(seps) != 1 or thousands == dec:
            return None
    digits = re.sub(r"[^\d]", "", whole)
    return round(int(digits) + int(cents) / 100, 2)


def amounts_in(line: str):
    """[(amount, currency_code, start_index)] for every money value in a line."""
    out = []
    for m in _AMOUNT_RE.finditer(line or ""):
        value = parse_amount(m.group("num"))
        if value is None or value <= 0:
            continue
        cur = currency_code(m.group("pre")) or currency_code(m.group("post"))
        out.append((value, cur, m.start("num")))
    return out


# Total keywords by strength. Matched on the lower-cased line.
_TOTAL_KEYWORDS = [
    (3, r"gesamtbetrag|rechnungsbetrag|endbetrag|zahlbetrag|zu zahlen|gesamtsumme|"
        r"bruttobetrag|summe brutto|gesamt brutto|invoice total|grand total|total amount|"
        r"amount payable|total due|total to pay"),
    (2, r"\btotal\b|\bgesamt\b|\bsumme\b|\bfahrpreis\b|\bendsumme\b"),
    (1, r"\bbetrag\b|\bamount\b|\bbrutto\b|\bpreis\b"),
]
_EXCLUDE = re.compile(
    r"zwischensumme|sub-?total|netto|\bnet\b|nettobetrag|excl|exkl|zzgl|rabatt|discount|"
    r"gegeben|r(?:ü|ue)ckgeld|\bchange\b|trinkgeld|\btip\b|gratuity|anzahlung|deposit|"
    r"bereits bezahlt|already paid|\boffen|balance|restbetrag|guthaben")
_TAX = re.compile(r"\bmwst\b|\bust\b|\bvat\b|\btax\b|steuer|\bmws\b")
_INCL = re.compile(r"\binkl\b|\bincl\b|inklusive|including|enthalten|inbegriffen")


def _line_rank(low: str) -> int:
    if _EXCLUDE.search(low):
        return 0
    if _TAX.search(low) and not _INCL.search(low):
        return 0
    for rank, rx in _TOTAL_KEYWORDS:
        m = re.search(rx, low)
        if m:
            return rank
    return 0


def _keyword_end(low: str) -> int:
    for _, rx in _TOTAL_KEYWORDS:
        m = re.search(rx, low)
        if m:
            return m.end()
    return 0


def _doc_currency(text: str) -> str:
    counts = {}
    for m in re.finditer(rf"(?<![A-Za-z])(?:{_CUR_RX})(?![A-Za-z])", text or "", re.I):
        code = currency_code(m.group(0))
        if code:
            counts[code] = counts.get(code, 0) + 1
    if not counts:
        return "EUR"
    return max(sorted(counts), key=lambda c: counts[c])


def find_total(text: str):
    """(amount, currency, confidence) or None."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    doc_cur = _doc_currency(text)
    best = None                      # (rank, index, amount, currency)
    for i, line in enumerate(lines):
        low = line.lower()
        rank = _line_rank(low)
        if not rank:
            continue
        after = _keyword_end(low)
        found = [a for a in amounts_in(line) if a[2] >= after] or amounts_in(line)
        if not found and i + 1 < len(lines) and not _line_rank(lines[i + 1].lower()):
            nxt = lines[i + 1]
            if not _EXCLUDE.search(nxt.lower()) and not _TAX.search(nxt.lower()):
                found = amounts_in(nxt)
        if not found:
            continue
        value, cur, _ = found[0]
        cand = (rank, i, value, cur or doc_cur)
        if best is None or (cand[0], cand[1]) >= (best[0], best[1]):
            best = cand
    if best is not None:
        return best[2], best[3], CONFIDENCE
    # No keyword: the largest amount that carries a currency, marked as weak.
    tagged = [(v, c) for ln in lines if not _EXCLUDE.search(ln.lower())
              for v, c, _ in amounts_in(ln) if c]
    if tagged:
        value, cur = max(tagged, key=lambda t: t[0])
        return value, cur, WEAK_CONFIDENCE
    return None


# ------------------------------------------------------------------ dates

_MONTHS = {
    "jan": 1, "januar": 1, "january": 1, "jän": 1, "jänner": 1,
    "feb": 2, "februar": 2, "february": 2,
    "mär": 3, "märz": 3, "maerz": 3, "mrz": 3, "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "mai": 5, "may": 5,
    "jun": 6, "juni": 6, "june": 6,
    "jul": 7, "juli": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "okt": 10, "oktober": 10, "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dez": 12, "dezember": 12, "dec": 12, "december": 12,
}
_MONTH_RX = "|".join(sorted((re.escape(k) for k in _MONTHS), key=len, reverse=True))

_DATE_PATTERNS = [
    (re.compile(r"(?<![\d.])(\d{4})-(\d{1,2})-(\d{1,2})(?![\d])"), "ymd"),
    (re.compile(r"(?<![\d.,])(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4}|\d{2})(?![\d]|[.,]\d)"), "dmy"),
    (re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{4})(?![\d/])"), "slash"),
    (re.compile(rf"(?<![\w])(\d{{1,2}})\.?\s+({_MONTH_RX})\.?,?\s+(\d{{4}})(?![\d])", re.I), "d_mon_y"),
    (re.compile(rf"(?<![\w])({_MONTH_RX})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})(?![\d])", re.I),
     "mon_d_y"),
]
_DATE_GOOD = re.compile(r"rechnungsdatum|belegdatum|invoice date|ausstellungsdatum|"
                        r"\bdatum\b|\bdate\b|\bvom\b|issued")
_DATE_BAD = re.compile(r"f(?:ä|ae)llig|zahlbar bis|\bdue\b|leistungszeitraum|zeitraum|"
                       r"\bperiod\b|lieferdatum|delivery|g(?:ü|ue)ltig|valid|geburt|"
                       r"\bbis\b|\buntil\b")


def _to_date(y: int, m: int, d: int):
    if y < 100:
        y += 2000
    if not 2000 <= y <= 2099:
        return None
    try:
        return date(y, m, d)
    except ValueError:
        return None


def dates_in(line: str):
    """[(date, start_index)] for every plausible date in a line, in order."""
    out = []
    taken = []
    for rx, kind in _DATE_PATTERNS:
        for m in rx.finditer(line or ""):
            if any(a <= m.start() < b for a, b in taken):
                continue
            g = m.groups()
            if kind == "ymd":
                d = _to_date(int(g[0]), int(g[1]), int(g[2]))
            elif kind == "dmy":
                d = _to_date(int(g[2]), int(g[1]), int(g[0]))
            elif kind == "slash":
                a, b, y = int(g[0]), int(g[1]), int(g[2])
                # European order unless only the US reading is a valid date.
                d = _to_date(y, b, a) or _to_date(y, a, b)
            elif kind == "d_mon_y":
                d = _to_date(int(g[2]), _MONTHS[g[1].lower()], int(g[0]))
            else:
                d = _to_date(int(g[2]), _MONTHS[g[0].lower()], int(g[1]))
            if d is not None:
                out.append((d, m.start()))
                taken.append((m.start(), m.end()))
    return sorted(out, key=lambda t: t[1])


def find_date(text: str):
    """ISO date string or None. Keyword line first, then the first plain date,
    and a due/period date only as the last resort."""
    good, plain, bad = [], [], []
    for line in (text or "").splitlines():
        found = dates_in(line)
        if not found:
            continue
        low = line.lower()
        if _DATE_BAD.search(low):
            bad.extend(found)
        elif _DATE_GOOD.search(low):
            good.extend(found)
        else:
            plain.extend(found)
    for bucket in (good, plain, bad):
        if bucket:
            return bucket[0][0].isoformat()
    return None


# ------------------------------------------------------------------ vendor

_LEGAL_FORM = re.compile(
    r"\b(?:GmbH|gGmbH|mbH|AG|KG|KGaA|OHG|GbR|UG|SE|e\.\s?K\.|e\.\s?V\.|eG|"
    r"Ltd\.?|Limited|Inc\.?|LLC|LLP|PLC|Corp\.?|S\.A\.|S\.r\.l\.|Srl|SARL|S\.p\.A\.|"
    r"B\.V\.|N\.V\.|ApS|A/S)(?![\w])")
_TITLE_WORDS = {
    "rechnung", "rechnungskopie", "invoice", "tax", "quittung", "beleg", "kassenbon", "bon",
    "receipt", "kundenbeleg", "händlerbeleg", "haendlerbeleg", "bewirtungsbeleg", "kopie",
    "copy", "original", "duplikat", "seite", "page", "nr", "no", "nummer", "number", "von",
    "of", "datum", "date", "gutschrift", "lieferschein", "zahlungsbeleg", "kartenzahlung",
}
_NOT_VENDOR = re.compile(
    r"@|www\.|https?://|\btel\b|\btelefon\b|\bfax\b|\bphone\b|\biban\b|\bbic\b|"
    r"\bust-?id|\bsteuer-?nr|\bvat\b|\bhrb\b|\bamtsgericht\b|stra(?:ß|ss)e\b|\bstr\.|"
    r"\bweg\b|\bplatz\b|\ballee\b|\bpostfach\b|^\d{4,5}\s|\bbill to\b|\binvoice to\b|"
    r"rechnung an|rechnungsempf|\bkunde\b|\bcustomer\b|synthetic sample|"
    r"kunden-?n(?:umme)?r|\bkd\.?-?nr|vertragsn|steuern|rechnungsn|auftragsn|bestelln|"
    r"\border\b|\baccount\b", re.I)
# A business type on its own is a heading, not a name ("Restaurant Quittung Nr 5").
_GENERIC_ALONE = {"restaurant", "hotel", "taxi", "cafe", "café", "bistro", "kiosk", "bar",
                  "shop", "store", "tankstelle", "apotheke", "bäckerei", "baeckerei", "markt"}
_SPLIT = re.compile(r"\s+[·|•]\s+|\s+-\s+|\s{3,}")


def _clean_vendor(line: str) -> str:
    part = _SPLIT.split(line.strip())[0]
    words = part.split()

    def noise(w):
        return w.lower().strip(".:#,") in _TITLE_WORDS or re.fullmatch(r"[\d.\-/:#,]+", w)
    while words and noise(words[-1]):
        words.pop()
    while words and noise(words[0]):
        words.pop(0)
    return " ".join(words).strip(" ,;:-")[:80]


def _is_title_or_value(line: str) -> bool:
    letters = re.sub(r"[^A-Za-zÄÖÜäöüß]", "", line)
    if len(letters) < 3:
        return True
    if dates_in(line) or amounts_in(line):
        return True
    words = [w.lower().strip(".:#,") for w in re.findall(r"[^\s]+", line)]
    words = [w for w in words if not re.fullmatch(r"[\d\-/.#:]+", w)]
    return all(w in _TITLE_WORDS for w in words)


def find_vendor(text: str, own_names=(), header_lines: int = 8):
    """Vendor name or None. own_names are lower-cased names to skip."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    own = [n.lower() for n in own_names if n]

    def usable(line):
        low = line.lower()
        return (not any(n in low for n in own) and not _NOT_VENDOR.search(line)
                and not _is_title_or_value(line))

    for line in lines[:header_lines]:
        if _LEGAL_FORM.search(line) and not any(n in line.lower() for n in own):
            name = _clean_vendor(line)
            if (_LEGAL_FORM.search(name) and not _NOT_VENDOR.search(name)
                    and len(re.sub(r"[^A-Za-zÄÖÜäöüß]", "", name)) >= 3):
                return name
    for line in lines[:header_lines * 2]:
        if usable(line):
            name = _clean_vendor(line)
            if (len(re.sub(r"[^A-Za-zÄÖÜäöüß]", "", name)) >= 3
                    and name.lower() not in _GENERIC_ALONE):
                return name
    return None


# ------------------------------------------------------------------ invoice id

_ID_RE = re.compile(
    r"(?:rechnungs?-?\s?(?:nr|nummer)|rechnung|invoice\s?(?:no|number|nr|#)?|beleg-?\s?nr|"
    r"bon-?\s?nr|quittung\s?nr|receipt\s?(?:no|number|#)|document\s?no)"
    r"\.?\s*:?\s*#?\s*([A-Z0-9][A-Z0-9\-/]{1,30})", re.I)
_PERIOD = re.compile(r"\d{1,2}[/.-]\d{2,4}")


def find_invoice_id(text: str):
    text = text or ""
    for m in _ID_RE.finditer(text):
        value = m.group(1).strip("-/")
        if re.match(r"[.,]\d", text[m.end():m.end() + 2]):
            continue                                   # part of a date or amount
        if (len(value) >= 3 and any(c.isdigit() for c in value)
                and not dates_in(value) and not _PERIOD.fullmatch(value)):
            return value
    return None


# ------------------------------------------------------------------ all fields

def extract_fields(text: str, own_names=()) -> dict:
    """analyzeResult-style fields dict (VendorName, InvoiceDate, InvoiceTotal,
    InvoiceId), each with a low confidence. Missing fields are left out."""
    fields = {}
    vendor = find_vendor(text, own_names)
    if vendor:
        fields["VendorName"] = {"valueString": vendor, "confidence": CONFIDENCE}
    when = find_date(text)
    if when:
        fields["InvoiceDate"] = {"valueDate": when, "confidence": CONFIDENCE}
    total = find_total(text)
    if total:
        amount, currency, conf = total
        fields["InvoiceTotal"] = {"valueCurrency": {"amount": amount, "currencyCode": currency},
                                  "confidence": conf}
    inv_id = find_invoice_id(text)
    if inv_id:
        fields["InvoiceId"] = {"valueString": inv_id, "confidence": CONFIDENCE}
    return fields

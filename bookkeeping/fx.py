# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Foreign-currency reconciliation from the statement side.

WHY
    A receipt paid abroad prints its total in the local currency (for example
    45,00 CHF), while the card statement books the converted EUR amount.
    No EUR amount tier can ever match the two. A vendor-name fallback exists,
    but it is weak: the name has to survive OCR on a thermal receipt and
    resemble the bank's descriptor.

THE GOOD NEWS
    The Visa export already carries the original amount and the bank's rate:

        "FONDUE STUBE BEISPIEL, ZUERICH CHF 45,00 0,94000"
        45.00 / 0.94 = 47.87  -> matches the booked EUR to the cent

    Comparing the invoice's own currency total against the bank's own figure
    for the same transaction is exact, not fuzzy. Such matches are accepted
    like a reference hit instead of a name-based needs-review.

    The Amex activity CSV has only Datum/Beschreibung/Betrag, so it carries no
    foreign-currency figure; Amex FX charges stay on the vendor-name tier.

USAGE
    fx = parse_descriptor_fx(charge.descriptor)
    if fx and invoice_currency == fx.currency:
        if fx.matches(invoice_amount):
            ...   # exact foreign-currency match
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Currency codes recognised in bank descriptors.
_CURRENCIES = "USD|GBP|CHF|SEK|NOK|DKK|PLN|CZK|TRY|AED|CAD|AUD|JPY"

#: "CHF 45,00 0,94000"  -> code, german-formatted amount, german-formatted rate
_FX_RE = re.compile(
    rf"\b({_CURRENCIES})\s+([\d][\d.]*,\d{{2}})\s+([\d]+[.,][\d]+)\b",
    re.IGNORECASE,
)

#: Same, but rate absent: "CHF 45,00"
_FX_NO_RATE_RE = re.compile(
    rf"\b({_CURRENCIES})\s+([\d][\d.]*,\d{{2}})\b",
    re.IGNORECASE,
)

#: Amex statement PDF wording.
_REF_RATE_RE = re.compile(r"referenzwechselkurs\s+([\d]+[.,][\d]+)", re.IGNORECASE)


def _de_float(s: str) -> float:
    """German money/rate string -> float. '1.500,00' -> 1500.0, '0,94000' -> 0.94.

    A bare '36.5000' (Amex prints the rate dot-decimal) must NOT be read as
    365000: treat a single dot with >2 trailing digits as a decimal point.
    """
    s = s.strip()
    if "," in s:
        return float(s.replace(".", "").replace(",", "."))
    if s.count(".") == 1:
        whole, frac = s.split(".")
        if len(frac) != 3:          # 3 digits after a lone dot = thousands sep
            return float(s)
        return float(whole + frac)
    return float(s.replace(".", ""))


@dataclass
class FxInfo:
    currency: str
    foreign_amount: float
    rate: float = None              # foreign units per 1 EUR, as the bank prints it
    eur_amount: float = None        # derived, when a rate is available

    def matches(self, invoice_amount, tolerance: float = 0.02) -> bool:
        """True when the invoice's printed foreign-currency total equals the
        foreign amount the bank booked. Exact by design - both numbers come from
        the same transaction, so any real gap is a tip or a different charge."""
        if invoice_amount is None:
            return False
        return abs(float(invoice_amount) - self.foreign_amount) <= tolerance

    def implied_eur(self):
        if self.rate:
            return round(self.foreign_amount / self.rate, 2)
        return None


def parse_descriptor_fx(descriptor: str):
    """Pull foreign-currency info out of a bank descriptor. None when absent."""
    if not descriptor:
        return None

    m = _FX_RE.search(descriptor)
    if m:
        cur, amt, rate = m.group(1).upper(), _de_float(m.group(2)), _de_float(m.group(3))
        info = FxInfo(cur, amt, rate)
        info.eur_amount = info.implied_eur()
        return info

    m = _FX_NO_RATE_RE.search(descriptor)
    if m:
        return FxInfo(m.group(1).upper(), _de_float(m.group(2)))
    return None


def parse_statement_rate(text: str):
    """Amex statement PDF: 'Referenzwechselkurs 1.0850' -> 1.085."""
    m = _REF_RATE_RE.search(text or "")
    return _de_float(m.group(1)) if m else None


def fx_candidate(charge, invoice, invoice_currency=None, invoice_amount=None) -> bool:
    """True when the invoice's FOREIGN total reconciles with the charge's booked
    foreign amount. Use as an additional matching tier alongside the EUR tiers.

    invoice_currency / invoice_amount default to the invoice's own attributes,
    so this works once di_client is fixed to keep currencyCode.
    """
    fx = parse_descriptor_fx(getattr(charge, "descriptor", ""))
    if fx is None:
        return False
    cur = invoice_currency or getattr(invoice, "currency", None)
    amt = invoice_amount if invoice_amount is not None else getattr(invoice, "amount", None)
    if not cur or cur.upper() != fx.currency:
        return False
    return fx.matches(amt)

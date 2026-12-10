# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Deterministic filename for a matched receipt.

Filename:  {YYYY}.{MM}.{DD}_{vendor}_IN_EUR {amount}.pdf
  - date   = statement transaction date (NOT the invoice's printed date)
  - amount = German format: '.' thousands, ',' decimal, 2 decimals
  - '_IN_EUR ' is a literal marker (single space before amount) so the
    accountant's import can read date, vendor and amount from the name alone.
"""

import os
import re
from datetime import datetime

from bookkeeping.money import german_amount


def build_filename(charge_date_iso: str, canonical_vendor: str, amount: float) -> str:
    dt = datetime.strptime(charge_date_iso, "%Y-%m-%d")
    # Strip characters illegal in file paths (a bank payee like "1/MAX MUSTER"
    # carries a slash that would otherwise split the path).
    vendor = re.sub(r'[\\/:*?"<>|,+]', " ", canonical_vendor)
    vendor = re.sub(r"\s+", " ", vendor).strip() or "Unknown"
    date_part = f"{dt.year}.{dt.month:02d}.{dt.day:02d}"
    return f"{date_part}_{vendor}_IN_EUR {german_amount(amount)}.pdf"


def resolve_collision(filename: str, existing: set) -> str:
    """Append a space and counter to the vendor; leave date/amount parseable."""
    folded = {n.casefold() for n in existing}
    if filename.casefold() not in folded:
        return filename
    stem, ext = os.path.splitext(filename)
    head, marker, tail = stem.partition("_IN_EUR")
    n = 1

    def candidate(n):
        return f"{head} {n}{marker}{tail}{ext}"
    while candidate(n).casefold() in folded:
        n += 1
    return candidate(n)

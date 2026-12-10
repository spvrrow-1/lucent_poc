# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""German statement amounts. Account-specific signs stay at the parser boundary."""
import re

def parse_german_amount(text: str):
    """German money string -> float. Handles ' EUR' suffix, thousands '.',
    decimal ',', and leading/trailing sign. Returns None if not a number."""
    s = text.strip().replace("EUR", "").replace("\xa0", " ").strip()
    if not s:
        return None
    neg = s.startswith("-") or s.endswith("-")
    s = s.strip("-").strip()
    if not re.fullmatch(r"(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{1,2})?", s):
        return None
    s = s.replace(".", "").replace(",", ".")
    try:
        val = round(float(s), 2)
    except ValueError:
        return None
    return -val if neg else val


def german_amount(amount: float) -> str:
    """1234.5 -> '1.234,50' ; 9.99 -> '9,99'."""
    s = f"{abs(amount):,.2f}"            # US: '1,234.50'
    return s.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


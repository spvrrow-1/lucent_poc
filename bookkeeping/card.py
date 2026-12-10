# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Which card paid for a receipt - a disambiguator for equal amounts.

WHY THIS EXISTS
    Two restaurant receipts on consecutive days can carry exactly the same
    total, one paid by Amex and one by Visa. Amount alone cannot separate
    them, and with dates days apart, date proximity is a coin flip.

    But the POS slip printed on every card receipt names the scheme and often
    the last four digits, and each charge already knows its statement bucket.
    That makes the card a hard, cheap discriminator sitting in the OCR text.

WHAT IT IS NOT
    Not a matching tier on its own. A receipt paid by Amex tells you the charge
    is on the Amex statement; it does not tell you which Amex charge. Use it to
    REJECT candidates from the wrong bucket, and to break ties.
"""

from __future__ import annotations

import re

#: bucket -> (scheme keywords, known last-4). A card is replaced from time to
#: time and one account can have several card numbers, so an unknown last-4 is
#: never treated as a contradiction - only a known-wrong one is.
from .accounts import BUCKET_CARDS

_SCHEMES = [
    ("amex", re.compile(r"american\s*express|\bamex\b", re.I)),
    ("visa", re.compile(r"\bvisa\b|payw?ave", re.I)),
    ("mastercard", re.compile(r"master\s*card|maestro", re.I)),
]

#: '***********1234', '**** **** **** 5678', 'K.N.:***********1234'
_LAST4 = re.compile(r"[*x∗]{3,}[\s*x]*(\d{4})\b", re.I)


def detect_card(text: str) -> dict:
    """What the POS slip says. Empty dict when the receipt is cash or unreadable."""
    if not text:
        return {}
    out = {}
    for name, rx in _SCHEMES:
        if rx.search(text):
            out["scheme"] = name
            break
    last4 = _LAST4.findall(text)
    if last4:
        # A slip can print the card twice; the modal value is the card.
        out["last4"] = max(set(last4), key=last4.count)
    return out


def bucket_verdict(card: dict, bucket: str) -> str:
    """'match' | 'conflict' | 'unknown' for this receipt against this bucket.

    'conflict' is the useful one: it lets the matcher drop a candidate that the
    amount would otherwise have accepted.
    """
    if not card or bucket not in BUCKET_CARDS:
        return "unknown"

    schemes, last4s = BUCKET_CARDS[bucket]

    if card.get("last4"):
        # A known last-4 is decisive in both directions.
        for b, (_, known) in BUCKET_CARDS.items():
            if card["last4"] in known:
                return "match" if b == bucket else "conflict"

    if card.get("scheme") and schemes:
        return "match" if any(card["scheme"] in s or s in card["scheme"]
                              for s in schemes) else "conflict"

    if card.get("scheme") and not schemes:
        # Card-paid receipt against the transfer-only Giro account.
        return "conflict"

    return "unknown"


def _text_of(inv) -> str:
    """Everything readable about one invoice: its OCR tokens and its vendor."""
    parts = list(getattr(inv, "text_tokens", None) or [])
    v = getattr(inv, "vendor", "") or ""
    if v:
        parts.append(v)
    return " ".join(parts)


def filter_candidates(candidates, charge, _unused_text=None):
    """Drop candidates whose OWN receipt names a card from another statement.

    Each candidate is judged on its own text. An earlier version took a single
    blob of text and dropped everything or nothing, which is wrong the moment
    the candidates disagree - and disagreeing is the entire case this exists
    for: two receipts, same total, different cards.

    `candidates` is the matcher's [(tier, invoice)] list. Only ever REMOVES, so
    a misread card costs a match rather than creating a false one. A known
    conflict is still rejected when it is the sole candidate; the caller
    returns the reason so it can be reviewed.
    """
    bucket = getattr(charge, "bucket", "")
    if not bucket:
        return candidates, ""

    kept, dropped = [], []
    for entry in candidates:
        inv = entry[1] if isinstance(entry, tuple) else entry
        card = detect_card(_text_of(inv))
        if card and bucket_verdict(card, bucket) == "conflict":
            label = card.get("scheme", "card")
            if card.get("last4"):
                label += f" ...{card['last4']}"
            dropped.append((getattr(inv, "source_file", "?"), label))
        else:
            kept.append(entry)

    if not dropped:
        return candidates, ""

    detail = ", ".join(f"{name} was paid by {label}" for name, label in dropped)
    return kept, f"card mismatch - {detail}, not {bucket}"

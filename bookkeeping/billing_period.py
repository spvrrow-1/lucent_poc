# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Contractor invoices usually bill the month BEFORE the payment.

WHY THIS EXISTS
    A monthly contractor invoice is typically dated the last day of the month
    of work and paid by bank transfer some days into the next month. When the
    next month's invoice already sits in the pool, two invoices from the same
    person are candidates for one transfer, and the one dated CLOSER to the
    payment is usually the wrong one (it bills the current month).

    So any rule that breaks a tie by date proximity gets transfers wrong as
    soon as two invoices from the same person are in the pool.

WHAT THIS MODULE ASSERTS, AND WHAT IT DOES NOT
    It does NOT assert "the invoice is always in the previous month". Some
    invoices are paid a day before their printed date, and ordinary suppliers
    invoice and collect inside the same month.

    It asserts the one thing that holds throughout: an invoice cannot be
    meaningfully dated well AFTER the payment that settles it. A few days of
    slack covers back-dating and clock differences; three weeks does not.
"""

from __future__ import annotations

from datetime import datetime

#: Descriptors for money leaving by transfer - the contractor payment run.
#: Direct debits (Lastschrift) are deliberately absent: utilities and telecom
#: providers bill and collect inside the same month and behave normally.
_TRANSFER_MARKERS = (
    "auslandszahlungsverk",     # international transfer - the contractor run
    "überweisung online",
    "ueberweisung online",
    "s-rz überw",
    "s-rz ueberw",
)

#: How many days an invoice may be dated AFTER the charge that pays it.
#: Five days is enough slack for a payment made a day before the printed
#: invoice date and for a scanner's date being read a day out; it is nowhere
#: near the ~18 days that separate a next-month invoice from this month's
#: payment, which is the case this has to reject.
FUTURE_GRACE_DAYS = 5


def is_transfer(charge) -> bool:
    """Is this charge an outgoing bank transfer (so: probably a contractor)?"""
    d = (getattr(charge, "descriptor", "") or "").lower()
    return any(m in d for m in _TRANSFER_MARKERS)


def _days_after(charge_date: str, invoice_date: str):
    """Days the invoice is dated AFTER the charge. Negative = before it.

    None when either date is unreadable - we never exclude on a field we
    failed to read.
    """
    if not charge_date or not invoice_date:
        return None
    try:
        c = datetime.strptime(charge_date[:10], "%Y-%m-%d")
        i = datetime.strptime(invoice_date[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return (i - c).days


def plausible(charge, inv, grace_days: int = FUTURE_GRACE_DAYS) -> bool:
    """Could this invoice have been settled by this charge?

    False only when the invoice is dated well after the payment. An invoice
    with no readable date stays plausible; it simply cannot win on its own.
    """
    after = _days_after(getattr(charge, "charge_date", ""),
                        getattr(inv, "invoice_date", "") or "")
    return True if after is None else after <= grace_days


def filter_candidates(charge, candidates, grace_days: int = FUTURE_GRACE_DAYS):
    """Drop candidates dated after the charge. Returns (kept, reason).

    Only ever REMOVES, never promotes - so a misread invoice date costs a match
    rather than inventing one. If it would remove everything, it removes
    everything: an absent plausible invoice must not turn a known future-period
    invoice into a confirmed match.
    """
    if not is_transfer(charge):
        return candidates, ""
    kept = [c for c in candidates
            if plausible(charge, c[1] if isinstance(c, tuple) else c, grace_days)]
    if not kept:
        return [], "No plausible invoice: every candidate is dated more than five days after the transfer."
    if len(kept) == len(candidates):
        return candidates, ""
    return kept, (f"dropped {len(candidates) - len(kept)} invoice(s) dated more than "
                  f"{grace_days} days after the charge - an invoice cannot be paid "
                  f"before it is written")


def use_date_proximity(charge) -> bool:
    """May date closeness be used to break a tie for this charge?

    No, for transfers. The contractor invoice that belongs to a payment is
    usually the OLDER of the two on file, so proximity actively points the
    wrong way. For card charges it stays available: a POS receipt really is
    written the day it is paid.
    """
    return not is_transfer(charge)

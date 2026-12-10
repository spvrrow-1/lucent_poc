# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Candidate selection for matcher.match(): uniqueness first, never guess.

THE PROBLEM
    An earlier version accepted exact-amount matches regardless of date and,
    when several invoices qualified, picked the one with the closest date. Any
    unused invoice whose total equalled the charge to the cent could win,
    silently and confidently wrong.

WHAT REAL DATA SHOWED
    Within a single month, same-amount collisions were almost always the SAME
    vendor split across documents. Cross-vendor same-amount collisions inside
    one month were very rare. So an exact amount IS a near-unique key, but
    only within a month and only when the pool contains real invoices.

THE RULES, IN ORDER
    1. UNIQUENESS FIRST. Exactly one candidate at the best tier -> accept.
       This deliberately does NOT require a vendor match, because contractor
       invoices often carry no clean, matchable name.
    2. AMBIGUITY NEEDS EVIDENCE. Several candidates -> try to single one out by
       reference-number hit, then vendor-token overlap, then a tight date bound.
       Exactly one survivor -> accept. Otherwise ->
    3. REFUSE TO GUESS. Still tied -> needs-review, carrying every candidate and
       the reason. Never pick by date proximity alone.

Also adds month scoping (MONTH_SCOPE_DAYS): an invoice more than N days away
from the charge is not a candidate at all, which stops last month's recurring
subscription from being consumed by this month's charge.

`used` is set by the caller ONLY when a match is actually accepted, so a
rejected candidate stays available for a later, better charge.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

#: An invoice further than this from the charge date is not a candidate at all.
#: 0 disables scoping. 45 covers the observed worst case (invoice issued well
#: before a card posts) without reaching into the adjacent statement cycle.
MONTH_SCOPE_DAYS = 45

#: Tight bound used only to break a tie between several equally-good candidates.
TIEBREAK_DAYS = 10


@dataclass
class Selection:
    invoice: object = None
    status: str = "missing"          # found / needs-review / missing
    notes: str = ""
    candidates: list = field(default_factory=list)


def _day_gap(charge_date: str, invoice_date: str):
    """Absolute days between charge and invoice. None when the invoice has no date."""
    if not invoice_date:
        return None
    try:
        a = datetime.strptime(charge_date, "%Y-%m-%d")
        b = datetime.strptime(invoice_date, "%Y-%m-%d")
    except ValueError:
        return None
    return abs((a - b).days)


def _describe(inv) -> str:
    v = (getattr(inv, "vendor", "") or "?").strip()
    d = getattr(inv, "invoice_date", "") or "no-date"
    a = getattr(inv, "amount", None)
    return f"{getattr(inv, 'source_file', '?')} [{v} | {d} | {a}]"


def in_scope(charge_date: str, inv, scope_days: int = MONTH_SCOPE_DAYS) -> bool:
    """Month scoping. An invoice with no readable date stays in scope - we cannot
    exclude on a field we failed to read - but it can never win rule 1 alone;
    it will be flagged by rule 3 whenever anything else competes."""
    if not scope_days:
        return True
    gap = _day_gap(charge_date, getattr(inv, "invoice_date", "") or "")
    return True if gap is None else gap <= scope_days


def select(charge, candidates, ref_hit_fn=None, vendor_overlap_fn=None) -> Selection:
    """candidates: list of (tier, invoice), lower tier = stronger evidence.

    Returns a Selection. The caller marks `invoice.used = True` only if
    `invoice` is not None.
    """
    if not candidates:
        return Selection(status="missing", notes="no candidate invoice")

    # ---- Rule 0: an invoice cannot be paid before it is written ------------
    # Contractor invoices are for the month BEFORE the payment, so a person's
    # NEXT invoice is usually sitting in the pool alongside the one this charge
    # settles. Removing anything dated after the charge separates them without
    # any appeal to date proximity, which for transfers points the wrong way.
    period_note = ""
    try:
        from . import billing_period
        candidates, period_note = billing_period.filter_candidates(charge, candidates)
    except ImportError:
        billing_period = None

    if not candidates:
        return Selection(status="needs-review", notes=period_note or "no candidate satisfies the billing period")

    # Keep only the strongest tier present - a fuzzy match never competes with
    # an exact one.
    best_tier = min(t for t, _ in candidates)
    short = [inv for t, inv in candidates if t == best_tier]
    all_desc = [_describe(i) for i in short]

    # ---- Rule 1: uniqueness is sufficient evidence ------------------------
    def _note(text):
        return f"{text}; {period_note}" if period_note else text

    if len(short) == 1:
        inv = short[0]
        if best_tier <= 0:
            return Selection(inv, "found",
                             _note("unique match at tier %d" % best_tier), all_desc)
        if best_tier == 1:
            return Selection(inv, "needs-review",
                             _note("amount matched within cent tolerance (not exact)"),
                             all_desc)
        return Selection(inv, "needs-review",
                         _note("matched by vendor name only "
                               "(amount/number did not link)"), all_desc)

    # ---- Rule 2: ambiguity needs evidence --------------------------------
    desc_low = (charge.descriptor or "").lower()

    if ref_hit_fn is not None:
        hits = [i for i in short if ref_hit_fn(i, desc_low)]
        if len(hits) == 1:
            return Selection(hits[0], "found",
                             f"{len(short)} candidates, singled out by reference number",
                             all_desc)
        if len(hits) > 1:
            short = hits
            all_desc = [_describe(i) for i in short]

    if vendor_overlap_fn is not None:
        scored = [(vendor_overlap_fn(charge.descriptor, getattr(i, "vendor", "") or ""), i)
                  for i in short]
        top = max(s for s, _ in scored)
        if top > 0:
            winners = [i for s, i in scored if s == top]
            if len(winners) == 1:
                return Selection(winners[0], "found",
                                 f"{len(short)} candidates, singled out by vendor name",
                                 all_desc)
            short = winners
            all_desc = [_describe(i) for i in short]

    # Date proximity is a LAST resort, and only for card charges. On a
    # contractor transfer the right invoice is usually the older of the two on
    # file (it bills the previous month), so proximity points the wrong way -
    # this is the rule that produced the wrong contractor filings.
    if billing_period is None or billing_period.use_date_proximity(charge):
        # `(gap or 999)` was a real bug: a gap of 0 - an invoice dated exactly
        # on the charge date, which is the strongest possible date evidence -
        # is falsy, so it scored 999 and was excluded. Test the None case.
        def _gap_or_far(i):
            g = _day_gap(charge.charge_date, getattr(i, "invoice_date", "") or "")
            return 999 if g is None else g

        near = [i for i in short if _gap_or_far(i) <= TIEBREAK_DAYS]
        if len(near) == 1:
            return Selection(near[0], "found",
                             _note(f"{len(short)} candidates, singled out by date "
                                   f"(only one within {TIEBREAK_DAYS} days)"),
                             all_desc)

    # ---- Rule 3: refuse to guess -----------------------------------------
    why = ("no reference or vendor evidence to separate them, and date "
           "proximity is not trusted on a contractor transfer"
           if billing_period is not None and not billing_period.use_date_proximity(charge)
           else "no reference / vendor / date evidence to separate them")
    return Selection(
        None, "needs-review",
        f"AMBIGUOUS: {len(short)} equally-good candidates at tier {best_tier}, {why}",
        all_desc)

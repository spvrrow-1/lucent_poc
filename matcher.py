# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Amount-first matching of statement charges to extracted invoices.

Deterministic. No fuzzy OCR here - the invoice's vendor/amount/date already came
from Azure Document Intelligence (or the demo extracts); this module pairs them
with statement charges and assigns the canonical vendor name from the alias list.

Matching rules:
  0. Reference-first: if the invoice's number (a distinctive token from its text)
     appears in the bank descriptor, that is a definitive match - independent of
     amount and date. This catches contractor invoices whose EUR total Document
     Intelligence can't read reliably but whose invoice number is echoed in the
     statement's purpose text.
  1. Amount-first: exact match preferred; small cent tolerance as fallback.
  2. Date window: invoice_date <= charge_date <= invoice_date + DATE_WINDOW_DAYS
     (some vendors bill up to ~14d late). Window only disambiguates duplicate amounts.
  3. If several remain, closest invoice date wins, then vendor-token overlap.
Each invoice can be consumed by only one charge.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime

from bookkeeping.matcher_fix import select as _select, in_scope as _in_scope
from bookkeeping.fx import parse_descriptor_fx as _parse_fx
from bookkeeping.card import filter_candidates as _card_filter

import config

DATE_WINDOW_DAYS = 16    # invoice issued up to N days BEFORE the charge (vendor billing lag)
DATE_LEAD_DAYS = 35      # invoice dated up to N days AFTER the charge (issued post-purchase, or prepaid rent)
CENT_TOLERANCE = 0.02
# Restaurant tips: the card posts food+tip, but DI reads the printed food total. A charge
# up to TIP_MAX_FRACTION above (and at most TIP_MAX_EUR above) an invoice total is accepted
# as a tip-inclusive match (flagged needs-review). Bounds keep an ordinary gratuity in, big
# gaps out.
TIP_MAX_FRACTION = 0.30
TIP_MAX_EUR = 40.0


@dataclass
class Invoice:
    source_file: str
    vendor: str                 # DI VendorName / VendorAddressRecipient
    amount: float               # DI InvoiceTotal
    invoice_date: str           # ISO YYYY-MM-DD (DI InvoiceDate), or "" if none
    confidence: float = 1.0
    invoice_id: str = ""        # DI InvoiceId
    currency: str = ""          # ISO code from DI valueCurrency.
                                # Empty means DI reported none (treat as EUR).
    used: bool = False
    # --- multi-invoice-PDF support ---
    pages: list = field(default_factory=list)  # 1-based page numbers this invoice spans
    doc_index: int = 0          # position among the documents DI found in the source
    doc_count: int = 1          # how many invoices DI found in the source file
    source_pages_total: int = 1 # total pages in the source file
    # --- reference-number matching (contractor invoices DI can't read by amount) ---
    ref_tokens: list = field(default_factory=list)  # distinctive tokens from the invoice
                                # text (invoice no. etc.); a hit in the bank descriptor
                                # is a definitive match, independent of amount/date.
    amount_candidates: list = field(default_factory=list)  # EUR amounts from the invoice
                                # text; used to confirm/disambiguate a reference hit when an
                                # invoice number is shared across contractors.
    text_tokens: list = field(default_factory=list)  # significant words from the invoice text
                                # (incl. the person it's billed for) for reimbursement linking.
    offline: bool = False       # fields guessed by the offline fallback, never 'found'


@dataclass
class MatchResult:
    charge: object              # charges_parser.Charge
    canonical_vendor: str
    expense_type: str
    status: str                 # "found" / "missing" / "needs-review"
    invoice: Invoice = None
    notes: str = ""
    invoices: list = None       # for a reimbursement bundle: several receipts -> one charge


# Giro booking-type words (longest first) stripped from the START of a descriptor
# when building the vendor NAME (they stay in the descriptor for ignore/alias matching).
_GIRO_TYPES = [
    "gutschriftüberweisung", "gutschrift überweisung", "überweisung online",
    "auslandszahlungsverkehr", "auslandszahlungsverk.", "auslandszahlungsverk",
    "folgelastschrift", "basislastschrift", "lastschrift", "kartenzahlung",
    "gutschrift", "überweisung", "dauerauftrag", "entgeltabrechnung",
    "s-rz überw. beleg", "echtzeitüberweisung",
]


def _strip_giro_type(s: str) -> str:
    """Strip a leading Giro booking-type word and any '/ Wert: DD.MM.YYYY' fragment."""
    out = s.lstrip()
    low = out.lower()
    for t in _GIRO_TYPES:
        if low.startswith(t):
            out = out[len(t):].lstrip(" /")
            break
    return re.sub(r"^\s*/?\s*wert:\s*\d{2}\.\d{2}\.\d{4}\s*", "", out, flags=re.I)


def canonicalize(descriptor: str, aliases):
    """aliases: list of (keyword_lower, canonical, expense_type, needs_receipt).
    Returns (canonical, expense_type, needs_receipt) by 'descriptor contains
    keyword'; longest keyword wins (more specific). Falls back to raw descriptor."""
    desc = descriptor.lower()
    best = None
    for kw, canonical, etype, needs in aliases:
        if kw and kw in desc:
            if best is None or len(kw) > len(best[0]):
                best = (kw, canonical, etype, needs)
    if best:
        return best[1], best[2], best[3]
    # No alias yet: provisional guess from the descriptor. First strip the Giro booking
    # type (kept in the descriptor for ignore-matching) so it doesn't become the name.
    cleaned = _strip_giro_type(descriptor.strip())
    # SEPA contractor line '1/NAME Ref.: ...' -> take the NAME between the prefix and
    # the first Ref/Betrag/Entgelt/KD/RNR token (so '1/MAX MUSTER Ref.: ...' -> 'Max Muster').
    m = re.match(r"\s*\d+/\s*(.+?)\s+(?:ref\.?:|betrag|entgelt|kd\b|rnr\b)", cleaned, re.I)
    if m:
        cleaned = m.group(1)
    else:
        cleaned = re.sub(r"^\s*\d+/", "", cleaned)   # drop a bare '1/' prefix
        # Card-processor descriptors look like 'VENDOR+*+AB12CD34, 800-555-0100' or
        # 'CARDPROC *SHOPNAME, 0800123456'. Drop everything after the first comma
        # (location/phone), the '*'/'+' separators, and any token containing a digit
        # (invoice codes, phone numbers) so only real name words remain.
        cleaned = re.sub(r"[*+]", " ", cleaned.split(",")[0])
        words = [w for w in cleaned.split()
                 if re.search(r"[A-Za-zÄÖÜäöü]", w) and not re.search(r"\d", w)]
        if words:
            cleaned = " ".join(words)
    return " ".join(cleaned.split()[:3]).title(), "", "Yes"


def _within_window(invoice_date: str, charge_date: str) -> bool:
    if not invoice_date:
        return True  # no date from DI -> don't exclude on date
    try:
        inv = datetime.strptime(invoice_date, "%Y-%m-%d")
        chg = datetime.strptime(charge_date, "%Y-%m-%d")
    except ValueError:
        return False
    delta = (chg - inv).days   # >0 invoice before charge, <0 invoice after charge
    return -DATE_LEAD_DAYS <= delta <= DATE_WINDOW_DAYS


def _amount_in_set(target: float, amounts) -> bool:
    """True if `target` matches any amount in the set (exact or within tolerance)."""
    for a in amounts:
        if a is None:
            continue
        if abs(a - target) <= CENT_TOLERANCE:
            return True
    return False


def _amount_matches(a: float, b: float):
    if abs(a - b) < 0.005:
        return 0          # exact
    if abs(a - b) <= CENT_TOLERANCE:
        return 1          # within cent tolerance
    return None           # no match


def _ref_hit(inv, descriptor_low: str) -> bool:
    """True if any of the invoice's distinctive tokens (invoice number etc.)
    appears in the (lower-cased) bank descriptor. Tokens are pre-filtered to be
    long/specific, so a hit is a confident match."""
    for tok in inv.ref_tokens or ():
        t = tok.lower()
        if len(t) >= 7 and t in descriptor_low:
            return True
    return False


def _fx_hit(inv, charge, info=None) -> bool:
    """True when the invoice's foreign-currency total equals the foreign amount
    the bank booked for this charge.

    Requires the invoice to carry a currency (di_client keeps valueCurrency's
    currencyCode) and the descriptor to carry the bank's
    original-currency figure. Both absent -> no opinion, and the ordinary EUR
    tiers apply as before.
    """
    cur = (getattr(inv, "currency", "") or "").upper()
    if not cur or cur == "EUR":
        return False
    if info is None:
        info = _parse_fx(getattr(charge, "descriptor", "") or "")
    if info is None or info.currency != cur:
        return False

    # The DI total is compared against the bank's original-currency figure.
    if info.matches(getattr(inv, "amount", None)):
        return True
    # amount_candidates are explicitly EUR-tagged; they cannot corroborate TRY/USD.
    return False


def _vendor_overlap(charge_desc: str, invoice_vendor: str) -> int:
    a = {w for w in charge_desc.lower().split() if len(w) > 3}
    b = {w for w in invoice_vendor.lower().split() if len(w) > 3}
    return len(a & b)


# Common corporate/address/format words that don't identify a vendor.
_NAME_STOP = {"gmbh", "mbh", "ohg", "kgaa", "corp", "ltd", "inc", "llc", "sarl", "srl",
              "germany", "deutschland", "munich", "muenchen", "münchen", "berlin",
              "frankfurt", "strasse", "straße", "www", "com", "http", "https",
              "rechnung", "invoice", "gesamt", "summe", "betrag", "datum", "page", "seite",
              "restaurant", "restaurants", "gastronomie", "tankstelle", "service"}


def _name_link(descriptor: str, inv) -> int:
    """Count of distinctive (>=4-char, non-stopword) tokens shared between the bank
    descriptor and the invoice (DI vendor + invoice text). Last-resort link for
    foreign-currency invoices whose amount can't match (e.g. a USD SaaS bill charged in
    EUR), where the vendor name still appears in the bank line."""
    desc_low = descriptor.lower()
    # De-spaced vendor as a strong single signal: a merchant whose invoice vendor is
    # 'Cloud Mail Box' shows on the statement as 'WWW.CLOUDMAILBOX.COM' - the spaced vs
    # concatenated forms never share tokens, but the concatenated vendor (>=6 chars)
    # appearing in the de-punctuated descriptor is a confident merchant match on its own.
    # Build it from the vendor's distinctive words only - drop corporate suffixes
    # (Inc/GmbH/Ltd...) so 'Data Feed Inc.' -> 'datafeed' still matches the
    # 'WWW.DATAFEED.IO' charge (the 'inc' would otherwise break the substring).
    vend = "".join(w for w in re.findall(r"[a-z0-9äöüß]+", (inv.vendor or "").lower())
                   if w not in _NAME_STOP)
    if len(vend) >= 6 and vend in re.sub(r"[^a-z0-9äöüß]", "", desc_low):
        return 2
    ch = {w for w in re.findall(r"[a-zäöüß]{4,}", desc_low) if w not in _NAME_STOP}
    if not ch:
        return 0
    words = set(re.findall(r"[a-zäöüß]{4,}", (inv.vendor or "").lower())) | set(inv.text_tokens or [])
    words = {w for w in words if w not in _NAME_STOP}
    return len(ch & words)


def _inv_amount(inv):
    """Use a total, or an unambiguous fallback; never guess the largest number."""
    if (getattr(inv, "currency", "") or "EUR").upper() != "EUR":
        return None
    if inv.amount is not None:
        return inv.amount
    return inv.amount_candidates[0] if len(inv.amount_candidates) == 1 else None


def _is_reimbursement(descriptor: str) -> bool:
    d = descriptor.lower()
    return any(k in d for k in config.REIMBURSEMENT_KEYWORDS)


def _link_tokens(descriptor: str):
    """Distinctive name tokens from a reimbursement charge (to find the receipts billed
    for that person), dropping the reimbursement keyword words."""
    kw_words = set()
    for k in config.REIMBURSEMENT_KEYWORDS:
        kw_words.update(k.split())
    return {t for t in re.findall(r"[a-zäöü]{4,}", descriptor.lower()) if t not in kw_words}


def _reimbursement_pass(results, invoices):
    """One transfer covering several receipts. For each still-missing charge that reads
    like a reimbursement, gather the unmatched receipts that name the same person and,
    if their amounts SUM to the charge, bundle them (else flag needs-review)."""
    for res in results:
        if res.status != "missing" or not _is_reimbursement(res.charge.descriptor):
            continue
        ch = res.charge
        links = _link_tokens(ch.descriptor)
        if not links:
            continue
        bundle = [inv for inv in invoices
                  if not inv.used and (links & set(inv.text_tokens))
                  and _in_scope(ch.charge_date, inv)
                  and _within_window(inv.invoice_date, ch.charge_date)]
        if not bundle:
            continue
        amts = [_inv_amount(b) for b in bundle]
        if all(a is not None for a in amts) and abs(sum(amts) - ch.amount) <= CENT_TOLERANCE:
            # Keep every receipt attached to this one transfer. Downstream filing
            # and review must not collapse the bundle to its first member or treat
            # the reimbursement transfer itself as an additional invoice cost.
            for b in bundle:
                b.used = True
            res.status, res.invoices = "found", bundle
            res.notes = f"reimbursement bundle of {len(bundle)} receipts"
        else:
            tot = sum(a for a in amts if a is not None)
            res.status = "needs-review"
            res.notes = (f"reimbursement: {len(bundle)} candidate receipt(s) sum {tot:.2f} "
                         f"vs charge {ch.amount:.2f} - verify/file manually")


# Booking types that pull or send exactly the billed amount. A gratuity is only ever
# added at the till on a card payment, so the tip band must never apply to these
# (a car-insurance direct debit was once matched to unrelated receipts as
# "total+tip").
_NO_TIP_TYPES = ("lastschrift", "überweisung", "ueberweisung", "dauerauftrag",
                 "gutschrift", "auslandszahlungsverk", "entgelt")


def _tip_possible(descriptor: str) -> bool:
    words = (descriptor or "").lower().split()
    first = words[0] if words else ""
    return not any(t in first for t in _NO_TIP_TYPES)


def _vendor_name_link(descriptor: str, inv) -> int:
    """Like _name_link, but only on the invoice's vendor name, never its body text."""
    desc_low = (descriptor or "").lower()
    vend_words = [w for w in re.findall(r"[a-z0-9äöüß]+", (inv.vendor or "").lower())
                  if w not in _NAME_STOP]
    vend = "".join(vend_words)
    if len(vend) >= 6 and vend in re.sub(r"[^a-z0-9äöüß]", "", desc_low):
        return 2
    ch = {w for w in re.findall(r"[a-zäöüß]{4,}", desc_low) if w not in _NAME_STOP}
    vw = {w for w in vend_words if len(w) >= 4 and w.isalpha()}
    return len(ch & vw)


def _tip_pass(results, invoices):
    """Restaurant tip handling. The card posts food + gratuity, but Document Intelligence
    reads the PRINTED total (the pre-tip food amount), so the charge (e.g. 82,00) is a bit
    larger than the invoice total (75,00) and never matches on amount. For each still-missing
    charge, claim an as-yet-UNUSED invoice whose total sits just below the charge by a
    plausible tip, preferring the smallest gap. Flagged needs-review. Runs AFTER the exact/
    near/name matching and the reimbursement pass, so it only ever takes leftover invoices -
    it can never steal an invoice from an exact match."""
    for res in results:
        if res.status != "missing":
            continue
        ch = res.charge
        if not _tip_possible(ch.descriptor):
            continue
        best = None
        for inv in invoices:
            if inv.used or not _in_scope(ch.charge_date, inv):
                continue
            amt = _inv_amount(inv)
            if amt is None or amt <= 0 or ch.amount <= amt:
                continue
            gap = round(ch.amount - amt, 2)
            # A bare amount band is NOT enough (it once linked a charging receipt of
            # 27,87 to an unrelated telecom charge of 30,00). Require the receipt's vendor
            # name to actually appear in the bank descriptor, so the tip match only fires
            # for the SAME merchant (e.g. a 'Trattoria Sole' receipt vs a 'TRATTORIA SOLE'
            # charge). The link must come from the receipt's VENDOR name, not its body
            # text: addresses and terms collide with unrelated bank lines (a train
            # ticket's street name once linked to an insurer's descriptor).
            if (gap <= TIP_MAX_FRACTION * amt and gap <= TIP_MAX_EUR
                    and _vendor_name_link(ch.descriptor, inv) >= 1
                    and _within_window(inv.invoice_date, ch.charge_date)):
                if best is None or gap < best[0]:
                    best = (gap, amt, inv)
        if best:
            gap, amt, inv = best
            inv.used = True
            res.status, res.invoice = "needs-review", inv
            res.notes = (f"amount matched as total+tip ({amt:.2f} + {gap:.2f} gratuity "
                         f"= {ch.amount:.2f}) - verify the receipt")


def match(charges, invoices, aliases, confidence_threshold=0.85):
    """Returns list[MatchResult] for the charges that need a receipt."""
    results = []
    for charge in charges:
        canonical, etype, needs_receipt = canonicalize(charge.descriptor, aliases)

        # A reimbursement transfer is handled ONLY by the bundle pass below - never
        # 1:1 matched, so a single receipt (matched by name/amount) can't claim it and
        # leave the rest of the bundle stranded.
        if _is_reimbursement(charge.descriptor):
            results.append(MatchResult(charge, canonical, etype, "missing"))
            continue

        # Build candidate list. Reference hit (tier -1) is strongest and bypasses
        # the amount/date checks; otherwise amount match (exact pref) + date window.
        desc_low = charge.descriptor.lower()
        # Parsed once per charge, not once per (charge, invoice) pair - this loop
        # is O(charges x invoices) and the regex is the expensive part.
        charge_fx = _parse_fx(charge.descriptor or "")
        # Contractors can legitimately share an invoice number (e.g. from a national
        # e-invoice portal). A reference must never override the named transfer
        # recipient. Normalize accents and dotted/dotless I before comparing OCR names.
        def name_words(value):
            folded=unicodedata.normalize('NFKD', value.casefold().replace('ı','i'))
            folded=''.join(c for c in folded if not unicodedata.combining(c))
            return set(re.findall(r'[a-z]{4,}', folded))
        recipient=re.search(r'\b1/\s*(.+?)(?=\s+(?:ref\.?\s*:|betrag|entgelt|kd\b|rnr\b)|$)', charge.descriptor, re.I)
        recipient_words=name_words(recipient.group(1)) if recipient else set()
        candidates = []
        for inv in invoices:
            if inv.used:
                continue
            if not _in_scope(charge.charge_date, inv):
                continue
            if recipient_words and not recipient_words.intersection(name_words((inv.vendor or '')+' '+' '.join(inv.text_tokens or []))):
                continue
            # Equal prices and nearby dates do not overcome two known, different
            # merchants (e.g. a 9.99 app subscription versus a 9.99 airline fee). Use issuer text,
            # never the filename which may already have been renamed by a match.
            known_names = {str(a[1]).casefold() for a in aliases}
            issuer = canonicalize(inv.vendor or '', aliases)[0]
            if (canonical.casefold() in known_names and issuer.casefold() in known_names
                    and canonical.casefold() != issuer.casefold()):
                continue
            # Amount tier: DI total (exact or near). If that doesn't match, accept an
            # EXACT match against a EUR amount read from the invoice TEXT (handles
            # invoices DI can't total, e.g. a receipt printing '€11.49'). Text candidates are
            # exact-only to limit false matches from subtotals/VAT.
            eur = (inv.currency or "EUR").upper() == "EUR"
            amt_tier = _amount_matches(inv.amount, charge.amount) if eur and inv.amount is not None else None
            # A known total wins over incidental subtotal/tax text. Only a single
            # fallback EUR value can supply a missing total.
            if eur and inv.amount is None and len(inv.amount_candidates) == 1:
                for a in inv.amount_candidates:
                    if abs(a - charge.amount) < 0.005:
                        amt_tier = 0
                        break
            if _ref_hit(inv, desc_low):
                # Reference hit (strongest); amount agreement -> -2, else -1.
                candidates.append((-2 if amt_tier is not None else -1, inv))
                continue

            # Foreign-currency match, tier -1 (as strong as a reference hit).
            #
            # The Visa descriptor carries the ORIGINAL amount and the bank's
            # rate: "FONDUE STUBE BEISPIEL, ZUERICH CHF 45,00 0,94000".
            # The receipt's printed total is 45,00 CHF, which can never
            # equal the booked 47,87 EUR, so no amount tier reaches it. Such
            # invoices previously fell to the vendor-NAME tier (tier 2) and were
            # flagged needs-review - matched, but on a weak signal that a human
            # then had to confirm. This makes them exact and self-corroborating.
            #
            # Comparing the invoice's own currency total against the bank's own
            # figure for the same transaction is exact, not fuzzy: both numbers
            # describe one payment. That makes it self-corroborating evidence, so
            # it is accepted like a reference hit rather than flagged for review.
            if charge_fx is not None and _fx_hit(inv, charge, charge_fx):
                candidates.append((-1, inv))
                continue
            if amt_tier is not None:
                # An EXACT amount match (0) is strong on its own - accept regardless of
                # date (invoice dates can be misread/ambiguous, e.g. '5/3/26', or the
                # card posts weeks after the receipt). Only a fuzzy NEAR match (1) needs
                # the date window to avoid spurious cent-tolerance pairings. The ranking
                # below still prefers the closest date among candidates.
                if amt_tier > 0 and not _within_window(inv.invoice_date, charge.charge_date):
                    continue
                candidates.append((amt_tier, inv))
                continue
            # Last resort: vendor-NAME overlap, for foreign-currency invoices where the
            # printed total (e.g. $95.25) can't equal the FX-converted charge (€83.15)
            # but the vendor name appears in the bank descriptor. The name is the
            # evidence (not the date), so it's not date-gated. Flagged for review.
            if _name_link(charge.descriptor, inv) >= 2:
                candidates.append((2, inv))

        if not candidates:
            results.append(MatchResult(charge, canonical, etype, "missing"))
            continue

        # Rank: strongest tier first, then closest invoice date (either direction),
        # then vendor overlap.
        def rank(item):
            tier, inv = item
            if inv.invoice_date:
                day_gap = abs((datetime.strptime(charge.charge_date, "%Y-%m-%d")
                               - datetime.strptime(inv.invoice_date, "%Y-%m-%d")).days)
            else:
                day_gap = 999
            return (tier, day_gap, -_vendor_overlap(charge.descriptor, inv.vendor))

        # --- Disambiguation instead of "sort and take the first" ---
        #
        # An earlier version sorted by (tier, day_gap, -vendor_overlap) and accepted
        # candidates[0] as 'found': any unused invoice whose total matched to the
        # cent won, chosen by date proximity, with no vendor check.
        #
        # select() accepts a unique candidate outright (no vendor needed - contractor
        # invoices often carry no matchable name), tries reference/vendor/date to
        # separate several, and otherwise returns needs-review with invoice=None
        # rather than guessing. See bookkeeping/matcher_fix.py.
        # Drop candidates whose card contradicts this charge's statement. Only
        # ever REMOVES - a misread card costs a match rather than inventing one -
        # and only when the receipt text actually names a card, so a cash receipt
        # or an unreadable slip changes nothing.
        card_note = ""
        if _card_filter is not None and candidates:
            before = len(candidates)
            candidates, why = _card_filter(candidates, charge)
            if len(candidates) < before:
                card_note = why

        sel = _select(charge, candidates, _ref_hit, _vendor_overlap)
        best, status, notes = sel.invoice, sel.status, sel.notes
        if card_note:
            notes = f"{notes}; {card_note}" if notes else card_note

        # Consume the invoice ONLY on an accepted match. The old code set
        # best.used = True before the status check, so a rejected candidate was
        # still burned and could not be matched by a later, better charge.
        if best is not None:
            if best.confidence < confidence_threshold:
                status = "needs-review"
                notes = f"{notes}; extraction confidence below threshold"
            best.used = True

        results.append(MatchResult(charge, canonical, etype, status, best, notes))

    _reimbursement_pass(results, invoices)
    _tip_pass(results, invoices)
    _offline_needs_review(results)
    return results


def _offline_needs_review(results):
    """Fields from the offline text fallback are guesses. Whatever pass matched
    them and whatever the confidence threshold is, a human has to look."""
    note = "offline text extraction, check the receipt"
    for res in results:
        bundle = res.invoices or ([res.invoice] if res.invoice else [])
        if not any(getattr(inv, "offline", False) for inv in bundle):
            continue
        if res.status == "found":
            res.status = "needs-review"
        if note not in (res.notes or ""):
            res.notes = f"{res.notes}; {note}" if res.notes else note

# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Document-type gate for the receipt pool.

WHY THIS EXISTS
    A month's inbox does not only contain invoices. Commercial-register
    extracts (showing the share capital), accounting reports, supplier forms
    and the company's own OUTGOING invoices all carry an amount, so every one
    of them would be a live candidate for amount-based matching. The matcher
    would not be failing; it would be handed junk.

DESIGN
    Deterministic and explainable. No ML, no LLM call. Each rule contributes a
    labelled reason so a human (or the review UI) can see WHY something was
    classified, and every classification carries a confidence.

    "unsure" is a first-class outcome. A document that cannot be confidently
    typed is routed to review, never guessed into the invoice pool. A blank
    costs less than a wrong answer.

USAGE
    from bookkeeping.classifier import classify, DocType
    r = classify(filename="register_extract.pdf", text=extracted_text,
                 di_vendor="", di_total=25000.0, di_invoice_id="")
    if r.enters_pool:
        ...
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum


class DocType(str, Enum):
    INCOMING_INVOICE = "incoming-invoice"   # -> the matching pool
    OUTGOING_INVOICE = "outgoing-invoice"   # -> Outgoing Invoices folder, never matched
    RECEIPT = "receipt"                     # restaurant / fuel / POS slip -> pool
    STATEMENT = "statement"                 # bank / card statement -> month root
    BROKER = "broker"                       # brokerage activity report
    CORPORATE = "corporate"                 # register extracts, articles, HRB
    ACCOUNTING = "accounting"               # BWA, DATEV, Summen- und Saldenliste
    FORM = "form"                           # contracts, declarations, privacy forms
    NOT_RELEVANT = "not-relevant"           # anything else we positively identify
    UNSURE = "unsure"                       # explicitly: do not guess


#: Only these ever enter the amount-matching pool.
POOL_TYPES = frozenset({DocType.INCOMING_INVOICE, DocType.RECEIPT})


@dataclass
class Classification:
    doc_type: DocType
    confidence: float                     # 0.0 - 1.0
    reasons: list = field(default_factory=list)

    @property
    def enters_pool(self) -> bool:
        return self.doc_type in POOL_TYPES

    def __str__(self):
        return f"{self.doc_type.value} ({self.confidence:.0%}) {'; '.join(self.reasons)}"


# --------------------------------------------------------------------------
# Filename rules. Strongest signal there is - these names are machine-generated
# by the bank, the broker, or your own outgoing-invoice numbering.
# --------------------------------------------------------------------------

_FILENAME_RULES = [
    # (regex, doc_type, confidence, reason)
    # Own outgoing invoices, numbered "<PREFIX>-YYYY-MM-NN". Adjust to your scheme.
    (r"^(OUT|AR|RE)-\d{4}-\d{2}-\d{2}", DocType.OUTGOING_INVOICE, 0.99,
     "filename matches the outgoing invoice numbering scheme"),
    (r"activity_report|mtm_report", DocType.BROKER, 0.99,
     "brokerage report name in filename"),
    (r"kontoauszug|-auszug_\d{4}_\d{4}|^konto_\d+", DocType.STATEMENT, 0.98,
     "bank statement (Kontoauszug) filename"),
    (r"^amex[_ ]?\d{4}-?\d{2}-?\d{2}", DocType.STATEMENT, 0.97,
     "Amex statement filename"),
    (r"abrechnung_vom_\d{4}-\d{2}-\d{2}", DocType.STATEMENT, 0.95,
     "card settlement ('Abrechnung vom') filename"),
    (r"hrb[_\s]?\d{5,}|handelsregister|amtsgerich", DocType.CORPORATE, 0.95,
     "commercial register reference in filename"),
    (r"auswertung|\bbwa\b|summen.?und.?salden|datev", DocType.ACCOUNTING, 0.93,
     "accounting report name in filename"),
]


# --------------------------------------------------------------------------
# Text rules. Applied to the extracted document text, lowercased.
# Each entry: (list of phrases, doc_type, confidence, reason, min_hits)
# --------------------------------------------------------------------------

_TEXT_RULES = [
    # NOTE: bare "handelsregister" / "amtsgericht" / "HRB" are NOT listed here.
    # Every German invoice carries the issuer's register details in its footer,
    # so those three words classify half the real invoices as corporate documents
    # Only phrases that cannot appear in an invoice footer qualify.
    (["auszug aus dem handelsregister", "registergericht", "stammkapital",
      "gesellschaftsvertrag", "eintragungen", "handelsregisterauszug",
      "gesellschafterliste", "prokura", "vertretungsberechtigt"],
     DocType.CORPORATE, 0.92, "commercial-register vocabulary", 2),

    (["betriebswirtschaftliche auswertung", "summen- und saldenliste",
      "gewinn- und verlustrechnung", "vorläufiges ergebnis", "buchungsjournal",
      "abgrenzungsbuchungen", "kontennachweis"],
     DocType.ACCOUNTING, 0.92, "accounting-report vocabulary", 1),

    (["declaration of", "privacy notice", "informativa", "data protection",
      "financial identification form", "management systems",
      "hereby declare", "supplier registration", "non-disclosure"],
     DocType.FORM, 0.88, "form/declaration vocabulary", 2),

    (["kontoauszug", "auszug nr", "saldo alt", "saldo neu", "buchungstag",
      "referenzwechselkurs", "betrag in fremdwährung", "abrechnung ihrer karte"],
     DocType.STATEMENT, 0.90, "bank statement vocabulary", 2),

    (["activity statement", "mark-to-market",
      "realized & unrealized performance"],
     DocType.BROKER, 0.93, "brokerage report vocabulary", 1),
]

#: Invoice-ish vocabulary, DE + EN. Presence raises invoice confidence.
_INVOICE_TOKENS = [
    "rechnung", "rechnungsnummer", "rechnungsdatum", "invoice", "invoice no",
    "invoice number", "invoice date", "bill to", "tax invoice", "vat",
    "umsatzsteuer", "mwst", "ust-idnr", "steuernummer", "netto", "brutto",
    "gesamtbetrag", "zahlbar", "leistungszeitraum",
    "receipt", "beleg", "quittung", "total", "subtotal", "amount due",
]

#: Receipt / POS specific.
_RECEIPT_TOKENS = [
    "trinkgeld", "tip", "bewirtung", "restaurant", "tankstelle", "terminal",
    "kartenzahlung", "beleg-nr", "ec-cash", "girocard", "contactless",
    "american express", "mastercard", "visa", "pos ",
]

#: Outgoing = WE issued it. Your company appears as the SELLER, not the buyer.
#: Company names come from config.OWN_COMPANY_NAMES (env LUCENT_OWN_COMPANY).
_OUTGOING_MARKERS = ["unsere leistungen", "leistungsnachweis"]


def _own_names():
    try:
        import config
        return list(config.OWN_COMPANY_NAMES)
    except ImportError:          # pragma: no cover
        return []


def _hits(text: str, needles) -> list:
    return [n for n in needles if n in text]


def classify(filename: str = "",
             text: str = "",
             di_vendor: str = "",
             di_total=None,
             di_invoice_id: str = "",
             source_folder: str = "") -> Classification:
    """Classify one document. All inputs optional; more inputs = better result.

    `source_folder` is the intake subfolder it arrived in; "scanned" biases
    towards RECEIPT.
    """
    fn = (filename or "").lower()
    tx = (text or "").lower()
    reasons = []

    # ---- 1. Filename rules win outright: these names are machine-generated ----
    # re.I because `fn` is lowercased but the patterns read more clearly in the
    # case the bank actually uses (AMEX_..., OUT-2026-07-01).
    for rx, dt, conf, why in _FILENAME_RULES:
        if re.search(rx, fn, re.IGNORECASE):
            return Classification(dt, conf, [why])

    inv_hits = _hits(tx, _INVOICE_TOKENS)

    # ---- 2. Strong text rules for non-invoice document classes ----
    # Guard: when the document already speaks fluent invoice, a non-invoice rule
    # needs one extra hit to overrule it. Without this, footer boilerplate on a
    # normal invoice can outvote the invoice itself.
    strong_invoice = len(inv_hits) >= 3
    best = None
    for needles, dt, conf, why, min_hits in _TEXT_RULES:
        found = _hits(tx, needles)
        need = min_hits + (1 if strong_invoice else 0)
        if len(found) >= need:
            # more hits than required -> slightly more confident, capped
            adj = min(0.98, conf + 0.01 * (len(found) - need))
            cand = Classification(dt, adj, [f"{why}: {', '.join(found[:4])}"])
            if best is None or cand.confidence > best.confidence:
                best = cand
    if best is not None:
        return best

    # ---- 3. Invoice vs receipt vs unsure ----
    rcp_hits = _hits(tx, _RECEIPT_TOKENS)
    has_total = di_total is not None and di_total > 0
    has_vendor = bool((di_vendor or "").strip())
    has_id = bool((di_invoice_id or "").strip())

    if inv_hits:
        reasons.append(f"invoice vocabulary: {', '.join(inv_hits[:4])}")
    if rcp_hits:
        reasons.append(f"receipt vocabulary: {', '.join(rcp_hits[:4])}")
    if has_total:
        reasons.append(f"DI total {di_total}")
    if has_vendor:
        reasons.append(f"DI vendor '{di_vendor}'")
    if has_id:
        reasons.append("DI invoice id present")

    # Outgoing: our own company is the issuer AND it looks like an invoice.
    own = _own_names()
    out_hits = _hits(tx, _OUTGOING_MARKERS + own)
    if out_hits and inv_hits and "bill to" not in tx and "rechnung an" not in tx:
        vendor_is_us = any(n in (di_vendor or "").lower() for n in own)
        if vendor_is_us:
            return Classification(
                DocType.OUTGOING_INVOICE, 0.85,
                reasons + [f"own company is the issuer ({', '.join(out_hits[:2])})"])

    receipt_lean = len(rcp_hits) >= 2 and len(rcp_hits) > len(inv_hits)
    if source_folder.lower() == "scanned":
        receipt_lean = receipt_lean or len(rcp_hits) >= 1
        reasons.append("arrived via Scanned")

    # Scoring. An amount alone is NOT evidence of an invoice - that is exactly
    # how a register extract (showing the share capital) would enter the pool.
    score = 0.0
    if inv_hits:
        score += min(0.45, 0.15 * len(inv_hits))
    if rcp_hits:
        score += min(0.35, 0.12 * len(rcp_hits))
    if has_total and (inv_hits or rcp_hits):
        score += 0.20
    if has_vendor and (inv_hits or rcp_hits):
        score += 0.10
    if has_id:
        score += 0.10

    if score < 0.45:
        return Classification(
            DocType.UNSURE, round(1.0 - score, 2),
            (reasons or ["no decisive vocabulary"])
            + ["below invoice threshold - routed to review, not guessed"])

    dt = DocType.RECEIPT if receipt_lean else DocType.INCOMING_INVOICE
    return Classification(dt, round(min(0.97, score), 2), reasons)


def explain(c: Classification) -> str:
    """One-line human summary, for the review queue and for logs."""
    verdict = "POOL" if c.enters_pool else "HOLD"
    return f"[{verdict}] {c.doc_type.value} {c.confidence:.0%} - {'; '.join(c.reasons)}"

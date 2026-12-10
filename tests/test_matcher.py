# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Matching rules in isolation. All fixtures are invented."""
from types import SimpleNamespace

import matcher
from bookkeeping import billing_period
from bookkeeping.card import detect_card, filter_candidates
from bookkeeping.classifier import DocType, classify
from bookkeeping.fx import parse_descriptor_fx, parse_statement_rate
from bookkeeping.matcher_fix import select
from matcher import Invoice, MatchResult, canonicalize, match

ALIASES = [("kaffeebar bohne", "Kaffeebar Bohne", "Meals", "Yes"),
           ("beispiel telekom", "Beispiel Telekom AG", "Telecom", "Yes")]


def _charge(descriptor, amount, date="2026-03-18", bucket="CC_VISA"):
    return SimpleNamespace(descriptor=descriptor, amount=amount, charge_date=date,
                           bucket=bucket, raw_amount=-amount, statement_month=date[:7])


def _inv(vendor, amount, date="2026-03-18", tokens=(), currency="EUR", **kw):
    return Invoice(source_file=f"{vendor}-{amount}-{date}.pdf", vendor=vendor, amount=amount,
                   invoice_date=date, currency=currency, text_tokens=list(tokens), **kw)


# --------------------------------------------------------------- canonical names

def test_alias_longest_keyword_wins_and_fallback_strips_booking_type():
    aliases = ALIASES + [("bohne", "Generic Bean", "", "Yes")]
    assert canonicalize("KAFFEEBAR BOHNE MUENCHEN", aliases)[0] == "Kaffeebar Bohne"
    name, _, _ = canonicalize("Lastschrift UNKNOWN SHOP GMBH 123", [])
    assert name == "Unknown Shop Gmbh"
    assert canonicalize("Überweisung 1/MAX MUSTER Ref.: x", [])[0] == "Max Muster"


# --------------------------------------------------------------- selection rules

def test_unique_exact_amount_is_found():
    res = match([_charge("BEISPIEL TELEKOM AG", 49.99)], [_inv("Beispiel Telekom AG", 49.99)], ALIASES)
    assert res[0].status == "found"


def test_ambiguous_candidates_are_not_guessed():
    a = _inv("Shop A", 10.00, "2026-03-17")
    b = _inv("Shop B", 10.00, "2026-03-19")
    sel = select(_charge("SOMETHING ELSE", 10.00), [(0, a), (0, b)])
    assert sel.invoice is None and sel.status == "needs-review"
    assert "AMBIGUOUS" in sel.notes


def test_low_extraction_confidence_goes_to_review():
    inv = _inv("Beispiel Telekom AG", 49.99, confidence=0.6)
    res = match([_charge("BEISPIEL TELEKOM AG", 49.99)], [inv], ALIASES, confidence_threshold=0.85)
    assert res[0].status == "needs-review"


def test_reference_number_in_descriptor_wins():
    inv = _inv("Vendor", None, ref_tokens=["RE-2026-0311"])
    res = match([_charge("Lastschrift RE-2026-0311 Material", 84.90, bucket="DEBIT_GIRO")], [inv], [])
    assert res[0].status == "found" and res[0].invoice is inv


def test_no_receipt_means_missing():
    res = match([_charge("DEVTOOLS EXAMPLE INC", 19.99)], [], [])
    assert res[0].status == "missing"


# --------------------------------------------------------------- billing period

def test_transfer_drops_invoice_dated_after_payment():
    ch = _charge("Ueberweisung Online 1/MAX MUSTER Ref.: Honorar", 2400.0, "2026-03-10", "DEBIT_GIRO")
    feb = _inv("Max Muster", 2400.0, "2026-02-28")
    mar = _inv("Max Muster", 2400.0, "2026-03-31")
    kept, why = billing_period.filter_candidates(ch, [(0, feb), (0, mar)])
    assert [k[1] for k in kept] == [feb] and "dated more than" in why
    assert not billing_period.use_date_proximity(ch)


# --------------------------------------------------------------- cards

def test_card_scheme_rejects_receipt_from_other_card():
    amex = _inv("Kaffeebar Bohne", 12.80, tokens=["amex", "kartenzahlung"])
    visa = _inv("Kaffeebar Bohne", 12.80, tokens=["visa", "kartenzahlung"])
    kept, why = filter_candidates([(0, amex), (0, visa)], _charge("KAFFEEBAR BOHNE", 12.80, bucket="CC_AMEX"))
    assert [k[1] for k in kept] == [amex] and "card mismatch" in why
    assert detect_card("Kartenzahlung VISA ************5678") == {"scheme": "visa", "last4": "5678"}


# --------------------------------------------------------------- foreign currency

def test_fx_descriptor_reconciles_foreign_total():
    fx = parse_descriptor_fx("FONDUE STUBE BEISPIEL ZUERICH CHF 45,00 0,94000")
    assert (fx.currency, fx.foreign_amount, fx.rate) == ("CHF", 45.0, 0.94)
    assert fx.implied_eur() == 47.87
    assert fx.matches(45.00) and not fx.matches(46.00)
    assert parse_descriptor_fx("KAFFEEBAR BOHNE MUENCHEN") is None
    assert parse_statement_rate("Referenzwechselkurs 1.0850") == 1.085


def test_fx_match_is_found_not_name_guess():
    inv = _inv("Fondue Stube Beispiel", 45.0, "2026-03-14", currency="CHF")
    res = match([_charge("FONDUE STUBE BEISPIEL ZUERICH CHF 45,00 0,94000", 47.87, "2026-03-14")], [inv], [])
    assert res[0].status == "found"


# --------------------------------------------------------------- tips and reimbursements

def _missing(ch):
    return MatchResult(charge=ch, canonical_vendor="", expense_type="", status="missing")


def test_restaurant_tip_on_card_matches_for_review():
    res = _missing(_charge("TRATTORIA SOLE, MUENCHEN", 52.00))
    inv = _inv("Trattoria Sole", 46.00)
    matcher._tip_pass([res], [inv])
    assert res.status == "needs-review" and res.invoice is inv


def test_direct_debit_never_gets_a_tip_match():
    res = _missing(_charge("Lastschrift BEISPIEL VERSICHERUNG KFZ 48,62", 48.62, bucket="DEBIT_GIRO"))
    inv = _inv("Beispiel Versicherung", 40.10)
    matcher._tip_pass([res], [inv])
    assert res.status == "missing" and not inv.used


def test_body_text_word_is_not_a_merchant_link():
    res = _missing(_charge("HAFEN BISTRO MUENCHEN", 48.62))
    inv = _inv("Rail Example AG", 40.10, tokens=["hafen", "strasse", "fahrkarte"])
    matcher._tip_pass([res], [inv])
    assert res.status == "missing"


def test_reimbursement_bundles_receipts_that_sum_to_transfer():
    taxi = _inv("Taxi", 23.40, "2026-03-24", tokens=["anna", "probst", "fahrgast"])
    food = _inv("Bistro", 38.00, "2026-03-25", tokens=["anna", "probst", "bewirtung"])
    res = match([_charge("Anna Probst Reisekosten Erstattung", 61.40, "2026-03-28", "DEBIT_GIRO")],
                [taxi, food], [])
    assert res[0].status == "found" and res[0].invoices == [taxi, food]


# --------------------------------------------------------------- document gate

def test_classifier_keeps_non_invoices_out_of_the_pool():
    r = classify(filename="register.pdf",
                 text="auszug aus dem handelsregister stammkapital gesellschaftsvertrag",
                 di_total=25000.0)
    assert r.doc_type is DocType.CORPORATE and not r.enters_pool
    assert classify(filename="mystery.pdf", text="unrelated", di_total=25000.0).doc_type is DocType.UNSURE
    assert classify(filename="AMEX_2026-03-02.pdf").doc_type is DocType.STATEMENT
    r = classify(filename="scan.pdf", text="rechnung gesamtbetrag mwst netto",
                 di_vendor="Muster Buerobedarf GmbH", di_total=84.90)
    assert r.enters_pool


def test_own_outgoing_invoice_is_not_an_incoming_receipt():
    r = classify(filename="x.pdf", text="example consulting gmbh rechnung leistungsnachweis gesamtbetrag",
                 di_vendor="Example Consulting GmbH", di_total=1000.0)
    assert r.doc_type is DocType.OUTGOING_INVOICE

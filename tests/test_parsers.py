# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Statement CSV parsing and direction-aware ignore rules, on the synthetic exports."""
from pathlib import Path

from charges_parser import parse_amex, parse_giro, parse_visa, sniff_bucket
from bookkeeping.money import german_amount, parse_german_amount
from ignore_rules import IgnoreRule, reason_for, transaction_direction
from pipeline import load_ignore_rules

STMT = Path(__file__).resolve().parents[1] / "sample_data" / "statements"


def test_sniff_identifies_each_export_by_header():
    assert sniff_bucket(str(STMT / "amex_2026-03.csv")) == "CC_AMEX"
    assert sniff_bucket(str(STMT / "giro_2026-03.csv")) == "DEBIT_GIRO"
    assert sniff_bucket(str(STMT / "visa_2026-03.csv")) == "CC_VISA"


def test_amex_keeps_charges_and_drops_payments():
    charges = parse_amex(str(STMT / "amex_2026-03.csv"))
    assert [c.amount for c in charges] == [65.30, 12.80]
    assert all(c.raw_amount > 0 for c in charges)
    assert charges[0].charge_date == "2026-03-04"


def test_giro_keeps_outgoing_only_as_positive_magnitude():
    charges = parse_giro(str(STMT / "giro_2026-03.csv"))
    assert len(charges) == 7                       # the incoming 5.000,00 is dropped
    assert all(c.amount > 0 and c.raw_amount < 0 for c in charges)
    assert 2400.00 in [c.amount for c in charges]  # German thousands separator


def test_visa_sign_is_opposite_to_amex():
    charges = parse_visa(str(STMT / "visa_2026-03.csv"))
    assert [c.amount for c in charges] == [47.87, 52.00, 12.80, 19.99]   # settlement dropped
    assert charges[0].charge_date == "2026-03-14"                         # DD.MM.YY
    assert "CHF 45,00 0,94000" in charges[0].descriptor


def test_german_amounts_round_trip():
    assert parse_german_amount("1.234,56") == 1234.56
    assert parse_german_amount("-9,90") == -9.90
    assert parse_german_amount("12,80 EUR") == 12.80
    assert parse_german_amount("abc") is None
    assert german_amount(2400.0) == "2.400,00"


def test_ignore_rules_on_sample_giro():
    rules = load_ignore_rules()
    reasons = [reason_for(c, rules) for c in parse_giro(str(STMT / "giro_2026-03.csv"))]
    assert sum(r is not None for r in reasons) == 2       # account fee + tax prepayment


def test_direction_specific_rule_never_hides_the_other_direction():
    rule = IgnoreRule("umbuchung", "All", "internal", "incoming")
    from types import SimpleNamespace
    out = SimpleNamespace(bucket="DEBIT_GIRO", descriptor="Umbuchung Tagesgeld", raw_amount=-100.0)
    assert transaction_direction("DEBIT_GIRO", -100.0) == "outgoing"
    assert reason_for(out, [rule]) is None

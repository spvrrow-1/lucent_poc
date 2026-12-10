# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Shared, direction-aware exclusions for already parsed statement transactions.

Direction comes from account-specific signed amounts, never memo keywords.
Rules can be scoped to one statement bucket; direction-specific rules require
positive evidence of that direction and cannot suppress an unknown transaction.
"""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class IgnoreRule:
    keyword: str
    scope: str
    reason: str
    direction: str = "any"


def from_record(row):
    direction = str(row.get("Direction") or "any").strip().lower()
    if direction not in {"any", "incoming", "outgoing"}:
        raise ValueError(f"Invalid ignore-rule direction: {direction}")
    return IgnoreRule(str(row.get("Keyword") or row.get("Title") or "").strip().lower(),
                      str(row.get("Scope") or "All"), str(row.get("Reason") or ""), direction)


def normalize(rule):
    if isinstance(rule, IgnoreRule):
        return from_record({"Keyword": rule.keyword, "Scope": rule.scope,
                            "Reason": rule.reason, "Direction": rule.direction})
    if isinstance(rule, dict):
        return from_record(rule)
    # Compatibility with existing in-process callers; all live loaders use
    # records so the Direction column cannot be accidentally discarded.
    keyword, scope, *rest = rule
    return from_record({"Keyword": keyword, "Scope": scope,
                        "Reason": rest[0] if rest else keyword,
                        "Direction": rest[1] if len(rest) > 1 else "any"})


def transaction_direction(bucket, raw_amount):
    try:
        raw = float(raw_amount)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(raw) or raw == 0:
        return None
    if bucket == "CC_AMEX":
        return "outgoing" if raw > 0 else "incoming"
    if bucket in {"DEBIT_GIRO", "CC_VISA"}:
        return "outgoing" if raw < 0 else "incoming"
    return None


def matching_rule(bucket, descriptor, rules, direction="outgoing"):
    text = (descriptor or "").lower()
    for value in rules:
        rule = normalize(value)
        if rule.scope not in ("All", bucket):
            continue
        if rule.direction != "any" and rule.direction != direction:
            continue
        if rule.keyword and rule.keyword in text:
            return rule
    return None


def reason_for(charge, rules):
    rule = matching_rule(charge.bucket, charge.descriptor, rules,
                         transaction_direction(charge.bucket, charge.raw_amount))
    return rule.reason if rule else None

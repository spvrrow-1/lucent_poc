# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
# Portions Copyright (c) 2026 Deep Network GmbH
"""Statement buckets and the card schemes that pay into them.

A bucket is one statement source (a card or the Giro account). The last four
digits of your own cards are optional: set LUCENT_CARD_LAST4, e.g.
"CC_AMEX:1234,CC_VISA:5678". Without them the card check falls back to the
scheme name printed on the receipt (Amex / Visa). Unknown last-4 values are
never treated as a contradiction.
"""
import os

ACCOUNTS = {
    'CC_AMEX': {'label': 'Amex card', 'schemes': ('american express', 'amex')},
    'CC_VISA': {'label': 'Visa card', 'schemes': ('visa', 'paywave')},
    'DEBIT_GIRO': {'label': 'Giro account', 'schemes': ()},
}


def _configured_last4():
    out = {key: set() for key in ACCOUNTS}
    for part in os.environ.get('LUCENT_CARD_LAST4', '').split(','):
        bucket, _, digits = part.partition(':')
        bucket, digits = bucket.strip(), digits.strip()
        if bucket in out and len(digits) == 4 and digits.isdigit():
            out[bucket].add(digits)
    return out


_LAST4 = _configured_last4()
BUCKET_CARDS = {key: (value['schemes'], _LAST4[key]) for key, value in ACCOUNTS.items()}

# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Property-based checks: the statement parsers, the pipeline and the upload
endpoint must survive arbitrary input without crashing or writing outside the
data directory."""
import re
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from bookkeeping.money import parse_german_amount
from charges_parser import parse_any
import config
import pipeline
from webapp.main import app

HEADERS = ["Datum,Beschreibung,Betrag",
           "Buchungstag;Valutadatum;Beguenstigter/Zahlungspflichtiger;Verwendungszweck;"
           "Buchungstext;Betrag;Auszugsnummer",
           '"Umsatz getaetigt von";"Belegdatum";"Buchungsdatum";"Originalbetrag";'
           '"Originalwaehrung";"Umrechnungskurs";"Buchungsbetrag"']
cells = st.one_of(st.text(max_size=20),
                  st.from_regex(r"-?\d{1,6},\d{2}", fullmatch=True),
                  st.from_regex(r"\d{2}[./]\d{2}[./]\d{2,4}", fullmatch=True))
rows = st.lists(st.lists(cells, min_size=0, max_size=17), max_size=15)
SLOW = dict(deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


@settings(max_examples=200, deadline=None)
@given(st.text(max_size=40))
def test_german_amount_never_raises(text):
    value = parse_german_amount(text)
    assert value is None or isinstance(value, float)


@settings(max_examples=150, **SLOW)
@given(st.sampled_from(HEADERS), rows, st.sampled_from([",", ";"]),
       st.sampled_from(["utf-8", "cp1252", "utf-16"]))
def test_statement_parsers_survive_garbage(header, body, delim, encoding):
    text = header + "\n" + "\n".join(delim.join(r) for r in body) + "\n"
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "x.csv"
        path.write_bytes(text.encode(encoding, errors="replace"))
        for c in parse_any(str(path)):
            assert c.amount > 0 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", c.charge_date)


@settings(max_examples=60, **SLOW)
@given(st.binary(max_size=2000))
def test_pipeline_reports_bad_files_instead_of_crashing(blob):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "receipts").mkdir()
        (root / "statements").mkdir()
        (root / "receipts" / "x.pdf").write_bytes(b"%PDF-1.4\n" + blob)
        (root / "receipts" / "y.json").write_bytes(blob)
        (root / "statements" / "z.csv").write_bytes(blob)
        report = pipeline.run(root)
        assert set(report["summary"]) >= {"found", "needs_review", "missing"}


@settings(max_examples=120, **SLOW)
@given(st.text(min_size=1, max_size=150).filter(lambda s: "\x00" not in s),
       st.binary(max_size=300))
def test_upload_endpoint_never_writes_outside_its_folder(data_dir, monkeypatch, name, blob):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", 10_000)
    c = TestClient(app, base_url="http://127.0.0.1")
    before = {p for p in data_dir.rglob("*")}
    r = c.post("/api/receipts", files={"file": (name, b"%PDF-1.4" + blob, "application/pdf")})
    assert r.status_code in (200, 400, 422)
    after = {p for p in data_dir.rglob("*")} - before
    if r.status_code == 200:
        stored = r.json()["stored"]
        assert re.fullmatch(r"[A-Za-z0-9._ -]{1,120}", stored)
        assert after <= {data_dir / "receipts" / stored}
    else:
        assert not after

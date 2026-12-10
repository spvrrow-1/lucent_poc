# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Optional encryption at rest for report, review decisions and cache."""
import os
import stat
import sys

import pytest
from cryptography.fernet import Fernet
from hypothesis import given, settings
from hypothesis import strategies as st

import config
import di_client
import pipeline
import storage

KEY = Fernet.generate_key().decode()
OTHER_KEY = Fernet.generate_key().decode()

PAYLOADS = [
    {}, [], {"a": 1}, {"rows": []}, {"decision": "confirmed", "note": ""},
    {"note": "Trinkgeld 6,00 € bestätigt"}, {"emoji": "\u2713 \u00e4\u00f6\u00fc\u00df"},
    {"nested": {"deep": {"deeper": [1, 2, {"x": None}]}}}, [1, 2.5, "drei", None, True, False],
    {"amount": 1234.56}, {"big": 10 ** 18}, {"neg": -0.01}, {"text": "a" * 10000},
    {"newlines": "line1\nline2\r\nline3"}, {"quotes": "\"'`"}, {"html": "<script>x</script>"},
    {"0123456789ab": {"decision": "rejected", "note": "wrong vendor"}},
    {"unicode_key_\u00e9": "v"}, {"list": list(range(500))}, "just a string", 42, 3.14, True,
    None, {"gAAAAA": "looks like a token prefix"}, {"zero_width": "a\u200bb"},
    {"tab": "a\tb"}, {"backslash": "C:\\data\\x"}, {"empty_list": [], "empty_dict": {}},
    {"bool": [True, False, None]},
]


@pytest.mark.parametrize("payload", PAYLOADS)
@pytest.mark.parametrize("key", ["", KEY], ids=["plain", "encrypted"])
def test_round_trip(tmp_path, monkeypatch, payload, key):
    monkeypatch.setattr(config, "DATA_KEY", key)
    path = storage.write_json(tmp_path / "x.json", payload)
    raw = path.read_bytes()
    assert storage.is_encrypted(raw) == bool(key)
    assert storage.read_json(path) == payload


@pytest.mark.parametrize("payload", PAYLOADS[:12])
def test_encrypted_file_shows_no_plaintext(tmp_path, monkeypatch, payload):
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    path = storage.write_json(tmp_path / "x.json", {"secret": "Kaffeebar Bohne 12,80", "p": payload})
    raw = path.read_bytes()
    assert b"Kaffeebar" not in raw and b"12,80" not in raw and b"secret" not in raw


def test_missing_file_gives_default(tmp_path):
    assert storage.read_json(tmp_path / "nope.json") is None
    assert storage.read_json(tmp_path / "nope.json", default={}) == {}


def test_encrypted_file_without_key_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    path = storage.write_json(tmp_path / "x.json", {"a": 1})
    monkeypatch.setattr(config, "DATA_KEY", "")
    with pytest.raises(storage.StorageError, match="encrypted"):
        storage.read_json(path)


def test_wrong_key_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    path = storage.write_json(tmp_path / "x.json", {"a": 1})
    monkeypatch.setattr(config, "DATA_KEY", OTHER_KEY)
    with pytest.raises(storage.StorageError, match="cannot be decrypted"):
        storage.read_json(path)


@pytest.mark.parametrize("flip", [10, 40, 80, -5, -1])
def test_tampered_file_raises(tmp_path, monkeypatch, flip):
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    path = storage.write_json(tmp_path / "x.json", {"a": 1})
    raw = bytearray(path.read_bytes())
    raw[flip] = ord("A") if raw[flip] != ord("A") else ord("B")
    path.write_bytes(bytes(raw))
    with pytest.raises(storage.StorageError):
        storage.read_json(path)


def test_plain_legacy_file_still_reads_with_key_and_is_encrypted_on_next_write(tmp_path, monkeypatch):
    path = tmp_path / "reviews.json"
    path.write_text('{"0123456789ab": {"decision": "confirmed", "note": ""}}', encoding="utf-8")
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    data = storage.read_json(path)
    assert data["0123456789ab"]["decision"] == "confirmed"
    storage.write_json(path, data)
    assert storage.is_encrypted(path.read_bytes())


@pytest.mark.parametrize("bad", ["x", "short", "a" * 44, "not base64 at all !!!!!!!!!!!!!!!!!!!!!!!!!!!!",
                                 Fernet.generate_key().decode()[:-2], "\u00e4" * 44, " " + KEY[1:],
                                 KEY + "A"])
def test_invalid_key_is_rejected(bad):
    with pytest.raises(storage.StorageError, match="not a valid Fernet key"):
        storage.check_key(bad)


def test_valid_key_and_no_key_pass_the_check():
    storage.check_key(KEY)
    storage.check_key("")


@pytest.mark.parametrize("content", [b"{not json", b"\xff\xfe\x00", b"", b"[1,2"])
def test_corrupt_plain_file_raises(tmp_path, content):
    path = tmp_path / "x.json"
    path.write_bytes(content)
    with pytest.raises(storage.StorageError, match="not valid JSON"):
        storage.read_json(path)


def test_write_is_atomic_and_leaves_no_temp_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    for i in range(5):
        storage.write_json(tmp_path / "x.json", {"i": i})
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]
    assert storage.read_json(tmp_path / "x.json") == {"i": 4}


def test_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    path = storage.write_json(tmp_path / "x.json", {"old": True})
    with pytest.raises(TypeError):
        storage.write_json(path, {"bad": object()})
    assert storage.read_json(path) == {"old": True}
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_files_are_private_to_the_owner(tmp_path):
    path = storage.write_json(tmp_path / "x.json", {"a": 1})
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_report_is_encrypted_when_key_is_set(data_dir, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    path = pipeline.save(pipeline.run(data_dir))
    assert storage.is_encrypted(path.read_bytes())
    assert pipeline.load(path)["summary"]["found"] == 7


def test_report_stays_plain_without_key(data_dir):
    path = pipeline.save(pipeline.run(data_dir))
    assert path.read_text(encoding="utf-8").lstrip().startswith("{")


def _fake_azure(monkeypatch, calls):
    fake = {"content": "Rechnung Gesamtbetrag", "pages": [{}], "documents": [{"fields": {
        "VendorName": {"valueString": "CloudHost Example Ltd", "confidence": 0.99},
        "InvoiceTotal": {"valueCurrency": {"amount": 29.0, "currencyCode": "EUR"},
                         "confidence": 0.99}}}]}
    monkeypatch.setattr(config, "DI_ENDPOINT", "https://example.invalid/")
    monkeypatch.setattr(di_client, "_analyze_remote", lambda data, name: calls.append(name) or fake)


def test_azure_cache_is_encrypted_with_key(data_dir, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    calls = []
    _fake_azure(monkeypatch, calls)
    for _ in range(3):
        inv = di_client.analyze_invoices(b"%PDF-1.4 bytes", "cloudhost.pdf")[0]
    assert calls == ["cloudhost.pdf"] and inv.amount == 29.0
    files = list((data_dir / "cache").iterdir())
    assert len(files) == 1 and storage.is_encrypted(files[0].read_bytes())
    assert b"CloudHost" not in files[0].read_bytes()


def test_unreadable_cache_entry_counts_as_miss(data_dir, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", KEY)
    calls = []
    _fake_azure(monkeypatch, calls)
    di_client.analyze_invoices(b"%PDF-1.4 bytes", "a.pdf")
    monkeypatch.setattr(config, "DATA_KEY", OTHER_KEY)
    di_client.analyze_invoices(b"%PDF-1.4 bytes", "a.pdf")
    di_client.analyze_invoices(b"%PDF-1.4 bytes", "a.pdf")
    assert calls == ["a.pdf", "a.pdf"]          # re-analysed once, then cached again


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=50),
    lambda children: st.lists(children, max_size=5) | st.dictionaries(st.text(max_size=10),
                                                                      children, max_size=5),
    max_leaves=20)


@settings(max_examples=150, deadline=None)
@given(json_values, st.booleans())
def test_encode_decode_property(value, encrypted):
    key = KEY if encrypted else ""
    assert storage.decode(storage.encode(value, key=key), key=key) == value

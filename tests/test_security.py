# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Luca Knaak
"""Web app hardening: access token, sessions, rate limits, uploads, export,
encryption at rest through the API, and the local-only guard."""
import csv
import io
import json

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import config
import pipeline
import storage
from webapp import main, security
from webapp.main import app

TOKEN = "-".join(["correct", "horse", "battery", "staple", "42"])   # test value only
ROW = "0123456789ab"

PROTECTED = [
    ("get", "/api/health", {}),
    ("post", "/api/run", {}),
    ("get", "/api/report", {}),
    ("get", "/api/export.csv", {}),
    ("post", f"/api/review/{ROW}", {"json": {"decision": "confirmed"}}),
    ("post", "/api/receipts", {"files": {"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")}}),
    ("post", "/api/statements", {"files": {"file": ("a.csv", b"Datum,Beschreibung,Betrag\n", "text/csv")}}),
    ("post", "/api/demo", {}),
]
PROTECTED_IDS = [f"{m.upper()} {p}" for m, p, _ in PROTECTED]


@pytest.fixture
def client(data_dir):
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.fixture
def locked(client, monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", TOKEN)
    return client


def _call(client, method, path, kwargs, **extra):
    return getattr(client, method)(path, **kwargs, **extra)


# ------------------------------------------------------------------ token

@pytest.mark.parametrize("method,path,kwargs", PROTECTED, ids=PROTECTED_IDS)
def test_open_by_default(client, method, path, kwargs):
    assert _call(client, method, path, kwargs).status_code not in (401, 403)


BAD_AUTH = {
    "none": {},
    "wrong_bearer": {"Authorization": "Bearer wrong-token-wrong-token"},
    "empty_bearer": {"Authorization": "Bearer "},
    "basic_scheme": {"Authorization": f"Basic {TOKEN}"},
    "no_scheme": {"Authorization": TOKEN},
    "prefix_only": {"Authorization": f"Bearer {TOKEN[:-1]}"},
    "longer": {"Authorization": f"Bearer {TOKEN}x"},
    "bad_cookie": {"Cookie": f"{security.SESSION_COOKIE}=forged-session-id"},
    "token_as_cookie": {"Cookie": f"{security.SESSION_COOKIE}={TOKEN}"},
}


@pytest.mark.parametrize("method,path,kwargs", PROTECTED, ids=PROTECTED_IDS)
@pytest.mark.parametrize("variant", sorted(BAD_AUTH))
def test_token_required_when_set(locked, method, path, kwargs, variant):
    r = _call(locked, method, path, kwargs, headers=BAD_AUTH[variant])
    assert r.status_code == 401
    assert r.json() == {"detail": "Sign in first."}


@pytest.mark.parametrize("method,path,kwargs", PROTECTED, ids=PROTECTED_IDS)
@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_bearer_token_opens_every_endpoint(locked, method, path, kwargs, scheme):
    r = _call(locked, method, path, kwargs, headers={"Authorization": f"{scheme} {TOKEN}"})
    assert r.status_code not in (401, 403)


@pytest.mark.parametrize("method,path,kwargs", PROTECTED, ids=PROTECTED_IDS)
def test_browser_session_opens_every_endpoint(locked, method, path, kwargs):
    assert locked.post("/api/login", json={"token": TOKEN}).status_code == 200
    assert _call(locked, method, path, kwargs).status_code not in (401, 403)


def test_login_sets_a_strict_http_only_cookie(locked):
    r = locked.post("/api/login", json={"token": TOKEN})
    cookie = r.headers["set-cookie"].lower()
    assert security.SESSION_COOKIE in cookie
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert TOKEN.lower() not in cookie


WRONG_TOKENS = ["x", "wrong", TOKEN.upper(), TOKEN[:-1], TOKEN + " ", " " + TOKEN, TOKEN * 2,
                TOKEN.replace("4", "5"), "' OR 1=1 --", "null", "undefined", "\u0000" + TOKEN,
                TOKEN[::-1], "correct-horse-battery-staple", "Bearer " + TOKEN, "\u00e4" * 20]


@pytest.mark.parametrize("wrong", WRONG_TOKENS)
def test_wrong_token_is_refused(locked, wrong):
    r = locked.post("/api/login", json={"token": wrong})
    assert r.status_code == 401
    assert "set-cookie" not in r.headers
    assert locked.get("/api/session").json() == {"auth_required": True, "authenticated": False}


@pytest.mark.parametrize("body", [{}, {"token": ""}, {"token": "x" * 513}, {"token": 123},
                                  {"tok": TOKEN}, [TOKEN]])
def test_login_body_is_validated(locked, body):
    assert locked.post("/api/login", json=body).status_code == 422


def test_login_without_configured_token_is_refused(client):
    assert client.post("/api/login", json={"token": TOKEN}).status_code == 400


def test_session_endpoint_reports_state(client, monkeypatch):
    assert client.get("/api/session").json() == {"auth_required": False, "authenticated": True}
    monkeypatch.setattr(config, "ACCESS_TOKEN", TOKEN)
    assert client.get("/api/session").json() == {"auth_required": True, "authenticated": False}
    client.post("/api/login", json={"token": TOKEN})
    assert client.get("/api/session").json() == {"auth_required": True, "authenticated": True}


def test_logout_ends_the_session(locked):
    locked.post("/api/login", json={"token": TOKEN})
    sid = locked.cookies.get(security.SESSION_COOKIE)
    assert locked.get("/api/health").status_code == 200
    locked.post("/api/logout")
    assert locked.get("/api/health").status_code == 401
    fresh = TestClient(app, base_url="http://127.0.0.1",
                       cookies={security.SESSION_COOKIE: sid})
    assert fresh.get("/api/health").status_code == 401


def test_health_shows_security_settings(locked, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", Fernet.generate_key().decode())
    h = locked.get("/api/health", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert h["auth"] is True and h["encryption"] is True


def test_static_ui_needs_no_token_and_holds_no_data(locked):
    for path in ("/", "/static/app.js", "/static/app.css"):
        assert locked.get(path).status_code == 200


# ------------------------------------------------------------------ sessions

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_session_expires(monkeypatch):
    monkeypatch.setattr(config, "SESSION_HOURS", 1)
    clock = Clock()
    s = security.Sessions(clock)
    sid = s.create()
    clock.now += 3599
    assert s.valid(sid)
    clock.now += 2
    assert not s.valid(sid)


def test_session_store_is_bounded():
    s = security.Sessions()
    first = s.create()
    ids = [s.create() for _ in range(security.MAX_SESSIONS)]
    assert not s.valid(first) and all(s.valid(i) for i in ids)


@pytest.mark.parametrize("sid", [None, "", 123, "a" * 43, "../../etc", b"bytes"])
def test_unknown_session_ids_are_invalid(sid):
    assert not security.Sessions().valid(sid)


def test_session_ids_are_random():
    s = security.Sessions()
    ids = {s.create() for _ in range(40)}
    assert len(ids) == 40 and all(len(i) >= 40 for i in ids)


# ------------------------------------------------------------------ settings at startup

@pytest.mark.parametrize("length", range(1, 16))
def test_short_token_stops_startup(monkeypatch, length):
    monkeypatch.setattr(config, "ACCESS_TOKEN", "t" * length)
    with pytest.raises(security.SettingsError, match="at least 16"):
        security.validate_settings()


@pytest.mark.parametrize("token", ["t" * 16, "t" * 64, TOKEN, "ä" * 16])
def test_good_token_passes(monkeypatch, token):
    monkeypatch.setattr(config, "ACCESS_TOKEN", token)
    security.validate_settings()


@pytest.mark.parametrize("token", [" " + "t" * 20, "t" * 20 + " ", "t" * 20 + "\n"])
def test_token_with_whitespace_stops_startup(monkeypatch, token):
    monkeypatch.setattr(config, "ACCESS_TOKEN", token)
    with pytest.raises(security.SettingsError, match="whitespace"):
        security.validate_settings()


def test_bad_data_key_stops_startup(monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", "not-a-key")
    with pytest.raises(security.SettingsError, match="Fernet"):
        security.validate_settings()


@pytest.mark.parametrize("name", ["RATE_LIMIT_PER_MIN", "LOGIN_LIMIT_PER_MIN"])
def test_zero_rate_limit_stops_startup(monkeypatch, name):
    monkeypatch.setattr(config, name, 0)
    with pytest.raises(security.SettingsError, match="Rate limits"):
        security.validate_settings()


def test_server_refuses_to_start_with_weak_token(data_dir, monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", "short")
    with pytest.raises(security.SettingsError):
        with TestClient(app, base_url="http://127.0.0.1"):
            pass


def test_server_starts_with_good_settings(data_dir, monkeypatch):
    monkeypatch.setattr(config, "ACCESS_TOKEN", TOKEN)
    monkeypatch.setattr(config, "DATA_KEY", Fernet.generate_key().decode())
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.get("/api/session").status_code == 200


# ------------------------------------------------------------------ rate limiting

WRITES = [p for p in PROTECTED if p[0] == "post"]
WRITE_IDS = [p[1] for p in WRITES]


@pytest.mark.parametrize("method,path,kwargs", WRITES, ids=WRITE_IDS)
@pytest.mark.parametrize("limit", [1, 3])
def test_write_endpoints_are_rate_limited(client, monkeypatch, method, path, kwargs, limit):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", limit)
    for _ in range(limit):
        assert _call(client, method, path, kwargs).status_code != 429
    r = _call(client, method, path, kwargs)
    assert r.status_code == 429
    assert 1 <= int(r.headers["retry-after"]) <= 61
    assert r.json()["detail"].startswith("Too many requests")


def test_write_limit_is_shared_across_endpoints(client, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", 3)
    client.post(f"/api/review/{ROW}", json={"decision": "confirmed"})
    client.post("/api/receipts", files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")})
    client.post("/api/run")
    assert client.post(f"/api/review/{ROW}", json={"decision": "rejected"}).status_code == 429


@pytest.mark.parametrize("path", ["/api/health", "/api/report", "/api/session", "/api/export.csv"])
def test_reads_are_not_rate_limited(client, monkeypatch, path):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", 1)
    client.post("/api/run")
    codes = {client.get(path).status_code for _ in range(20)}
    assert 429 not in codes


def test_login_attempts_are_limited_even_for_the_right_token(locked, monkeypatch):
    monkeypatch.setattr(config, "LOGIN_LIMIT_PER_MIN", 5)
    for _ in range(5):
        assert locked.post("/api/login", json={"token": "wrong-wrong-wrong"}).status_code == 401
    assert locked.post("/api/login", json={"token": TOKEN}).status_code == 429


def test_login_limit_does_not_block_writes(locked, monkeypatch):
    monkeypatch.setattr(config, "LOGIN_LIMIT_PER_MIN", 1)
    locked.post("/api/login", json={"token": TOKEN})
    assert locked.post("/api/login", json={"token": TOKEN}).status_code == 429
    assert locked.post("/api/run").status_code == 200


def test_unauthenticated_flood_is_limited_too(locked, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", 2)
    codes = [locked.post("/api/run").status_code for _ in range(4)]
    assert codes == [401, 401, 429, 429]


@pytest.mark.parametrize("limit", [1, 2, 5, 10, 60])
def test_sliding_window(limit):
    clock = Clock()
    rl = security.RateLimiter(limit, window=60, clock=clock)
    for _ in range(limit):
        assert rl.hit("k") is None
    wait = rl.hit("k")
    assert wait == pytest.approx(60)
    clock.now += 30
    assert rl.hit("k") == pytest.approx(30)
    clock.now += 30
    assert rl.hit("k") is None                  # the first hit left the window


@pytest.mark.parametrize("limit", [1, 4])
def test_limits_are_per_key(limit):
    rl = security.RateLimiter(limit, clock=Clock())
    for _ in range(limit):
        assert rl.hit("a") is None and rl.hit("b") is None
    assert rl.hit("a") is not None and rl.hit("b") is not None
    assert rl.hit("c") is None


def test_blocked_requests_do_not_extend_the_wait():
    clock = Clock()
    rl = security.RateLimiter(1, window=10, clock=clock)
    rl.hit("k")
    for _ in range(50):
        rl.hit("k")
    clock.now += 10
    assert rl.hit("k") is None


def test_limiter_reads_the_limit_at_request_time(monkeypatch):
    rl = security.RateLimiter(lambda: config.RATE_LIMIT_PER_MIN, clock=Clock())
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", 2)
    assert rl.hit("k") is None and rl.hit("k") is None and rl.hit("k") is not None


# ------------------------------------------------------------------ local-only guard

@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.nip.io", "localhost.evil.example",
                                  "10.0.0.5", "192.168.1.10", "example.com", "0.0.0.0"])
def test_foreign_host_header_is_refused(data_dir, host):
    c = TestClient(app, base_url=f"http://{host}")
    assert c.get("/api/health").status_code == 403
    assert c.post("/api/run").status_code == 403


@pytest.mark.parametrize("ip", ["10.0.0.5", "192.168.178.20", "172.17.0.1", "203.0.113.7",
                                "fe80::1", "0.0.0.0"])
def test_remote_client_is_refused_even_with_token(data_dir, monkeypatch, ip):
    monkeypatch.setattr(config, "ACCESS_TOKEN", TOKEN)
    c = TestClient(app, base_url="http://127.0.0.1", client=(ip, 5000))
    r = c.get("/api/health", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 403


@pytest.mark.parametrize("origin", ["http://evil.example", "http://127.0.0.1:9999", "null",
                                    "http://localhost", "https://127.0.0.1",
                                    "http://127.0.0.1.evil.example"])
def test_cross_origin_writes_are_refused(client, origin):
    assert client.post("/api/run", headers={"Origin": origin}).status_code == 403


def test_same_origin_is_allowed(client):
    assert client.post("/api/run", headers={"Origin": "http://127.0.0.1"}).status_code == 200


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/api/health", "/api/session",
                                  "/api/nope", "/api/report"])
def test_security_headers_everywhere(client, path):
    r = client.get(path)
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_refusals_carry_security_headers_too(locked):
    r = locked.get("/api/health")
    assert r.status_code == 401 and r.headers["x-frame-options"] == "DENY"


def test_api_responses_are_not_cached(client):
    assert client.get("/api/health").headers["cache-control"] == "no-store"


# ------------------------------------------------------------------ uploads

@pytest.mark.parametrize("name,stored", [
    ("receipt.pdf", "receipt.pdf"),
    ("../../evil.pdf", "evil.pdf"),
    ("..\\..\\evil.pdf", "evil.pdf"),
    ("C:\\Users\\x\\beleg.pdf", "beleg.pdf"),
    ("/etc/passwd.pdf", "passwd.pdf"),
    ("a b.pdf", "a b.pdf"),
    ("ümlaut.pdf", "_mlaut.pdf"),
    ("x;rm -rf.pdf", "x_rm -rf.pdf"),
    ("RECEIPT.PDF", "RECEIPT.PDF"),
    ("<script>.pdf", "_script_.pdf"),
    ("$(whoami).pdf", "__whoami_.pdf"),
    ("a\u0000b.pdf", "a_00b.pdf"),          # sent as %00, kept harmless
    ("  spaced.pdf  ", "spaced.pdf"),
    (".hidden.pdf", "hidden.pdf"),
    ("x" * 300 + ".pdf", "x" * 116 + ".pdf"),
    ("rechnung%2F..%2Fx.pdf", "rechnung_2F.._2Fx.pdf"),
])
def test_upload_names_are_reduced_to_a_safe_basename(client, data_dir, name, stored):
    r = client.post("/api/receipts", files={"file": (name, b"%PDF-1.4 x", "application/pdf")})
    assert r.status_code == 200 and r.json()["stored"] == stored
    assert (data_dir / "receipts" / stored).is_file()
    assert len(stored) <= 120


@pytest.mark.parametrize("path,name", [
    ("/api/receipts", "x.exe"), ("/api/receipts", "x.pdf.exe"), ("/api/receipts", "x.csv"),
    ("/api/receipts", "...pdf"), ("/api/receipts", "x.html"), ("/api/receipts", "x.svg"),
    ("/api/statements", "x.pdf"), ("/api/statements", "x.json"), ("/api/statements", "x.xlsx"),
    ("/api/statements", "x"), ("/api/statements", "csv"), ("/api/receipts", "pdf"),
])
def test_upload_extension_allowlist(client, path, name):
    r = client.post(path, files={"file": (name, b"%PDF-1.4 x", "application/octet-stream")})
    assert r.status_code == 400


@pytest.mark.parametrize("data", [b"MZ\x90\x00", b"<html>", b"PDF-1.4", b" %PDF-1.4", b"\x00" * 10])
def test_pdf_magic_is_checked(client, data):
    r = client.post("/api/receipts", files={"file": ("x.pdf", data, "application/pdf")})
    assert r.status_code == 400


@pytest.mark.parametrize("data,ok", [(b'{"analyzeResult": {}}', True), (b"[]", True),
                                     (b"{broken", False), (b"gAAAAAsomething", False),
                                     (b"\xff\xfe", False)])
def test_json_sidecar_must_be_json(client, data, ok):
    r = client.post("/api/receipts", files={"file": ("x.json", data, "application/json")})
    assert (r.status_code == 200) is ok


@pytest.mark.parametrize("path,name", [("/api/receipts", "x.pdf"), ("/api/statements", "x.csv")])
def test_empty_upload_is_refused(client, path, name):
    assert client.post(path, files={"file": (name, b"", "application/octet-stream")}).status_code == 400


def test_oversized_request_is_refused_before_parsing(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_UPLOAD_REQUEST", 512)
    r = client.post("/api/receipts", files={"file": ("x.pdf", b"%PDF-" + b"0" * 2000, "application/pdf")})
    assert r.status_code == 413


def test_oversized_file_is_refused(client, monkeypatch, data_dir):
    monkeypatch.setattr(main, "MAX_UPLOAD_BYTES", 100)
    r = client.post("/api/receipts", files={"file": ("big.pdf", b"%PDF-" + b"0" * 200, "application/pdf")})
    assert r.status_code == 413 and not (data_dir / "receipts" / "big.pdf").exists()


def test_upload_example_pdf_is_accepted_and_matched(client):
    pdf = (pipeline.SAMPLE_DIR / "upload_example" / "tankstelle_nord_2026-03-04.pdf").read_bytes()
    assert client.post("/api/receipts", files={"file": ("tankstelle.pdf", pdf, "application/pdf")}).status_code == 200
    rep = client.post("/api/run").json()
    row = next(r for r in rep["rows"] if r["vendor"] == "Tankstelle Nord")
    assert row["status"] == "needs-review" and row["files"] == ["tankstelle.pdf"]


# ------------------------------------------------------------------ demo endpoint

@pytest.fixture
def empty_dir(tmp_path_factory, monkeypatch):
    d = tmp_path_factory.mktemp("empty")
    monkeypatch.setattr(config, "DATA_DIR", d)
    monkeypatch.setattr(config, "RECEIPTS_DIR", d / "receipts")
    monkeypatch.setattr(config, "STATEMENTS_DIR", d / "statements")
    monkeypatch.setattr(config, "CACHE_DIR", d / "cache")
    monkeypatch.setattr(config, "REPORT_FILE", d / "reconciliation.json")
    monkeypatch.setattr(config, "DI_ENDPOINT", "")
    return d


def test_demo_loads_into_an_empty_directory_and_gives_the_expected_month(empty_dir):
    c = TestClient(app, base_url="http://127.0.0.1")
    assert c.get("/api/report").status_code == 404
    r = c.post("/api/demo")
    assert r.status_code == 200 and r.json()["copied"] == 23
    s = c.post("/api/run").json()["summary"]
    assert (s["found"], s["needs_review"], s["missing"], s["ignored"]) == (7, 1, 3, 2)


def test_demo_can_be_loaded_twice(empty_dir):
    c = TestClient(app, base_url="http://127.0.0.1")
    assert c.post("/api/demo").status_code == 200
    assert c.post("/api/demo").status_code == 200


@pytest.mark.parametrize("sub,name", [("receipts", "real_receipt.pdf"), ("statements", "real.csv")])
def test_demo_never_mixes_with_real_files(empty_dir, sub, name):
    (empty_dir / sub).mkdir()
    (empty_dir / sub / name).write_bytes(b"%PDF-1.4")
    c = TestClient(app, base_url="http://127.0.0.1")
    r = c.post("/api/demo")
    assert r.status_code == 409 and "1 other file" in r.json()["detail"]
    assert sorted(p.name for p in (empty_dir / sub).iterdir()) == [name]


# ------------------------------------------------------------------ export

def _rows(resp):
    text = resp.content.decode("utf-8")
    assert text.startswith("\ufeff")
    return list(csv.reader(io.StringIO(text[1:]), delimiter=";"))


def test_export_before_a_run_is_404(empty_dir):
    assert TestClient(app, base_url="http://127.0.0.1").get("/api/export.csv").status_code == 404


def test_export_lists_every_charge_with_its_review(client):
    rep = client.post("/api/run").json()
    row = next(r for r in rep["rows"] if r["status"] == "needs-review")
    client.post(f"/api/review/{row['id']}", json={"decision": "confirmed", "note": "tip ok"})
    r = client.get("/api/export.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'filename="lucent-report.csv"' in r.headers["content-disposition"]
    rows = _rows(r)
    assert rows[0] == main.EXPORT_COLUMNS and len(rows) == 12
    by_status = [x[0] for x in rows[1:]]
    assert by_status.count("found") == 7 and by_status.count("missing") == 3
    reviewed = [x for x in rows[1:] if x[9] == "confirmed"]
    assert len(reviewed) == 1 and reviewed[0][10] == "tip ok"
    assert "2.400,00" in [x[3] for x in rows[1:]]


@pytest.mark.parametrize("value", ["=1+1", "+49 89 123", "-5", "@SUM(A1)", "\t=x", "|calc", "%x",
                                   "=HYPERLINK(\"http://evil.example\")"])
def test_csv_cells_cannot_start_a_formula(value):
    assert main._csv_cell(value).startswith("'")


@pytest.mark.parametrize("value,expected", [("normal", "normal"), ("", ""), (None, ""), (12, "12"),
                                            ("a\nb", "a b"), ("a\r\nb", "a  b"),
                                            ("Kaffee = gut", "Kaffee = gut")])
def test_csv_cells_plain_values(value, expected):
    assert main._csv_cell(value) == expected


def test_export_neutralises_formulas_from_statement_text(client, data_dir):
    (data_dir / "statements" / "amex_evil.csv").write_text(
        'Datum,Beschreibung,Betrag\n05/03/2026,=HYPERLINK("http://evil.example"),"9,99"\n',
        encoding="utf-8")
    client.post("/api/run")
    cells = [c for row in _rows(client.get("/api/export.csv")) for c in row]
    assert not any(c.startswith(("=", "+", "@")) for c in cells)
    assert any(c.startswith("'=HYPERLINK") for c in cells)


# ------------------------------------------------------------------ encryption through the API

def test_web_run_and_review_are_encrypted_on_disk(client, data_dir, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", Fernet.generate_key().decode())
    rep = client.post("/api/run").json()
    client.post(f"/api/review/{rep['rows'][0]['id']}", json={"decision": "rejected"})
    for name in ("reconciliation.json", "reviews.json"):
        raw = (data_dir / name).read_bytes()
        assert storage.is_encrypted(raw) and b"Kaffeebar" not in raw and b"rejected" not in raw
    again = client.get("/api/report").json()
    assert again["rows"][0]["review"]["decision"] == "rejected"
    assert client.get("/api/export.csv").status_code == 200


def test_wrong_key_is_reported_and_never_wipes_reviews(client, data_dir, monkeypatch):
    monkeypatch.setattr(config, "DATA_KEY", Fernet.generate_key().decode())
    rep = client.post("/api/run").json()
    client.post(f"/api/review/{rep['rows'][0]['id']}", json={"decision": "confirmed"})
    before = (data_dir / "reviews.json").read_bytes()
    monkeypatch.setattr(config, "DATA_KEY", Fernet.generate_key().decode())
    r = client.get("/api/report")
    assert r.status_code == 409 and "LUCENT_DATA_KEY" in r.json()["detail"]
    assert client.post(f"/api/review/{ROW}", json={"decision": "confirmed"}).status_code == 409
    assert (data_dir / "reviews.json").read_bytes() == before


def test_corrupt_reviews_file_is_not_overwritten(client, data_dir):
    client.post("/api/run")
    (data_dir / "reviews.json").write_text("{broken", encoding="utf-8")
    assert client.post(f"/api/review/{ROW}", json={"decision": "confirmed"}).status_code == 409
    assert (data_dir / "reviews.json").read_text(encoding="utf-8") == "{broken"


def test_reviews_file_with_wrong_shape_is_reported(client, data_dir):
    client.post("/api/run")
    (data_dir / "reviews.json").write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
    assert client.get("/api/report").status_code == 409

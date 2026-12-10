# Lucent (proof of concept)

A small local tool that reads receipts and bank or card exports, matches each charge to its receipt and lists the charges that still have no invoice.

## Why

At a 20-person IT consulting firm I sorted 60 to 100 receipts a month by hand: find the PDF for every card and bank line, rename it, and chase whatever was missing before the accountant's deadline. I built an internal tool for this while working there as a student. With it my monthly effort went from about 25 hours to about 7.

This repository is a reduced proof-of-concept version of that tool. It contains no company data: every vendor, person, amount and number in `seeds/` and `sample_data/` is invented.

## What it does

- Reads receipts as PDFs. Fields come from Azure AI Document Intelligence (`prebuilt-invoice`) or, in demo mode, from pre-extracted JSON files. Without either, a text fallback reads the PDF itself and everything it finds goes to review.
- Parses three German bank export layouts (Amex, Visa and Giro account CSV) with per-account sign rules.
- Drops statement lines covered by ignore rules (bank fees, tax payments) and names vendors through a keyword alias list.
- Matches charges to receipts: reference number in the transfer text, exact amount, foreign-currency total, then vendor name as a last resort.
- Refuses to guess. Ties, cent differences, low extraction confidence and tip-inclusive amounts go to "needs review" instead of "found".
- Reports missing invoices, receipts without a charge and a suggested filename per match (`2026.03.05_Vendor_IN_EUR 49,99.pdf`). Nothing gets moved or renamed.
- Small local web page to load the demo, run a pass, upload files, confirm or reject each proposed match and export the result as CSV.

## How it works

Python 3 (tested with 3.13), FastAPI, pypdf, reportlab for the sample PDFs, cryptography for the optional encryption. No database: input files and a JSON report live in one data directory.

```mermaid
flowchart TB
  R["Receipts<br/>PDF + JSON"] --> X["di_client<br/>Azure or demo"] --> G["Classifier gate"] --> M["Matcher"]
  S["Statement CSVs"] --> P["charges_parser"] --> I["Ignore rules<br/>and aliases"] --> M
  M --> J["JSON report"] --> W["Web UI<br/>for review"]
```

`pipeline.py` is the glue. `matcher.py` and `bookkeeping/` hold the rules I found the hard way on real months:

- `classifier.py` keeps register extracts, accounting reports and our own outgoing invoices out of the pool, since each of them carries an amount.
- `card.py` drops a receipt whose POS slip names a different card scheme than the statement it is compared against.
- `billing_period.py` stops a bank transfer from being matched to an invoice dated weeks after the payment. Contractors bill the previous month, so date proximity points the wrong way there.
- `fx.py` reads the original amount and rate from the Visa descriptor, so a receipt printed in CHF matches its EUR charge exactly.
- The matcher also bundles several receipts into one reimbursement transfer when their amounts add up to it.

## Security

- Runs on your machine only. The server binds to `127.0.0.1` by default, and every `/api/` request is refused unless it comes from loopback, uses a local `Host` header and, if the browser sends an `Origin`, the same origin. That covers other machines on the network, DNS rebinding and cross-site posts.
- Optional access token. With `LUCENT_TOKEN` set (at least 16 characters) every API call needs it. The browser asks for it once and then holds an HttpOnly, SameSite=Strict session cookie; scripts send `Authorization: Bearer <token>`. This keeps other users and processes on the same machine out. Without the variable there is no sign-in, so the demo starts right away.
- Rate limits per client: 60 requests per minute for run, review, upload and demo, 10 sign-in attempts per minute (`LUCENT_RATE_LIMIT_PER_MIN`, `LUCENT_LOGIN_LIMIT_PER_MIN`). Upload requests above the size limit are refused before the body is parsed.
- Optional encryption at rest. With `LUCENT_DATA_KEY` set to a Fernet key, the report, the review decisions and the Document Intelligence cache are written encrypted (AES-128-CBC with HMAC-SHA256 from the `cryptography` package). Existing plain files still load and are encrypted on their next write. A missing or wrong key is reported as an error; the app never continues with an empty review list in that case.
- Files the app writes are replaced atomically and created readable by the owner only. Bad settings (short token, invalid key) stop the server at startup.
- Data processed: receipt PDFs and statement CSVs, so vendor names, amounts, dates and transfer texts. Everything stays in `LUCENT_DATA_DIR` (default `./data`, ignored by git). In Azure mode the receipt bytes are sent to your own Document Intelligence resource and the results are cached under `data/cache`.
- Secrets only through environment variables (`DI_ENDPOINT`, `DI_KEY`, `LUCENT_TOKEN`, `LUCENT_DATA_KEY`, see `.env.example`). Without `DI_KEY` it uses an Entra ID token via `DefaultAzureCredential`, so no key has to be stored at all.
- Uploads: file name reduced to a basename with a safe character set, extension allowlist, `%PDF-` magic check, JSON must parse, 20 MB limit. The UI writes data with `textContent` only and sends a strict CSP plus `X-Frame-Options: DENY`. The CSV export prefixes cells that a spreadsheet would run as a formula.
- The extraction is machine output and gets treated that way: a match only counts as "found" on strong evidence, everything else waits for a human to confirm or reject it.
- Offline fallback (no Azure, no JSON next to the PDF): `offline_extract.py` reads the PDF text layer. It knows German and English date and number formats, ranks total keywords and skips net, tax, change and tip lines, detects the currency and takes the vendor from the letterhead. Its fields carry a confidence of 0.5 or lower, and every match built on them goes to review, whatever the threshold. On the ten demo receipts it reads the same vendor, total and currency as the pre-extracted JSON.
- Checks I ran myself: bandit on the code (no findings) and pip-audit on the pinned dependencies (no known vulnerabilities after upgrading FastAPI, Starlette, pypdf and python-multipart), plus about 1,000 tests, among them property-based tests for the parsers and the upload endpoint. This is my own review, not an external audit.
- Known limits: one shared token, no user accounts or roles. No TLS, so the app stays on loopback even with a token. Receipt PDFs and statement CSVs in `data/` are your input files and are not encrypted by the app; use disk encryption for them. Sessions and rate-limit counters live in memory and reset on restart. The offline fallback is pattern matching and will misread unusual layouts, which is why it never marks a match as found.

## Run it locally

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

python scripts/load_demo.py          # copies sample_data/ into ./data
python pipeline.py                   # prints the report, writes data/reconciliation.json
uvicorn webapp.main:app --host 127.0.0.1 --port 8000   # open http://127.0.0.1:8000
pytest

bandit -r . -x ./tests,./.venv      # optional: static security check
pip-audit -r requirements.txt        # optional: known vulnerabilities in the pinned packages
```

The demo month has 10 receipts and 11 relevant charges. Expected result: 7 found, 1 needs review (restaurant bill plus tip), 3 missing invoices, 1 receipt for next month left unmatched, 2 lines ignored by rule.

In the web page, "Load demo data" does the same as `scripts/load_demo.py`, but refuses if the data directory already holds other files. `sample_data/upload_example/` holds a receipt without a JSON file: upload it and run again, and the offline fallback pairs it with the missing fuel charge and leaves it for review. "Export CSV" downloads the charges with their review decisions.

To require a token or encrypt the stored results, set `LUCENT_TOKEN` and `LUCENT_DATA_KEY` (commands to generate both are in `.env.example`) and start uvicorn with `--env-file .env`. Keep the key outside the data directory; without it the encrypted files cannot be read.

To use Azure AI Document Intelligence, set `DI_ENDPOINT` (and optionally `DI_KEY`) in your shell or in `.env` and start uvicorn with `--env-file .env`. Put your own PDFs into `data/receipts` and CSV exports into `data/statements`. `python scripts/make_sample_data.py` regenerates the sample files.

## Status

Proof of concept. Compared to the internal version this leaves out the intake from mail and scans, splitting multi-receipt scans into single PDFs, parsing statement PDFs, filing into the accountant's folder structure, the persistent review database and several company-specific monthly tasks.

What I would do next:

- Store review decisions in SQLite with an audit trail instead of a JSON file.
- Add user accounts and TLS before the tool ever leaves localhost.
- Let a confirmed match actually rename and file the receipt.

## License

This is a logical fork of an internal tool I built as a working student at Deep Network GmbH. The original code is MIT-licensed by Deep Network GmbH (see [LICENSE-DEEPNETWORK](LICENSE-DEEPNETWORK)). My changes and additions are MIT-licensed under my name (see [LICENSE](LICENSE)). Source files say which notice applies in their header.

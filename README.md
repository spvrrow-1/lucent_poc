<!-- TODO Luca: rewrite 2-3 sentences in your own words before publishing. Decide whether to mention AI coding assistance. -->

# Lucent (proof of concept)

A small local tool that reads receipts and bank or card exports, matches each charge to its receipt and lists the charges that still have no invoice.

## Why

At a 20-person IT consulting firm I sorted 60 to 100 receipts a month by hand: find the PDF for every card and bank line, rename it, and chase whatever was missing before the accountant's deadline. I built an internal tool for this while working there as a student. With it my monthly effort went from about 25 hours to about 7.

This repository is a reduced proof-of-concept version of that tool. It contains no company data: every vendor, person, amount and number in `seeds/` and `sample_data/` is invented.

## What it does

- Reads receipts as PDFs. Fields come from Azure AI Document Intelligence (`prebuilt-invoice`) or, in demo mode, from pre-extracted JSON files.
- Parses three German bank export layouts (Amex, Visa and Giro account CSV) with per-account sign rules.
- Drops statement lines covered by ignore rules (bank fees, tax payments) and names vendors through a keyword alias list.
- Matches charges to receipts: reference number in the transfer text, exact amount, foreign-currency total, then vendor name as a last resort.
- Refuses to guess. Ties, cent differences, low extraction confidence and tip-inclusive amounts go to "needs review" instead of "found".
- Reports missing invoices, receipts without a charge and a suggested filename per match (`2026.03.05_Vendor_IN_EUR 49,99.pdf`). Nothing gets moved or renamed.
- Small local web page to run a pass, upload files and confirm or reject each proposed match.

## How it works

Python 3 (tested with 3.13), FastAPI, pypdf, reportlab for the sample PDFs. No database: input files and a JSON report live in one data directory.

```mermaid
flowchart LR
  R[receipts PDF/JSON] --> X[di_client: Azure or demo] --> G[classifier gate] --> M[matcher]
  S[statement CSVs] --> P[charges_parser] --> I[ignore rules + aliases] --> M
  M --> J[reconciliation.json] --> W[local web UI / review]
```

`pipeline.py` is the glue. `matcher.py` and `bookkeeping/` hold the rules I found the hard way on real months:

- `classifier.py` keeps register extracts, accounting reports and our own outgoing invoices out of the pool, since each of them carries an amount.
- `card.py` drops a receipt whose POS slip names a different card scheme than the statement it is compared against.
- `billing_period.py` stops a bank transfer from being matched to an invoice dated weeks after the payment. Contractors bill the previous month, so date proximity points the wrong way there.
- `fx.py` reads the original amount and rate from the Visa descriptor, so a receipt printed in CHF matches its EUR charge exactly.
- The matcher also bundles several receipts into one reimbursement transfer when their amounts add up to it.

## Security

- Runs on your machine only. The server binds to `127.0.0.1` by default, and every `/api/` request is refused unless it comes from loopback, uses a local `Host` header and, if the browser sends an `Origin`, the same origin. That covers other machines on the network, DNS rebinding and cross-site posts.
- Data processed: receipt PDFs and statement CSVs, so vendor names, amounts, dates and transfer texts. Everything stays in `LUCENT_DATA_DIR` (default `./data`, ignored by git). In Azure mode the receipt bytes are sent to your own Document Intelligence resource and the results are cached under `data/cache`.
- Secrets only through environment variables (`DI_ENDPOINT`, `DI_KEY`, see `.env.example`). Without `DI_KEY` it uses an Entra ID token via `DefaultAzureCredential`, so no key has to be stored at all.
- Uploads: file name reduced to a basename with a safe character set, extension allowlist, `%PDF-` magic check, 20 MB limit. The UI writes data with `textContent` only and sends a strict CSP plus `X-Frame-Options: DENY`.
- The extraction is machine output and gets treated that way: a match only counts as "found" on strong evidence, everything else waits for a human to confirm or reject it.
- Known limits: no login and no user separation, because it assumes one user on one machine. Files, cache and review decisions sit unencrypted on disk. No rate limiting. The offline fallback (PDF text plus regex) is crude, which is why its confidence is fixed at 0.5 and its matches always need review. I have not run a formal security review on it.

## Run it locally

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

python scripts/load_demo.py          # copies sample_data/ into ./data
python pipeline.py                   # prints the report, writes data/reconciliation.json
uvicorn webapp.main:app --host 127.0.0.1 --port 8000   # open http://127.0.0.1:8000
pytest
```

The demo month has 10 receipts and 11 relevant charges. Expected result: 7 found, 1 needs review (restaurant bill plus tip), 3 missing invoices, 1 receipt for next month left unmatched, 2 lines ignored by rule.

To use Azure AI Document Intelligence, set `DI_ENDPOINT` (and optionally `DI_KEY`) in your shell or in `.env` and start uvicorn with `--env-file .env`. Put your own PDFs into `data/receipts` and CSV exports into `data/statements`. `python scripts/make_sample_data.py` regenerates the sample files.

## Status

Proof of concept. Compared to the internal version this leaves out the intake from mail and scans, splitting multi-receipt scans into single PDFs, parsing statement PDFs, filing into the accountant's folder structure, the persistent review database and several company-specific monthly tasks.

What I would do next:

- Store review decisions in SQLite with an audit trail instead of a JSON file.
- Add authentication before the tool ever leaves localhost.
- Let a confirmed match actually rename and file the receipt.
- Fuzz the CSV parsers and the upload endpoint.

## License

This is a logical fork of an internal tool I built as a working student at Deep Network GmbH. The original code is MIT-licensed by Deep Network GmbH (see [LICENSE-DEEPNETWORK](LICENSE-DEEPNETWORK)). My changes and additions are MIT-licensed under my name (see [LICENSE](LICENSE)). Source files say which notice applies in their header.

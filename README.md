# placsp-scraper

A CLI that pulls Spanish public tenders from the official **PLACSP Open Data ATOM feeds (CODICE)**, filters them by contract-notice date, amount and topic (web / software / AI), exports JSON and CSV, downloads the tender documents and writes a per-tender report in four blocks.

The spec it implements is in [specs/procurement_scraper.md](specs/procurement_scraper.md) and the implementation plan in [plans/procurement_scraper.md](plans/procurement_scraper.md).

## Result for 24 November 2026

**The deliverable is [resultado_2026-11-24.md](resultado_2026-11-24.md)** (in Spanish): 13 tenders published on 24/11/2026 about web development, software and AI, under €70,000 excl. VAT. Each one has its basic data and the 4 blocks taken from the PCAP/PPT. It also lists the candidates that were discarded and why.

It was produced in two phases:

1. **Scraper (this repo):** crawl both feeds, filter, download the documents and extract their text. This gave 17 candidates (`results_2026_11_24.json` / `.csv`, `run_summary.json`).
2. **Reading the documents (Claude Code):** for each candidate, the extracted text of the PCAP/PPT was read to fill the 4 blocks and discard the false positives. One tender that the filters missed (Ayuntamiento de Madrid, CPV 30211300) was added after a manual review of the borderline cases.

## Installation

Requires Python ≥ 3.11.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (Linux/macOS: source .venv/bin/activate)
pip install -e ".[dev]"         # add ,ocr for optional OCR support
```

> On Windows, `tzdata` is installed automatically. `zoneinfo` needs it to resolve `Europe/Madrid`.

## Usage

```bash
python -m placsp_scraper.cli \
  --date 2026-11-24 \
  --max-amount 70000 \
  --output results_2026_11_24 \
  --format both \
  --download-pliegos
```

`placsp-scraper` (the installed script) and `python -m placsp_scraper` also work.

| Option | Default | Description |
|---|---|---|
| `--date` | **required** | Publication date of the contract notice (`DOC_CN`), `YYYY-MM-DD`, Europe/Madrid. |
| `--max-amount` | `70000` | Maximum amount excl. VAT (strict: `0 < amount < max`). |
| `--amount-field` | `budget` | `budget` = tender budget excl. VAT, falling back to the estimated value. `estimated` = the reverse. |
| `--status` | (none) | Restrict to these status codes (`PUB`, `EV`, `ADJ`, `RES`, `ANUL`…). Repeatable. |
| `--output` | `results_<date>` | Prefix for `.json` / `.csv`. `run_summary.json` is written to the same folder. |
| `--format` | `both` | `json`, `csv` or `both`. |
| `--download-pliegos` | off | Download PPT / PCAP / annexes and extract their text. |
| `--ocr` | off | OCR scanned PDFs with `ocrmypdf`, if it is installed. |
| `--max-pages` | `200` | Page limit per feed. If it is reached, a warning is shown and `max_pages_hit=true` is recorded. |
| `--use-cache` | off | Reuse the pages saved in `cache/<feed>/page_NNNN.atom`. |
| `--from-zip` | — | Read `.atom` files from a monthly ZIP or a folder instead of HTTP. Repeatable. |
| `--feed` | `placsp`, `aggregated` | Feeds to crawl. `menores` (minor contracts) is also available. |
| `--verbose` | off | Debug logging. |

### Past months (monthly ZIPs)

The live feeds only cover the current month. For older dates, download the monthly ZIP from the PLACSP Open Data page (for example `licitacionesPerfilesContratanteCompleto3_202610.zip` and `PlataformasAgregadasSinMenores_202610.zip`) and run:

```bash
python -m placsp_scraper.cli --date 2026-10-15 \
  --from-zip licitacionesPerfilesContratanteCompleto3_202610.zip \
  --from-zip PlataformasAgregadasSinMenores_202610.zip
```

The feed is inferred from the file name. Every `.atom` inside is read (nested ZIPs included), and the most recent version of each `atom:id` is kept regardless of file order.

## Output

```
results_2026_11_24.json        # full Tender objects (nested data preserved)
results_2026_11_24.csv         # one row per tender, lists joined with |, UTF-8 with BOM (Excel-friendly)
run_summary.json               # pages per feed, oldest updated, dedup, deleted, matches, max_pages_hit…
output/report_2026-11-24.md    # combined report
output/<folder_id>/report.md   # per-tender report (4 blocks)
output/<folder_id>/*.pdf|.txt  # documents and extracted text (with --download-pliegos)
cache/<feed>/page_NNNN.atom    # raw pages (for --use-cache and debugging)
```

Only the `.md` reports and the extracted `.txt` files under `output/` are committed. The original documents are not, and `--download-pliegos` downloads them again.

Each report fills in what the XML provides (amounts, duration, extensions, award criteria with their weights and notes, deadline). It leaves `TODO (from PPT/PCAP)` markers for the scope, payment terms, price formula, abnormally-low tender rule (baja temeraria) and submission method, with paths to the extracted `.txt` files so a person or an LLM can complete them.

## Filtering rules (summary)

1. **Date:** the **earliest** `DOC_CN` publication date equals `--date`. Rectifications, PINs, awards and later republications (e.g. DOUE) on that date do not count. Entries with no `ValidNoticeInfo` that were updated on that date are included with `needs_review`.
2. **Amount:** folder-level amount (also for multi-lot tenders), `0 < amount < max`. Both amounts are always exported.
3. **Status:** no status filter unless `--status` is given.
4. **Topic:** a CPV starting with `72` or `48`, or the keyword regex in `config.py`. A match on CPV `48` alone, or on keywords alone, is marked `needs_review`.

## Document statuses

| `doc_status` | Meaning |
|---|---|
| `ok` | PDF with extracted text (≥ 200 characters per page on average). |
| `needs_ocr` | PDF without enough text (scanned). Use `--ocr`. |
| `not_pdf` | HTML (regional platform landing page), DOCX (text extracted), ZIP (inner PDFs/DOCX processed), etc. |
| `download_failed` | Network error, HTTP 4xx/5xx or a file over 100 MB. The run is never aborted. |

### OCR on Windows

`--ocr` requires `pip install -e ".[ocr]"` plus **Tesseract** (with the `spa` language pack) and **Ghostscript** on the `PATH`. If `ocrmypdf` is not available, a warning is printed and the document stays `needs_ocr`.

## Development

```bash
pytest -q
```

The tests run without network access. They use fixtures in `tests/fixtures/` (`<entry>` fragments that `tests/conftest.py` wraps in a feed declaring the CODICE namespaces) and cover the parser, filters, crawler (pagination, stop condition, dedup, tombstones, cache, ZIP), document downloader, exports, report and the end-to-end CLI.

## Architecture

| Module | Responsibility |
|---|---|
| `config.py` | Feed URLs, namespaces, HTTP policy, CPV prefixes, keywords, time zone. |
| `crawler.py` | HTTP session with backoff, pagination via `rel="next"`, stop condition, cache, ZIP/folder input, dedup and merging across feeds. |
| `parser.py` | Pydantic models and CODICE parsing (fault-tolerant: a bad field logs a warning and becomes `None`). |
| `filters.py` | Date, amount, status and topic rules. |
| `pliegos.py` | Document download, type detection by magic bytes, text extraction (pypdf, python-docx, ZIP), optional OCR. |
| `report.py` | Markdown reports. |
| `exporter.py` | JSON, CSV and `run_summary.json`. |
| `cli.py` | Typer CLI with live progress (`rich`). |

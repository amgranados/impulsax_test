# Plan: PLACSP / CODICE procurement scraper

## Context
The repo (`impulsax_test`) only contains an empty `README.md` and the spec [specs/procurement_scraper.md](specs/procurement_scraper.md). The goal is to build from scratch a Python CLI that reads the official PLACSP ATOM/CODICE feeds (state feed + aggregated regional feed), filters tenders whose **contract notice (DOC_CN)** was published on a target date (default use case 2026-11-24), on web/software/AI topics and under €70,000 excl. VAT, exports JSON/CSV, downloads tender documents (pliegos), extracts their text and generates a Markdown report per tender with its basic data and the structured fields already present in the XML.

**After the scraper runs, Claude Code itself reads the extracted pliego texts and fills the 4 report blocks (what they ask for, payment, scoring, closing), one tender at a time, following the rules in "Phase 2". The final deliverable is `resultado_2026-11-24.md` at the repo root.**

Environment: Windows 11, Python 3.12.4. Today is 2026-11-30, so the 24th is still inside the live feed (current month) and needs no monthly ZIP.

User decisions:
- **Date:** a tender matches only if `contract_notice_date` (the **earliest** DOC_CN `issue_date`) equals `target_date`. Later DOC_CN republications (e.g. DOUE) on the 24th do **not** make it match. Excluded tenders whose DOC_CN on the 24th is not the earliest are logged in `excluded_republications.json` (id, title, earliest DOC_CN date) for the "Method and limitations" section.
- **Amount:** budget excluding VAT (`budget_excl_vat`, falling back to `estimated_value`), strictly under €70,000. This choice is stated in `resultado_2026-11-24.md`.
- **Contratos menores:** not included by default (separate feed, usually without pliegos). Stated in `resultado_2026-11-24.md`.
- **Commits:** commit the spec and this plan **before** writing code (`docs: spec and plan`). Then one commit per finished phase. The final commit must include `resultado_2026-11-24.md`.
- **Scope:** OCR and ZIP/monthly-file input are **out of scope** for this challenge. They are listed in the README as future work.

## Final structure
```
pyproject.toml   .gitignore   README.md   resultado_2026-11-24.md
specs/procurement_scraper.md   plans/procurement_scraper.md
src/placsp_scraper/{__init__,__main__,cli,config,crawler,parser,filters,pliegos,report,exporter}.py
tests/conftest.py  tests/fixtures/*.xml
tests/{test_parser,test_filters,test_crawler}.py
output/<safe_id>/report.md   output/report_<date>.md   results_<date>/*.json|*.csv
```
- `pyproject.toml`: hatchling, src layout. Deps: `requests`, `lxml`, `pydantic>=2`, `typer`, `pypdf`, `rich`, `python-docx`, `tzdata` (on Windows `zoneinfo` has no tz database without it). Extras: `dev = [pytest]`. Script `placsp-scraper = placsp_scraper.cli:app`.
- `.gitignore`: `cache/`, `.venv/`, `__pycache__/`, `*.egg-info`, `.env`, and the downloaded documents and extracted texts: `output/**/*.pdf`, `output/**/*.docx`, `output/**/*.zip`, `output/**/*.html`, `output/**/*.txt`. **Reports (`*.md`), `results_*` (JSON/CSV/run_summary) and `resultado_2026-11-24.md` are committed.**
- Pydantic models live in `parser.py`. The shared HTTP session lives in `crawler.py` and `pliegos.py` reuses it.

## Modules

### `config.py`
- `TZ = ZoneInfo("Europe/Madrid")`, `NAMESPACES` (exactly as in spec 3.3).
- `FEEDS: dict[str, str]` = `{"placsp": ..._643..., "aggregated": ..._1044...}`, `OPTIONAL_FEEDS = {"menores": ..._1143...}`, `DEFAULT_FEEDS = ("placsp", "aggregated")`.
- HTTP: `USER_AGENT` (generic, no personal data), `TIMEOUT=60`, `PAGE_DELAY=1.0`, retry `total=5, backoff_factor=1, status_forcelist=(429,500,502,503,504)`, `allowed_methods={"GET"}`, `respect_retry_after_header=True`.
- `CPV_PREFIXES = ("72", "48")`, `KEYWORD_PATTERN` compiled exactly as in the spec, plus `normalize_text()` (NFKD → drop combining chars → casefold).
- Limits: `MAX_DOC_BYTES` (~100 MB), `MIN_CHARS_PER_PAGE=200`, `DEFAULT_MAX_PAGES=200`, `OUTPUT_DIR=Path("output")`, `CACHE_DIR=Path("cache")`.

### `parser.py`
- Models: `Notice{notice_type, media, issue_dates: list[date]}`, `Lot{lot_id, name, budget_excl_vat, budget_incl_vat, cpvs}`, `AwardCriterion{type_code, description, weight}`, `Duration{value, unit, start_date, end_date}`, `DocRef{kind: technical|admin|additional, doc_id, url, local_path, text_path, doc_status}`, `Tombstone{ref, when}`.
  `Tender` holds every field in 3.4 (all optional except `entry_id`), plus the raw deadline strings, plus filter fields (`match_reasons: list`, `needs_review: bool`, `review_reasons: list`, `amount_used`, `amount_source`), plus `documents: list[DocRef]`. A `review_reason` property joins the reasons with `"; "` for the CSV.
- `parse_page(content: bytes, source_feed) -> FeedPage{entries, tombstones, next_url, nsmap}`. Uses an `lxml.etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)`.
- `check_namespaces(nsmap)`: logs the declared namespaces. Raises `SchemaError` if `atom`, `cbc`, `cac`, `cac-place-ext` or `cbc-place-ext` is missing. For `at`, only warns.
- `parse_entry(entry, source_feed) -> Tender`: helpers `_text/_float/_date/_all_text` that never raise. Each field is extracted inside its own `try`; on failure it logs `warning(entry_id, field, error)` and leaves `None`. Main-project XPaths are **direct children** of `ContractFolderStatus` (`cac:ProcurementProject/...`) so lot amounts are never picked up. CPVs = main project ∪ lot CPVs, deduplicated while keeping order.
- `updated_at`: `datetime.fromisoformat` → aware → `.astimezone(TZ)`. A naive value is assumed UTC and logs a warning.
- `submission_deadline`: `EndDate` + `EndTime` → Europe/Madrid datetime. The raw strings are always kept too.
- `contract_notice_date` = `min(issue_dates)` of `DOC_CN` notices.

### `filters.py`
- `FilterCriteria{target_date, max_amount, amount_field, statuses}`. `evaluate(tender, criteria) -> bool` is a pure function that fills `match_reasons`, `needs_review`, `review_reasons` and `amount_used`.
- **Date:** `tender.contract_notice_date == target_date`. With no `ValidNoticeInfo` at all and `updated_at.date() == target_date`, the date rule passes with review reason `"no notice info"`. With notices but no DOC_CN, the date rule fails. If a DOC_CN on the target date exists but is not the earliest, the tender is excluded and recorded in `excluded_republications`.
- **Amount:** `budget` → `budget_excl_vat`, falling back to `estimated_value`. `estimated` is the reverse. Requires `0 < amount < max_amount`. With no amount the tender is excluded and counted in `excluded_no_amount`.
- **Status:** only applied if `--status` is passed.
- **Topic:** reasons `cpv:72xxxxxx` / `cpv:48xxxxxx` / `keyword:<match>`. Only CPV 48 → review `"only CPV 48 (likely licences)"`. Keyword-only → review `"keyword-only match"`.

### `crawler.py`
- `build_session()`: `requests.Session` + `HTTPAdapter(max_retries=Retry(...))` + User-Agent.
- `PageSource` protocol with 2 implementations:
  1. HTTP: follows `rel="next"`, waits 1 s between pages, saves to `cache/<feed>/page_NNNN.atom`.
  2. Cache (`--use-cache`): reads `page_NNNN.atom` in order; if a page is missing, falls back to HTTP using the `next` link of the last cached page.
- `crawl_feed(name, source, target_date, max_pages, progress) -> FeedResult{latest: dict[id, Tender|Tombstone], stats}`.
  - **Dedup by timestamp:** an occurrence replaces the stored one only if it is strictly newer.
  - **Stop:** after processing a page, stop if every entry has `updated < target_date 00:00 Madrid`, if the page is empty, if there is no `next` link, or if `max_pages` is reached (warning + `max_pages_hit=True`).
  - Stats: pages, oldest `updated`, entries seen, tombstones.
- `merge_feeds(results)`: drops IDs whose latest version is a tombstone (logged). Dedup across feeds by `entry_id`, then by `(normalize(folder_id), normalize(contracting_authority))`. Keeps the most recent; on a tie, prefers `placsp`.

### `pliegos.py`
- `safe_name()`: replaces `/ \ :` plus `* ? " < > |` and control characters, strips trailing dots/spaces, adds a `_2` suffix on collisions.
- `download_documents(tender, session)`: deduplicates URLs across categories, waits 1 s, streams with `allow_redirects=True` and stops past `MAX_DOC_BYTES`. File name from `cbc:ID`, `Content-Disposition` or the URL, sanitized.
- Type detection by magic bytes before `Content-Type`: `%PDF` → pdf; `PK\x03\x04` with `word/document.xml` → docx, otherwise zip; `<html`/`<!doctype` → html.
- Text extraction: pypdf page by page, prefixing each page with `--- page N ---` so Phase 2 can cite pages. DOCX via `python-docx` (paragraphs + tables). ZIPs: process the inner PDFs/DOCX, guarding against zip-slip. HTML saved as `.html` with status `not_pdf`.
- `needs_ocr` if the average is under 200 characters per page (no OCR is run; the tender is flagged for manual reading).
- Status per document: `ok | not_pdf | needs_ocr | download_failed`. Every exception is caught and the run is never aborted.

### `report.py`
`render_tender(t) -> str` with:
- Basic data: expediente, contracting authority, title, direct link.
- Fields **pre-filled from the XML** (source of truth for these): budget excl./incl. VAT, duration, submission deadline (date + time), award criteria with their weights.
- The 4 blocks exactly as in spec 3.7, with `TODO (Phase 2)` placeholders only for what is not in the XML: summary of the object, extensions, payment terms, how each criterion is calculated, price formula, abnormally low tender criterion, where to submit.
- The paths to the extracted `.txt` files and their `doc_status`.
Writes `output/<safe_id>/report.md` and the combined `output/report_<date>.md`. f-strings only. Escapes `|` inside table cells.

### `exporter.py`
- JSON: `[t.model_dump(mode="json") for t in matches]`, `ensure_ascii=False`, indented.
- CSV: `utf-8-sig`, columns from spec §4 in order, lists joined with `|`, `duration` as `"12 MON"`, `doc_status` summary such as `ok:2|not_pdf:1`.
- `run_summary.json` next to the exports: per-feed pages, oldest updated, entries and `max_pages_hit`, plus unique tenders, deletions, matches, needs_review, `excluded_no_amount`, `excluded_republications`, and document counts by status.

### `cli.py` + `__main__.py`
- One Typer command with the options from spec §4, minus `--ocr` and `--from-zip`. `--date` required and validated as `YYYY-MM-DD`; `--amount-field` and `--format` are Enums; `--status` repeatable.
- Flow: build the sources → `crawl_feed` per feed (simple `rich` progress output) → `merge_feeds` → `evaluate` → optional pliegos (progress bar) → exports → reports → final summary table.
- Logging via `RichHandler`; `--verbose` switches to DEBUG.
- Sanity checks: a feed with 0 entries, or 0 matches overall, prints a red warning but still writes the files. A `SchemaError` exits with code 2.

## Tests (no network)
- `conftest.py`: `make_feed(entries_xml, next_url=None, tombstones=())`. Fixtures in `tests/fixtures/`: `multi_lot.xml`, `no_estimated.xml`, `cn_on_target.xml`, `cn_other_date_rect_on_target.xml`, `no_notice_info.xml`, `utc_2330.xml`, `keyword_ia_app.xml`, `fitosanitarios.xml`, `portal_recinto.xml`, `cpv48_only.xml`.
- `test_parser.py`: lots, fallback when `EstimatedOverallContractAmount` is missing, `2026-11-23T23:30:00Z` → the 24th, deadline parsing, document URLs + IDs, malformed field → warning + `None`, missing namespace → `SchemaError`.
- `test_filters.py`: DOC_CN on the 24th matches; DOC_CN on another date + rectification on the 24th does not; no notice info + updated on the 24th → needs_review; DOC_CN on the 20th and on the 24th → no match and recorded as republication; keyword false positives; "aplicación móvil con IA" matches; amount boundaries (0, 70000, None); CPV 48 only → review.
- `test_crawler.py` (fake pages): same `atom:id` twice keeps the most recent; a newer `at:deleted-entry` excludes the tender; stop condition; `max_pages` sets the flag; cross-feed dedup.

## Phase 2: filling the 4 blocks (Claude Code, after the scraper run)
Run only after the live run with `--download-pliegos` has finished. Process **one tender at a time** and finish its `report.md` before moving to the next one.

For each tender in `output/`:
1. Read its `report.md` and the extracted `.txt` files of its PCAP and PPT.
2. Fill every `TODO (Phase 2)` following the spec 3.7 template exactly:
   - **Qué piden:** object and works in 3–4 lines (mainly from the PPT).
   - **Cuánto pagan:** keep the XML amounts and duration; add extensions (prórrogas) and payment terms from the PCAP.
   - **Baremo:** table `criterio | puntos | cómo se calcula`. Keep the XML weights; add how each criterion is calculated, the **price formula** and the **abnormally low tender (baja temeraria) criterion** from the PCAP.
   - **Cierre:** keep the XML date and time; add where and how to submit.
3. Rules:
   - Never infer or invent data. If something does not appear in the documents, write **"No consta en el pliego"**.
   - After each data point taken from a document, cite its source: `(PCAP, apartado X / pág. N)` or `(PPT, pág. N)`.
   - If the pliego contradicts the XML (amount, deadline, duration, weights), keep the XML value and add **"⚠ Discrepancia: el pliego indica …"**.
   - If a document has status `needs_ocr`, `not_pdf` or `download_failed`, fill what the XML provides and mark the rest as "Documento no legible automáticamente: revisar manualmente".
4. When all tenders are done, regenerate the combined report and build **`resultado_2026-11-24.md`** at the repo root with:
   - A summary table: expediente | órgano | título | importe sin IVA | cierre | enlace.
   - One section per tender with its 4 blocks.
   - A **"Método y limitaciones"** section: sources used (feeds 643 and 1044), date criterion (earliest DOC_CN, with the list of excluded republications), amount criterion (excl. VAT, < €70,000), topic criteria (CPV 72/48 + keywords), contratos menores excluded, tenders flagged for review and why, and documents that could not be read.
5. Then stop and ask the user to manually verify 2–3 tenders (price formula, baja temeraria, amounts and deadline) against the original PDFs before the final commit.

## Implementation order
1. Commit the spec and this plan (`docs: spec and plan`).
2. Scaffolding (pyproject, .gitignore, package, `config.py`) → `pip install -e .[dev]`.
3. `parser.py` + fixtures + `test_parser.py`.
4. `filters.py` + `test_filters.py`.
5. `crawler.py` + `test_crawler.py`.
6. `exporter.py` + `cli.py` without pliegos. Commit.
7. **First live run:** check the real namespaces on the first page (especially `at`), the notice codes that actually appear, and the XPaths for amounts, deadline, award criteria and documents. Adjust parser and fixtures if anything differs.
8. `pliegos.py` (with page markers in the `.txt`).
9. `report.py` (XML-prefilled fields + `TODO (Phase 2)` placeholders). Commit.
10. Live run with `--download-pliegos`.
11. **Phase 2** (filling the 4 blocks + `resultado_2026-11-24.md`).
12. `README.md`: install, usage examples, flags, how Phase 2 works, and future work (OCR, monthly ZIP input, contratos menores feed, LLM API module for unattended daily runs, regional platforms not covered by feed 1044).
13. Final commit including `resultado_2026-11-24.md`, reports and `results_*`.

## Verification
1. `pytest -q`: all green.
2. Live run: `python -m placsp_scraper.cli --date 2026-11-24 --max-amount 70000 --output results_2026_11_24 --format both --verbose`
   - Check in `run_summary.json` that both feeds reached an oldest `updated` before the 24th and that `max_pages_hit=false`.
   - Spot-check 2–3 matches against their `detail_url` (DOC_CN date, amount, CPV).
3. `--use-cache` re-run: same results, no HTTP requests.
4. Run with `--download-pliegos`: `output/<id>/` contains the extracted `.txt` files with page markers and a `report.md` with XML fields pre-filled.
5. After Phase 2: no `TODO (Phase 2)` left in `resultado_2026-11-24.md`; every non-XML data point has a source citation or "No consta en el pliego"; manual check of 2–3 tenders done by the user.
6. `git status` clean and `resultado_2026-11-24.md` visible in the public repo.
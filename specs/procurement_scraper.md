# SPEC: Public Procurement Scraper (PLACSP / CODICE)

## 1. Project Goal
Build a Python CLI tool that extracts, filters, and exports Spanish public tenders by consuming the official Open Data feeds in **ATOM / XML format (CODICE standard)** from Spain's Public Sector Procurement Platform (PLACSP), avoiding HTML scraping of the web search interface.

### Primary Use Case (Default)
Retrieve all public tenders whose **contract notice (anuncio de licitación)** was published on **November 24, 2026** (`2026-11-24`, Europe/Madrid time) in Spain, related to **web development, software, and artificial intelligence**, with an amount below **€70,000** (excluding VAT).

For each matching tender, the final deliverable needs:
- **Basic data:** folder ID (nº de expediente), contracting authority, title, direct link.
- **Block 1 – What they ask for:** scope and work items (3–4 lines).
- **Block 2 – Payment:** amount excl. and incl. VAT, duration, extensions (prórrogas), payment terms.
- **Block 3 – Award criteria:** table `criterion | points | how it is scored`, including the price formula and the abnormally-low-tender rule (baja temeraria).
- **Block 4 – Deadline:** exact submission date and time, and where/how bids are submitted.

The tool must extract everything available in the XML, download the tender documents, and produce a per-tender report with the XML-derived fields filled in and the document text ready for the pliego-derived fields (see 3.7).

---

## 2. Architecture & File Structure

```text
impulsax_test/
├── pyproject.toml          # Dependencies (requests, lxml, pydantic, typer, pypdf, rich, pytest)
├── README.md               # Usage instructions
├── tests/
│   ├── fixtures/           # Sample <atom:entry> XML files
│   ├── test_parser.py
│   └── test_filters.py
└── src/
    └── placsp_scraper/
        ├── __init__.py
        ├── cli.py          # CLI entry point (Typer)
        ├── config.py       # Feed URLs, XML namespaces, CPV prefixes, regex patterns, timezone
        ├── crawler.py      # Paginated ATOM feed downloader with stop condition + dedup
        ├── parser.py       # CODICE/UBL XML node parser using lxml
        ├── filters.py      # Filtering logic by date, amount, and topic
        ├── pliegos.py      # Tender document (PPT/PCAP/annexes) downloader and text extractor
        ├── report.py       # Per-tender Markdown report (4 blocks)
        └── exporter.py     # JSON and CSV exporter
```

---

## 3. Technical Specifications

### 3.1. Data Sources (ATOM Feeds)
By default, the crawler must query **both** of the following official paginated feeds (newest first). Both must be crawled; missing the second one loses most regional tenders.

1. **PLACSP (Central State & hosted entities):**
   `https://contrataciondelestado.es/sindicacion/sindicacion_643/licitacionesPerfilesContratanteCompleto3.atom`
2. **Aggregated Regional Platforms (Comunidades Autónomas):**
   `https://contrataciondelestado.es/sindicacion/sindicacion_1044/PlataformasAgregadasSinMenores.atom`

Notes:
- These live `.atom` feeds cover the current month. Past months are published as monthly ZIP files (`..._AAAAMM.zip`) containing chained `.atom` files. Support an optional `--from-zip <path>` input that reads `.atom` files from a local ZIP/folder instead of HTTP, using the same parser.
- Design `config.py` so additional syndication URLs (e.g., contratos menores: `https://contrataciondelestado.es/sindicacion/sindicacion_1143/contratosMenoresPerfilesContratantes.atom`) can be appended. Minor contracts are **out of scope by default**.

### 3.2. Crawler & Pagination Logic (`crawler.py`)
- **Headers & Rate Limiting:** Descriptive `User-Agent`, retries with *exponential backoff* (`urllib3.util.retry`) for `429`/`5xx` and connection errors, `1.0s` delay between page requests, request timeout of 60s.
- **Pagination:** Read `<atom:link rel="next" href="..."/>` in each document to step backward in time. Stop if there is no `next` link or `--max-pages` is reached (log a warning in the latter case: results may be incomplete).
- **Timezone:** `<atom:updated>` carries a UTC offset. Parse it as timezone-aware and convert to `Europe/Madrid` (`zoneinfo`) before any date comparison. Never compare naive datetimes or raw strings.
- **Stop Condition:** Since the feed is sorted by update timestamp descending, stop paginating a feed when **all** `<atom:entry>` items on the current page have `updated` (in Europe/Madrid) strictly earlier than `target_date 00:00:00 Europe/Madrid`. (Entries updated *after* the target date must still be processed: a tender published on the 24th and modified later appears with a later `updated`.)
- **Deduplication:** The same tender appears once per modification. Key by `<atom:id>`. Because pages are read newest → oldest, **keep the first occurrence seen** (most recent version) and ignore older ones. Apply dedup per feed and then across feeds (also by `folder_id` + contracting authority, in case a tender appears in both).
- **Deleted entries:** Handle `<at:deleted-entry ref="..." when="...">` (namespace `http://purl.org/atompub/tombstones/1.0`). If the most recent occurrence of an ID is a deletion, exclude that tender and log it.
- **Raw cache:** Save every downloaded page to `cache/<feed_name>/page_NNNN.atom` so re-runs and debugging don't need to hit the server again (`--use-cache` flag).

### 3.3. XML Namespaces (CODICE / UBL Standard)
```python
NAMESPACES = {
    "atom": "http://www.w3.org/2005/Atom",
    "at": "http://purl.org/atompub/tombstones/1.0",
    "cbc": "urn:dgpe:names:draft:codice:schema:xsd:CommonBasicComponents-2",
    "cac": "urn:dgpe:names:draft:codice:schema:xsd:CommonAggregateComponents-2",
    "cac-place-ext": "urn:dgpe:names:draft:codice-place-ext:schema:xsd:CommonAggregateComponents-2",
    "cbc-place-ext": "urn:dgpe:names:draft:codice-place-ext:schema:xsd:CommonBasicComponents-2",
}
```
On the first run, log the namespaces actually declared in the first downloaded page (`root.nsmap`) and fail loudly if any of the above is missing, so a schema change is detected instead of silently returning zero results.

### 3.4. Field Extraction (`parser.py`)
For each `<atom:entry>`, parse `<cac-place-ext:ContractFolderStatus>` into a Pydantic model (`Tender`). Every field is optional except `entry_id`; a missing/malformed field logs a warning and sets `None`.

**Identification**
- `entry_id`: `<atom:id>`
- `source_feed`: `"placsp"` or `"aggregated"`
- `folder_id`: `cbc:ContractFolderID`
- `detail_url`: `<atom:link href="..."/>` (first link of the entry; fallback `<atom:id>`)
- `title`: `<atom:title>`; also `project_name`: `cac:ProcurementProject/cbc:Name`
- `summary`: `<atom:summary>`
- `contracting_authority`: `cac-place-ext:LocatedContractingParty/cac:Party/cac:PartyName/cbc:Name`
- `status`: `cbc-place-ext:ContractFolderStatusCode` (e.g., `PUB`, `EV`, `ADJ`, `RES`, `ANUL`)
- `updated_at`: `<atom:updated>` as timezone-aware datetime (Europe/Madrid)

**Publication notices**
- `notices`: list of objects, one per `cac-place-ext:ValidNoticeInfo`:
  - `notice_type`: `cbc-place-ext:NoticeTypeCode` (e.g., `DOC_CN` = contract notice / anuncio de licitación, `DOC_PIN` = prior information notice, `DOC_CAN_ADJ` = award, `DOC_FORM` = formalisation; also store any rectification types found)
  - `media`: `cac-place-ext:AdditionalPublicationStatus/cbc-place-ext:PublicationMediaName`
  - `issue_dates`: all `cac-place-ext:AdditionalPublicationStatus/cac-place-ext:AdditionalPublicationDocumentReference/cbc:IssueDate`
- `contract_notice_date`: earliest `issue_date` among notices with `notice_type == "DOC_CN"` (or `None`).

**Contract & money**
- `contract_type`: `cac:ProcurementProject/cbc:TypeCode` (and `SubTypeCode`)
- `procedure`: `cac:TenderingProcess/cbc:ProcedureCode`
- `budget_excl_vat`: `cac:ProcurementProject/cac:BudgetAmount/cbc:TaxExclusiveAmount` (`float | None`)
- `budget_incl_vat`: `cac:ProcurementProject/cac:BudgetAmount/cbc:TotalAmount` (`float | None`)
- `estimated_value`: `cac:ProcurementProject/cac:BudgetAmount/cbc:EstimatedOverallContractAmount` (`float | None`)
- `duration`: `cac:ProcurementProject/cac:PlannedPeriod/cbc:DurationMeasure` + its `unitCode` attribute (e.g., `DAY`, `MON`, `ANN`); or `StartDate`/`EndDate` if present
- `extensions`: `cac:ProcurementProject/cac:ContractExtension/cbc:OptionsDescription` (+ any `OptionValidityPeriod`)
- `cpvs`: all `cac:RequiredCommodityClassification/cbc:ItemClassificationCode`, from the main project **and** from every `cac:ProcurementProjectLot`
- `lots`: list of `{lot_id, name, budget_excl_vat, budget_incl_vat, cpvs}` from `cac:ProcurementProjectLot`
- `execution_location`: `cac:ProcurementProject/cac:RealizedLocation/cbc:CountrySubentity`

**Award criteria (when present in the XML)**
- `award_criteria`: list from `cac:TenderingTerms/cac:AwardingTerms/cac:AwardingCriteria`, each `{type_code, description, weight}` (`cbc:AwardingCriteriaTypeCode`, `cbc:Description`, `cbc:WeightNumeric`). Formulas and abnormally-low rules are usually only in the PCAP.

**Deadline**
- `submission_deadline`: `cac:TenderingProcess/cac:TenderSubmissionDeadlinePeriod/cbc:EndDate` + `cbc:EndTime` (combine into a Europe/Madrid datetime; keep the raw strings too)

**Documents**
- `technical_specs_urls` (PPT): all `cac:TechnicalDocumentReference/cac:Attachment/cac:ExternalReference/cbc:URI`
- `admin_specs_urls` (PCAP): all `cac:LegalDocumentReference/cac:Attachment/cac:ExternalReference/cbc:URI`
- `additional_docs_urls`: all `cac:AdditionalDocumentReference/cac:Attachment/cac:ExternalReference/cbc:URI` (annexes, sometimes contain the PCAP or award criteria)
- Store the `cbc:ID` / filename of each document alongside its URL.

### 3.5. Filtering Rules (`filters.py`)
A tender passes the filter if it satisfies **all** of the following:

1. **Date:** `target_date` equals the date of a `DOC_CN` (contract notice) `issue_date`.
   - Rectifications, prior notices, awards, etc. published on the target date must **not** make a tender match.
   - If an entry has **no** `ValidNoticeInfo` at all, do not include it automatically: if `updated_at` falls on `target_date`, include it with `needs_review = True` and `review_reason = "no notice info"`.
2. **Amount:** Configurable via `--amount-field {budget,estimated}` (default `budget` = presupuesto base de licitación excl. VAT, fallback to `estimated_value` if `None`; `estimated` = the reverse). Must satisfy `0 < amount < max_amount`. Always export **both** values regardless of which one is used to filter. For multi-lot tenders, use the folder-level amount.
3. **Status:** **No status filtering by default** (a tender published on the 24th may already be `EV` or `ANUL`); export `status` as a column. Optional `--status PUB` (repeatable) to restrict.
4. **Topic (Web, Software, AI):** passes if at least one rule matches; record which one(s) in `match_reasons` (list).
   - **CPV rule:** any code in `cpvs` starts with `"72"` (IT services) or `"48"` (software packages). If the **only** match is a `48` CPV (typically license purchases, not development), set `needs_review = True`.
   - **Keyword rule** (applied to `title` + `project_name` + `summary`; case-insensitive, accents stripped with `unicodedata`), using specific phrases to avoid false positives such as "aplicación de fitosanitarios" or "portal" in construction works:
     ```
     \b(software|desarrollo web|pagina web|paginas web|sitio web|portal web|portal de transparencia|sede electronica|aplicacion (movil|web|informatica)|aplicaciones (moviles|web|informaticas)|app movil|plataforma (digital|web|tecnologica)|inteligencia artificial|\bia\b|machine learning|aprendizaje automatico|deep learning|chatbot|asistente virtual|modelo de lenguaje|llm|algoritmo|desarrollo informatico|programacion informatica|saas|cloud|nube)\b
     ```
     Keep the keyword list in `config.py`. Keyword-only matches (no 72/48 CPV) get `needs_review = True`.

### 3.6. Tender Document Downloader (`pliegos.py`)
When `--download-pliegos` is enabled:
- Download every URL in `technical_specs_urls`, `admin_specs_urls`, and `additional_docs_urls` into `output/<safe_folder_id>/` (sanitize the folder ID for filesystem use: `/`, `\`, `:` → `_`).
- Same retry/backoff/delay policy as the crawler. Follow redirects.
- Check `Content-Type` and magic bytes: if the response is not a PDF (e.g., HTML landing page of a regional platform, DOCX, ZIP), save it with the right extension and log `doc_status = "not_pdf"`; extract text from DOCX with `python-docx` and from ZIPs by unpacking and processing their PDFs.
- Extract plain text with `pypdf` into a `.txt` next to each PDF. If extracted text is empty or under ~200 characters per page on average, set `doc_status = "needs_ocr"` (do not run OCR by default; optional `--ocr` flag using `ocrmypdf` if installed).
- Record per-document status (`ok`, `not_pdf`, `needs_ocr`, `download_failed`) in the tender's export record.

### 3.7. Per-tender Report (`report.py`)
Generate `output/<safe_folder_id>/report.md` and a combined `output/report_<date>.md` with, for each tender:
- **Basic data:** folder ID, contracting authority, title, direct link (`detail_url`), source feed, status, match reasons, review flags.
- **Block 1 – What they ask for:** placeholder `TODO (from PPT)`, plus `summary` from the XML as a hint.
- **Block 2 – Payment:** `budget_excl_vat`, `budget_incl_vat`, `estimated_value`, `duration`, `extensions` from the XML; payment terms `TODO (from PCAP)`.
- **Block 3 – Award criteria:** table `criterion | points | how it is scored`, pre-filled with `award_criteria` from the XML when present; price formula and abnormally-low rule `TODO (from PCAP)`.
- **Block 4 – Deadline:** `submission_deadline` from the XML; submission place/method `TODO (from PCAP)`.
- Paths to the extracted `.txt` files, so an LLM or a human can complete the TODOs.

---

## 4. CLI Interface (`cli.py`)
```bash
python -m placsp_scraper.cli \
  --date 2026-11-24 \
  --max-amount 70000 \
  --output results_2026_11_24 \
  --format both \
  --download-pliegos
```

Parameters:
- `--date` (**required**): Target contract-notice publication date (`YYYY-MM-DD`, Europe/Madrid).
- `--max-amount` (optional, default `70000`): Maximum amount excluding VAT, in euros.
- `--amount-field` (optional, default `budget`): `budget` or `estimated` (see 3.5).
- `--status` (optional, repeatable): Restrict to these status codes. Default: no status filter.
- `--output` (optional, default `results_<date>`): Output path/prefix (generates `.json` and/or `.csv`).
- `--format` (optional, default `both`): `json`, `csv`, or `both`.
- `--download-pliegos` (flag, default off): Download documents and extract text.
- `--ocr` (flag, default off): OCR scanned PDFs if `ocrmypdf` is available.
- `--max-pages` (optional, default `200`): Safety page limit per feed.
- `--use-cache` (flag): Read pages from `cache/` instead of downloading.
- `--from-zip` (optional, repeatable): Read `.atom` files from a local monthly ZIP or folder instead of HTTP.
- `--verbose` (flag): Debug logging.

### Exports (`exporter.py`)
- JSON: full `Tender` objects (lists and nested objects preserved).
- CSV: one row per tender; list fields joined with `|`; columns at minimum: `folder_id, contracting_authority, title, detail_url, source_feed, status, contract_notice_date, budget_excl_vat, budget_incl_vat, estimated_value, duration, extensions, cpvs, match_reasons, needs_review, review_reason, submission_deadline, admin_specs_urls, technical_specs_urls, doc_status`. UTF-8 with BOM so Excel opens accents correctly.
- Also write `run_summary.json`: pages read per feed, oldest `updated` reached per feed, entries seen, unique tenders after dedup, deleted entries, matches, matches needing review, and whether `--max-pages` was hit.

---

## 5. Acceptance Criteria & Testing
1. **Unit tests (`pytest`)** with XML fixtures of `<atom:entry>` following CODICE, covering at least:
   - multi-lot tender (CPVs and budgets from lots collected);
   - missing `EstimatedOverallContractAmount` (fallback works);
   - tender with a `DOC_CN` on another date and a rectification on the target date → **must not match**;
   - tender with `DOC_CN` on the target date → matches;
   - entry with no `ValidNoticeInfo` updated on the target date → included with `needs_review`;
   - same `atom:id` appearing twice → only the most recent version kept;
   - `at:deleted-entry` → tender excluded;
   - `updated` at `2026-11-23T23:30:00Z` (= 24th 00:30 Madrid) → treated as the 24th;
   - keyword false positive ("aplicación de fitosanitarios", "portal de acceso al recinto") → no keyword match;
   - "Servicio de desarrollo de una aplicación móvil con IA" → keyword match.
2. **Resilience:** A malformed/missing field never aborts the run; log a `warning` with the `<atom:id>` and continue. A failed document download never aborts the run.
3. **Clean output:** Terminal progress (`rich`) showing feed, pages processed, oldest `updated` read so far, unique tenders, and matches. End with a short summary table (matches, needing review, documents ok / failed / needs OCR).
4. **Sanity check:** If a run finds 0 entries for a feed, or 0 matches overall, print a clear warning (likely namespace, URL, or date issue) instead of silently writing empty files.
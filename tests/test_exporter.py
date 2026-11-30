from __future__ import annotations

import csv
import json

from conftest import TARGET, parse_fixture

from placsp_scraper.exporter import CSV_COLUMNS, output_paths, write_csv, write_json
from placsp_scraper.filters import FilterCriteria, evaluate
from placsp_scraper.report import render_tender, write_reports

SPEC_COLUMNS = (
    "folder_id, contracting_authority, title, detail_url, source_feed, status, "
    "contract_notice_date, budget_excl_vat, budget_incl_vat, estimated_value, duration, "
    "extensions, cpvs, match_reasons, needs_review, review_reason, submission_deadline, "
    "admin_specs_urls, technical_specs_urls, doc_status"
).split(", ")


def _matched(name: str):
    t = parse_fixture(name)
    assert evaluate(t, FilterCriteria(target_date=TARGET))
    return t


def test_csv_has_bom_spec_columns_and_pipe_lists(tmp_path):
    tenders = [_matched("multi_lot"), _matched("keyword_ia_app")]
    path = write_csv(tenders, tmp_path / "out.csv")
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert all(c in CSV_COLUMNS for c in SPEC_COLUMNS)
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    assert rows[0]["cpvs"] == "72000000|72212000|48000000"
    assert rows[0]["budget_excl_vat"] == "60000.00"
    assert rows[0]["duration"] == "2027-01-01 -> 2027-12-31"
    assert rows[1]["needs_review"] == "true"
    assert "keyword-only" in rows[1]["review_reason"]
    assert rows[1]["title"] == "Servicio de desarrollo de una aplicación móvil con IA"


def test_json_keeps_nested_objects(tmp_path):
    path = write_json([_matched("cn_on_target")], tmp_path / "out.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data[0]["notices"][0]["notice_type"] == "DOC_CN"
    assert data[0]["award_criteria"][0]["weight"] == 60.0
    assert data[0]["submission_deadline"] == "2026-12-10T14:00:00+01:00"
    assert data[0]["review_reason"] == ""
    assert "documents" in data[0]


def test_output_paths():
    p = output_paths("results_2026_11_24", "both")
    assert p["json"].name == "results_2026_11_24.json"
    assert p["csv"].name == "results_2026_11_24.csv"
    assert p["summary"].name == "run_summary.json"
    assert "csv" not in output_paths("x", "json")


def test_report_blocks(tmp_path):
    t = _matched("cn_on_target")
    t.doc_dir = str(tmp_path / "EXP-2026_001")
    md = render_tender(t)
    for needle in (
        "Basic data", "Block 1 – What they ask for", "TODO (from PPT)",
        "Block 2 – Payment", "45.000,00 €", "12 MON", "Prórroga de 12 meses",
        "Block 3 – Award criteria", "| Oferta económica | 60 | Automatic / formula — Fórmula",
        "Abnormally-low tender rule", "Block 4 – Deadline", "2026-12-10 14:00",
        "Where / how to submit:** TODO (from PCAP)",
    ):
        assert needle in md, needle
    combined = write_reports([t], TARGET, out_dir=tmp_path)
    assert combined.name == "report_2026-11-24.md"
    assert (tmp_path / "EXP-2026_001" / "report.md").exists()

"""JSON / CSV exports and the run summary."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from placsp_scraper.parser import Tender

CSV_COLUMNS: tuple[str, ...] = (
    "folder_id",
    "contracting_authority",
    "title",
    "detail_url",
    "source_feed",
    "status",
    "contract_notice_date",
    "budget_excl_vat",
    "budget_incl_vat",
    "estimated_value",
    "amount_used",
    "amount_source",
    "duration",
    "extensions",
    "cpvs",
    "match_reasons",
    "needs_review",
    "review_reason",
    "submission_deadline",
    "admin_specs_urls",
    "technical_specs_urls",
    "additional_docs_urls",
    "doc_status",
    "contract_type",
    "procedure",
    "execution_location",
    "updated_at",
    "entry_id",
)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, (list, tuple)):
        return "|".join(_cell(v) for v in value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def tender_row(t: Tender) -> dict[str, str]:
    row: dict[str, str] = {}
    for col in CSV_COLUMNS:
        if col == "duration":
            row[col] = str(t.duration) if t.duration else ""
        else:
            row[col] = _cell(getattr(t, col))
    return row


def write_json(tenders: Iterable[Tender], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = [t.model_dump(mode="json") for t in tenders]
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_csv(tenders: Iterable[Tender], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for t in tenders:
            writer.writerow(tender_row(t))
    return path


def write_summary(summary: dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def output_paths(prefix: str | Path, fmt: str) -> dict[str, Path]:
    """``results_2026_11_24`` → {json: results_2026_11_24.json, csv: ..., summary: ...}."""
    base = Path(prefix)
    if base.suffix.lower() in (".json", ".csv"):
        base = base.with_suffix("")
    paths: dict[str, Path] = {}
    if fmt in ("json", "both"):
        paths["json"] = base.with_name(base.name + ".json")
    if fmt in ("csv", "both"):
        paths["csv"] = base.with_name(base.name + ".csv")
    paths["summary"] = base.parent / "run_summary.json"
    return paths

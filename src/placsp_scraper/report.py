"""Per-tender Markdown report (basic data + 4 blocks)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from placsp_scraper import config
from placsp_scraper.parser import Tender

TODO_PPT = "TODO (from PPT)"
TODO_PCAP = "TODO (from PCAP)"


def _md(value: object | None) -> str:
    if value is None or value == "" or value == []:
        return "—"
    if isinstance(value, float):
        return f"{value:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M (%Z)")
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def _cell(value: object | None) -> str:
    return _md(value).replace("|", "\\|").replace("\n", " ")


def _rel(path: str | None, base: Path) -> str:
    if not path:
        return "—"
    p = Path(path)
    try:
        return p.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def render_tender(t: Tender, base_dir: Path | None = None, heading_level: int = 1) -> str:
    h = "#" * heading_level
    base = base_dir or Path.cwd()
    lines: list[str] = []
    title = t.title or t.project_name or t.entry_id
    lines += [f"{h} {t.folder_id or '—'} — {title}", ""]

    # ---------------------------------------------------------------- basic data
    lines += [
        f"{h}# Basic data",
        "",
        f"- **Folder ID (nº expediente):** {_md(t.folder_id)}",
        f"- **Contracting authority:** {_md(t.contracting_authority)}",
        f"- **Title:** {_md(t.title)}",
        f"- **Direct link:** {t.detail_url or '—'}",
        f"- **Source feed:** {_md(t.source_feed)}",
        f"- **Status:** {_md(t.status)}",
        f"- **Contract notice date:** {_md(t.contract_notice_date)}",
        f"- **Contract type / procedure:** {_md(t.contract_type)} / {_md(t.procedure)}",
        f"- **CPVs:** {_md(t.cpvs)}",
        f"- **Execution location:** {_md(t.execution_location)}",
        f"- **Match reasons:** {_md(t.match_reasons)}",
        f"- **Needs review:** {'yes — ' + t.review_reason if t.needs_review else 'no'}",
        "",
    ]

    # ---------------------------------------------------------------- block 1
    lines += [
        f"{h}# Block 1 – What they ask for",
        "",
        TODO_PPT,
        "",
        f"> Hint (XML summary): {t.summary or '—'}",
    ]
    if t.project_name and t.project_name != t.title:
        lines.append(f">\n> Project name: {t.project_name}")
    if t.lots:
        lines += ["", "Lots:", ""]
        lines += [
            f"- Lot {lot.lot_id or '?'}: {lot.name or '—'} — {_md(lot.budget_excl_vat)} excl. VAT"
            for lot in t.lots
        ]
    lines.append("")

    # ---------------------------------------------------------------- block 2
    lines += [
        f"{h}# Block 2 – Payment",
        "",
        f"- **Budget excl. VAT:** {_md(t.budget_excl_vat)}",
        f"- **Budget incl. VAT:** {_md(t.budget_incl_vat)}",
        f"- **Estimated value:** {_md(t.estimated_value)}",
        f"- **Duration:** {_md(str(t.duration) if t.duration else None)}",
        f"- **Extensions (prórrogas):** {_md(t.extensions)}",
        f"- **Payment terms:** {TODO_PCAP}",
        "",
    ]

    # ---------------------------------------------------------------- block 3
    lines += [
        f"{h}# Block 3 – Award criteria",
        "",
        "| Criterion | Points | How it is scored |",
        "|---|---|---|",
    ]
    if t.award_criteria:
        for c in t.award_criteria:
            weight = (
                (str(int(c.weight)) if float(c.weight).is_integer() else str(c.weight))
                if c.weight is not None
                else "—"
            )
            kind = {"OBJ": "Automatic / formula", "SUBJ": "Value judgement"}.get(
                (c.type_code or "").upper(), c.type_code
            )
            how = " — ".join(x for x in (kind, c.note) if x) or TODO_PCAP
            lines.append(f"| {_cell(c.description)} | {weight} | {_cell(how)} |")
    else:
        lines.append(f"| {TODO_PCAP} | | |")
    lines += [
        "",
        f"- **Price formula:** {TODO_PCAP}",
        f"- **Abnormally-low tender rule (baja temeraria):** {TODO_PCAP}",
        "",
    ]

    # ---------------------------------------------------------------- block 4
    raw = " ".join(x for x in (t.submission_deadline_date_raw, t.submission_deadline_time_raw) if x)
    lines += [
        f"{h}# Block 4 – Deadline",
        "",
        f"- **Submission deadline:** {_md(t.submission_deadline)}"
        + (f" (raw: `{raw}`)" if raw else ""),
        f"- **Where / how to submit:** {TODO_PCAP}",
        "",
    ]

    # ---------------------------------------------------------------- documents
    lines += [f"{h}# Documents", ""]
    if not t.documents:
        lines += ["No documents referenced in the XML.", ""]
    else:
        lines += ["| Kind | Document | Status | Text file | URL |", "|---|---|---|---|---|"]
        for d in t.documents:
            lines.append(
                f"| {d.kind} | {_cell(d.doc_id)} | {d.doc_status}"
                + (f" ({_cell(d.note)})" if d.note else "")
                + f" | {_cell(_rel(d.text_path, base))} | {d.url} |"
            )
        lines.append("")
    return "\n".join(lines)


def write_reports(
    tenders: Iterable[Tender], target_date: date, out_dir: Path = config.OUTPUT_DIR
) -> Path:
    """Write ``<doc_dir>/report.md`` per tender and the combined ``report_<date>.md``."""
    tenders = list(tenders)
    out_dir.mkdir(parents=True, exist_ok=True)
    sections: list[str] = []
    for t in tenders:
        if t.doc_dir:
            folder = Path(t.doc_dir)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "report.md").write_text(render_tender(t, folder), encoding="utf-8")
        sections.append(render_tender(t, out_dir, heading_level=2))

    header = [
        f"# Tenders — contract notices published on {target_date.isoformat()}",
        "",
        f"{len(tenders)} matching tender(s); "
        f"{sum(t.needs_review for t in tenders)} flagged for review.",
        "",
    ]
    if tenders:
        header += ["| # | Folder ID | Authority | Title | Excl. VAT | Deadline | Review |", "|---|---|---|---|---|---|---|"]
        for i, t in enumerate(tenders, 1):
            header.append(
                f"| {i} | {_cell(t.folder_id)} | {_cell(t.contracting_authority)} | {_cell(t.title)} "
                f"| {_cell(t.budget_excl_vat)} | {_cell(t.submission_deadline)} | {'yes' if t.needs_review else ''} |"
            )
        header.append("")
    path = out_dir / f"report_{target_date.isoformat()}.md"
    path.write_text("\n".join(header) + "\n---\n\n" + "\n\n---\n\n".join(sections), encoding="utf-8")
    return path

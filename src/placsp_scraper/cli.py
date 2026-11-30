"""Command-line entry point.

    python -m placsp_scraper.cli --date 2026-11-24 --max-amount 70000 \\
        --output results_2026_11_24 --format both --download-pliegos
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.live import Live
from rich.logging import RichHandler
from rich.table import Table

from placsp_scraper import __version__, config
from placsp_scraper.crawler import (
    FeedAccumulator,
    Record,
    Throttle,
    build_session,
    crawl_http,
    crawl_local,
    merge_feeds,
)
from placsp_scraper.exporter import output_paths, write_csv, write_json, write_summary
from placsp_scraper.filters import AmountField, FilterCriteria, FilterStats, evaluate
from placsp_scraper.parser import SchemaError, Tender
from placsp_scraper.pliegos import DocumentDownloader, summarize_documents
from placsp_scraper.report import write_reports

app = typer.Typer(add_completion=False, help="Spanish public tenders from the PLACSP ATOM/CODICE feeds.")
console = Console()
log = logging.getLogger("placsp_scraper")


class OutputFormat(str, Enum):
    json = "json"
    csv = "csv"
    both = "both"


def _parse_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise typer.BadParameter("expected YYYY-MM-DD") from exc


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True, show_path=verbose)],
        force=True,
    )
    for noisy in ("urllib3", "pypdf"):
        logging.getLogger(noisy).setLevel(logging.WARNING if verbose else logging.ERROR)


class Progress:
    """Live table: feed, pages, oldest updated, unique tenders, (provisional) matches."""

    def __init__(self, criteria: FilterCriteria) -> None:
        self.criteria = criteria
        self.rows: dict[str, dict] = {}
        self.matched: dict[str, set[str]] = {}
        self.live: Live | None = None

    def table(self) -> Table:
        table = Table(title="Crawling feeds", expand=False)
        for col in ("Feed", "Source", "Pages", "Oldest updated (Madrid)", "Unique tenders", "Matches"):
            table.add_column(col, justify="right" if col in ("Pages", "Unique tenders", "Matches") else "left")
        for name, row in self.rows.items():
            table.add_row(
                name, row["source"], str(row["pages"]), row["oldest"], str(row["unique"]),
                str(len(self.matched.get(name, ()))),
            )
        return table

    def on_page(self, acc: FeedAccumulator, accepted: list[Record]) -> None:
        name = acc.stats.name
        matched = self.matched.setdefault(name, set())
        for record in accepted:
            if isinstance(record, Tender) and evaluate(record, self.criteria):
                matched.add(record.entry_id)
            else:
                matched.discard(record.entry_id if isinstance(record, Tender) else record.ref)
        oldest = acc.stats.oldest_updated
        self.rows[name] = {
            "source": acc.stats.source,
            "pages": acc.stats.pages,
            "oldest": oldest.strftime("%Y-%m-%d %H:%M") if oldest else "—",
            "unique": len(acc.tenders),
        }
        if self.live:
            self.live.update(self.table())


@app.command()
def main(
    date_: Annotated[str, typer.Option("--date", help="Contract-notice publication date (YYYY-MM-DD, Europe/Madrid).")],
    max_amount: Annotated[float, typer.Option(help="Maximum amount excl. VAT (EUR).")] = config.DEFAULT_MAX_AMOUNT,
    amount_field: Annotated[AmountField, typer.Option(help="Amount used to filter.")] = AmountField.budget,
    status: Annotated[Optional[list[str]], typer.Option("--status", help="Restrict to status code (repeatable).")] = None,
    output: Annotated[Optional[str], typer.Option(help="Output path/prefix. Default: results_<date>.")] = None,
    format_: Annotated[OutputFormat, typer.Option("--format", help="Export format.")] = OutputFormat.both,
    download_pliegos: Annotated[bool, typer.Option("--download-pliegos", help="Download documents and extract text.")] = False,
    ocr: Annotated[bool, typer.Option("--ocr", help="OCR scanned PDFs if ocrmypdf is available.")] = False,
    max_pages: Annotated[int, typer.Option(min=1, help="Safety page limit per feed.")] = config.DEFAULT_MAX_PAGES,
    use_cache: Annotated[bool, typer.Option("--use-cache", help="Read pages from cache/ instead of downloading.")] = False,
    from_zip: Annotated[Optional[list[Path]], typer.Option("--from-zip", help="Local monthly ZIP or folder of .atom files (repeatable).")] = None,
    feeds: Annotated[Optional[list[str]], typer.Option("--feed", help=f"Feeds to crawl (repeatable). Default: {', '.join(config.DEFAULT_FEEDS)}. Also: {', '.join(config.OPTIONAL_FEEDS)}.")] = None,
    verbose: Annotated[bool, typer.Option("--verbose", help="Debug logging.")] = False,
) -> None:
    """Extract, filter and export tenders whose contract notice was published on --date."""
    _setup_logging(verbose)
    target = _parse_date(date_)
    criteria = FilterCriteria(
        target_date=target,
        max_amount=max_amount,
        amount_field=amount_field,
        statuses={s.upper() for s in status or []},
    )
    all_feeds = {**config.FEEDS, **config.OPTIONAL_FEEDS}
    feed_names = feeds or list(config.DEFAULT_FEEDS)
    unknown = [f for f in feed_names if f not in all_feeds]
    if unknown:
        raise typer.BadParameter(f"unknown feed(s): {unknown}; known: {list(all_feeds)}", param_hint="--feed")

    console.rule(f"placsp-scraper {__version__} — target {target} — max {max_amount:,.0f} € ({amount_field.value})")
    started = datetime.now(config.TZ)
    session = build_session()
    throttle = Throttle(config.PAGE_DELAY)
    progress = Progress(criteria)
    accs: dict[str, FeedAccumulator] = {}

    # ------------------------------------------------------------------ crawl
    try:
        with Live(progress.table(), console=console, refresh_per_second=4) as live:
            progress.live = live
            if from_zip:
                accs = crawl_local(from_zip, on_page=progress.on_page)
            else:
                for name in feed_names:
                    accs[name] = crawl_http(
                        name, all_feeds[name], target,
                        session=session, max_pages=max_pages, use_cache=use_cache,
                        throttle=throttle, on_page=progress.on_page,
                    )
    except SchemaError as exc:
        console.print(f"[bold red]Schema check failed:[/] {exc}")
        raise typer.Exit(code=2) from exc
    except FileNotFoundError as exc:
        console.print(f"[bold red]Input not found:[/] {exc}")
        raise typer.Exit(code=2) from exc

    for name, acc in accs.items():
        if acc.stats.entries_seen == 0:
            console.print(
                f"[bold yellow]WARNING:[/] feed '{name}' returned 0 entries "
                "(check URL, namespaces, network or cache)."
            )

    # ------------------------------------------------------------------ merge & filter
    merged = merge_feeds(accs.values())
    fstats = FilterStats()
    matches = [t for t in merged.tenders if evaluate(t, criteria, fstats)]
    matches.sort(key=lambda t: (t.needs_review, t.contracting_authority or "", t.folder_id or ""))
    log.info(
        "%d unique tenders after dedup (%d cross-feed duplicates, %d deleted); %d match",
        len(merged.tenders), merged.cross_feed_duplicates, len(merged.deleted), len(matches),
    )

    # ------------------------------------------------------------------ documents & reports
    downloader = DocumentDownloader(session=session, throttle=throttle, ocr=ocr)
    for t in matches:
        t.doc_dir = str(downloader.tender_dir(t))
    if download_pliegos and matches:
        total_docs = sum(len(t.documents) for t in matches)
        with console.status(f"Downloading {total_docs} documents for {len(matches)} tenders…") as st:
            for i, t in enumerate(matches, 1):
                st.update(f"[{i}/{len(matches)}] {t.folder_id}: {len(t.documents)} documents")
                downloader.process_tender(t)
    report_path = write_reports(matches, target)

    # ------------------------------------------------------------------ exports
    paths = output_paths(output or f"results_{target.isoformat().replace('-', '_')}", format_.value)
    if "json" in paths:
        write_json(matches, paths["json"])
    if "csv" in paths:
        write_csv(matches, paths["csv"])
    doc_counts = summarize_documents(matches)
    summary = {
        "target_date": target.isoformat(),
        "started_at": started.isoformat(),
        "finished_at": datetime.now(config.TZ).isoformat(),
        "criteria": {
            "max_amount": max_amount,
            "amount_field": amount_field.value,
            "statuses": sorted(criteria.statuses),
        },
        "feeds": {
            name: acc.stats.to_dict(unique=len(acc.tenders), deleted=len(acc.deleted))
            for name, acc in accs.items()
        },
        "unique_tenders_after_dedup": len(merged.tenders),
        "cross_feed_duplicates": merged.cross_feed_duplicates,
        "deleted_entries": len(merged.deleted),
        "filter": vars(fstats),
        "matches": len(matches),
        "matches_needing_review": sum(t.needs_review for t in matches),
        "max_pages_hit": any(acc.stats.max_pages_hit for acc in accs.values()),
        "documents": doc_counts if download_pliegos else None,
        "outputs": {k: str(v) for k, v in paths.items()} | {"report": str(report_path)},
    }
    write_summary(summary, paths["summary"])

    # ------------------------------------------------------------------ final table
    table = Table(title="Run summary")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Unique tenders", str(len(merged.tenders)))
    table.add_row("Deleted entries excluded", str(len(merged.deleted)))
    table.add_row("Matches", f"[bold green]{len(matches)}[/]")
    table.add_row("Matches needing review", str(summary["matches_needing_review"]))
    if download_pliegos:
        table.add_row("Documents ok", str(doc_counts["ok"]))
        table.add_row("Documents not PDF", str(doc_counts["not_pdf"]))
        table.add_row("Documents needing OCR", str(doc_counts["needs_ocr"]))
        table.add_row("Documents failed", str(doc_counts["download_failed"]))
    console.print(table)
    for key, path in summary["outputs"].items():
        console.print(f"  {key}: {path}")

    if summary["max_pages_hit"]:
        console.print("[bold yellow]WARNING:[/] --max-pages was hit; results may be incomplete.")
    if not matches:
        console.print(
            "[bold yellow]WARNING:[/] 0 matches. Check the date (is it inside the live feed's "
            "month? otherwise use --from-zip), the namespaces, or the amount/topic filters. "
            f"Filter breakdown: {vars(fstats)}"
        )


if __name__ == "__main__":
    app()

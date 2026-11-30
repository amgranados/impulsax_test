"""ATOM feed crawling: HTTP pagination, raw cache, local ZIP/folder input, dedup."""

from __future__ import annotations

import io
import logging
import time
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from placsp_scraper import config
from placsp_scraper.config import TZ, normalize_text
from placsp_scraper.parser import FeedPage, Tender, Tombstone, check_namespaces, parse_page

log = logging.getLogger(__name__)

Record = Tender | Tombstone


# =========================================================================== HTTP
def build_session() -> requests.Session:
    """Session with descriptive User-Agent and exponential-backoff retries."""
    retry = Retry(
        total=config.RETRY_TOTAL,
        connect=config.RETRY_TOTAL,
        read=config.RETRY_TOTAL,
        status=config.RETRY_TOTAL,
        backoff_factor=config.RETRY_BACKOFF,
        status_forcelist=config.RETRY_STATUS,
        allowed_methods=frozenset({"GET", "HEAD"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.headers.update({"User-Agent": config.USER_AGENT, "Accept": "*/*"})
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


class Throttle:
    """Enforces a minimum delay between consecutive network requests."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._last = 0.0

    def wait(self) -> None:
        elapsed = time.monotonic() - self._last
        if self._last and elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last = time.monotonic()


# =========================================================================== stats & dedup
@dataclass
class FeedStats:
    name: str
    source: str = "http"
    pages: int = 0
    entries_seen: int = 0
    tombstones_seen: int = 0
    oldest_updated: datetime | None = None
    max_pages_hit: bool = False
    stopped_reason: str | None = None
    namespaces: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def to_dict(self, unique: int, deleted: int) -> dict:
        return {
            "source": self.source,
            "pages_read": self.pages,
            "oldest_updated": self.oldest_updated.isoformat() if self.oldest_updated else None,
            "entries_seen": self.entries_seen,
            "deleted_entries_seen": self.tombstones_seen,
            "unique_ids": unique,
            "deleted_ids": deleted,
            "max_pages_hit": self.max_pages_hit,
            "stopped_reason": self.stopped_reason,
            "errors": self.errors,
        }


def _ts(record: Record) -> datetime | None:
    return record.updated_at if isinstance(record, Tender) else record.when


def _id(record: Record) -> str:
    return record.entry_id if isinstance(record, Tender) else record.ref


class FeedAccumulator:
    """Keeps the most recent occurrence of each ``atom:id`` (entry or tombstone).

    Pages are read newest → oldest, so the first occurrence normally wins. An
    occurrence replaces the stored one only if its timestamp is strictly newer,
    which keeps the result correct for unordered inputs (monthly ZIPs) too.
    """

    def __init__(self, name: str, source: str = "http") -> None:
        self.stats = FeedStats(name=name, source=source)
        self.latest: dict[str, Record] = {}

    def offer(self, record: Record) -> bool:
        key = _id(record)
        current = self.latest.get(key)
        if current is None:
            self.latest[key] = record
            return True
        new_ts, cur_ts = _ts(record), _ts(current)
        if new_ts is not None and (cur_ts is None or new_ts > cur_ts):
            self.latest[key] = record
            return True
        return False

    def add_page(self, page: FeedPage) -> list[Record]:
        """Register a parsed page; return the records that became the latest version."""
        self.stats.pages += 1
        self.stats.entries_seen += len(page.entries)
        self.stats.tombstones_seen += len(page.tombstones)
        accepted: list[Record] = []
        for record in [*page.tombstones, *page.entries]:
            ts = _ts(record)
            if isinstance(record, Tender) and ts is not None:
                if self.stats.oldest_updated is None or ts < self.stats.oldest_updated:
                    self.stats.oldest_updated = ts
            if self.offer(record):
                accepted.append(record)
        return accepted

    @property
    def tenders(self) -> dict[str, Tender]:
        return {k: v for k, v in self.latest.items() if isinstance(v, Tender)}

    @property
    def deleted(self) -> dict[str, Tombstone]:
        return {k: v for k, v in self.latest.items() if isinstance(v, Tombstone)}


def page_is_older_than(page: FeedPage, cutoff: datetime) -> bool:
    """True when every dated item on the page is strictly older than ``cutoff``."""
    stamps = [e.updated_at for e in page.entries] + [t.when for t in page.tombstones]
    if not stamps or any(s is None for s in stamps):
        return False
    return all(s < cutoff for s in stamps)  # type: ignore[operator]


def day_start(target: date) -> datetime:
    return datetime(target.year, target.month, target.day, tzinfo=TZ)


# =========================================================================== crawling
PageCallback = Callable[[FeedAccumulator, list[Record]], None]


def _process(
    acc: FeedAccumulator,
    content: bytes,
    label: str,
    check_ns: bool,
    on_page: PageCallback | None,
) -> FeedPage | None:
    try:
        page = parse_page(content, acc.stats.name)
    except Exception as exc:  # noqa: BLE001 - malformed page must not abort the run
        log.warning("%s: could not parse %s: %s", acc.stats.name, label, exc)
        acc.stats.errors.append(f"{label}: {exc}")
        return None
    if check_ns:
        acc.stats.namespaces = page.namespaces
        log.info("%s: namespaces declared on first page: %s", acc.stats.name, page.namespaces)
        check_namespaces(page.namespaces)  # raises SchemaError
    accepted = acc.add_page(page)
    if on_page:
        on_page(acc, accepted)
    return page


def crawl_http(
    feed_name: str,
    start_url: str,
    target_date: date,
    *,
    session: requests.Session | None = None,
    max_pages: int = config.DEFAULT_MAX_PAGES,
    use_cache: bool = False,
    cache_dir: Path = config.CACHE_DIR,
    throttle: Throttle | None = None,
    on_page: PageCallback | None = None,
) -> FeedAccumulator:
    """Follow ``rel="next"`` links from ``start_url`` until the stop condition holds."""
    acc = FeedAccumulator(feed_name, "cache" if use_cache else "http")
    session = session or build_session()
    throttle = throttle or Throttle(config.PAGE_DELAY)
    feed_cache = cache_dir / feed_name
    feed_cache.mkdir(parents=True, exist_ok=True)
    if not use_cache:
        for stale in feed_cache.glob("page_*.atom"):
            stale.unlink()
    cutoff = day_start(target_date)

    url: str | None = start_url
    page_no = 0
    while url:
        if page_no >= max_pages:
            acc.stats.max_pages_hit = True
            acc.stats.stopped_reason = "max_pages"
            log.warning(
                "%s: --max-pages=%d reached before %s; results may be incomplete",
                feed_name, max_pages, target_date,
            )
            break
        page_no += 1
        path = feed_cache / f"page_{page_no:04d}.atom"
        if use_cache and path.exists():
            content = path.read_bytes()
        else:
            throttle.wait()
            try:
                resp = session.get(url, timeout=config.TIMEOUT)
                resp.raise_for_status()
            except requests.RequestException as exc:
                log.error("%s: failed to download page %d (%s): %s", feed_name, page_no, url, exc)
                acc.stats.errors.append(f"page {page_no}: {exc}")
                acc.stats.stopped_reason = "download_error"
                break
            content = resp.content
            path.write_bytes(content)

        page = _process(acc, content, path.name, page_no == 1, on_page)
        if page is None:
            acc.stats.stopped_reason = "parse_error"
            break
        if not page.entries and not page.tombstones:
            acc.stats.stopped_reason = "empty_page"
            log.warning("%s: page %d has no entries; stopping", feed_name, page_no)
            break
        if page_is_older_than(page, cutoff):
            acc.stats.stopped_reason = "reached_target_date"
            break
        url = page.next_url
    else:
        acc.stats.stopped_reason = acc.stats.stopped_reason or "no_next_link"
    return acc


# ----------------------------------------------------------------------- local files
def infer_feed_name(name: str) -> str:
    for hint, feed in config.FEED_FILENAME_HINTS.items():
        if hint.lower() in name.lower():
            return feed
    return "local"


def _zip_atoms(zip_bytes_or_path, label: str) -> Iterator[tuple[str, bytes]]:
    with zipfile.ZipFile(zip_bytes_or_path) as zf:
        for info in sorted(zf.infolist(), key=lambda i: i.filename):
            if info.is_dir():
                continue
            if info.file_size > config.MAX_ZIP_MEMBER_BYTES:
                log.warning("%s: skipping oversized member %s", label, info.filename)
                continue
            lower = info.filename.lower()
            if lower.endswith(".atom") or lower.endswith(".xml"):
                yield f"{label}!{info.filename}", zf.read(info)
            elif lower.endswith(".zip"):
                yield from _zip_atoms(io.BytesIO(zf.read(info)), f"{label}!{info.filename}")


def iter_local_atoms(path: Path) -> Iterator[tuple[str, bytes]]:
    """Yield ``(label, content)`` for every .atom file in a ZIP or folder (recursive)."""
    if path.is_dir():
        for child in sorted(path.rglob("*")):
            if child.suffix.lower() in (".atom", ".xml"):
                yield str(child), child.read_bytes()
            elif child.suffix.lower() == ".zip":
                yield from _zip_atoms(child, str(child))
    elif path.suffix.lower() == ".zip":
        yield from _zip_atoms(path, str(path))
    elif path.exists():
        yield str(path), path.read_bytes()
    else:
        raise FileNotFoundError(path)


def crawl_local(
    paths: Iterable[Path], on_page: PageCallback | None = None
) -> dict[str, FeedAccumulator]:
    """Read every .atom file; feeds are inferred from file names. No stop condition."""
    accs: dict[str, FeedAccumulator] = {}
    for path in paths:
        for label, content in iter_local_atoms(Path(path)):
            feed = infer_feed_name(label)
            first = feed not in accs
            acc = accs.setdefault(feed, FeedAccumulator(feed, "zip"))
            _process(acc, content, label, first, on_page)
    for acc in accs.values():
        acc.stats.stopped_reason = "all_files_read"
    return accs


# =========================================================================== merge
@dataclass
class MergeResult:
    tenders: list[Tender]
    deleted: list[Tombstone]
    cross_feed_duplicates: int = 0


def merge_feeds(accs: Iterable[FeedAccumulator]) -> MergeResult:
    """Dedup across feeds by ``atom:id`` and then by (folder_id, authority)."""
    combined = FeedAccumulator("all")
    for acc in accs:
        for record in acc.latest.values():
            combined.offer(record)

    deleted = list(combined.deleted.values())
    for tomb in deleted:
        log.info("excluded deleted entry %s (deleted %s)", tomb.ref, tomb.when)

    by_key: dict[tuple[str, str], Tender] = {}
    singles: list[Tender] = []
    duplicates = 0
    for tender in combined.tenders.values():
        if not tender.folder_id:
            singles.append(tender)
            continue
        key = (normalize_text(tender.folder_id), normalize_text(tender.contracting_authority))
        current = by_key.get(key)
        if current is None:
            by_key[key] = tender
            continue
        duplicates += 1
        if _prefer(tender, current):
            by_key[key] = tender
    return MergeResult(
        tenders=[*by_key.values(), *singles], deleted=deleted, cross_feed_duplicates=duplicates
    )


def _prefer(candidate: Tender, current: Tender) -> bool:
    a, b = candidate.updated_at, current.updated_at
    if a and b and a != b:
        return a > b
    if a and not b:
        return True
    return candidate.source_feed == "placsp" and current.source_feed != "placsp"

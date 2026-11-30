from __future__ import annotations

import zipfile

import pytest
from conftest import TARGET, make_feed, simple_entry

from placsp_scraper.config import NAMESPACES
from placsp_scraper.crawler import (
    FeedAccumulator,
    Throttle,
    crawl_http,
    crawl_local,
    infer_feed_name,
    merge_feeds,
)
from placsp_scraper.parser import SchemaError, parse_page


class FakeResponse:
    def __init__(self, content: bytes, status: int = 200) -> None:
        self.content = content
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def get(self, url, timeout=None, **_):
        self.calls.append(url)
        if url not in self.pages:
            return FakeResponse(b"", 404)
        return FakeResponse(self.pages[url])


class ExplodingSession:
    def get(self, *a, **k):  # pragma: no cover - must never be called
        raise AssertionError("network used while --use-cache")


def _pages() -> dict[str, bytes]:
    return {
        "u1": make_feed(
            simple_entry("urn:x", "2026-11-26T10:00:00+01:00", title="Desarrollo de software v2"),
            simple_entry("urn:y", "2026-11-25T10:00:00+01:00", folder_id="F-Y"),
            next_url="u2",
            tombstones=(("urn:z", "2026-11-25T12:00:00+01:00"),),
        ),
        "u2": make_feed(
            simple_entry("urn:x", "2026-11-24T10:00:00+01:00", title="Desarrollo de software v1"),
            simple_entry("urn:z", "2026-11-24T09:00:00+01:00", folder_id="F-Z"),
            # 23rd 23:30 UTC = 24th 00:30 Madrid → page is NOT entirely older
            simple_entry("urn:w", "2026-11-23T23:30:00Z", folder_id="F-W"),
            next_url="u3",
        ),
        "u3": make_feed(
            simple_entry("urn:old", "2026-11-23T22:59:59Z", folder_id="F-OLD"),  # 23:59:59 Madrid
            next_url="u4",
        ),
        "u4": make_feed(simple_entry("urn:older", "2026-11-20T10:00:00+01:00"), next_url=None),
    }


def _crawl(tmp_path, session, **kw):
    return crawl_http(
        "placsp", "u1", TARGET, session=session, cache_dir=tmp_path / "cache",
        throttle=Throttle(0), **kw,
    )


def test_pagination_stops_when_whole_page_older_than_target(tmp_path):
    session = FakeSession(_pages())
    acc = _crawl(tmp_path, session)
    assert session.calls == ["u1", "u2", "u3"]
    assert acc.stats.pages == 3
    assert acc.stats.stopped_reason == "reached_target_date"
    assert not acc.stats.max_pages_hit
    assert acc.stats.oldest_updated.isoformat() == "2026-11-23T23:59:59+01:00"
    assert sorted(p.name for p in (tmp_path / "cache" / "placsp").iterdir()) == [
        "page_0001.atom", "page_0002.atom", "page_0003.atom",
    ]


def test_same_id_twice_keeps_most_recent(tmp_path):
    acc = _crawl(tmp_path, FakeSession(_pages()))
    assert acc.tenders["urn:x"].title == "Desarrollo de software v2"
    assert acc.stats.entries_seen == 6


def test_deleted_entry_excludes_tender(tmp_path):
    acc = _crawl(tmp_path, FakeSession(_pages()))
    assert "urn:z" in acc.deleted
    merged = merge_feeds([acc])
    assert "urn:z" not in {t.entry_id for t in merged.tenders}
    assert [t.ref for t in merged.deleted] == ["urn:z"]


def test_entry_newer_than_tombstone_is_kept():
    acc = FeedAccumulator("f")
    acc.add_page(parse_page(make_feed(simple_entry("urn:z", "2026-11-26T10:00:00+01:00"))))
    acc.add_page(parse_page(make_feed(tombstones=(("urn:z", "2026-11-25T10:00:00+01:00"),))))
    assert "urn:z" in acc.tenders


def test_max_pages_sets_flag(tmp_path):
    acc = _crawl(tmp_path, FakeSession(_pages()), max_pages=1)
    assert acc.stats.pages == 1
    assert acc.stats.max_pages_hit
    assert acc.stats.stopped_reason == "max_pages"


def test_use_cache_does_not_hit_network(tmp_path):
    first = _crawl(tmp_path, FakeSession(_pages()))
    second = _crawl(tmp_path, ExplodingSession(), use_cache=True)
    assert set(second.tenders) == set(first.tenders)
    assert second.stats.source == "cache"


def test_http_error_stops_feed_without_raising(tmp_path):
    pages = _pages()
    del pages["u2"]
    acc = _crawl(tmp_path, FakeSession(pages))
    assert acc.stats.stopped_reason == "download_error"
    assert acc.stats.pages == 1 and acc.stats.errors


def test_malformed_page_stops_feed_without_raising(tmp_path):
    pages = _pages()
    pages["u2"] = b"<feed><entry>broken"
    acc = _crawl(tmp_path, FakeSession(pages))
    assert acc.stats.stopped_reason == "parse_error"
    assert "urn:x" in acc.tenders


def test_schema_change_fails_loudly(tmp_path):
    ns = {k: v for k, v in NAMESPACES.items() if k != "cac-place-ext"}
    session = FakeSession({"u1": make_feed(namespaces=ns)})
    with pytest.raises(SchemaError):
        _crawl(tmp_path, session)


def test_cross_feed_dedup_by_folder_and_authority():
    a, b = FeedAccumulator("placsp"), FeedAccumulator("aggregated")
    a.add_page(parse_page(make_feed(simple_entry("urn:p1", "2026-11-24T10:00:00+01:00", folder_id="EXP/1", authority="Ayto. Cádiz")), "placsp"))
    b.add_page(parse_page(make_feed(simple_entry("urn:a1", "2026-11-25T10:00:00+01:00", folder_id="exp/1", authority="AYTO. CADIZ")), "aggregated"))
    b.add_page(parse_page(make_feed(simple_entry("urn:a2", "2026-11-25T10:00:00+01:00", folder_id="EXP/2")), "aggregated"))
    merged = merge_feeds([a, b])
    assert merged.cross_feed_duplicates == 1
    assert sorted(t.entry_id for t in merged.tenders) == ["urn:a1", "urn:a2"]  # newest wins


def test_local_zip_unordered_and_feed_inferred(tmp_path):
    zpath = tmp_path / "PlataformasAgregadasSinMenores_202611.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        # older file first in the archive: dedup must still keep the newest version
        zf.writestr("a_old.atom", make_feed(simple_entry("urn:x", "2026-11-24T10:00:00+01:00", title="old")))
        zf.writestr("b_new.atom", make_feed(simple_entry("urn:x", "2026-11-26T10:00:00+01:00", title="new")))
        zf.writestr("readme.txt", "ignored")
    accs = crawl_local([zpath])
    assert list(accs) == ["aggregated"]
    assert accs["aggregated"].tenders["urn:x"].title == "new"
    assert accs["aggregated"].stats.pages == 2


def test_local_folder(tmp_path):
    folder = tmp_path / "atoms"
    folder.mkdir()
    (folder / "licitacionesPerfilesContratanteCompleto3.atom").write_bytes(
        make_feed(simple_entry("urn:x", "2026-11-24T10:00:00+01:00"))
    )
    accs = crawl_local([folder])
    assert list(accs) == ["placsp"]


def test_infer_feed_name():
    assert infer_feed_name("x/PlataformasAgregadasSinMenores_202610.zip!f.atom") == "aggregated"
    assert infer_feed_name("licitacionesPerfilesContratanteCompleto3_20261128.atom") == "placsp"
    assert infer_feed_name("other.atom") == "local"

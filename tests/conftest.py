"""Shared test helpers.

Fixtures in ``tests/fixtures/*.xml`` are bare ``<entry>`` fragments (Atom default
namespace + CODICE prefixes). ``make_feed`` wraps them in a ``<feed>`` that declares
the namespaces, exactly as the real PLACSP pages do.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from placsp_scraper.config import NAMESPACES
from placsp_scraper.parser import Tender, parse_page

FIXTURES = Path(__file__).parent / "fixtures"
TARGET = date(2026, 11, 24)


def feed_open(namespaces: dict[str, str] | None = None) -> str:
    ns = dict(NAMESPACES if namespaces is None else namespaces)
    atom = ns.pop("atom", None)
    decls = [f'xmlns="{atom}"'] if atom else []
    decls += [f'xmlns:{p}="{u}"' for p, u in ns.items()]
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<feed {" ".join(decls)}>'


def make_feed(
    *entries: str,
    next_url: str | None = None,
    tombstones: tuple[tuple[str, str], ...] = (),
    namespaces: dict[str, str] | None = None,
) -> bytes:
    parts = [feed_open(namespaces), "<id>urn:test</id><title>test</title>"]
    parts.append("<updated>2026-11-30T00:00:00+01:00</updated>")
    if next_url:
        parts.append(f'<link rel="next" href="{next_url}"/>')
    parts += [f'<at:deleted-entry ref="{ref}" when="{when}"/>' for ref, when in tombstones]
    parts += entries
    parts.append("</feed>")
    return "\n".join(parts).encode("utf-8")


def load_fixture(name: str) -> str:
    return (FIXTURES / f"{name}.xml").read_text(encoding="utf-8")


def parse_fixture(name: str, source_feed: str = "placsp") -> Tender:
    page = parse_page(make_feed(load_fixture(name)), source_feed)
    assert len(page.entries) == 1
    return page.entries[0]


def simple_entry(
    entry_id: str,
    updated: str,
    *,
    title: str = "Servicio de desarrollo de software",
    folder_id: str = "F-1",
    authority: str = "Organismo de Prueba",
    cn_date: str | None = "2026-11-24",
    budget: float = 10000,
    cpv: str = "72000000",
) -> str:
    notice = (
        f"""<cac-place-ext:ValidNoticeInfo>
          <cbc-place-ext:NoticeTypeCode>DOC_CN</cbc-place-ext:NoticeTypeCode>
          <cac-place-ext:AdditionalPublicationStatus>
            <cac-place-ext:AdditionalPublicationDocumentReference>
              <cbc:IssueDate>{cn_date}</cbc:IssueDate>
            </cac-place-ext:AdditionalPublicationDocumentReference>
          </cac-place-ext:AdditionalPublicationStatus>
        </cac-place-ext:ValidNoticeInfo>"""
        if cn_date
        else ""
    )
    return f"""<entry>
      <id>{entry_id}</id>
      <link href="{entry_id}/detail"/>
      <title>{title}</title>
      <updated>{updated}</updated>
      <cac-place-ext:ContractFolderStatus>
        <cbc:ContractFolderID>{folder_id}</cbc:ContractFolderID>
        <cbc-place-ext:ContractFolderStatusCode>PUB</cbc-place-ext:ContractFolderStatusCode>
        <cac-place-ext:LocatedContractingParty><cac:Party><cac:PartyName>
          <cbc:Name>{authority}</cbc:Name>
        </cac:PartyName></cac:Party></cac-place-ext:LocatedContractingParty>
        <cac:ProcurementProject>
          <cac:BudgetAmount><cbc:TaxExclusiveAmount>{budget}</cbc:TaxExclusiveAmount></cac:BudgetAmount>
          <cac:RequiredCommodityClassification>
            <cbc:ItemClassificationCode>{cpv}</cbc:ItemClassificationCode>
          </cac:RequiredCommodityClassification>
        </cac:ProcurementProject>
        {notice}
      </cac-place-ext:ContractFolderStatus>
    </entry>"""


@pytest.fixture
def target() -> date:
    return TARGET

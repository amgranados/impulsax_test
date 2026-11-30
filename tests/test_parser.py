from __future__ import annotations

import logging
from datetime import date, datetime

import pytest
from conftest import make_feed, parse_fixture, simple_entry

from placsp_scraper.config import NAMESPACES, TZ
from placsp_scraper.parser import (
    SchemaError,
    check_namespaces,
    combine_deadline,
    parse_date,
    parse_page,
)


def test_full_entry_fields():
    t = parse_fixture("cn_on_target")
    assert t.entry_id.endswith("/1000001")
    assert t.source_feed == "placsp"
    assert t.folder_id == "EXP-2026/001"
    assert t.detail_url.startswith("https://contrataciondelestado.es/wps/poc")
    assert t.title == "Servicio de desarrollo web del portal municipal"
    assert t.project_name == "Desarrollo y mantenimiento del portal web municipal"
    assert "Ayuntamiento de Ejemplo" in t.summary
    assert t.contracting_authority == "Ayuntamiento de Ejemplo"
    assert t.status == "PUB"
    assert t.contract_type == "2" and t.contract_subtype == "7"
    assert t.procedure == "1"
    assert (t.budget_excl_vat, t.budget_incl_vat, t.estimated_value) == (45000, 54450, 90000)
    assert t.duration.value == 12 and t.duration.unit == "MON"
    assert str(t.duration) == "12 MON"
    assert "Prórroga de 12 meses" in t.extensions
    assert "Máximo una prórroga anual" in t.extensions
    assert t.cpvs == ["72413000"]
    assert t.execution_location == "Madrid"


def test_notices_and_contract_notice_date():
    t = parse_fixture("cn_on_target")
    assert len(t.notices) == 1
    notice = t.notices[0]
    assert notice.notice_type == "DOC_CN"
    assert notice.media == ["Perfil del contratante"]
    assert notice.issue_dates == [date(2026, 11, 24)]
    assert t.contract_notice_date == date(2026, 11, 24)


def test_contract_notice_date_is_earliest_doc_cn_only():
    t = parse_fixture("cn_other_date_rect_on_target")
    assert [n.notice_type for n in t.notices] == ["DOC_CN", "DOC_CN_RECT", "DOC_CD"]
    assert t.contract_notice_date == date(2026, 11, 10)


def test_award_criteria():
    t = parse_fixture("cn_on_target")
    assert [(c.type_code, c.description, c.weight) for c in t.award_criteria] == [
        ("OBJ", "Oferta económica", 60.0),
        ("SUBJ", "Memoria técnica", 40.0),
    ]
    assert t.award_criteria[0].note.startswith("Fórmula proporcional inversa")
    assert t.award_criteria[0].subtype_code == "1"


def test_deadline_combined_in_madrid():
    t = parse_fixture("cn_on_target")
    assert t.submission_deadline == datetime(2026, 12, 10, 14, 0, tzinfo=TZ)
    assert t.submission_deadline.utcoffset().total_seconds() == 3600
    assert (t.submission_deadline_date_raw, t.submission_deadline_time_raw) == ("2026-12-10", "14:00:00")


def test_documents_with_ids_and_kinds():
    t = parse_fixture("cn_on_target")
    assert t.admin_specs_urls == [
        "https://contrataciondelestado.es/FileSystem/servlet/GetDocumentByIdServlet?DocumentIdParam=PCAP1"
    ]
    assert t.technical_specs_urls[0].endswith("PPT1")
    assert [u[-4:] for u in t.additional_docs_urls] == ["ANX1", "MEM1"]
    by_kind = {(d.kind, d.doc_id) for d in t.documents}
    assert ("admin", "PCAP.pdf") in by_kind
    assert ("technical", "PPT.pdf") in by_kind
    assert ("additional", "ANEXO I.docx") in by_kind
    general = next(d for d in t.documents if d.url.endswith("MEM1"))
    assert general.file_name == "Memoria.pdf" and general.doc_type_code == "ZZZ"


def test_multi_lot_collects_cpvs_and_lot_budgets():
    t = parse_fixture("multi_lot")
    assert t.cpvs == ["72000000", "72212000", "48000000"]  # main first, deduplicated
    assert [(lot.lot_id, lot.budget_excl_vat, lot.budget_incl_vat) for lot in t.lots] == [
        ("1", 40000, 48400),
        ("2", 20000, 24200),
    ]
    assert t.lots[1].cpvs == ["48000000", "72000000"]
    # folder-level amount is not polluted by lot amounts
    assert t.budget_excl_vat == 60000
    assert t.duration.start_date == date(2027, 1, 1) and t.duration.end_date == date(2027, 12, 31)


def test_missing_estimated_value_is_none():
    t = parse_fixture("no_estimated")
    assert t.estimated_value is None
    assert t.budget_excl_vat == 30000


def test_utc_updated_converted_to_madrid():
    t = parse_fixture("no_notice_info")  # <updated>2026-11-23T23:30:00Z</updated>
    assert t.updated_at.tzinfo is not None
    assert t.updated_at.date() == date(2026, 11, 24)
    assert (t.updated_at.hour, t.updated_at.minute) == (0, 30)
    assert t.notices == []


def test_malformed_fields_warn_and_continue(caplog):
    caplog.set_level(logging.WARNING)
    t = parse_fixture("malformed")
    assert t.budget_excl_vat is None
    assert t.estimated_value == 40000
    assert t.duration is None
    assert t.submission_deadline is None
    assert t.submission_deadline_date_raw == "10/12/2026"  # raw string kept
    assert t.contract_notice_date == date(2026, 11, 24)  # xsd date with tz suffix
    warned = " ".join(r.getMessage() for r in caplog.records)
    assert "1000010" in warned and "budget_excl_vat" in warned and "submission_deadline" in warned


def test_entry_without_id_is_skipped():
    page = parse_page(make_feed("<entry><title>x</title></entry>", simple_entry("urn:a", "2026-11-24T10:00:00+01:00")))
    assert [e.entry_id for e in page.entries] == ["urn:a"]


def test_page_next_link_and_tombstones():
    page = parse_page(
        make_feed(
            simple_entry("urn:a", "2026-11-24T10:00:00+01:00"),
            next_url="https://example.org/next.atom",
            tombstones=(("urn:b", "2026-11-25T08:00:00+01:00"),),
        )
    )
    assert page.next_url == "https://example.org/next.atom"
    assert [(t.ref, t.when.isoformat()) for t in page.tombstones] == [
        ("urn:b", "2026-11-25T08:00:00+01:00")
    ]


def test_namespace_check_passes_on_full_declaration():
    page = parse_page(make_feed(simple_entry("urn:a", "2026-11-24T10:00:00+01:00")))
    check_namespaces(page.namespaces)


def test_namespace_check_fails_loudly_when_codice_missing():
    ns = {k: v for k, v in NAMESPACES.items() if k != "cbc-place-ext"}
    page = parse_page(make_feed(namespaces=ns))
    with pytest.raises(SchemaError, match="cbc-place-ext"):
        check_namespaces(page.namespaces)


@pytest.mark.parametrize(
    ("raw_date", "raw_time", "expected"),
    [
        ("2026-12-10", "23:59:00", datetime(2026, 12, 10, 23, 59, tzinfo=TZ)),
        ("2026-12-10", "13:00:00Z", datetime(2026, 12, 10, 14, 0, tzinfo=TZ)),
        ("2026-12-10+01:00", "10:00:00.000+01:00", datetime(2026, 12, 10, 10, 0, tzinfo=TZ)),
        ("2026-12-10", None, datetime(2026, 12, 10, 23, 59, 59, tzinfo=TZ)),
    ],
)
def test_combine_deadline(raw_date, raw_time, expected):
    assert combine_deadline(raw_date, raw_time) == expected


def test_parse_date_rejects_garbage():
    with pytest.raises(ValueError):
        parse_date("24/11/2026")

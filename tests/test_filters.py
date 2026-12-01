from __future__ import annotations

from datetime import date

import pytest
from conftest import TARGET, parse_fixture

from placsp_scraper.filters import (
    AmountField,
    FilterCriteria,
    FilterStats,
    evaluate,
    keyword_matches,
    pick_amount,
)
from placsp_scraper.parser import Notice


def crit(**kw) -> FilterCriteria:
    return FilterCriteria(target_date=TARGET, **kw)


# ----------------------------------------------------------------------- date rule
def test_doc_cn_on_target_matches():
    t = parse_fixture("cn_on_target")
    assert evaluate(t, crit())
    assert t.match_reasons[0] == "cpv:72413000"
    assert "keyword:desarrollo web" in t.match_reasons
    assert not t.needs_review


def test_doc_cn_other_date_with_rectification_on_target_does_not_match():
    t = parse_fixture("cn_other_date_rect_on_target")
    stats = FilterStats()
    assert not evaluate(t, crit(), stats)
    assert stats.failed_date == 1


def test_republication_of_doc_cn_on_target_does_not_match():
    """User decision: only the earliest DOC_CN issue date counts."""
    t = parse_fixture("cn_on_target")
    t.notices.append(Notice(notice_type="DOC_CN", media=["DOUE"], issue_dates=[date(2026, 11, 20)]))
    t.contract_notice_date = date(2026, 11, 20)
    assert not evaluate(t, crit())


def test_no_notice_info_updated_on_target_needs_review():
    t = parse_fixture("no_notice_info")  # updated 2026-11-23T23:30Z = 24th 00:30 Madrid
    assert evaluate(t, crit())
    assert t.needs_review
    assert t.review_reasons == ["no notice info"]


def test_no_notice_info_updated_other_day_excluded():
    t = parse_fixture("no_notice_info")
    assert not evaluate(t, FilterCriteria(target_date=date(2026, 11, 23)))


def test_notices_without_doc_cn_never_match_even_if_updated_on_target():
    t = parse_fixture("cn_on_target")
    t.notices = [Notice(notice_type="DOC_CAN_ADJ", issue_dates=[TARGET])]
    t.contract_notice_date = None
    assert not evaluate(t, crit())


# ----------------------------------------------------------------------- amount rule
def test_amount_budget_fallback_to_estimated():
    t = parse_fixture("malformed")  # TaxExclusiveAmount unparsable, Estimated = 40000
    assert pick_amount(t, AmountField.budget) == (40000, "estimated_value")


def test_amount_estimated_fallback_to_budget():
    t = parse_fixture("no_estimated")
    assert pick_amount(t, AmountField.estimated) == (30000, "budget_excl_vat")
    assert evaluate(t, crit(amount_field=AmountField.estimated))
    assert t.amount_source == "budget_excl_vat"


def test_amount_field_choice_changes_result():
    t = parse_fixture("cn_on_target")  # budget 45000, estimated 90000
    assert evaluate(t, crit(amount_field=AmountField.budget))
    assert not evaluate(t, crit(amount_field=AmountField.estimated))


@pytest.mark.parametrize(("amount", "ok"), [(0, False), (69999.99, True), (70000, False), (-5, False)])
def test_amount_bounds(amount, ok):
    t = parse_fixture("cn_on_target")
    t.budget_excl_vat = amount
    assert evaluate(t, crit()) is ok


def test_no_amount_excluded_and_counted():
    t = parse_fixture("cn_on_target")
    t.budget_excl_vat = t.estimated_value = None
    stats = FilterStats()
    assert not evaluate(t, crit(), stats)
    assert stats.excluded_no_amount == 1


def test_multi_lot_uses_folder_amount():
    t = parse_fixture("multi_lot")  # folder 60000, lots 40000 + 20000
    assert evaluate(t, crit(max_amount=65000))
    assert t.amount_used == 60000
    assert not evaluate(t, crit(max_amount=50000))


# ----------------------------------------------------------------------- status rule
def test_status_not_filtered_by_default():
    assert evaluate(parse_fixture("cpv48_only"), crit())  # status EV


def test_status_filter_restricts():
    assert not evaluate(parse_fixture("cpv48_only"), crit(statuses={"PUB"}))
    assert evaluate(parse_fixture("cn_on_target"), crit(statuses={"PUB"}))


# ----------------------------------------------------------------------- topic rule
@pytest.mark.parametrize("fixture", ["fitosanitarios", "portal_recinto"])
def test_keyword_false_positives_rejected(fixture):
    t = parse_fixture(fixture)
    assert keyword_matches(t.title, t.project_name, t.summary) == []
    assert not evaluate(t, crit())


def test_mobile_app_with_ia_keyword_match():
    t = parse_fixture("keyword_ia_app")
    assert evaluate(t, crit())
    assert "keyword:aplicacion movil" in t.match_reasons
    assert "keyword:ia" in t.match_reasons
    assert t.needs_review  # keyword-only (CPV 79...)
    assert any("keyword-only" in r for r in t.review_reasons)


def test_only_cpv_48_needs_review():
    t = parse_fixture("cpv48_only")
    assert evaluate(t, crit())
    assert t.match_reasons == ["cpv:48310000"]
    assert t.needs_review and "only CPV 48" in t.review_reason


def test_cpv_48_plus_72_no_review():
    t = parse_fixture("multi_lot")
    assert evaluate(t, crit())
    assert not t.needs_review


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Servicio de desarrollo de una aplicación móvil con IA", ["aplicacion movil", "ia"]),
        ("Mantenimiento de la SEDE ELECTRÓNICA", ["sede electronica"]),
        ("Suministro de mobiliario urbano", []),
        ("Aplicaciones informáticas de gestión", ["aplicaciones informaticas"]),
        ("Diseño de página web", ["pagina web"]),
        ("Contrato de iluminación media", []),  # 'ia' only as a whole word
        ("Migración a la nube y servicios cloud", ["nube", "cloud"]),
        ("Desenvolupament d'una aplicació web i llicències de programari", ["aplicacio web", "programari"]),
        ("Servei basat en intel·ligència artificial i un xatbot", ["intel·ligencia artificial", "xatbot"]),
        ("Mantemento da páxina web con intelixencia artificial", ["paxina web", "intelixencia artificial"]),
        ("Aplicació de productes fitosanitaris", []),
    ],
)
def test_keyword_matches(text, expected):
    assert keyword_matches(text) == expected

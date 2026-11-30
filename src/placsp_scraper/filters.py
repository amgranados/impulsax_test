"""Filtering rules: contract-notice date, amount, status and topic."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum

from placsp_scraper.config import (
    CPV_PREFIXES,
    CPV_REVIEW_ONLY_PREFIXES,
    DEFAULT_MAX_AMOUNT,
    KEYWORD_PATTERN,
    TZ,
    normalize_text,
)
from placsp_scraper.parser import Tender


class AmountField(str, Enum):
    budget = "budget"
    estimated = "estimated"


@dataclass
class FilterCriteria:
    target_date: date
    max_amount: float = DEFAULT_MAX_AMOUNT
    amount_field: AmountField = AmountField.budget
    statuses: set[str] = field(default_factory=set)


@dataclass
class FilterStats:
    evaluated: int = 0
    failed_date: int = 0
    excluded_no_amount: int = 0
    failed_amount: int = 0
    failed_status: int = 0
    failed_topic: int = 0
    matched: int = 0


# --------------------------------------------------------------------------- rules
def date_rule(tender: Tender, target: date) -> tuple[bool, str | None]:
    """Return (passes, review_reason).

    A tender matches when its contract notice (earliest DOC_CN issue date) was
    published on ``target``. Rectifications, PINs, awards, ... never count.
    """
    if tender.notices:
        return tender.contract_notice_date == target, None
    if tender.updated_at is not None and tender.updated_at.astimezone(TZ).date() == target:
        return True, "no notice info"
    return False, None


def pick_amount(tender: Tender, amount_field: AmountField) -> tuple[float | None, str | None]:
    order = (
        [("budget_excl_vat", tender.budget_excl_vat), ("estimated_value", tender.estimated_value)]
        if amount_field == AmountField.budget
        else [("estimated_value", tender.estimated_value), ("budget_excl_vat", tender.budget_excl_vat)]
    )
    for name, value in order:
        if value is not None:
            return value, name
    return None, None


def keyword_matches(*texts: str | None) -> list[str]:
    haystack = normalize_text(" . ".join(t for t in texts if t))
    found: list[str] = []
    for match in KEYWORD_PATTERN.finditer(haystack):
        term = match.group(1)
        if term not in found:
            found.append(term)
    return found


def topic_rule(tender: Tender) -> tuple[list[str], list[str]]:
    """Return (match_reasons, review_reasons). Empty reasons → no topic match."""
    reasons: list[str] = []
    cpv_prefixes_hit: set[str] = set()
    for cpv in tender.cpvs:
        for prefix in CPV_PREFIXES:
            if cpv.startswith(prefix):
                reasons.append(f"cpv:{cpv}")
                cpv_prefixes_hit.add(prefix)
                break
    keywords = keyword_matches(tender.title, tender.project_name, tender.summary)
    reasons += [f"keyword:{k}" for k in keywords]

    review: list[str] = []
    if cpv_prefixes_hit and cpv_prefixes_hit <= set(CPV_REVIEW_ONLY_PREFIXES) and not keywords:
        review.append("only CPV 48 (likely licence purchase)")
    if keywords and not cpv_prefixes_hit:
        review.append("keyword-only match (no 72/48 CPV)")
    return reasons, review


# --------------------------------------------------------------------------- evaluate
def evaluate(tender: Tender, criteria: FilterCriteria, stats: FilterStats | None = None) -> bool:
    """Apply all rules; annotate the tender in place and return whether it matches."""
    stats = stats or FilterStats()
    stats.evaluated += 1
    tender.match_reasons, tender.review_reasons, tender.needs_review = [], [], False

    ok, date_review = date_rule(tender, criteria.target_date)
    if not ok:
        stats.failed_date += 1
        return False

    amount, source = pick_amount(tender, criteria.amount_field)
    tender.amount_used, tender.amount_source = amount, source
    if amount is None:
        stats.excluded_no_amount += 1
        return False
    if not (0 < amount < criteria.max_amount):
        stats.failed_amount += 1
        return False

    if criteria.statuses and (tender.status or "").upper() not in criteria.statuses:
        stats.failed_status += 1
        return False

    reasons, topic_review = topic_rule(tender)
    if not reasons:
        stats.failed_topic += 1
        return False

    tender.match_reasons = reasons
    tender.review_reasons = ([date_review] if date_review else []) + topic_review
    tender.needs_review = bool(tender.review_reasons)
    stats.matched += 1
    return True

"""CODICE / UBL ATOM parser.

Every field extractor is defensive: a malformed value logs a warning tagged with the
entry's ``<atom:id>`` and yields ``None`` (or an empty list) instead of aborting.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, datetime, time, timezone
from typing import Any, Literal, TypeVar

from lxml import etree
from pydantic import BaseModel, Field, computed_field

from placsp_scraper.config import NAMESPACES as NS
from placsp_scraper.config import REQUIRED_NAMESPACES, TZ

log = logging.getLogger(__name__)

T = TypeVar("T")

_XML_PARSER = etree.XMLParser(
    resolve_entities=False, no_network=True, huge_tree=True, remove_blank_text=True
)


class SchemaError(RuntimeError):
    """Raised when the feed no longer declares the expected CODICE namespaces."""


# =========================================================================== models
class Notice(BaseModel):
    notice_type: str | None = None
    media: list[str] = Field(default_factory=list)
    issue_dates: list[date] = Field(default_factory=list)


class Lot(BaseModel):
    lot_id: str | None = None
    name: str | None = None
    budget_excl_vat: float | None = None
    budget_incl_vat: float | None = None
    cpvs: list[str] = Field(default_factory=list)


class AwardCriterion(BaseModel):
    type_code: str | None = None  # OBJ (formula) / SUBJ (value judgement)
    subtype_code: str | None = None
    description: str | None = None
    weight: float | None = None
    note: str | None = None  # often points to the PCAP clause or holds the formula


class Duration(BaseModel):
    value: float | None = None
    unit: str | None = None
    start_date: date | None = None
    end_date: date | None = None

    def __str__(self) -> str:
        parts: list[str] = []
        if self.value is not None:
            value = int(self.value) if float(self.value).is_integer() else self.value
            parts.append(f"{value} {self.unit or ''}".strip())
        if self.start_date or self.end_date:
            parts.append(f"{self.start_date or '?'} -> {self.end_date or '?'}")
        return " | ".join(parts)


DocKind = Literal["technical", "admin", "additional"]
DocStatus = Literal["pending", "ok", "not_pdf", "needs_ocr", "download_failed"]


class DocRef(BaseModel):
    kind: DocKind
    doc_id: str | None = None
    file_name: str | None = None
    doc_type_code: str | None = None
    url: str
    local_path: str | None = None
    text_path: str | None = None
    content_type: str | None = None
    doc_status: DocStatus = "pending"
    note: str | None = None


class Tombstone(BaseModel):
    ref: str
    when: datetime | None = None
    source_feed: str | None = None


class Tender(BaseModel):
    # identification
    entry_id: str
    source_feed: str | None = None
    folder_id: str | None = None
    detail_url: str | None = None
    title: str | None = None
    project_name: str | None = None
    summary: str | None = None
    contracting_authority: str | None = None
    status: str | None = None
    updated_at: datetime | None = None
    # notices
    notices: list[Notice] = Field(default_factory=list)
    contract_notice_date: date | None = None
    # contract & money
    contract_type: str | None = None
    contract_subtype: str | None = None
    procedure: str | None = None
    budget_excl_vat: float | None = None
    budget_incl_vat: float | None = None
    estimated_value: float | None = None
    duration: Duration | None = None
    extensions: str | None = None
    cpvs: list[str] = Field(default_factory=list)
    lots: list[Lot] = Field(default_factory=list)
    execution_location: str | None = None
    # award criteria
    award_criteria: list[AwardCriterion] = Field(default_factory=list)
    # deadline
    submission_deadline: datetime | None = None
    submission_deadline_date_raw: str | None = None
    submission_deadline_time_raw: str | None = None
    # documents
    technical_specs_urls: list[str] = Field(default_factory=list)
    admin_specs_urls: list[str] = Field(default_factory=list)
    additional_docs_urls: list[str] = Field(default_factory=list)
    documents: list[DocRef] = Field(default_factory=list)
    doc_dir: str | None = None
    # filter results
    match_reasons: list[str] = Field(default_factory=list)
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    amount_used: float | None = None
    amount_source: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def review_reason(self) -> str:
        return "; ".join(self.review_reasons)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def doc_status(self) -> str:
        counts: dict[str, int] = {}
        for doc in self.documents:
            counts[doc.doc_status] = counts.get(doc.doc_status, 0) + 1
        return "|".join(f"{k}:{v}" for k, v in sorted(counts.items()))


class FeedPage(BaseModel):
    entries: list[Tender] = Field(default_factory=list)
    tombstones: list[Tombstone] = Field(default_factory=list)
    next_url: str | None = None
    namespaces: dict[str, str] = Field(default_factory=dict)


# =========================================================================== primitives
def _clean(text: str | None) -> str | None:
    if text is None:
        return None
    text = " ".join(text.split())
    return text or None


def _text(el: etree._Element | None, path: str) -> str | None:
    if el is None:
        return None
    return _clean(el.findtext(path, namespaces=NS))


def _all_text(el: etree._Element | None, path: str) -> list[str]:
    if el is None:
        return []
    out: list[str] = []
    for node in el.findall(path, namespaces=NS):
        value = _clean(node.text)
        if value and value not in out:
            out.append(value)
    return out


def _to_float(value: str | None) -> float | None:
    if value is None:
        return None
    return float(value.strip())


_DATE_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})")
_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?\s*$")


def parse_date(value: str | None) -> date | None:
    """Parse ``YYYY-MM-DD`` with an optional xsd timezone suffix (``2026-11-24+01:00``)."""
    if not value:
        return None
    match = _DATE_RE.match(value)
    if not match:
        raise ValueError(f"invalid date {value!r}")
    return date.fromisoformat(match.group(1))


def parse_datetime(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp into an aware Europe/Madrid datetime."""
    if not value:
        return None
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        log.warning("naive timestamp %r assumed to be UTC", value)
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ)


def combine_deadline(date_raw: str | None, time_raw: str | None) -> datetime | None:
    """Combine CODICE ``EndDate`` + ``EndTime`` into an aware Europe/Madrid datetime."""
    day = parse_date(date_raw)
    if day is None:
        return None
    if not time_raw:
        return datetime.combine(day, time(23, 59, 59), tzinfo=TZ)
    match = _TIME_RE.match(time_raw)
    if not match:
        raise ValueError(f"invalid time {time_raw!r}")
    hh, mm, ss, offset = match.groups()
    naive = datetime.combine(day, time(int(hh), int(mm), int(ss or 0)))
    if offset:
        offset = "+00:00" if offset == "Z" else offset
        if ":" not in offset:
            offset = f"{offset[:3]}:{offset[3:]}"
        return datetime.fromisoformat(naive.isoformat() + offset).astimezone(TZ)
    return naive.replace(tzinfo=TZ)


# =========================================================================== page
def declared_namespaces(root: etree._Element) -> dict[str, str]:
    """Namespaces declared on the feed root plus those in scope on the first entry."""
    found: dict[str, str] = {}
    for prefix, uri in root.nsmap.items():
        found[prefix or "(default)"] = uri
    first = root.find("atom:entry/cac-place-ext:ContractFolderStatus", namespaces=NS)
    if first is None:
        first = root.find("atom:entry", namespaces=NS)
    for node in ([first] if first is not None else []) + root.findall(
        "at:deleted-entry", namespaces=NS
    )[:1]:
        for prefix, uri in node.nsmap.items():
            found.setdefault(prefix or "(default)", uri)
    return found


def check_namespaces(found: dict[str, str]) -> None:
    """Fail loudly if the CODICE namespaces we rely on are not declared."""
    uris = set(found.values())
    missing = [p for p in REQUIRED_NAMESPACES if NS[p] not in uris]
    if missing:
        raise SchemaError(
            "Feed does not declare expected namespaces "
            + ", ".join(f"{p}={NS[p]}" for p in missing)
            + f". Declared: {found}"
        )
    if NS["at"] not in uris:
        log.info("Tombstone namespace (at) not declared on this page; no deletions on it.")


def parse_page(content: bytes, source_feed: str | None = None) -> FeedPage:
    root = etree.fromstring(content, parser=_XML_PARSER)
    page = FeedPage(namespaces=declared_namespaces(root))

    for link in root.findall("atom:link", namespaces=NS):
        if link.get("rel") == "next" and link.get("href"):
            page.next_url = link.get("href").strip()
            break

    for entry in root.findall("atom:entry", namespaces=NS):
        tender = parse_entry(entry, source_feed)
        if tender is not None:
            page.entries.append(tender)

    for node in root.findall("at:deleted-entry", namespaces=NS):
        ref = (node.get("ref") or "").strip()
        if not ref:
            continue
        try:
            when = parse_datetime(node.get("when"))
        except ValueError as exc:
            log.warning("deleted-entry %s: bad 'when' attribute: %s", ref, exc)
            when = None
        page.tombstones.append(Tombstone(ref=ref, when=when, source_feed=source_feed))
    return page


# =========================================================================== entry
class _EntryParser:
    def __init__(self, entry_id: str) -> None:
        self.entry_id = entry_id

    def safe(self, field: str, fn: Callable[[], T], default: Any = None) -> T | Any:
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 - resilience is a requirement
            log.warning("entry %s: could not parse %s: %s", self.entry_id, field, exc)
            return default
        return default if result is None and default is not None else result


def _lot(node: etree._Element) -> Lot:
    project = node.find("cac:ProcurementProject", namespaces=NS)
    return Lot(
        lot_id=_text(node, "cbc:ID"),
        name=_text(project, "cbc:Name"),
        budget_excl_vat=_to_float(_text(project, "cac:BudgetAmount/cbc:TaxExclusiveAmount")),
        budget_incl_vat=_to_float(_text(project, "cac:BudgetAmount/cbc:TotalAmount")),
        cpvs=_all_text(
            project, "cac:RequiredCommodityClassification/cbc:ItemClassificationCode"
        ),
    )


def _notice(node: etree._Element) -> Notice:
    statuses = node.findall("cac-place-ext:AdditionalPublicationStatus", namespaces=NS)
    media: list[str] = []
    dates: list[date] = []
    for status in statuses:
        name = _text(status, "cbc-place-ext:PublicationMediaName")
        if name and name not in media:
            media.append(name)
        for raw in _all_text(
            status, "cac-place-ext:AdditionalPublicationDocumentReference/cbc:IssueDate"
        ):
            parsed = parse_date(raw)
            if parsed and parsed not in dates:
                dates.append(parsed)
    return Notice(
        notice_type=_text(node, "cbc-place-ext:NoticeTypeCode"),
        media=media,
        issue_dates=sorted(dates),
    )


def _duration(project: etree._Element | None) -> Duration | None:
    period = project.find("cac:PlannedPeriod", namespaces=NS) if project is not None else None
    if period is None:
        return None
    measure = period.find("cbc:DurationMeasure", namespaces=NS)
    duration = Duration(
        value=_to_float(_clean(measure.text)) if measure is not None else None,
        unit=measure.get("unitCode") if measure is not None else None,
        start_date=parse_date(_text(period, "cbc:StartDate")),
        end_date=parse_date(_text(period, "cbc:EndDate")),
    )
    if duration.value is None and duration.start_date is None and duration.end_date is None:
        return None
    return duration


def _extensions(project: etree._Element | None) -> str | None:
    if project is None:
        return None
    parts: list[str] = []
    for ext in project.findall("cac:ContractExtension", namespaces=NS):
        parts += _all_text(ext, "cbc:OptionsDescription")
        for period in ext.findall("cac:OptionValidityPeriod", namespaces=NS):
            parts += _all_text(period, "cbc:Description")
            measure = period.find("cbc:DurationMeasure", namespaces=NS)
            if measure is not None and _clean(measure.text):
                parts.append(f"{_clean(measure.text)} {measure.get('unitCode') or ''}".strip())
    return " | ".join(dict.fromkeys(parts)) or None


def _criteria(folder: etree._Element) -> list[AwardCriterion]:
    out: list[AwardCriterion] = []
    for node in folder.findall(
        "cac:TenderingTerms/cac:AwardingTerms/cac:AwardingCriteria", namespaces=NS
    ):
        out.append(
            AwardCriterion(
                type_code=_text(node, "cbc:AwardingCriteriaTypeCode"),
                subtype_code=_text(node, "cbc:AwardingCriteriaSubTypeCode"),
                description=_text(node, "cbc:Description"),
                weight=_to_float(_text(node, "cbc:WeightNumeric")),
                note=" ".join(_all_text(node, "cbc:Note")) or None,
            )
        )
    return out


_DOC_PATHS: dict[DocKind, tuple[str, ...]] = {
    "technical": ("cac:TechnicalDocumentReference",),
    "admin": ("cac:LegalDocumentReference",),
    "additional": (
        "cac:AdditionalDocumentReference",
        "cac-place-ext:GeneralDocument/cac-place-ext:GeneralDocumentDocumentReference",
    ),
}


def _documents(folder: etree._Element) -> list[DocRef]:
    docs: list[DocRef] = []
    seen: set[str] = set()
    for kind, paths in _DOC_PATHS.items():
        for path in paths:
            for ref in folder.findall(path, namespaces=NS):
                doc_id = _text(ref, "cbc:ID")
                type_code = _text(ref, "cbc:DocumentTypeCode")
                for ext in ref.findall("cac:Attachment/cac:ExternalReference", namespaces=NS):
                    uri = _text(ext, "cbc:URI")
                    if not uri or uri in seen:
                        continue
                    seen.add(uri)
                    docs.append(
                        DocRef(
                            kind=kind,
                            doc_id=doc_id,
                            file_name=_text(ext, "cbc:FileName"),
                            doc_type_code=type_code,
                            url=uri,
                        )
                    )
    return docs


def parse_entry(entry: etree._Element, source_feed: str | None = None) -> Tender | None:
    entry_id = _text(entry, "atom:id")
    if not entry_id:
        log.warning("skipping <atom:entry> without <atom:id> (title=%r)", _text(entry, "atom:title"))
        return None
    p = _EntryParser(entry_id)
    t = Tender(entry_id=entry_id, source_feed=source_feed)

    t.title = p.safe("title", lambda: _text(entry, "atom:title"))
    t.summary = p.safe("summary", lambda: _text(entry, "atom:summary"))
    t.updated_at = p.safe("updated_at", lambda: parse_datetime(_text(entry, "atom:updated")))

    def _detail_url() -> str:
        for link in entry.findall("atom:link", namespaces=NS):
            href = (link.get("href") or "").strip()
            if href:
                return href
        return entry_id

    t.detail_url = p.safe("detail_url", _detail_url, entry_id)

    folder = entry.find("cac-place-ext:ContractFolderStatus", namespaces=NS)
    if folder is None:
        log.warning("entry %s: no ContractFolderStatus element", entry_id)
        return t

    project = folder.find("cac:ProcurementProject", namespaces=NS)
    process = folder.find("cac:TenderingProcess", namespaces=NS)

    t.folder_id = p.safe("folder_id", lambda: _text(folder, "cbc:ContractFolderID"))
    t.status = p.safe(
        "status", lambda: _text(folder, "cbc-place-ext:ContractFolderStatusCode")
    )
    t.contracting_authority = p.safe(
        "contracting_authority",
        lambda: _text(
            folder, "cac-place-ext:LocatedContractingParty/cac:Party/cac:PartyName/cbc:Name"
        ),
    )
    t.project_name = p.safe("project_name", lambda: _text(project, "cbc:Name"))

    # notices
    notices: list[Notice] = []
    for node in folder.findall("cac-place-ext:ValidNoticeInfo", namespaces=NS):
        notice = p.safe("notices", lambda node=node: _notice(node))
        if notice is not None:
            notices.append(notice)
    t.notices = notices
    cn_dates = [d for n in notices if n.notice_type == "DOC_CN" for d in n.issue_dates]
    t.contract_notice_date = min(cn_dates) if cn_dates else None

    # contract & money
    t.contract_type = p.safe("contract_type", lambda: _text(project, "cbc:TypeCode"))
    t.contract_subtype = p.safe("contract_subtype", lambda: _text(project, "cbc:SubTypeCode"))
    t.procedure = p.safe("procedure", lambda: _text(process, "cbc:ProcedureCode"))
    t.budget_excl_vat = p.safe(
        "budget_excl_vat",
        lambda: _to_float(_text(project, "cac:BudgetAmount/cbc:TaxExclusiveAmount")),
    )
    t.budget_incl_vat = p.safe(
        "budget_incl_vat",
        lambda: _to_float(_text(project, "cac:BudgetAmount/cbc:TotalAmount")),
    )
    t.estimated_value = p.safe(
        "estimated_value",
        lambda: _to_float(_text(project, "cac:BudgetAmount/cbc:EstimatedOverallContractAmount")),
    )
    t.duration = p.safe("duration", lambda: _duration(project))
    t.extensions = p.safe("extensions", lambda: _extensions(project))
    t.execution_location = p.safe(
        "execution_location",
        lambda: _text(project, "cac:RealizedLocation/cbc:CountrySubentity"),
    )

    lots: list[Lot] = []
    for node in folder.findall("cac:ProcurementProjectLot", namespaces=NS):
        lot = p.safe("lots", lambda node=node: _lot(node))
        if lot is not None:
            lots.append(lot)
    t.lots = lots

    cpvs = p.safe(
        "cpvs",
        lambda: _all_text(
            project, "cac:RequiredCommodityClassification/cbc:ItemClassificationCode"
        ),
        [],
    )
    for lot in lots:
        cpvs += [c for c in lot.cpvs if c not in cpvs]
    t.cpvs = cpvs

    t.award_criteria = p.safe("award_criteria", lambda: _criteria(folder), [])

    # deadline
    t.submission_deadline_date_raw = _text(process, "cac:TenderSubmissionDeadlinePeriod/cbc:EndDate")
    t.submission_deadline_time_raw = _text(process, "cac:TenderSubmissionDeadlinePeriod/cbc:EndTime")
    t.submission_deadline = p.safe(
        "submission_deadline",
        lambda: combine_deadline(t.submission_deadline_date_raw, t.submission_deadline_time_raw),
    )

    # documents
    t.documents = p.safe("documents", lambda: _documents(folder), [])
    t.technical_specs_urls = [d.url for d in t.documents if d.kind == "technical"]
    t.admin_specs_urls = [d.url for d in t.documents if d.kind == "admin"]
    t.additional_docs_urls = [d.url for d in t.documents if d.kind == "additional"]
    return t

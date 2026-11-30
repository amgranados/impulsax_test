"""Tender document (PPT / PCAP / annexes) downloader and text extractor."""

from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

from placsp_scraper import config
from placsp_scraper.crawler import Throttle, build_session
from placsp_scraper.parser import DocRef, Tender

log = logging.getLogger(__name__)
logging.getLogger("pypdf").setLevel(logging.ERROR)

EXTENSIONS = {
    "pdf": ".pdf",
    "docx": ".docx",
    "xlsx": ".xlsx",
    "odt": ".odt",
    "zip": ".zip",
    "html": ".html",
    "doc": ".doc",
    "rtf": ".rtf",
    "other": ".bin",
}
_CT_KINDS = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/msword": "doc",
    "application/zip": "zip",
    "application/x-zip-compressed": "zip",
    "text/html": "html",
    "application/rtf": "rtf",
}

_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


# =========================================================================== helpers
def safe_name(value: str | None, fallback: str = "unnamed", max_len: int = 120) -> str:
    """Filesystem-safe name (Windows rules): ``/ \\ :`` and other invalid chars → ``_``."""
    name = _BAD_CHARS.sub("_", value or "").strip().rstrip(". ")
    if not name:
        name = fallback
    if name.split(".")[0].upper() in _RESERVED:
        name = f"_{name}"
    return name[:max_len]


def detect_kind(head: bytes, content_type: str | None = None, zip_names: list[str] | None = None) -> str:
    """Classify a file by its magic bytes, falling back to the Content-Type header."""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        names = zip_names or []
        if "word/document.xml" in names:
            return "docx"
        if any(n.startswith("xl/") for n in names):
            return "xlsx"
        if "mimetype" in names and "content.xml" in names:
            return "odt"
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "doc"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    if b"%PDF-" in head[:1024]:  # PDFs with leading junk bytes (checked after archives)
        return "pdf"
    sniff = head[:512].lstrip().lower()
    if sniff.startswith((b"<!doctype html", b"<html")) or b"<html" in sniff:
        return "html"
    ct = (content_type or "").split(";")[0].strip().lower()
    return _CT_KINDS.get(ct, "other")


def _filename_from_headers(resp: requests.Response) -> str | None:
    cd = resp.headers.get("Content-Disposition", "")
    match = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", cd) or re.search(
        r'filename\s*=\s*"?([^";]+)"?', cd
    )
    return unquote(match.group(1)).strip() if match else None


def _stem(name: str) -> str:
    p = Path(name)
    return p.stem if p.suffix.lower() in {*EXTENSIONS.values(), ".xml", ".txt"} else p.name


# =========================================================================== extraction
def extract_pdf_text(path: Path) -> tuple[str, int]:
    """Return (text, page_count). Raises on unreadable PDFs."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        reader.decrypt("")
    chunks: list[str] = []
    for i, page in enumerate(reader.pages):
        try:
            chunks.append(page.extract_text() or "")
        except Exception as exc:  # noqa: BLE001
            log.debug("%s: page %d text extraction failed: %s", path.name, i + 1, exc)
            chunks.append("")
    return "\n\n".join(chunks).strip(), len(reader.pages)


def text_is_sufficient(text: str, pages: int) -> bool:
    if not text.strip():
        return False
    return len(text) / max(pages, 1) >= config.MIN_CHARS_PER_PAGE


def extract_docx_text(source: Path | io.BytesIO) -> str:
    from docx import Document

    doc = Document(source)
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n".join(parts).strip()


def run_ocr(pdf: Path) -> Path | None:
    exe = shutil.which("ocrmypdf")
    if not exe:
        log.warning("--ocr requested but ocrmypdf is not installed; skipping %s", pdf.name)
        return None
    out = pdf.with_name(pdf.stem + ".ocr.pdf")
    for args in (["-l", "spa+eng"], []):
        try:
            subprocess.run(
                [exe, "--skip-text", *args, str(pdf), str(out)],
                check=True, capture_output=True, timeout=900,
            )
            return out
        except (subprocess.SubprocessError, OSError) as exc:
            log.debug("ocrmypdf %s failed on %s: %s", args, pdf.name, exc)
    log.warning("OCR failed for %s", pdf.name)
    return None


# =========================================================================== downloader
class DocumentDownloader:
    def __init__(
        self,
        session: requests.Session | None = None,
        throttle: Throttle | None = None,
        out_dir: Path = config.OUTPUT_DIR,
        ocr: bool = False,
    ) -> None:
        self.session = session or build_session()
        self.throttle = throttle or Throttle(config.PAGE_DELAY)
        self.out_dir = out_dir
        self.ocr = ocr
        self._dirs: dict[str, str] = {}  # safe dir name → entry_id

    # ------------------------------------------------------------------ public
    def tender_dir(self, tender: Tender) -> Path:
        base = safe_name(tender.folder_id or tender.entry_id.rsplit("/", 1)[-1], "tender")
        name, n = base, 1
        while self._dirs.get(name, tender.entry_id) != tender.entry_id:
            n += 1
            name = f"{base}_{n}"
        self._dirs[name] = tender.entry_id
        path = self.out_dir / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def process_tender(self, tender: Tender) -> None:
        folder = self.tender_dir(tender)
        tender.doc_dir = str(folder)
        used: set[str] = set()
        for doc in tender.documents:
            try:
                self.process_document(doc, folder, used)
            except Exception as exc:  # noqa: BLE001 - never abort the run
                log.warning("%s: document %s failed: %s", tender.entry_id, doc.url, exc)
                doc.doc_status = "download_failed"
                doc.note = str(exc)

    def process_document(self, doc: DocRef, folder: Path, used: set[str]) -> None:
        self.throttle.wait()
        tmp = folder / f".download_{len(used)}.part"
        try:
            resp = self.session.get(doc.url, timeout=config.TIMEOUT, stream=True, allow_redirects=True)
            resp.raise_for_status()
            size = 0
            with tmp.open("wb") as fh:
                for chunk in resp.iter_content(64 * 1024):
                    size += len(chunk)
                    if size > config.MAX_DOC_BYTES:
                        raise ValueError(f"document larger than {config.MAX_DOC_BYTES} bytes")
                    fh.write(chunk)
        except (requests.RequestException, ValueError, OSError) as exc:
            tmp.unlink(missing_ok=True)
            log.warning("download failed %s: %s", doc.url, exc)
            doc.doc_status, doc.note = "download_failed", str(exc)
            return

        doc.content_type = resp.headers.get("Content-Type")
        with tmp.open("rb") as fh:
            head = fh.read(2048)
        names: list[str] = []
        if head.startswith(b"PK\x03\x04"):
            try:
                with zipfile.ZipFile(tmp) as zf:
                    names = zf.namelist()
            except zipfile.BadZipFile:
                pass
        kind = detect_kind(head, doc.content_type, names)

        raw_name = (
            doc.file_name
            or doc.doc_id
            or _filename_from_headers(resp)
            or unquote(Path(urlparse(doc.url).path).name)
            or "document"
        )
        stem = safe_name(f"{doc.kind}__{_stem(raw_name)}", "document", 100)
        name, n = stem, 1
        while name in used:
            n += 1
            name = f"{stem}_{n}"
        used.add(name)
        dest = folder / f"{name}{EXTENSIONS[kind]}"
        tmp.replace(dest)
        doc.local_path = str(dest)
        self._extract(doc, dest, kind)

    # ------------------------------------------------------------------ internals
    def _extract(self, doc: DocRef, path: Path, kind: str) -> None:
        if kind == "pdf":
            status, txt = self._pdf(path)
            doc.doc_status = status
            doc.text_path = str(txt) if txt else None
            return

        doc.doc_status = "not_pdf"
        if kind == "docx":
            text = extract_docx_text(path)
            txt = path.with_suffix(".txt")
            txt.write_text(text, encoding="utf-8")
            doc.text_path, doc.note = str(txt), f"docx ({len(text)} chars)"
        elif kind == "zip":
            doc.text_path, doc.note = self._zip(path)
        elif kind == "html":
            doc.note = "HTML page (likely a regional platform landing page); open it manually"
        else:
            doc.note = f"{kind} file; no text extraction"
        log.info("not_pdf: %s (%s)", path.name, doc.note)

    def _pdf(self, path: Path) -> tuple[str, Path | None]:
        try:
            text, pages = extract_pdf_text(path)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not read PDF %s: %s", path.name, exc)
            return "needs_ocr", None
        txt = path.with_suffix(".txt")
        if not text_is_sufficient(text, pages) and self.ocr:
            ocr_pdf = run_ocr(path)
            if ocr_pdf is not None:
                try:
                    text, pages = extract_pdf_text(ocr_pdf)
                except Exception as exc:  # noqa: BLE001
                    log.warning("could not read OCR output %s: %s", ocr_pdf.name, exc)
        txt.write_text(text, encoding="utf-8")
        return ("ok" if text_is_sufficient(text, pages) else "needs_ocr"), txt

    def _zip(self, path: Path) -> tuple[str | None, str]:
        target = path.with_name(path.stem + "_unzipped")
        target.mkdir(exist_ok=True)
        combined: list[str] = []
        counts: dict[str, int] = {}
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir() or info.file_size > config.MAX_DOC_BYTES:
                    continue
                # Flatten member paths: never trust names inside the archive (zip-slip).
                member = safe_name(Path(info.filename.replace("\\", "/")).name, "member")
                lower = member.lower()
                if not lower.endswith((".pdf", ".docx")):
                    counts["skipped"] = counts.get("skipped", 0) + 1
                    continue
                dest = target / member
                dest.write_bytes(zf.read(info))
                if lower.endswith(".pdf"):
                    status, txt = self._pdf(dest)
                    text = txt.read_text(encoding="utf-8") if txt else ""
                else:
                    text = extract_docx_text(dest)
                    dest.with_suffix(".txt").write_text(text, encoding="utf-8")
                    status = "ok" if text else "needs_ocr"
                counts[status] = counts.get(status, 0) + 1
                combined.append(f"===== {member} =====\n{text}")
        note = "zip: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        if not combined:
            return None, note
        txt = path.with_suffix(".txt")
        txt.write_text("\n\n".join(combined), encoding="utf-8")
        return str(txt), note


def summarize_documents(tenders: list[Tender]) -> dict[str, int]:
    counts = {"ok": 0, "not_pdf": 0, "needs_ocr": 0, "download_failed": 0, "pending": 0}
    for t in tenders:
        for d in t.documents:
            counts[d.doc_status] = counts.get(d.doc_status, 0) + 1
    return counts

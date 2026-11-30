from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
import requests
from conftest import parse_fixture

from placsp_scraper.crawler import Throttle
from placsp_scraper.pliegos import (
    DocumentDownloader,
    detect_kind,
    extract_docx_text,
    safe_name,
    summarize_documents,
)

LOREM = (
    "El objeto del contrato es el desarrollo y mantenimiento evolutivo del portal web "
    "municipal, incluyendo la sede electronica, la accesibilidad y la integracion con "
    "los servicios de administracion electronica del Ayuntamiento. "
)


# --------------------------------------------------------------------------- builders
def make_text_pdf(text: str) -> bytes:
    """Minimal one-page PDF with a Helvetica text stream (correct xref offsets)."""
    lines = [text[i : i + 80] for i in range(0, len(text), 80)]
    ops = ["BT", "/F1 9 Tf", "40 800 Td", "11 TL"]
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({safe}) Tj T*")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def make_blank_pdf() -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def make_docx(text: str) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph(text)
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Precio"
    table.rows[0].cells[1].text = "60 puntos"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


class FakeStreamResponse:
    def __init__(self, body: bytes, content_type: str = "application/octet-stream", status: int = 200, cd: str | None = None):
        self.body = body
        self.status_code = status
        self.headers = {"Content-Type": content_type}
        if cd:
            self.headers["Content-Disposition"] = cd

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i : i + size]


class FakeDocSession:
    def __init__(self, responses: dict[str, FakeStreamResponse | Exception]):
        self.responses = responses

    def get(self, url, **_):
        r = self.responses[url]
        if isinstance(r, Exception):
            raise r
        return r


# --------------------------------------------------------------------------- unit
def test_safe_name():
    assert safe_name("EXP/2026:01\\A") == "EXP_2026_01_A"
    assert safe_name('a*b?c"d<e>f|g') == "a_b_c_d_e_f_g"
    assert safe_name("CON") == "_CON"
    assert safe_name("  ") == "unnamed"
    assert safe_name("trailing. ") == "trailing"


@pytest.mark.parametrize(
    ("head", "ct", "names", "kind"),
    [
        (b"%PDF-1.7\n...", "application/octet-stream", None, "pdf"),
        (b"PK\x03\x04....", None, ["[Content_Types].xml", "word/document.xml"], "docx"),
        (b"PK\x03\x04....", None, ["PCAP.pdf"], "zip"),
        (b"  <!DOCTYPE html><html>", "application/pdf", None, "html"),
        (b"\xd0\xcf\x11\xe0....", None, None, "doc"),
        (b"garbage", "application/pdf", None, "pdf"),
        (b"garbage", None, None, "other"),
    ],
)
def test_detect_kind(head, ct, names, kind):
    assert detect_kind(head, ct, names) == kind


def test_extract_docx_text():
    text = extract_docx_text(io.BytesIO(make_docx("Objeto del contrato")))
    assert "Objeto del contrato" in text and "Precio | 60 puntos" in text


# --------------------------------------------------------------------------- downloader
def _downloader(tmp_path: Path, responses) -> DocumentDownloader:
    return DocumentDownloader(session=FakeDocSession(responses), throttle=Throttle(0), out_dir=tmp_path / "output")


def test_process_tender_all_statuses(tmp_path):
    t = parse_fixture("cn_on_target")  # PCAP1, PPT1, ANX1, MEM1
    base = "https://contrataciondelestado.es/FileSystem/servlet/GetDocumentByIdServlet?DocumentIdParam="
    responses = {
        base + "PCAP1": FakeStreamResponse(make_text_pdf(LOREM * 4), "application/pdf"),
        base + "PPT1": FakeStreamResponse(make_blank_pdf(), "application/pdf"),  # scanned-like
        base + "ANX1": FakeStreamResponse(make_docx("Anexo de solvencia"), "application/octet-stream"),
        base + "MEM1": requests.ConnectionError("boom"),
    }
    dl = _downloader(tmp_path, responses)
    dl.process_tender(t)

    folder = tmp_path / "output" / "EXP-2026_001"
    assert t.doc_dir == str(folder)
    docs = {d.url.rsplit("=", 1)[-1]: d for d in t.documents}

    assert docs["PCAP1"].doc_status == "ok"
    assert Path(docs["PCAP1"].local_path) == folder / "admin__PCAP.pdf"
    assert "desarrollo y mantenimiento" in Path(docs["PCAP1"].text_path).read_text(encoding="utf-8")

    assert docs["PPT1"].doc_status == "needs_ocr"
    assert docs["ANX1"].doc_status == "not_pdf"
    assert Path(docs["ANX1"].local_path).suffix == ".docx"
    assert "Anexo de solvencia" in Path(docs["ANX1"].text_path).read_text(encoding="utf-8")
    assert docs["MEM1"].doc_status == "download_failed"

    assert t.doc_status == "download_failed:1|needs_ocr:1|not_pdf:1|ok:1"
    assert summarize_documents([t])["ok"] == 1
    assert not list(folder.glob("*.part"))


def test_html_landing_page_and_zip(tmp_path):
    t = parse_fixture("cn_on_target")
    base = "https://contrataciondelestado.es/FileSystem/servlet/GetDocumentByIdServlet?DocumentIdParam="
    zip_body = make_zip({"../../evil/PCAP.pdf": make_text_pdf(LOREM * 4), "notes.txt": b"x"})
    responses = {
        base + "PCAP1": FakeStreamResponse(b"<!DOCTYPE html><html><body>Login</body></html>", "text/html"),
        base + "PPT1": FakeStreamResponse(zip_body, "application/zip"),
        base + "ANX1": FakeStreamResponse(b"", "application/pdf", status=500),
        base + "MEM1": FakeStreamResponse(make_text_pdf(LOREM * 4), "application/pdf"),
    }
    dl = _downloader(tmp_path, responses)
    dl.process_tender(t)
    docs = {d.url.rsplit("=", 1)[-1]: d for d in t.documents}

    assert docs["PCAP1"].doc_status == "not_pdf"
    assert docs["PCAP1"].local_path.endswith(".html")

    assert docs["PPT1"].doc_status == "not_pdf"
    assert "ok=1" in docs["PPT1"].note
    unzipped = Path(docs["PPT1"].local_path).with_name("technical__PPT_unzipped")
    assert (unzipped / "PCAP.pdf").exists()  # zip-slip path flattened
    assert not (tmp_path / "evil").exists()
    assert "portal web" in Path(docs["PPT1"].text_path).read_text(encoding="utf-8")

    assert docs["ANX1"].doc_status == "download_failed"
    assert docs["MEM1"].doc_status == "ok"
    assert Path(docs["MEM1"].local_path).name == "additional__Memoria.pdf"  # FileName preferred


def test_folder_collision_gets_suffix(tmp_path):
    dl = _downloader(tmp_path, {})
    a, b = parse_fixture("cn_on_target"), parse_fixture("cn_on_target")
    b.entry_id = "urn:other"
    assert dl.tender_dir(a).name == "EXP-2026_001"
    assert dl.tender_dir(b).name == "EXP-2026_001_2"
    assert dl.tender_dir(a).name == "EXP-2026_001"  # stable for the same tender

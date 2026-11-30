from __future__ import annotations

import csv
import json
import zipfile

from conftest import load_fixture, make_feed
from typer.testing import CliRunner

from placsp_scraper.cli import app

FIXTURES = [
    "cn_on_target", "multi_lot", "no_estimated", "cn_other_date_rect_on_target",
    "no_notice_info", "keyword_ia_app", "fitosanitarios", "portal_recinto", "cpv48_only",
]


def test_end_to_end_from_zip(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    zpath = tmp_path / "licitacionesPerfilesContratanteCompleto3_202611.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("page1.atom", make_feed(*(load_fixture(n) for n in FIXTURES)))
        zf.writestr(
            "page2.atom",
            make_feed(tombstones=(("https://contrataciondelestado.es/sindicacion/licitacionesPerfilContratante/1000003", "2026-11-28T10:00:00+01:00"),)),
        )

    result = CliRunner().invoke(
        app, ["--date", "2026-11-24", "--from-zip", str(zpath), "--output", "out/res"]
    )
    assert result.exit_code == 0, result.output

    rows = list(csv.DictReader((tmp_path / "out" / "res.csv").open(encoding="utf-8-sig")))
    got = {r["folder_id"] for r in rows}
    # SW-3 deleted; SEDE-4 CN on another date; FITO-7 / OBRA-8 false positives
    assert got == {"EXP-2026/001", "LOT-7", "APP-5", "IA-6", "LIC-9"}

    summary = json.loads((tmp_path / "out" / "run_summary.json").read_text(encoding="utf-8"))
    assert summary["matches"] == 5
    assert summary["deleted_entries"] == 1
    assert summary["matches_needing_review"] == 3  # APP-5, IA-6, LIC-9
    assert summary["feeds"]["placsp"]["entries_seen"] == len(FIXTURES)

    assert (tmp_path / "output" / "report_2026-11-24.md").exists()
    assert (tmp_path / "output" / "EXP-2026_001" / "report.md").exists()
    assert json.loads((tmp_path / "out" / "res.json").read_text(encoding="utf-8"))


def test_zero_matches_warns(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "atoms"
    folder.mkdir()
    (folder / "x.atom").write_bytes(make_feed(load_fixture("fitosanitarios")))
    result = CliRunner().invoke(app, ["--date", "2026-11-24", "--from-zip", str(folder)])
    assert result.exit_code == 0, result.output
    assert "0 matches" in result.output


def test_bad_date_rejected():
    result = CliRunner().invoke(app, ["--date", "24/11/2026"])
    assert result.exit_code != 0

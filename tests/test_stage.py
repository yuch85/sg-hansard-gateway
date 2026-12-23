"""The stage rule, and the column that stores it."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hansard_gateway.config import Settings
from hansard_gateway.index.build import build_index
from hansard_gateway.index.stage import stage_of
from hansard_gateway.index.queries import indexed_reports


def _old(text):
    return stage_of(report_type="bill", sitting_date="1990-03-01", text=text)


@pytest.mark.parametrize("text, stage", [
    ("Bill read the first time and ordered to be printed.", "introduction"),
    ("Order for Second Reading read. The Minister: I beg to move.", "second_reading"),
    ("Debate resumed on Question. Debate resumed.", "second_reading"),
    ("Order for Third Reading read. Bill read a third time.", "third_reading"),
    ("Order for Second Reading read. Read a third time and passed.", "second_reading"),
    ("Bill read the first time. Bill read a third time.", "second_reading"),
    ("presented by Mr X; read the   \n      \n   First time, to be read a Second time", "introduction"),
    ("Some procedural words with no marker.", "other"),
    ("", "other"),
])
def test_old_bill_stage_is_the_earliest_marker(text, stage) -> None:
    assert _old(text) == stage


def test_old_bill_never_examined_has_no_stage() -> None:
    assert _old(None) is None


def test_modern_rows_are_staged_by_type_and_other_rows_not_at_all() -> None:
    day = "2020-01-01"
    assert stage_of(report_type="bill-intro", sitting_date=day, text=None) == "introduction"
    assert stage_of(report_type="bill", sitting_date=day, text=None) == "second_reading"
    assert stage_of(report_type="oral-answer", sitting_date=day, text="x") is None
    assert stage_of(report_type="oral-answer", sitting_date="1990-01-01", text="x") is None
    assert stage_of(report_type="bill-intro", sitting_date="2011-10-17", text=None) == "introduction"
    assert stage_of(report_type="bill", sitting_date="2012-09-10", text=None) is None
    assert stage_of(report_type="bill", sitting_date="2012-09-11", text=None) == "second_reading"


def _row(report_id, day, rtype, stage=None):
    return {"report_id": report_id, "link_id": report_id.rstrip("#"), "sitting_date": day,
            "title": "Alpha Bill", "report_type": rtype, "speaker": None, "stage": stage}


def test_build_stores_stage_and_fills_modern_rows(tmp_path: Path) -> None:
    target = tmp_path / "index.db"
    build_index([_row("a#", "2020-01-01", "bill-intro"),
                 _row("b#", "1990-01-01", "bill", "third_reading"),
                 _row("c#", "1990-02-01", "bill")],
                target, settings=Settings(index_db_path=target))
    conn = sqlite3.connect(target)
    assert dict(conn.execute("SELECT report_id, stage FROM report")) == {
        "a#": "introduction", "b#": "third_reading", "c#": None}
    assert {r.link_id: r.stage for r in indexed_reports(conn)}["b"] == "third_reading"


def test_catalogue_loads_an_index_without_the_column(tmp_path: Path) -> None:
    target = tmp_path / "index.db"
    build_index([_row("a#", "2020-01-01", "bill"), _row("c#", "1990-02-01", "bill")],
                target, settings=Settings(index_db_path=target))
    conn = sqlite3.connect(target)
    conn.execute("ALTER TABLE report DROP COLUMN stage")
    assert {r.link_id: r.stage for r in indexed_reports(conn)} == {
        "a": "second_reading", "c": None}


# --- what a reader sees ---

import respx
from datetime import date
from fastapi.testclient import TestClient

import hansard_gateway.auth as auth_mod
from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.index.loader import IndexService
from hansard_gateway.main import create_app
from hansard_gateway.models import SearchHit
from hansard_gateway.render import hit_reading

SPRS = "https://sprs.parl.gov.sg/search/searchResult"


def _app(tmp_path, token_store, rows, *, drop_column=False, state=()):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = Settings(index_db_path=tmp_path / "index.db")
    build_index(rows, cfg.index_db_path, settings=cfg)
    conn = sqlite3.connect(cfg.index_db_path)
    conn.executemany("INSERT INTO crawl_state VALUES (?, 1, '2026-12-01T00:00:00Z')",
                     [(d,) for d in state])
    if drop_column:
        conn.execute("ALTER TABLE report DROP COLUMN stage")
    conn.commit()
    conn.close()
    auth_mod._store = token_store
    return TestClient(create_app(
        index_override=IndexService(path=cfg.index_db_path, settings=cfg)))


def _live(link_id, rtype="bill"):
    return {"reportId": f"{link_id}#", "title": "Alpha Bill", "reportVersion": "sprs2",
            "sittingDate": "01-03-1990", "reportType": rtype, "maxResult": "1"}


def _date(client, rows, *, fail=False):
    with respx.mock(assert_all_called=False) as mock:
        if fail:
            mock.post(SPRS).respond(503, text="down")
        else:
            mock.post(SPRS).respond(200, json=rows)
        hits = client.get(f"/a/{TEST_TOKEN}/date/1990-03-01?format=json").json()["hits"]
        html = client.get(f"/a/{TEST_TOKEN}/date/1990-03-01").text
        text = client.get(f"/a/{TEST_TOKEN}/date/1990-03-01?format=text").text
    return {h["link_id"]: h["stage"] for h in hits}, html, text


def test_live_date_page_shows_the_reading_the_index_recorded(tmp_path, token_store) -> None:
    client = _app(tmp_path, token_store,
                  [_row("x-1#", "1990-03-01", "bill", "second_reading")])
    stages, html, text = _date(client, [_live("x-1")])
    assert stages == {"x-1": "second_reading"}
    assert "Second reading" in html and "reading: Second reading" in text


def test_live_row_of_an_old_bill_the_index_has_not_staged_shows_no_label(
    tmp_path, token_store
) -> None:
    for drop in (True, False):
        client = _app(tmp_path / str(drop), token_store, [_row("x-1#", "1990-03-01", "bill")],
                      drop_column=drop)
        stages, html, text = _date(client, [_live("x-1"), _live("y-9")])
        assert stages == {"x-1": None, "y-9": None}
        assert "Alpha Bill" in html and "Reading</dt>" not in html
        assert "reading:" not in text


def test_index_stand_in_for_failing_sprs_shows_no_label_when_unstaged(
    tmp_path, token_store
) -> None:
    client = _app(tmp_path, token_store, [_row("x-1#", "1990-03-01", "bill")],
                  drop_column=True, state=["1990-03-01"])
    stages, html, _ = _date(client, [], fail=True)
    assert stages == {"x-1": None} and "Reading</dt>" not in html


def test_hit_reading_labels_only_what_it_knows() -> None:
    def hit(rtype, day, stage=None):
        return SearchHit(report_id="r", link_id="r", date=date.fromisoformat(day),
                         title="t", report_type=rtype, speaker=None,
                         excerpt=None, stage=stage)
    assert hit_reading(hit("bill", "1990-03-01")) is None
    assert hit_reading(hit("oral-answer", "2020-03-01")) is None
    assert hit_reading(hit("bill", "1990-03-01", "introduction")) == "First reading"
    assert hit_reading(hit("bill", "2020-03-01")) == "Second reading"
    assert hit_reading(hit("bill-intro", "2020-03-01")) == "First reading"


@pytest.mark.parametrize(("text", "stage"), [
    ("Order for Second and Third Readings read.", "second_reading"),
    ("CRIMINAL PROCEDURE CODE (AMENDMENT) BILL Third Reading Mr A: Sir, I beg", "third_reading"),
])
def test_combined_and_headed_readings(text: str, stage: str) -> None:
    assert stage_of(report_type="bill", sitting_date="1963-12-17", text=text) == stage

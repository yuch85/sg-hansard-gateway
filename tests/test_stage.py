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

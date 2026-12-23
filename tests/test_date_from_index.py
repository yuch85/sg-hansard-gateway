"""/date/{day} is served from the index only when it matches SPRS."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import respx
from fastapi.testclient import TestClient

import hansard_gateway.auth as auth_mod
from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.config import Settings
from hansard_gateway.index.build import build_index
from hansard_gateway.index.loader import IndexService
from hansard_gateway.main import create_app

SPRS = "https://sprs.parl.gov.sg/search/searchResult"


def _client(tmp_path: Path, token_store, *, day: str, crawled_at: str) -> TestClient:
    """An app whose index holds z-1 then a-2 for ``day``."""
    cfg = Settings(index_db_path=tmp_path / "index.db")
    build_index(
        [
            {"report_id": f"{rid}#", "link_id": rid, "sitting_date": day,
             "title": f"Title {rid}", "report_type": "bill", "speaker": "Tan"}
            for rid in ("z-1", "a-2")
        ],
        cfg.index_db_path, settings=cfg,
    )
    conn = sqlite3.connect(cfg.index_db_path)
    conn.execute("INSERT INTO crawl_state VALUES (?, 1, ?)", (day, crawled_at))
    conn.commit()
    conn.close()
    auth_mod._store = token_store
    return TestClient(create_app(index_override=IndexService(path=cfg.index_db_path, settings=cfg)))


def _row(day: str) -> dict:
    y, m, d = (int(p) for p in day.split("-"))
    return {"reportId": "live-1#", "title": "Live", "reportVersion": "sprs3",
            "sittingDate": f"{d}-{m}-{y}", "reportType": "bill", "maxResult": "1"}


def _ids(client: TestClient, day: str) -> list[str]:
    response = client.get(f"/a/{TEST_TOKEN}/date/{day}?format=json")
    assert response.status_code == 200
    return [h["link_id"] for h in response.json()["hits"]]


def test_settled_sitting_comes_from_the_index_in_crawl_order(tmp_path, token_store) -> None:
    client = _client(tmp_path, token_store, day="2026-03-02", crawled_at="2026-04-01T00:00:00Z")
    with respx.mock(assert_all_called=False) as mock:
        sprs = mock.post(SPRS).respond(200, json=[_row("2026-03-02")])
        response = client.get(f"/a/{TEST_TOKEN}/date/2026-03-02?format=json")
    assert not sprs.called
    hits = response.json()["hits"]
    assert [h["link_id"] for h in hits] == ["z-1", "a-2"]
    assert hits[0]["title"] == "Title z-1"
    assert hits[0]["report_type"] == "bill"
    assert hits[0]["speaker"] == "Tan"


@pytest.mark.parametrize(
    ("day", "crawled_at"),
    [
        pytest.param("2026-03-02", "2026-03-31T00:00:00Z", id="crawled-29-days-after"),
        pytest.param("2004-10-19", "2026-04-01T00:00:00Z", id="live-rows-have-excerpts"),
    ],
)
def test_sitting_the_index_may_not_match_stays_live(
    tmp_path, token_store, day: str, crawled_at: str
) -> None:
    client = _client(tmp_path, token_store, day=day, crawled_at=crawled_at)
    with respx.mock:
        respx.post(SPRS).respond(200, json=[_row(day)])
        assert _ids(client, day) == ["live-1"]


def test_unindexed_sitting_stays_live(tmp_path, token_store) -> None:
    client = _client(tmp_path, token_store, day="2026-03-02", crawled_at="2026-04-01T00:00:00Z")
    with respx.mock:
        respx.post(SPRS).respond(200, json=[_row("2026-03-03")])
        assert _ids(client, "2026-03-03") == ["live-1"]


def test_settled_sitting_survives_an_sprs_outage_and_recovers(tmp_path, token_store) -> None:
    client = _client(tmp_path, token_store, day="2004-10-19", crawled_at="2026-04-01T00:00:00Z")
    with respx.mock:
        sprs = respx.post(SPRS).respond(504, json={})
        assert _ids(client, "2004-10-19") == ["z-1", "a-2"]
        sprs.respond(200, json=[_row("2004-10-19")])
        assert _ids(client, "2004-10-19") == ["live-1"]


def test_unsettled_sitting_fails_during_an_sprs_outage(tmp_path, token_store) -> None:
    client = _client(tmp_path, token_store, day="2026-12-22", crawled_at="2026-12-22T19:00:00Z")
    with respx.mock:
        respx.post(SPRS).respond(504, json={})
        response = client.get(f"/a/{TEST_TOKEN}/date/2026-12-22?format=json")
    assert response.status_code == 502

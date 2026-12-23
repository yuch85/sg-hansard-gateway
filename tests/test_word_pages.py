"""Whole-word pages, true counts and the capped ladder (PR 4)."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.config import settings
from hansard_gateway.index.build import build_index
from hansard_gateway.index.loader import IndexService
from hansard_gateway.main import create_app



def _rows() -> list[dict]:
    rows = [
        {"report_id": f"m{k}", "link_id": f"m{k}", "sitting_date": "2020-03-04",
         "title": f"Mediation Practice Topic {k}", "report_type": "oral-answer",
         "speaker": None}
        for k in range(4000)
    ]
    rows += [
        {"report_id": f"x{k}", "link_id": f"x{k}", "sitting_date": "2019-01-02",
         "title": title, "report_type": "oral-answer", "speaker": None}
        for k, title in enumerate(
            ["Medical Mediators Act", "Media Literacy", "Community Mediation Centres"])
    ]
    return rows


@pytest.fixture()
def client(tmp_path: Path, token_store):
    import hansard_gateway.auth as auth_mod

    auth_mod._store = token_store
    target = tmp_path / "words.db"
    build_index(_rows(), target)
    index = IndexService(path=target)
    try:
        yield TestClient(create_app(index_override=index))
    finally:
        index.close()


def _get_json(client: TestClient, path: str) -> dict:
    resp = client.get(f"/a/{TEST_TOKEN}{path}{'&' if '?' in path else '?'}format=json")
    assert resp.status_code == 200, path
    return json.loads(resp.text)


class _Count(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chars = self.links = self._skip = 0

    def handle_starttag(self, tag, attrs):
        self._skip += tag in ("style", "script")
        self.links += tag == "a"

    def handle_endtag(self, tag):
        self._skip -= tag in ("style", "script")

    def handle_data(self, data):
        if not self._skip:
            self.chars += len(" ".join(data.split()))


def _tail(url: str) -> str:
    return "/" + url.split(f"/a/{TEST_TOKEN}/", 1)[1]


def test_parent_counts_equal_page_totals(client: TestClient) -> None:
    launcher = _get_json(client, "/")
    for letter in launcher["letters"]:
        page = _get_json(client, f"/nav/{letter['prefix']}")
        assert letter["n_terms"] == page["total"]
    for prefix in ("m", "me", "med", "medi", "media"):
        page = _get_json(client, f"/nav/{prefix}")
        for child in page["children"]:
            assert child["n_terms"] == _get_json(client, _tail(child["url"]))["total"]
        for word in page["words"]:
            assert word["n_terms"] == _get_json(client, _tail(word["url"]))["total"]


def test_depth5_links_whole_words(client: TestClient) -> None:
    page = _get_json(client, "/nav/media")
    assert {w["word"]: w["n_terms"] for w in page["words"]} == {
        "media": 1, "mediation": 4001, "mediators": 1}
    assert page["children"] == []


def test_prefix_that_is_a_word_links_itself(client: TestClient) -> None:
    assert [w["word"] for w in _get_json(client, "/nav/m")["words"]] == []
    resp = client.get(f"/a/{TEST_TOKEN}/nav/media")
    assert f"/a/{TEST_TOKEN}/word/media" in resp.text


def test_word_page_lists_only_that_word(client: TestClient) -> None:
    page = _get_json(client, "/word/mediation")
    assert page["total"] == 4001
    assert len(page["terms"]) == settings.ladder_term_cap
    assert all(re.search(r"\bmediation\b", t["surface"], re.I) for t in page["terms"])
    assert not any("Mediators" in t["surface"] for t in page["terms"])
    html = client.get(f"/a/{TEST_TOKEN}/word/mediation").text
    assert f"/a/{TEST_TOKEN}/search?q=mediation" in html
    assert html.index("search?q=mediation") < html.index("Mediation Practice Topic")


def test_unknown_word_is_navigable_404(client: TestClient) -> None:
    resp = client.get(f"/a/{TEST_TOKEN}/word/nonesuch")
    assert resp.status_code == 404
    assert f"/a/{TEST_TOKEN}/" in resp.text


def test_dates_show_in_ladder(client: TestClient) -> None:
    html = client.get(f"/a/{TEST_TOKEN}/word/media").text
    assert ", 2019" in html and "2019–" not in html


def test_big_prefix_pages_fit_budgets(client: TestClient) -> None:
    paths = ["/nav/m", "/nav/me", "/nav/media", "/nav/mediat", "/word/mediation"]
    for path in paths:
        resp = client.get(f"/a/{TEST_TOKEN}{path}")
        count = _Count()
        count.feed(resp.text)
        assert len(resp.content) < 100 * 1024, path
        assert count.links < 400, path
        assert count.chars < 44_000 - 40, path


def test_no_members_links(client: TestClient) -> None:
    for path in ("/", "/nav/m", "/word/media", "/concepts"):
        assert "/members" not in client.get(f"/a/{TEST_TOKEN}{path}").text


def test_concepts_page(client: TestClient) -> None:
    resp = client.get(f"/a/{TEST_TOKEN}/concepts")
    assert resp.status_code == 200
    assert f"/a/{TEST_TOKEN}/" in resp.text
    assert "concepts" in _get_json(client, "/concepts")


def test_word_page_keeps_bills_when_capped(tmp_path: Path, token_store) -> None:
    import hansard_gateway.auth as auth_mod

    auth_mod._store = token_store
    rows = [
        {"report_id": f"t{k}", "link_id": f"t{k}", "sitting_date": "2020-01-01",
         "title": f"Lunar Topic {k}", "report_type": "oral-answer", "speaker": None}
        for k in range(300)
    ] + [
        {"report_id": "b1", "link_id": "b1", "sitting_date": "2001-01-01",
         "title": "Lunar Orbit Bill", "report_type": "bill", "speaker": None},
    ]
    for k in range(5):
        rows += [dict(rows[0], report_id=f"d{k}", link_id=f"d{k}", title="Lunar Topic 0")]
    target = tmp_path / "bills.db"
    build_index(rows, target)
    index = IndexService(path=target)
    try:
        client = TestClient(create_app(index_override=index))
        page = _get_json(client, "/word/lunar")
        assert len(page["terms"]) == settings.ladder_term_cap
        assert "bill_url" in page["terms"][0]
    finally:
        index.close()

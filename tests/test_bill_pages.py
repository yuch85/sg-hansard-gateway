"""The Bills index, the letter pages and one page per Bill, read as a link-only
client reads them: from the HTML, through the routes."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import respx
from fastapi.testclient import TestClient

from hansard_gateway.auth import TEST_TOKEN, TokenStore
from hansard_gateway.index.build import build_index
from hansard_gateway.index.loader import IndexService

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from link_walk import WINDOW, _Reader  # noqa: E402

#: The length of a production capability token.
LONG_TOKEN = "hg_" + "x" * 43

POFMA = "Protection from Online Falsehoods and Manipulation Bill"


def _row(link_id: str, day: str, title: str, kind: str = "bill") -> dict[str, Any]:
    return {"report_id": link_id, "link_id": link_id, "sitting_date": day,
            "title": title, "report_type": kind, "speaker": None}


def _days(title: str, n: int, prefix: str, start: str = "1970-01-01",
          step: int = 30) -> list[dict[str, Any]]:
    first = date.fromisoformat(start)
    return [_row(f"{prefix}-{i:03d}", (first + timedelta(days=step * i)).isoformat(), title)
            for i in range(n)]


@pytest.fixture()
def make_client(tmp_path):
    def make(rows: list[dict[str, Any]], token: str = TEST_TOKEN) -> TestClient:
        import hansard_gateway.auth as auth_mod
        from hansard_gateway.main import create_app

        store = tmp_path / "tokens.yaml"
        store.write_text(
            "tokens:\n- label: t\n  sha256: "
            f"{hashlib.sha256(token.encode()).hexdigest()}\n"
            "  enabled: true\n  last4: xxxx\n")
        auth_mod._store = TokenStore(path=store)
        build_index(rows, tmp_path / "index.db")
        return TestClient(create_app(
            index_override=IndexService(path=tmp_path / "index.db")))

    return make


def _get(client: TestClient, path: str, token: str = TEST_TOKEN):
    return client.get(f"/a/{token}{path}")


def _local(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}" if parts.query else parts.path


def _paths(html: str, token: str = TEST_TOKEN) -> list[str]:
    return [unescape(m) for m in re.findall(rf'href="[^"]*?/a/{token}([^"]*)"', html)]


def _report_ids(html: str) -> list[str]:
    return [p[len("/report/"):] for p in _paths(html) if p.startswith("/report/")]


def _section(html: str, heading: str) -> str:
    return html.split(f"<h2>{heading}</h2>")[1].split("<h2>")[0]


def test_the_index_links_only_letters_that_have_bills(make_client) -> None:
    client = make_client([_row("a", "2020-01-01", "Zoo Bill"),
                          _row("b", "2020-01-02", "Zebra Bill"),
                          _row("c", "2020-01-03", "Zoning", "oral-answer")])
    html = _get(client, "/bills").text
    assert [p for p in _paths(html) if p.startswith("/bills/")] == ["/bills/z"]
    assert "2 Bills" in html


def test_a_letter_page_links_each_title_to_its_bill_page(make_client) -> None:
    client = make_client([_row("a", "2020-01-01", "Zoo Bill"),
                          _row("b", "2020-01-02", "Zoo Bill"),
                          _row("c", "2020-01-03", "Zebra (Amendment) Bill")])
    html = _get(client, "/bills/z").text
    assert [p for p in _paths(html) if p.startswith("/bill/")] == [
        "/bill/zebra-amendment-bill", "/bill/zoo-bill"]
    assert "Zoo Bill" in html and "2 reports" in html


def test_letter_pages_split_at_120_titles_and_page_links_exist(make_client) -> None:
    rows = [_row(f"b{i}", "2020-01-01", f"Alpha {i:03d} Bill") for i in range(130)]
    client = make_client(rows)
    first = _get(client, "/bills/a").text
    second = _get(client, "/bills/a?page=2").text
    assert len([p for p in _paths(first) if p.startswith("/bill/")]) == 120
    assert len([p for p in _paths(second) if p.startswith("/bill/")]) == 10
    assert "/bills/a?page=2" in _paths(first) and "/bills/a?page=1" not in _paths(first)
    assert "/bills/a" in _paths(second) and "/bills/a?page=3" not in _paths(second)
    assert _get(client, "/bills/a?page=3").status_code == 422
    assert _get(client, "/bills/a?page=0").status_code == 422


def test_a_letter_with_no_bill_is_a_not_found_page_with_a_way_out(make_client) -> None:
    client = make_client([_row("a", "2020-01-01", "Zoo Bill")])
    response = _get(client, "/bills/x")
    assert response.status_code == 404
    assert "/bills" in _paths(response.text)


def test_a_bill_page_lists_the_readings_first_with_date_and_reading(make_client) -> None:
    client = make_client([
        _row("bill-intro-1", "2019-04-01", POFMA, "bill-intro"),
        _row("bill-364", "2019-05-07", POFMA),
        _row("bill-365", "2019-05-08", POFMA),
    ])
    html = _get(client, "/bill/protection-from-online-falsehoods-and-manipulation-bill").text
    assert _report_ids(_section(html, "Reports, best first")) == [
        "bill-364", "bill-365", "bill-intro-1"]
    assert "2019-05-07, Second reading" in html
    assert "2019-04-01, First reading" in html


def test_a_bill_page_groups_the_reports_by_passage_and_links_related_bills(make_client) -> None:
    client = make_client([
        _row("i1", "2009-03-02", "Foo Bill", "bill-intro"), _row("b1", "2009-04-01", "Foo Bill"),
        _row("i2", "2015-03-02", "Foo Bill", "bill-intro"), _row("b2", "2015-04-01", "Foo Bill"),
        _row("c1", "2016-04-01", "Foo (Amendment) Bill"),
    ])
    html = _get(client, "/bill/foo-bill").text
    assert _report_ids(_section(html, "Reports by passage")) == ["i2", "b2", "i1", "b1"]
    assert _paths(_section(html, "Bills with the same parent name")) == [
        "/bill/foo-amendment-bill"]


def test_a_parent_name_opens_every_bill_of_that_name(make_client) -> None:
    client = make_client([_row("a", "2010-01-01", "Penal Code (Amendment) Bill"),
                          _row("b", "2019-01-01", "Penal Code (Miscellaneous Amendments) Bill")])
    html = _get(client, "/bill/penal-code").text
    assert sorted(_report_ids(_section(html, "Reports, best first"))) == ["a", "b"]
    assert len(_paths(_section(html, "Bills with the same parent name"))) == 2


def test_an_unknown_bill_is_a_not_found_page_with_a_way_out(make_client) -> None:
    client = make_client([_row("a", "2020-01-01", "Zoo Bill")])
    for slug in ("no-such-bill", "Zoo_Bill", "zoo--bill"):
        response = _get(client, f"/bill/{slug}")
        assert response.status_code == 404, slug
        assert "/bills" in _paths(response.text)
    assert _get(client, "/bill/no-such-bill?format=json").json()["error"]["code"] == "not_found"


def test_a_bad_token_gets_the_plain_not_found_page(make_client) -> None:
    client = make_client([_row("a", "2020-01-01", "Zoo Bill")])
    assert (_get(client, "/bill/zoo-bill", "hg_wrong").text
            == _get(client, "/report/x", "hg_wrong").text)


def test_the_json_and_text_forms_list_the_same_reports(make_client) -> None:
    client = make_client([_row("x1", "2020-01-01", "Zoo Bill"),
                          _row("x2", "2020-01-02", "Zoo Bill", "bill-intro")])
    page = _get(client, "/bill/zoo-bill").text
    data = _get(client, "/bill/zoo-bill?format=json").json()
    assert [r["report_id"] for r in data["reports"]] == _report_ids(
        _section(page, "Reports, best first"))
    assert data["reports"][0]["url"].endswith(f"/a/{TEST_TOKEN}/report/x1")
    text = _get(client, "/bill/zoo-bill?format=text").text
    assert f"/a/{TEST_TOKEN}/report/x1" in text and "Zoo Bill" in text


def _budget(client: TestClient, path: str) -> tuple[int, int, int]:
    response = _get(client, path, LONG_TOKEN)
    assert response.status_code == 200, path
    reader = _Reader()
    reader.feed(response.text)
    return len(response.content), len(reader.links), reader.chars


@pytest.mark.parametrize("path", [
    "/bill/supply-bill", "/bill/income-tax", "/bills/a", "/bills/s", "/bills/a?page=2"])
def test_the_longest_pages_fit_both_budgets_with_a_production_token(make_client, path) -> None:
    rows = (_days("Supply Bill", 125, "sup")
            + _days("Income Tax (Amendment) Bill", 109, "inc", "1960-01-01", 40)
            + _days("Income Tax (Amendment No. 2) Bill", 24, "inc2", "1980-01-01", 40)
            + [_row(f"s{i}", "2020-01-01", f"Sea {i:03d} Bill") for i in range(130)]
            + [_row(f"a{i}", "2020-01-01", f"Alpha {i:03d} Bill") for i in range(130)])
    size, links, chars = _budget(make_client(rows, LONG_TOKEN), path)
    assert size <= 100_000 and links <= 400 and chars <= WINDOW, (size, links, chars)


def test_a_bill_term_links_to_its_page_and_other_terms_keep_their_search_link(make_client) -> None:
    rows = [_row("a", "2020-01-01", "Foo (Amendment) Bill"),
            _row("b", "2020-01-02", "Foo (Amendment) Bill"),
            _row("q", "2020-01-03", "Quux Bill", "oral-answer"),
            _row("t", "2020-01-03", "Foobar Policy", "oral-answer")]
    client = make_client(rows)
    terms = {t["surface"]: t for t in _get(client, "/nav/f?format=json").json()["terms"]}
    foo = terms["Foo"]
    assert foo["kind"] == "bill" and foo["bill_url"].endswith(f"/a/{TEST_TOKEN}/bill/foo")
    assert "bill_url" not in terms["Foobar Policy"]
    html = _get(client, "/nav/f").text
    assert "/bill/foo" in _paths(html)
    assert "/search?q=Foobar%20Policy" in _paths(html)
    assert f"bill: {foo['bill_url']}" in _get(client, "/nav/f?format=text").text


def test_every_ladder_and_launcher_bill_term_opens_a_page_or_a_search(make_client) -> None:
    rows = [_row("a", "2020-01-01", "Foo (Amendment) Bill"),
            _row("b", "2021-01-01", "Quux Bill", "oral-answer"),
            _row("c", "2021-01-02", "Quux Bill", "oral-answer"),
            _row("d", "2022-01-01", "Zed Bill"),
            _row("e", "2022-01-01", "Zed Bill", "bill-intro")]
    client = make_client(rows)
    launcher = _get(client, "/?format=json").json()
    terms = list(launcher["common_topics"])
    for letter in launcher["letters"]:
        if letter["n_terms"]:
            terms += client.get(_local(letter["url"]) + "?format=json").json()["terms"]
    bills = [t for t in terms if t.get("kind", "bill") == "bill"]
    assert {t["surface"] for t in bills} >= {"Foo", "Quux", "Zed"}
    opened = searched = 0
    for term in bills:
        if "bill_url" in term:
            response = client.get(_local(term["bill_url"]))
            assert response.status_code == 200 and _report_ids(response.text), term
            opened += 1
        else:
            assert "/search?q=" in term["search_url"]
            searched += 1
    assert opened and searched


def _report_page(client: TestClient, link_id: str) -> str:
    topic = json.loads(
        (Path(__file__).parent / "fixtures" / "topic_20041019_saf.json").read_text())
    with respx.mock(base_url="https://sprs.parl.gov.sg/search") as mock:
        mock.post("/getHansardTopic").respond(json=topic)
        response = _get(client, f"/report/{link_id}")
    assert response.status_code == 200
    return response.text


def test_the_pofma_reports_link_to_one_another_across_the_two_sittings(make_client) -> None:
    client = make_client([
        _row("bill-intro-363", "2019-04-01", POFMA, "bill-intro"),
        _row("bill-364", "2019-05-07", POFMA), _row("bill-365", "2019-05-07", POFMA),
        _row("bill-366", "2019-05-08", POFMA), _row("bill-367", "2019-05-08", POFMA),
    ])
    pages = {i: _report_page(client, f"bill-{i}") for i in (364, 365, 366, 367)}
    assert "Report 1 of 4 in this debate" in pages[364]
    assert "Report 3 of 4 in this debate" in pages[366]
    assert "Report 4 of 4 in this debate" in pages[367]
    around = {i: [p for p in _paths(pages[i]) if p.startswith("/report/bill-36")]
              for i in pages}
    assert "/report/bill-365" in around[364] and "/report/bill-364" not in around[364]
    assert "/report/bill-364" in around[365] and "/report/bill-366" in around[365]
    assert "/report/bill-366" in around[367] and "/report/bill-368" not in around[367]


def test_a_report_outside_any_debate_shows_no_debate_line(make_client) -> None:
    client = make_client([
        _row("bill-intro-363", "2019-04-01", POFMA, "bill-intro"),
        _row("bill-364", "2019-05-07", POFMA),
        _row("bill-900", "2019-09-01", "Gap Bill"), _row("bill-901", "2019-09-09", "Gap Bill"),
    ])
    for link_id in ("bill-intro-363", "bill-364", "bill-900", "bill-not-in-the-index"):
        assert "in this debate" not in _report_page(client, link_id), link_id


def test_a_bill_that_was_only_introduced_says_so(make_client) -> None:
    client = make_client([_row("bill-intro-1", "2026-11-04", "New Bill", "bill-intro"),
                          _row("bill-intro-2", "2026-01-05", "Old Bill", "bill-intro"),
                          _row("bill-2", "2026-02-03", "Old Bill")])
    assert "Only a first reading is on record" in client.get(f"/a/{TEST_TOKEN}/bill/new-bill").text
    assert "Only a first reading" not in client.get(f"/a/{TEST_TOKEN}/bill/old-bill").text

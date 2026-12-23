"""/search ranks one list (titled reports, Pair, SPRS), filters it, then pages it."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from html import unescape
from typing import Any, Callable

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.index.build import build_index
from hansard_gateway.index.loader import IndexService

SPRS = "https://sprs.parl.gov.sg/search/searchResult"
PAIR = "https://search.pair.gov.sg/api/v1/search"
BILL = "Income Tax (Amendment) Bill"


def _index_row(link_id: str, day: str, title: str, kind: str = "bill") -> dict[str, Any]:
    return {"report_id": link_id, "link_id": link_id, "sitting_date": day,
            "title": title, "report_type": kind, "speaker": None}


def _sprs_row(link_id: str, day: str, title: str, kind: str = "bill",
              speaker: str | None = None) -> dict[str, Any]:
    d = date.fromisoformat(day)
    return {"reportId": link_id, "htmlFileName": link_id, "title": title,
            "sittingDate": f"{d.day:02d}-{d.month:02d}-{d.year}",
            "reportVersion": "sprs2", "reportType": kind, "mpNames": speaker}


def _upstream(rows: list[dict[str, Any]]) -> Callable[[httpx.Request], httpx.Response]:
    """SPRS stub: slices by index, honours the date range and the speaker."""

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        low, high = re.findall(r"\d{4}-\d{2}-\d{2}", body["dateRange"])

        def day(row: dict[str, Any]) -> str:
            d, m, y = row["sittingDate"].split("-")
            return f"{y}-{m}-{d}"

        kept = [r for r in rows if low <= day(r) <= high
                and (not body["mpName"] or body["mpName"] in (r["mpNames"] or ""))]
        for r in kept:
            r["maxResult"] = str(len(kept))
        return httpx.Response(
            200, json=kept[int(body["startIndex"]):int(body["endIndex"]) + 1])

    return answer


@pytest.fixture()
def make_client(token_store, tmp_path):
    def make(index_rows: list[dict[str, Any]]) -> TestClient:
        import hansard_gateway.auth as auth_mod
        from hansard_gateway.main import create_app

        auth_mod._store = token_store
        target = tmp_path / "index.db"
        build_index(index_rows, target)
        return TestClient(create_app(index_override=IndexService(path=target)))

    return make


def _search(client: TestClient, query: str, rows: list[dict[str, Any]], *,
            pair: list[dict[str, Any]] | httpx.Response | None = None) -> httpx.Response:
    pair_answer = (pair if isinstance(pair, httpx.Response)
                   else httpx.Response(201, json={"searchResults": pair or []}))
    with respx.mock:
        respx.post(SPRS).mock(side_effect=_upstream(rows))
        respx.post(PAIR).mock(return_value=pair_answer)
        return client.get(f"/a/{TEST_TOKEN}/search?{query}")


def _ids(response: httpx.Response) -> list[str]:
    return [h["link_id"] for h in response.json()["hits"]]


def _bill_reports(n: int) -> list[dict[str, Any]]:
    start = date(1970, 1, 1)
    return [_index_row(f"inc-{i:03d}", (start + timedelta(days=90 * i)).isoformat(), BILL)
            for i in range(n)]


def _noise(n: int, year: int = 2020) -> list[dict[str, Any]]:
    return [_sprs_row(f"noise-{i:03d}", f"{year}-03-01", f"Question {i}", "oral-answer")
            for i in range(n)]


@pytest.mark.parametrize("query", [
    "Income Tax (Amendment) Bill", "income tax (amendment) bill",
    "INCOME TAX (AMENDMENT) BILL", "  Income  Tax (Amendment) Bill  ",
    "income tax amendment",
])
def test_titled_reports_come_first_whatever_the_case_or_spacing(make_client, query) -> None:
    client = make_client([_index_row("inc-1", "2019-05-06", BILL)])
    rows = _noise(60) + [_sprs_row("inc-1", "2019-05-06", BILL)]
    ids = _ids(_search(client, f"format=json&q={query}", rows))
    assert ids[0] == "inc-1" and ids.count("inc-1") == 1


def test_a_bill_title_with_sixty_reports_puts_all_sixty_on_page_one(make_client) -> None:
    client = make_client(_bill_reports(60))
    response = _search(client, f"format=json&q={BILL}", _noise(80))
    data = response.json()
    assert {h["link_id"] for h in data["hits"][:60]} == {f"inc-{i:03d}" for i in range(60)}
    assert len(data["hits"]) == 60
    assert data["page_count"] == 3  # 60, then 50 and 30 of the 80 others
    later = _search(client, f"format=json&page=2&q={BILL}", _noise(80))
    assert not {*_ids(later)} & {*_ids(response)}


def test_a_year_filter_returns_only_that_year_and_pins_ignore_other_years(make_client) -> None:
    client = make_client(_bill_reports(20))
    rows = _noise(5, 2019) + _noise(5, 2020)
    query = f"format=json&q={BILL}&from_=2019-01-01&to=2019-12-31"
    data = _search(client, query, rows).json()
    assert data["hits"] and all(h["date"].startswith("2019") for h in data["hits"])
    assert data["filters"] == {"from": "2019-01-01", "to": "2019-12-31", "speaker": None}


def test_from_is_accepted_as_well_as_from_underscore(make_client) -> None:
    client = make_client(_bill_reports(20))
    both = [
        _ids(_search(client, f"format=json&q={BILL}&{name}=1971-01-01&to=1971-12-31", []))
        for name in ("from", "from_")
    ]
    assert both[0] == both[1] and both[0]
    assert all(i.startswith("inc-") for i in both[0])


def test_a_speaker_filter_keeps_only_pins_the_sweep_returned(make_client) -> None:
    client = make_client(_bill_reports(5))
    rows = [_sprs_row("inc-002", _bill_reports(5)[2]["sitting_date"], BILL, speaker="Dr Tan"),
            _sprs_row("other", "2020-01-01", "Other", "oral-answer", speaker="Dr Tan")]
    response = _search(client, f"format=json&q={BILL}&speaker=Tan", rows,
                       pair=[{"id": "pair-1", "title": "From Pair"}])
    assert _ids(response) == ["inc-002", "other"]


def test_pair_failure_still_returns_sprs_hits(make_client) -> None:
    client = make_client(_bill_reports(1))
    rows = _noise(3)
    response = _search(client, "format=json&q=anything", rows,
                       pair=httpx.Response(500, json={}))
    assert response.status_code == 200
    assert _ids(response) == ["noise-000", "noise-001", "noise-002"]


def test_pair_hits_keep_pairs_order_ahead_of_sprs_rows(make_client) -> None:
    client = make_client(_bill_reports(1))
    pair = [{"id": f"bill-{n}", "title": "Evidence (Amendment) Bill",
             "date": "14 Feb 2012", "snippet": "the <b>hearsay</b> rule &amp; more"}
            for n in (7, 3, 9)]
    data = _search(client, "format=json&q=hearsay", _noise(30), pair=pair).json()
    assert [h["link_id"] for h in data["hits"][:4]] == ["bill-7", "bill-3", "bill-9", "noise-000"]
    assert data["hits"][0]["excerpt"] == "the hearsay rule & more"


def test_a_doubled_title_and_a_numeric_type_are_repaired_from_the_index(make_client) -> None:
    client = make_client([_index_row("c-1", "2004-10-19", "COMPETITION BILL,COMPETITION BILL")])
    rows = [dict(_sprs_row("c-1", "2004-10-19", "COMPETITION BILL,COMPETITION BILL"),
                 reportType="3")]
    hit = _search(client, "format=json&q=competition", rows).json()["hits"][0]
    assert (hit["title"], hit["report_type"]) == ("COMPETITION BILL", "bill")


def _links(html: str, heading: str) -> list[str]:
    section = html.split(f"<h2>{heading}</h2>", 1)[1].split("</ul>", 1)[0]
    return [unescape(u) for u in re.findall(r'<a href="([^"]+)"', section)]


def _page_ids(html: str) -> list[str]:
    return re.findall(r"<dd><code>([^<]+)</code></dd>", html)


def test_every_displayed_page_link_returns_hits_and_pages_join_to_the_list(make_client) -> None:
    client = make_client(_bill_reports(3))
    rows = _noise(95)
    html = _search(client, "q=Question&limit=20", rows).text
    seen = _page_ids(html)
    for url in _links(html, "Pages"):
        path = url.split(f"/a/{TEST_TOKEN}", 1)[1]
        page = _search(client, path[len("/search?"):], rows).text
        assert _page_ids(page), url
        seen += [i for i in _page_ids(page) if i not in seen]
    assert len(seen) == len(set(seen)) == 95
    assert "page=6" not in html


@pytest.mark.parametrize("filters", [
    "", "&from_=2020-01-01&to=2020-12-31", "&from_=2020-01-01&to=2029-12-31",
    "&speaker=Tan",
])
def test_the_json_link_gives_the_ids_the_page_shows(make_client, filters) -> None:
    client = make_client([_index_row("x", "2020-03-01", "Question 1", "oral-answer")])
    rows = [_sprs_row(f"r-{i}", "2020-03-01", f"Question {i}", "oral-answer", "Mr Tan; Ms Lee")
            for i in range(30)]
    html = _search(client, f"q=Question{filters}", rows,
                   pair=[{"id": "pair-1", "title": "Pair title", "date": "1 Mar 2020"}]).text
    json_url = unescape(re.search(r'href="([^"]+format=json)"', html).group(1))
    data = _search(client, json_url.split("/search?", 1)[1], rows,
                   pair=[{"id": "pair-1", "title": "Pair title", "date": "1 Mar 2020"}]).json()
    assert [h["link_id"] for h in data["hits"]] == _page_ids(html)
    assert data["filters"]["speaker"] == (filters.split("speaker=")[1] if "speaker" in filters else None)


def test_speaker_lists_split_into_one_link_per_person(make_client) -> None:
    client = make_client(_bill_reports(1))
    rows = [_sprs_row("r-1", "2020-03-01", "Q", "oral-answer", "Mr Tan; Ms Lee"),
            _sprs_row("r-2", "2020-03-01", "Q2", "oral-answer", "Ms Lee")]
    links = _links(_search(client, "q=Q", rows).text, "Refine by speaker")
    assert [re.search(r"speaker=([^&]+)", u).group(1) for u in links] == ["Ms%20Lee", "Mr%20Tan"]


def _date_labels(**kwargs: Any) -> list[str]:
    from hansard_gateway.render.links import build_refine_by_date

    return [l["label"] for l in build_refine_by_date(token=TEST_TOKEN, query="q", **kwargs)]


def test_date_links_are_capped_and_decades_reach_the_rest() -> None:
    years = [str(y) for y in range(2026, 1966, -1)]
    labels = _date_labels(hit_years=years, recent_years=years[:10], complete=True)
    assert labels[:30] == years[:30] and "1960s" in labels and "2020s" in labels
    assert len(labels) == 30 + 7


def test_a_decade_page_offers_its_ten_years_and_a_way_back() -> None:
    kwargs = dict(date_from="1990-01-01", date_to="1999-12-31", hit_years=["1993", "1995"],
                  recent_years=["2026"])
    assert _date_labels(complete=True, **kwargs) == ["1995", "1993", "Any date"]
    labels = _date_labels(complete=False, **kwargs)
    assert labels[:10] == [str(y) for y in range(1999, 1989, -1)] and "1990s" not in labels


def test_an_undated_search_reaches_the_first_sittings(make_client) -> None:
    rows = [_sprs_row("012_19551109_S0002_T0003", "1955-11-09", "Rubber Dealers")]
    client = make_client([])
    with respx.mock:
        respx.post(SPRS).mock(side_effect=_upstream(rows))
        respx.post(PAIR).respond(201, json={"searchResults": []})
        hits = client.get(f"/a/{TEST_TOKEN}/search?q=smallholders&format=json").json()["hits"]
    assert [h["link_id"] for h in hits] == ["012_19551109_S0002_T0003"]


def test_a_row_with_a_broken_date_does_not_break_search(make_client) -> None:
    client = make_client([_index_row("bill-1", "2020-01-06", BILL),
                          _index_row("bill-2", "2020-13-45", BILL)])
    response = _search(client, "q=Income+Tax+(Amendment)+Bill&format=json", [])
    assert [h["link_id"] for h in response.json()["hits"]] == ["bill-1"]


def test_long_pair_excerpts_are_cut(make_client) -> None:
    pair = [{"id": "motion-1", "title": "Motion", "date": "6 Jan 2020", "snippet": "word " * 900}]
    response = _search(make_client([]), "q=word&format=json", [], pair=pair)
    assert len(response.json()["hits"][0]["excerpt"]) <= 300


def test_the_title_note_counts_only_reports_on_the_page(make_client) -> None:
    rows = [_index_row(f"motion-{n}", f"2020-01-{n % 28 + 1:02d}", "Adjournment", "motion")
            for n in range(80)]
    assert "The first 50 results carry the title" in _search(make_client(rows), "q=adjournment", []).text

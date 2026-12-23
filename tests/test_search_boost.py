"""F-4 (wave 6) rectify: reports titled like the query come first, honest
results header, related-topics tie-break.

Offline: the HIB-style scenario is built with the spec 8.1 fixture terms
(the ``rich_index`` corpus carries 'Health Information Bill' + the 120-row
'Budget' corpus), and the upstream is stubbed with respx. No live call.
"""

from __future__ import annotations

import json
from typing import Any

import respx
from fastapi.testclient import TestClient

from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.config import Settings, settings
from hansard_gateway.index.loader import IndexService
from hansard_gateway.models import SearchHit, SearchPage
from hansard_gateway.render.links import build_related_terms
from hansard_gateway.render import results_line
from tests.conftest import RICH_HIT_COUNT, _rich_fixture_report_rows

UPSTREAM_BASE = "https://sprs.parl.gov.sg/search"
PAIR_BASE = "https://search.pair.gov.sg"

BASE = settings.public_base_url.rstrip("/")

#: The fixture index's HIB surface (the exact term for the boost scenario).
_HIB_SURFACE = "Health Information Bill"

#: The fixture index's second HIB word ('information' shares 'health').
_HIB_PARTIAL = "Health Information"


def _row(report_id: str, title: str, *, max_result: str) -> dict[str, Any]:
    """One searchResult row in the committed fixture shape (sprs3 date form)."""
    return {
        "reportId": report_id,
        "htmlFileName": report_id,
        "title": title,
        "sittingDate": "12-01-2026",
        "reportVersion": "sprs2",
        "reportType": "bill",
        "mpNames": None,
        "maxResult": max_result,
    }


def _hib_noise_rows() -> list[dict[str, Any]]:
    """Upstream rows for q='Health Information Bill' where the HIB reports
    rank on page 3 (the F-4 live symptom): 40 noise rows first (maxResult
    says ~2505), then the HIB reports (bill-773/774/775 @2026-01-12,
    bill-intro-668 — the live ids, absent from the fixture index)."""
    rows = [
        _row(f"noise{i:03d}", f"Health information and other matters {i}",
             max_result="2505")
        for i in range(40)
    ]
    rows += [
        _row("bill-773", "Health Information Bill", max_result="2505"),
        _row("bill-774", "Health Information Bill", max_result="2505"),
        _row("bill-775", "Health Information Bill", max_result="2505"),
    ]
    return rows


def _hib_search(client: TestClient, *, query: str, rows: list[dict[str, Any]]):
    """Run one /search with a respx stubbed upstream.

    The stub slices ``rows`` by (startIndex, endIndex) — the same pattern the
    spec 8.1 strict simulator uses (a chained ``.respond()`` does NOT advance
    per sweep call, which would silently return page 1 on every probe)."""
    import json as _json
    from urllib.parse import unquote

    # The ReportCache is per-app (create_app builds its own) but the
    # app_with_index fixture re-creates the app per test — still purge any
    # entry for this exact query to be safe (real-time 600s TTL).
    cache = client.app.state.cache
    cache._cache.pop(cache.search_key(
        keyword=unquote(query), date_from="", date_to="", speaker=""), None)

    def _handler(request: object) -> object:
        body = _json.loads(request.content)
        start = int(body.get("startIndex") or 0)
        end = int(body.get("endIndex") or start)
        return __import__("httpx").Response(200, json=rows[start : end + 1])

    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/searchResult").mock(side_effect=_handler)
        pair = respx.mock(base_url=PAIR_BASE, assert_all_called=False,
                          assert_all_mocked=False)
        pair.start()
        try:
            return client.get(f"/a/{TEST_TOKEN}/search?q={query}")
        finally:
            pair.stop()


# --- (1) exact-term boost ----------------------------------------------------


def test_exact_term_boost_pins_hib_to_top(
    client_with_index: TestClient,
) -> None:
    """q='Health Information Bill' (an exact indexed term): the fixture's HIB
    reports (b1/b2) are PINNED to the top of page 1 even though the stubbed
    upstream ranks the real HIB reports (bill-773/...) on page 3."""
    resp = _hib_search(
        client_with_index, query="Health%20Information%20Bill",
        rows=_hib_noise_rows(),
    )
    assert resp.status_code == 200
    body = resp.text
    # The index-pinned reports link first ...
    assert body.index(f"/report/b1") < body.index(f"/report/bill-773"), (
        "exact-term reports must be pinned above the upstream-ranked HIB "
        "reports (they were page 3 pre-fix)"
    )
    assert body.index(f"/report/b1") < body.index(f"/report/noise000")
    # b1 is the fixture index's report under the exact term
    # "health information bill". (b2 is a DISTINCT indexed term —
    # "health information bill amendment no 2" — and is not pinned here;
    # it is exercised by the unique-prefix test below.)
    # ... and the boost is announced (no silent re-ranking).
    assert "carry the title you searched for" in body
    # The header is the honest rendered count, not the bare ~2,505 estimate.
    assert "about 2,505 match upstream" in body
    assert "Results: 2505" not in body


def test_unique_title_prefix_pins(
    client_with_index: TestClient,
) -> None:
    """q='Economic Recovery' begins exactly ONE title ('Economic Recovery and
    Jobs') — its reports (t3/t4) come first, ahead of the upstream hits."""
    rows = [_row("noise000", "Economic recovery and other matters",
                 max_result="5")]
    resp = _hib_search(
        client_with_index,
        query="Economic%20Recovery",
        rows=rows,
    )
    assert resp.status_code == 200
    body = resp.text
    assert body.index("/report/t3") < body.index("/report/noise000")
    assert body.index("/report/t4") < body.index("/report/noise000")
    assert "carry the title you searched for" in body


def test_exact_term_amendment_pins(
    client_with_index: TestClient,
) -> None:
    """q='Health Information Bill (Amendment No. 2)' normalises (parens
    stripped) to an EXACT indexed term — its report b2 is PINNED to the top
    (exact-title mode), distinct from the ranked unique-prefix case above."""
    rows = [_row("noise000", "Health information and other matters",
                 max_result="5")]
    resp = _hib_search(
        client_with_index,
        query="Health%20Information%20Bill%20(Amendment%20No.%202)",
        rows=rows,
    )
    assert resp.status_code == 200
    body = resp.text
    assert body.index(f"/report/b2") < body.index(f"/report/noise000"), (
        "exact indexed term must PIN to the top"
    )
    assert "carry the title you searched for" in body


def test_ambiguous_prefix_no_boost(
    client_with_index: TestClient,
) -> None:
    """q='Health' prefixes MULTIPLE indexed terms — the boost is skipped
    (documented threshold), upstream order is untouched, no boost note."""
    rows = [_row("noise000", "Health information and other matters",
                 max_result="2")]
    resp = _hib_search(
        client_with_index, query="Health", rows=rows)
    assert resp.status_code == 200
    assert "/report/b1" not in resp.text
    assert "carry the title you searched for" not in resp.text


def test_catalogue_finds_nothing_for_an_unindexed_title(
    rich_index: IndexService,
) -> None:
    assert rich_index.catalogue.exact("zzz not indexed").reports == ()


# --- (2) honest results header ------------------------------------------------


def _hits(n: int) -> list[SearchHit]:
    return [SearchHit(report_id=str(i), link_id=str(i), date=None, title="t",
                      report_type=None, speaker=None, excerpt=None)
            for i in range(n)]


def test_results_line_says_when_the_sweep_stopped_early() -> None:
    page = SearchPage(query="q", total=2505, page=1, limit=50, hits=[],
                      provider="sprs", rendered_total=100, truncated=True,
                      page_count=2)
    assert results_line(page=page, hits=_hits(50)) == (
        "Showing 50 of 100 results, about 2,505 match upstream (page 1 of 2)")


def test_results_line_exact_when_complete() -> None:
    page = SearchPage(query="q", total=3, page=1, limit=50, hits=[],
                      provider="sprs", rendered_total=3, page_count=1)
    assert results_line(page=page, hits=_hits(3)) == "Results: 3"


def test_search_page_json_carries_rendered_total(
    client_with_index: TestClient,
) -> None:
    """format=json exposes rendered_total (exact) alongside total (estimate)."""
    rows = _hib_noise_rows()[:20]
    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        route = mock.post("/searchResult").respond(json=rows)
        pair = respx.mock(base_url=PAIR_BASE, assert_all_called=False,
                          assert_all_mocked=False)
        pair.start()
        try:
            resp = client_with_index.get(
                f"/a/{TEST_TOKEN}/search?q=Health%20Information%20Bill"
                "&format=json")
        finally:
            pair.stop()
    assert resp.status_code == 200
    data = json.loads(resp.text)
    # The ranked list: the 20 upstream rows and the one report pinned by title.
    assert data["rendered_total"] == len(rows) + 1
    assert data["total"] == 2505  # the upstream estimate is preserved


def test_html_header_on_hib_query(client_with_index: TestClient) -> None:
    """The HTML header for the HIB query is the honest 'Showing N of ~T'."""
    resp = _hib_search(
        client_with_index, query="Health%20Information%20Bill",
        rows=_hib_noise_rows(),
    )
    assert resp.status_code == 200
    # 40 noise + 3 upstream HIB (bill-773/774/775) + 1 index-pinned (b1)
    # = 44 listed, of the ~2,505 upstream estimate.
    assert "Results: 44" in resp.text
    assert "about 2,505 match upstream" in resp.text
    assert "Results: 2505" not in resp.text


# --- (3) related-topics tie-break ---------------------------------------------


def test_related_terms_all_words_first(rich_index: IndexService) -> None:
    """q='Health Information': surfaces containing ALL query words sort
    before surfaces sharing only 'health'/'information' (the 'bill'
    doc_count flood no longer buries the 4-doc HIB surface)."""
    links = build_related_terms(
        token=TEST_TOKEN, query="Health Information",
        terms=rich_index.terms_by_norm(),
    )
    labels = [l["label"] for l in links]
    # The all-words tier: every 'Health Information*' surface (the 120 Budget
    # rows share no query word, so they are absent by construction).
    assert _HIB_SURFACE in labels and _HIB_PARTIAL in labels
    hib_positions = [labels.index(l) for l in labels
                     if l.startswith("Health Information")]
    # All-words tier occupies the FIRST len(tier) slots, in doc_count order.
    assert hib_positions == list(range(len(hib_positions))), (
        f"all-words tier must be a contiguous prefix: {labels[:8]}")
    # The 4-doc 'Health Information Bill' surface is visible (not flooded).
    assert _HIB_SURFACE in labels[:6]


def test_related_terms_single_word_query_partial_only() -> None:
    """A single-word query: no surface contains all words unless it IS the
    word — partial matches rank by doc_count as before."""
    # The input rows are doc_count-sorted (the index query's order).
    terms = [
        ("tax", "tax", 25000),
        ("Health Information Tax", "health information tax", 4),
        ("Income Tax Bill", "income tax bill", 3),
    ]
    links = build_related_terms(token=TEST_TOKEN, query="tax", terms=terms)
    labels = [l["label"] for l in links]
    assert labels[0] == "tax"  # the exact single-word term (all words)
    # Partial tier follows, doc_count order (25k > 4 > 3).
    assert labels[1:] == ["Health Information Tax", "Income Tax Bill"]


def test_related_terms_ignore_words_every_title_has() -> None:
    terms = [
        ("Income Tax (Amendment) Bill", "income tax amendment bill", 9),
        ("Civil Law (Amendment) Bill", "civil law amendment bill", 5),
    ]
    assert build_related_terms(
        token=TEST_TOKEN, query="Penal Code (Amendment) Bill", terms=terms) == []
    assert [l["label"] for l in build_related_terms(
        token=TEST_TOKEN, query="Income Tax Bill", terms=terms)] == [
            "Income Tax (Amendment) Bill"]

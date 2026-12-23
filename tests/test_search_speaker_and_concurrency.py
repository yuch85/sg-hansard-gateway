"""/search keeps speakers apart in the cache and asks SPRS and Pair together."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import respx
from fastapi.testclient import TestClient

from hansard_gateway.auth import TEST_TOKEN

SPRS = "https://sprs.parl.gov.sg/search/searchResult"
PAIR = "https://search.pair.gov.sg/api/v1/search"


def _row(report_id: str) -> dict[str, Any]:
    return {
        "reportId": report_id,
        "title": f"Title {report_id}",
        "sittingDate": "12-1-2026",
        "reportVersion": "sprs3",
        "reportType": "oral-answer",
        "maxResult": "1",
    }


def _get(client: TestClient, query: str) -> httpx.Response:
    return client.get(f"/a/{TEST_TOKEN}/search?format=json&{query}")


def test_searches_that_differ_only_by_speaker_do_not_share_results(
    client_with_index: TestClient,
) -> None:
    def sprs(request: httpx.Request) -> httpx.Response:
        speaker = json.loads(request.content)["mpName"]
        return httpx.Response(200, json=[_row({"Tan": "tan-1", "Lee": "lee-1"}[speaker])])

    with respx.mock:
        respx.post(SPRS).mock(side_effect=sprs)
        respx.post(PAIR).respond(201, json={"searchResults": []})
        tan, lee, tan_again = (
            [h["link_id"] for h in _get(client_with_index, f"q=housing&speaker={name}").json()["hits"]]
            for name in ("Tan", "Lee", "Tan")
        )
    assert tan == tan_again == ["tan-1"]
    assert lee == ["lee-1"]


def test_pair_is_asked_before_sprs_has_answered(client_with_index: TestClient) -> None:
    pair_asked = asyncio.Event()

    async def sprs(request: httpx.Request) -> httpx.Response:
        await asyncio.wait_for(pair_asked.wait(), timeout=2)
        return httpx.Response(200, json=[_row("sprs-1")])

    async def pair(request: httpx.Request) -> httpx.Response:
        pair_asked.set()
        return httpx.Response(
            201, json={"searchResults": [{"id": "pair-1", "title": "From Pair"}]})

    with respx.mock:
        respx.post(SPRS).mock(side_effect=sprs)
        respx.post(PAIR).mock(side_effect=pair)
        response = _get(client_with_index, "q=concurrent")
    assert response.status_code == 200
    assert [h["link_id"] for h in response.json()["hits"]] == ["pair-1", "sprs-1"]


def test_sprs_failure_returns_502_without_waiting_for_pair(client_with_index: TestClient) -> None:
    pair_finished = False

    async def pair(request: httpx.Request) -> httpx.Response:
        nonlocal pair_finished
        await asyncio.sleep(30)
        pair_finished = True
        return httpx.Response(201, json={"searchResults": []})

    with respx.mock:
        respx.post(SPRS).respond(504, json={})
        respx.post(PAIR).mock(side_effect=pair)
        response = _get(client_with_index, "q=down")
    assert response.status_code == 502
    assert not pair_finished

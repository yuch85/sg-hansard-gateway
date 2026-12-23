"""The /report route over old debates: names, numbers and the title fallback."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import respx
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from hansard_gateway.auth import TEST_TOKEN

UPSTREAM_BASE = "https://sprs.parl.gov.sg/search"
FIXTURES = Path(__file__).parent / "fixtures" / "old_debates"
INDEPENDENCE_ID = "006_19651222_S0002_T0005"
EVIDENCE_ID = "021_20120214_S0003_T0002"


def _payload(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _client_report(client: TestClient, name: str, report_id: str, route: str) -> Any:
    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/getHansardTopic").respond(json=_payload(name))
        return client.get(f"/a/{TEST_TOKEN}/report/{report_id}{route}")


def test_report_route_json_names_and_locators(client_with_index: TestClient) -> None:
    response = _client_report(
        client_with_index, "independence_bill_19651222.json",
        INDEPENDENCE_ID, "?format=json",
    )
    data = response.json()
    assert data["parser_version"] == "sprs-2.0"
    assert data["date"] == "1965-12-22"
    speech = data["speeches"][1]
    assert speech["speaker_original"] == "The Prime Minister"
    assert speech["speaker_name"] == "Mr Lee Kuan Yew"
    assert speech["speaker_basis"] == "stated"
    assert speech["locators"][0] == {"kind": "column", "number": 451, "paragraph": 0}
    assert speech["cite_url"].endswith(f"/report/{INDEPENDENCE_ID}#speech-2")


def test_report_route_html_shows_name_and_numbers(client_with_index: TestClient) -> None:
    response = _client_report(
        client_with_index, "evidence_bill_20120214.json", EVIDENCE_ID, "",
    )
    assert response.status_code == 200
    page = BeautifulSoup(response.text, "lxml")
    headings = [h.get_text(" ", strip=True) for h in page.select("article.speech h3")]
    assert "Mr Hri Kumar Nair (continued, speaker inferred)" in headings
    assert "Mr K Shanmugam" in headings
    assert "[Page 1128]" in page.get_text(" ", strip=True)
    toc = [a.get_text(" ", strip=True) for a in page.select("nav.toc a")]
    assert any("Mr Hri Kumar Nair (continued, speaker inferred)" in entry for entry in toc)


def test_report_route_html_adds_name_to_a_role_only_label(client_with_index: TestClient) -> None:
    response = _client_report(
        client_with_index, "independence_bill_19651222.json",
        INDEPENDENCE_ID, "",
    )
    page = BeautifulSoup(response.text, "lxml")
    headings = [h.get_text(" ", strip=True) for h in page.select("article.speech h3")]
    assert "The Prime Minister (Mr Lee Kuan Yew)" in headings
    text = _client_report(
        client_with_index, "independence_bill_19651222.json",
        INDEPENDENCE_ID, "?format=text",
    ).text
    assert "== The Prime Minister (Mr Lee Kuan Yew) ==" in text


def test_title_falls_back_to_the_index(token_store, tmp_path: Path) -> None:
    import hansard_gateway.auth as auth_mod
    from hansard_gateway.index.build import build_index
    from hansard_gateway.index.loader import IndexService
    from hansard_gateway.main import create_app

    payload = _payload("independence_bill_19651222.json")
    payload["htmlContent"] = re.sub(
        r'<meta name="Title"[^>]*>', "",
        re.sub(r"(Title:</font></td><td[^>]*><font size=\"2\">)[^<]*", r"\1",
               payload["htmlContent"]),
    )
    target = tmp_path / "index.db"
    build_index([{
        "report_id": INDEPENDENCE_ID, "link_id": INDEPENDENCE_ID, "sitting_date": "1965-12-22",
        "title": "Republic of Singapore Independence Bill", "report_type": "bill",
        "speaker": None,
    }], target)
    auth_mod._store = token_store
    client = TestClient(create_app(index_override=IndexService(path=target)))
    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/getHansardTopic").respond(json=payload)
        data = client.get(f"/a/{TEST_TOKEN}/report/{INDEPENDENCE_ID}?format=json").json()
    assert data["title"] == "Republic of Singapore Independence Bill"

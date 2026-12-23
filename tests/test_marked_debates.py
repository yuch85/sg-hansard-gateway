"""October 2003 to April 2011 debates: nothing lost, continued turns named.

Drives ``parse_topic`` and the ``/report`` route with trimmed real payloads: the
7 March 2006 Committee of Supply (Ministry of Health) and the 11 April 2011
assents to Bills.
"""

from __future__ import annotations

import collections
import json
import re
from pathlib import Path
from typing import Any

import pytest
import respx
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.models import HansardReport
from hansard_gateway.sprs.names import display_name
from hansard_gateway.sprs.payload import from_result_html, parse_topic

UPSTREAM_BASE = "https://sprs.parl.gov.sg/search"
FIXTURES = Path(__file__).parent / "fixtures" / "old_debates"
HEALTH = "committee_of_supply_health_20060307.json"
HEALTH_ID = "007_20060307_S0003_T0005"
ASSENTS = "assents_to_bills_20110411.json"
ASSENTS_ID = "031_20110411_S0002"
SPEAKER_MARKER = re.compile(r"<!--\s*MP_NAME:")
COLUMN_LINE = re.compile(r"Column(?: No)?\s*:\s*\d+")


def _payload(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _report(name: str, report_id: str) -> HansardReport:
    return parse_topic(
        from_result_html(_payload(name), source_url="https://sprs.example/x"),
        report_id=report_id,
    )


@pytest.fixture(scope="module")
def health() -> HansardReport:
    return _report(HEALTH, HEALTH_ID)


def _letters(text: str) -> collections.Counter[str]:
    return collections.Counter("".join(text.split()))


def _letters_in_page(html: str) -> collections.Counter[str]:
    """Visible non-space characters of a payload, minus its metadata table and head."""
    soup = BeautifulSoup(html, "lxml")
    for node in soup(["head", "script", "style"]):
        node.decompose()
    for table in soup.find_all("table"):
        if table.find(string=re.compile("Parliament No:")):
            table.decompose()
            break
    return _letters(soup.get_text(" ").replace("\xa0", " "))


@pytest.mark.parametrize(
    ("name", "report_id", "left_out"),
    [
        (HEALTH, HEALTH_ID, "Column: 1227"),
        (ASSENTS, ASSENTS_ID, "ASSENTS TO BILLS PASSED"),
    ],
)
def test_every_character_appears_once(name: str, report_id: str, left_out: str) -> None:
    """Only the heading and the column line before the first speaker are left out."""
    report = _report(name, report_id)
    kept = _letters(" ".join(p for s in report.speeches for p in s.paragraphs))
    page = _letters_in_page(_payload(name)["htmlContent"])
    assert kept - page == collections.Counter()
    assert page - kept == _letters(left_out)


def test_one_speech_per_marker_so_numbering_holds(health: HansardReport) -> None:
    markers = len(SPEAKER_MARKER.findall(_payload(HEALTH)["htmlContent"]))
    assert [s.sequence for s in health.speeches] == list(range(1, markers + 1))
    assert [s.speaker_original for s in health.speeches] == [
        "Dr Tan Sze Wee", "Mr Abdullah Tarmugi", None, "Mr Khaw Boon Wan", None,
    ]


def test_text_after_a_column_line_is_restored(health: HansardReport) -> None:
    pathology = health.speeches[0].paragraphs
    at = pathology.index("Column: 1261")
    assert pathology[at + 1].startswith("note in the Ministry of Health's budget estimates")
    assert health.speeches[4].paragraphs[-1].startswith('unnecessary "one Singaporean')


def test_column_lines_stay_in_the_paragraphs_and_become_locators(health: HansardReport) -> None:
    first = health.speeches[0]
    assert "Column: 1261" in first.paragraphs
    assert [(l.kind, l.number, l.paragraph) for l in first.locators] == [
        ("column", 1227, 0), ("column", 1261, first.paragraphs.index("Column: 1261")),
    ]
    resumed = health.speeches[2]
    assert [(l.number, resumed.paragraphs[l.paragraph]) for l in resumed.locators] == [
        (1261, "Sitting resumed at 3.15 pm"), (1262, "Column: 1262"), (1262, "Column: 1262"),
    ]


def test_turn_after_a_page_break_continues_the_speaker(health: HansardReport) -> None:
    khaw, continued = health.speeches[3], health.speeches[4]
    assert khaw.speaker_basis == "stated"
    assert (continued.speaker_original, continued.speaker_name, continued.speaker_role) == (
        None, "Mr Khaw Boon Wan", None,
    )
    assert continued.speaker_basis == "continued"
    assert display_name(continued) == "Mr Khaw Boon Wan (continued, speaker inferred)"
    assert continued.paragraphs[0].startswith("Quietly and unglamorously")


def test_procedure_after_a_page_break_stays_unnamed(health: HansardReport) -> None:
    resumed = health.speeches[2]
    assert resumed.paragraphs[0] == "Sitting resumed at 3.15 pm"
    assert (resumed.speaker_original, resumed.speaker_name, resumed.speaker_basis) == (None, None, None)


def test_a_chair_label_inside_a_marker_is_not_renamed(health: HansardReport) -> None:
    chair = health.speeches[1]
    assert chair.speaker_original == "Mr Abdullah Tarmugi"
    assert chair.paragraphs[0].startswith("The Chairman: Order.")


def test_text_before_the_first_marker_is_a_turn_of_its_own() -> None:
    report = _report(ASSENTS, ASSENTS_ID)
    assert len(report.speeches) == 1
    (turn,) = report.speeches
    assert (turn.speaker_original, turn.speaker_basis) == (None, None)
    assert turn.paragraphs[0].startswith("The following Bills were assented to")
    assert turn.paragraphs[-1] == "Parliament of Singapore"


def test_header_fields(health: HansardReport) -> None:
    assert health.title == "HEAD O - MINISTRY OF HEALTH"
    assert health.date.isoformat() == "2006-03-07"
    assert health.sitting_no == "8"


def test_report_route_names_continued_turn_and_numbers(client_with_index: TestClient) -> None:
    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/getHansardTopic").respond(json=_payload(HEALTH))
        data = client_with_index.get(
            f"/a/{TEST_TOKEN}/report/{HEALTH_ID}?format=json"
        ).json()
        page = client_with_index.get(f"/a/{TEST_TOKEN}/report/{HEALTH_ID}")
    continued = data["speeches"][4]
    assert continued["speaker_original"] is None
    assert continued["speaker_name"] == "Mr Khaw Boon Wan"
    assert continued["speaker_basis"] == "continued"
    assert continued["locators"][0] == {"kind": "column", "number": 1262, "paragraph": 0}
    soup = BeautifulSoup(page.text, "lxml")
    headings = [h.get_text(" ", strip=True) for h in soup.select("article.speech h3")]
    assert "Mr Khaw Boon Wan (continued, speaker inferred)" in headings
    text = soup.get_text(" ", strip=True)
    assert "Column: 1261" in text
    assert "[Column 1261] Column: 1261" not in text

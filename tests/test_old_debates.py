"""Old debates (1955 to 2003, October 2011 to August 2012) split into named turns.

Drives ``parse_topic`` and the ``/report`` route with trimmed real payloads:
the 22 December 1965 Independence Bill and the 14 February 2012 Evidence
(Amendment) Bill. The October 2003 to April 2011 format and the post-2012
format must keep their digest and numbering.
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
from hansard_gateway.sprs.payload import PARSER_VERSION, from_result_html, parse_topic

UPSTREAM_BASE = "https://sprs.parl.gov.sg/search"
FIXTURES = Path(__file__).parent / "fixtures"
INDEPENDENCE_ID = "006_19651222_S0002_T0005"
EVIDENCE_ID = "021_20120214_S0003_T0002"

#: Digest and speech count of the two modern fixtures before the parser change.
UNCHANGED = {
    "topic_20041019_saf.json": (
        "037_20041019_S0004_T0023", 5,
        "cd06f80c472850c20945f7d7d3216da636e84647de8206563299b30d86a5adc9",
    ),
    "topic_20250108_bill742.json": (
        "bill-742", 41,
        "7cecfb2933bb144931e390e7d43d3f85dd5ca156d69a22e6397868e758b9f3a2",
    ),
}
MARKER = re.compile(r"(?:Column|Page)\s*:?\s*\d+")


def _payload(name: str) -> dict[str, Any]:
    raw = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return raw.get("resultHTML", raw)


def _report(name: str, report_id: str) -> HansardReport:
    return parse_topic(
        from_result_html(_payload(name), source_url="https://sprs.example/x"),
        report_id=report_id,
    )


@pytest.fixture(scope="module")
def independence() -> HansardReport:
    return _report("old_debates/independence_bill_19651222.json", INDEPENDENCE_ID)


@pytest.fixture(scope="module")
def evidence() -> HansardReport:
    return _report("old_debates/evidence_bill_20120214.json", EVIDENCE_ID)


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
    for line in soup.find_all("p", class_="column"):
        line.decompose()
    text = MARKER.sub(" ", soup.get_text(" ").replace("\xa0", " "))
    return _letters(text)


@pytest.mark.parametrize(
    ("name", "report_id", "heading"),
    [
        ("old_debates/independence_bill_19651222.json", INDEPENDENCE_ID,
         "REPUBLIC OF SINGAPORE INDEPENDENCE BILL"),
        ("old_debates/evidence_bill_20120214.json", EVIDENCE_ID, "Evidence (Amendment) Bill"),
        ("old_debates/isa_bill_19890125.json", "006_19890125_S0002_T0003", ""),
        ("old_debates/committee_of_supply_20120302.json", "008_20120302_S0004_T0005",
         "Committee of Supply \u2212 Head Q (Ministry of Information, Communications and the Arts)"),
    ],
)
def test_every_character_appears_once(name: str, report_id: str, heading: str) -> None:
    """Nothing is lost or repeated; only the heading the title already holds is left out."""
    report = _report(name, report_id)
    kept = _letters(" ".join(p for s in report.speeches for p in s.paragraphs))
    page = _letters_in_page(_payload(name)["htmlContent"])
    assert kept - page == collections.Counter()
    assert page - kept == _letters(heading)


def test_independence_bill_separates_prime_minister_from_speaker(
    independence: HansardReport,
) -> None:
    turns = [(s.speaker_original, s.speaker_name, s.speaker_role) for s in independence.speeches]
    assert ("The Prime Minister", "Mr Lee Kuan Yew", "Prime Minister") in turns
    assert ("Mr Speaker", "Mr A. P. Rajah", "Mr Speaker") in turns
    assert len(independence.speeches) == 19
    for speech in independence.speeches:
        if speech.speaker_original == "Mr Speaker":
            assert "The Prime Minister" not in speech.paragraphs[0].split(":")[0]


def test_independence_bill_header_fields(independence: HansardReport) -> None:
    assert independence.title == "REPUBLIC OF SINGAPORE INDEPENDENCE BILL"
    assert independence.date.isoformat() == "1965-12-22"
    assert independence.topic_type == "BILLS"
    assert independence.parser_version == PARSER_VERSION == "sprs-2.0"


def test_quotation_stays_in_the_speech(independence: HansardReport) -> None:
    prime_minister = independence.speeches[1]
    assert prime_minister.paragraphs[-1].endswith(
        'I beg to move, "That the Bill be now read a Second time."'
    )
    assert independence.speeches[8].paragraphs == [
        'Mr Speaker: I will now put the Question again, "That the Bill be now read a Second time."'
    ]


def test_chair_note_is_not_speech(independence: HansardReport, evidence: HansardReport) -> None:
    for report, note in ((independence, "[Mr Speaker in the Chair]"),
                         (evidence, "[Mr Deputy Speaker (Mr Charles Chong) in the Chair]")):
        holders = [s for s in report.speeches if note in s.paragraphs]
        assert holders
        assert all(s.speaker_original is None and s.speaker_basis is None for s in holders)
        assert not any(note in p for s in report.speeches if s.speaker_basis for p in s.paragraphs)


def test_column_cut_sentence_is_rejoined_and_numbered(independence: HansardReport) -> None:
    opening = independence.speeches[1]
    assert "the contents of this Bill in some detail" in opening.paragraphs[0]
    assert [(l.kind, l.number, l.paragraph) for l in opening.locators] == [
        ("column", 451, 0), ("column", 452, 0),
    ]
    assert not any(MARKER.fullmatch(p) for s in independence.speeches for p in s.paragraphs)


def test_evidence_bill_names_without_inventing_roles(evidence: HansardReport) -> None:
    assert evidence.title == "Evidence (Amendment) Bill"
    assert evidence.date.isoformat() == "2012-02-14"
    shanmugam = next(s for s in evidence.speeches if s.speaker_original == "Mr K Shanmugam")
    assert (shanmugam.speaker_name, shanmugam.speaker_role) == ("Mr K Shanmugam", None)
    lee = next(s for s in evidence.speeches if s.speaker_name == "Mr Desmond Lee")
    assert lee.speaker_role is None
    assert lee.speaker_original == "Mr Desmond Lee (Jurong)"
    assert lee.speaker_basis == "stated"


def test_evidence_bill_quotation_and_continued_turn(evidence: HansardReport) -> None:
    lee = next(s for s in evidence.speeches if s.speaker_name == "Mr Desmond Lee")
    assert any(p.startswith('"The significance of these questions') for p in lee.paragraphs)
    continued = [s for s in evidence.speeches if s.speaker_basis == "continued"]
    assert [(s.speaker_original, s.speaker_name, display_name(s)) for s in continued] == [
        (None, "Mr Hri Kumar Nair", "Mr Hri Kumar Nair (continued, speaker inferred)"),
    ]


def test_evidence_bill_page_locators(evidence: HansardReport) -> None:
    shanmugam = evidence.speeches[1]
    assert [(l.kind, l.number) for l in shanmugam.locators] == [("page", 1127), ("page", 1128)]
    assert shanmugam.locators[0].paragraph == 0
    assert "Page: 1128" not in " ".join(shanmugam.paragraphs)


def test_stage_direction_is_not_part_of_a_speech() -> None:
    report = _report("old_debates/isa_bill_19890125.json", "006_19890125_S0002_T0003")
    lee, direction, speaker = report.speeches[:3]
    assert lee.speaker_name == "Dr Lee Siew-Choh"
    assert "Mr Peter Sung stood up." not in lee.paragraphs
    assert (direction.speaker_basis, direction.paragraphs) == (None, ["Mr Peter Sung stood up."])
    assert speaker.speaker_basis == "stated"


def test_chairman_with_a_bold_label_outside_the_member_span_is_a_new_speaker() -> None:
    report = _report("old_debates/committee_of_supply_20120302.json", "008_20120302_S0004_T0005")
    assert [s.speaker_original for s in report.speeches] == [
        "Ms Low Yen Ling", "The Chairman", "Assoc Prof Dr Yaacob Ibrahim",
    ]
    assert "Chairman" not in " ".join(report.speeches[0].paragraphs)


def test_digest_is_the_paragraph_join(independence: HansardReport) -> None:
    import hashlib

    joined = "\n".join(p for s in independence.speeches for p in s.paragraphs)
    assert independence.transcript_sha256 == hashlib.sha256(joined.encode()).hexdigest()


@pytest.mark.parametrize("name", sorted(UNCHANGED))
def test_other_formats_keep_digest_and_numbering(name: str) -> None:
    report_id, count, digest = UNCHANGED[name]
    report = _report(name, report_id)
    assert report.transcript_sha256 == digest
    assert [s.sequence for s in report.speeches] == list(range(1, count + 1))
    assert report.parser_version == PARSER_VERSION


def _without(html: str, pattern: str, replacement: str) -> dict[str, Any]:
    return {"htmlContent": re.sub(pattern, replacement, html, count=1)}


def test_date_falls_back_to_the_report_id() -> None:
    html = _payload("old_debates/independence_bill_19651222.json")["htmlContent"]
    stripped = _without(html, r"<td[^>]*><font size=\"2\">22-12-1965</font></td>", "<td></td>")
    stripped = _without(stripped["htmlContent"], r'<meta name="Sit_Date"[^>]*>', "")
    report = parse_topic(from_result_html(stripped, source_url="x"), report_id=INDEPENDENCE_ID)
    assert report.date.isoformat() == "1965-12-22"


def test_no_date_anywhere_is_an_error_never_year_one() -> None:
    html = _payload("old_debates/independence_bill_19651222.json")["htmlContent"]
    stripped = _without(html, r"22-12-1965", "")
    stripped = _without(stripped["htmlContent"], r'<meta name="Sit_Date"[^>]*>', "")
    with pytest.raises(ValueError, match="sitting date"):
        parse_topic(from_result_html(stripped, source_url="x"), report_id="bill-1")


def _oldest(*lines: str) -> list[tuple[str | None, str | None, str]]:
    html = "<html><body>" + "".join(f"<br><br>{line}" for line in lines) + "</body></html>"
    report = parse_topic(
        from_result_html({"htmlContent": html}, source_url=""),
        report_id="015_19830317_S0002_T0006")
    return [(s.speaker_name, s.speaker_basis, s.paragraphs[0]) for s in report.speeches]


_MR_A = "<!-- Mr A Tan --><b>Mr A Tan:</b> Sir, I beg leave to withdraw."


def test_a_printed_list_after_a_decision_is_nobodys_speech() -> None:
    turns = _oldest(
        _MR_A, "Amendment by leave, withdrawn.", "7.00 p.m.",
        "<pre>The following amendments stood on the Order Paper</pre>")
    assert {(name, basis) for name, basis, _ in turns[1:]} == {(None, None)}


@pytest.mark.parametrize("line", [
    "4.27 p.m, until 5.00 p.m.", "until 5.30 p.m.", "Head L (cont.) -", "Head L - (cont.)",
    "Debate in Committee of Supply resumed.", "Resumption of debate on Question,",
])
def test_a_procedural_line_is_not_a_continued_speech(line: str) -> None:
    assert _oldest(_MR_A, "[Mr Speaker in the Chair]", line)[-1][:2] == (None, None)


def test_a_speech_resumes_after_the_clock() -> None:
    turns = _oldest(_MR_A, "4.30 p.m.", "Sir, my second point is this.")
    assert turns[-1] == ("Mr A Tan", "continued", "Sir, my second point is this.")


@pytest.mark.parametrize("line", [
    "Question on the amendment put, and negatived.",
    'Question, "That the words be there added," put, and agreed to.',
    "Original Question, as amended, again proposed.",
    "Amendment accordingly negatived.",
    "The following amendment stood in the name of Mr Ng -",
])
def test_the_clerks_record_is_nobodys_speech(line: str) -> None:
    assert _oldest(_MR_A, line)[-1] == (None, None, line)


def test_the_chair_putting_the_question_stays_the_chairs() -> None:
    line = 'The Question is, "That the words be there added."'
    assert len(_oldest(_MR_A, line)) == 1

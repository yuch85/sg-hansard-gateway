"""Readable parts of a long report, through the /report route."""

from __future__ import annotations

import re
from datetime import date
from html import unescape

import pytest

from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.models import HansardReport, Speech
from hansard_gateway.render.parts import clean_paragraph, split_report

LONG_ID = "bill-9001"
SHORT_ID = "bill-9002"


def _report(report_id: str, speeches: list[Speech]) -> HansardReport:
    return HansardReport(
        report_id=report_id, date=date(2020, 1, 1), title="Test Bill",
        topic_type="BILLS", source_url="https://sprs.parl.gov.sg/search/#/topic?reportid=x",
        volume=None, parliament_no=None, session_no=None, sitting_no=None,
        speeches=speeches, transcript_sha256="x",
    )


def _speech(n: int, paragraphs: list[str]) -> Speech:
    return Speech(
        sequence=n, speaker_original=f"Mr Member {n}", speaker_name=None,
        speaker_role=None, paragraphs=paragraphs,
    )


def _many(count: int) -> HansardReport:
    return _report(LONG_ID, [_speech(i, [f"Remark {i}. " + "x" * 400]) for i in range(1, count + 1)])


def _one_huge_speech() -> HansardReport:
    return _report(LONG_ID, [
        _speech(1, ["Opening."]),
        _speech(2, [f"Para {i}. " + "y" * 900 for i in range(90)]),
        _speech(3, ["Closing."]),
    ])


def _serve(client, report: HansardReport, query: str = "") -> object:
    cache = client.app.state.cache
    cache.set(key=cache.report_key(report_id=report.report_id), value=report)
    return client.get(f"/a/{TEST_TOKEN}/report/{report.report_id}{query}")


@pytest.mark.parametrize("make", [lambda: _many(300), _one_huge_speech])
def test_parts_hold_every_paragraph_once_in_order(make) -> None:
    report = make()
    parts = split_report(report)
    assert len(parts) > 1
    seen = [
        (s.speech.sequence, p) for part in parts for s in part.slices
        for p in s.speech.paragraphs[s.start:s.end]
    ]
    assert seen == [(s.sequence, p) for s in report.speeches for p in s.paragraphs]


def test_long_speech_continues_across_parts(client_with_index) -> None:
    report = _one_huge_speech()
    parts = split_report(report)
    second = parts[1].slices[0]
    assert second.speech.sequence == 2 and second.continued
    body = _serve(client_with_index, report, "?part=2").text
    assert "speech 2, Mr Member 2 (continued)" in body
    assert 'id="speech-2"' not in body


def test_full_page_of_long_report_links_every_part_and_cites_every_speech(client_with_index) -> None:
    report = _many(300)
    body = _serve(client_with_index, report).text
    n = len(split_report(report))
    assert f"This report is long. Read it in {n} parts." in body
    assert body.count("?part=") >= n
    assert 'class="toc"' not in body
    assert len(re.findall(r'<p class="cite">Cite speech \d+ ', body)) == 300
    assert 'id="speech-300"' in body


def test_part_page_cites_every_speech_and_cite_opens_the_plain_address(client_with_index) -> None:
    report = _many(300)
    part = split_report(report)[1]
    body = _serve(client_with_index, report, "?part=2").text
    hrefs = dict(re.findall(r'Cite speech (\d+) \([^)]*\): <a href="([^"]+)"', body))
    assert set(hrefs) == {str(s.speech.sequence) for s in part.slices}
    for n, href in hrefs.items():
        assert href.endswith(f"/report/{LONG_ID}#speech-{n}")
    assert 'class="toc"' in body and "Previous part" in body and "Next part" in body
    assert f'/report/{LONG_ID}">Full report' in body


def test_short_report_has_no_part_links_and_part_is_unknown(client_with_index) -> None:
    report = _report(SHORT_ID, [_speech(1, ["Short."]), _speech(2, ["Also short."])])
    r = _serve(client_with_index, report)
    assert "?part=" not in r.text and "Read it in" not in r.text
    assert 'class="toc"' in r.text
    assert 'Cite speech 2 (Mr Member 2): <a href=' in r.text
    assert _serve(client_with_index, report, "?part=2").status_code == 422


def test_unknown_part_is_422_with_link_to_the_report(client_with_index) -> None:
    r = _serve(client_with_index, _many(300), "?part=99")
    assert r.status_code == 422
    assert f"/report/{LONG_ID}" in unescape(r.text)


def test_json_and_text_keep_markers_html_drops_them(client_with_index) -> None:
    report = _report(SHORT_ID, [_speech(1, ["(proc text) : Hello."])])
    html = _serve(client_with_index, report).text
    assert "(proc text)" not in html and "Hello." in html
    assert "(proc text) : Hello." in _serve(client_with_index, report, "?format=json").text.replace("\\u003a", ":")
    assert "(proc text) : Hello." in _serve(client_with_index, report, "?format=text").text
    assert clean_paragraph("(proc text) : Hello.") == "Hello."

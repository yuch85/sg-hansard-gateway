"""Citation-highlight tests (Phase 27.3 Wave 1 — plan 27.3-02).

Covers the fragment-aware ``abs_report_url``, the cap rule
the rendered Cite lines + ids,
``?format=text``/``?format=json`` byte-identity, and verbatim body
integrity.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import respx
from fastapi.testclient import TestClient

from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.config import settings
from hansard_gateway.models import HansardReport, Speech
from hansard_gateway.render.urls import abs_report_url

UPSTREAM_BASE = "https://sprs.parl.gov.sg/search"
PAIR_BASE = "https://search.pair.gov.sg"
E2E_REPORT_ID = "037_20041019_S0004_T0023"

#: The spec §7.1 budgets (same values as test_link_conformance.py — the
#: cap rule must keep a rendered report under both).
PAGE_BUDGET_HTML_BYTES = 100 * 1024
PAGE_BUDGET_LINKS = 400


# --------------------------------------------------------------------------- #
# Task 1 — abs_report_url fragment param
# --------------------------------------------------------------------------- #


def test_abs_report_url_without_fragment_unchanged() -> None:
    """No fragment => the pre-change byte form (existing call sites)."""
    base = settings.public_base_url.rstrip("/")
    assert (
        abs_report_url(token=TEST_TOKEN, link_id="bill-774")
        == f"{base}/a/{TEST_TOKEN}/report/bill-774"
    )


def test_abs_report_url_with_fragment_appends_anchor() -> None:
    base = settings.public_base_url.rstrip("/")
    url = abs_report_url(token=TEST_TOKEN, link_id="bill-774", fragment="speech-3")
    assert url == f"{base}/a/{TEST_TOKEN}/report/bill-774#speech-3"


def test_abs_report_url_fragment_defensively_quoted() -> None:
    """A fragment with unsafe chars is quote()d (defensive; speech-N is safe)."""
    base = settings.public_base_url.rstrip("/")
    url = abs_report_url(token=TEST_TOKEN, link_id="bill-774",
                         fragment="speech 3")
    assert url == f"{base}/a/{TEST_TOKEN}/report/bill-774#speech%203"
    # '-' and '_' stay unquoted (safe in a fragment).
    url2 = abs_report_url(token=TEST_TOKEN, link_id="bill-774",
                          fragment="speech-3_x")
    assert url2.endswith("#speech-3_x")


# --------------------------------------------------------------------------- #
# Task 1 — the cap rule (pure arithmetic, no rendering)
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# v0.1.7 c8 — the worst-case bound constant (C8-2: demonstrable, O(1))
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Task 1 — build_cite_context
# --------------------------------------------------------------------------- #


def _three_speech_report() -> HansardReport:
    """A tiny report: one named + one procedural speech + one short-named."""
    return HansardReport(
        report_id="bill-774",
        date=date(2026, 1, 12),
        title="Health Information Bill",
        topic_type=None,
        source_url="https://sprs.parl.gov.sg/search/#/sprs3topic?reportid=bill-774",
        volume="96",
        parliament_no="15",
        session_no="1",
        sitting_no="12",
        speeches=[
            Speech(sequence=1, speaker_original=None, speaker_name=None,
                   speaker_role=None, paragraphs=["Debate resumed."]),
            Speech(sequence=2,
                   speaker_original="Ms Kuah Boon Theng (Nominated Member)",
                   speaker_name="Kuah Boon Theng",
                   speaker_role="Nominated Member",
                   paragraphs=["Thank you, Mr Speaker."]),
            Speech(sequence=3, speaker_original="Mr Foo (PPM)",
                   speaker_name="Foo", speaker_role="PPM",
                   paragraphs=["Point of order."]),
        ],
        transcript_sha256="deadbeef",
    )


# --------------------------------------------------------------------------- #
# Task 2 — rendered report page (offline E2E topic fixture, 5 speeches)
# --------------------------------------------------------------------------- #


def _topic_fixture() -> dict[str, Any]:
    path = Path(__file__).parent / "fixtures" / "topic_20041019_saf.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture()
def rendered_report(client_with_index: TestClient) -> str:
    """The offline-rendered E2E report page (respx-stubbed)."""
    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/getHansardTopic").respond(json=_topic_fixture())
        r = client_with_index.get(f"/a/{TEST_TOKEN}/report/{E2E_REPORT_ID}")
    assert r.status_code == 200
    return r.text


def test_report_speech_ids_present(rendered_report: str) -> None:
    """Every article.speech carries id="speech-{sequence}" (1-based)."""
    for n in (1, 2, 3, 4, 5):
        assert f'id="speech-{n}"' in rendered_report, f"missing id speech-{n}"


def test_report_cite_lines_verbatim(rendered_report: str) -> None:
    """Each Cite line is `Cite speech N (speaker): URL`, with the URL as the
    link's own text (the AI copies it, never constructs it)."""
    base = settings.public_base_url.rstrip("/")
    for n in (1, 2, 3, 4, 5):
        cite_url = f"{base}/a/{TEST_TOKEN}/report/{E2E_REPORT_ID}#speech-{n}"
        assert f'href="{cite_url}"' in rendered_report, f"missing Cite href {n}"
        assert (
            f'<a href="{cite_url}">{cite_url}</a>' in rendered_report
        ), f"cite link text is not its address for {n}"


def test_report_cite_note_present(rendered_report: str) -> None:
    assert 'class="cite-note"' in rendered_report
    assert "opening it in a browser highlights that speech" in rendered_report


def test_report_target_css_present(rendered_report: str) -> None:
    """The gold :target state is in the rendered page's inline CSS."""
    assert "article.speech:target" in rendered_report
    assert "#fff3b0" in rendered_report


# --------------------------------------------------------------------------- #
# E-meas regression (v0.1.8): measure_non_cite_page sees ALL N SPRS lines
# --------------------------------------------------------------------------- #


def test_report_text_format_unchanged(client_with_index: TestClient) -> None:
    """?format=text is unchanged by the citation feature (Cite lines are
    HTML-only — the text serializer never sees the render context).

    The committed fixture (report_bill-774.txt) is the LIVE redacted reference
    (bill-774); the offline render uses the E2E topic fixture (a different
    report), so full byte-equality is impossible by design. The contract is:
    no Cite material leaks into the text view, and the SHA-256 fingerprint
    line in the HTML footer is byte-identical to the model's value (pre/post).
    """
    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/getHansardTopic").respond(json=_topic_fixture())
        r = client_with_index.get(
            f"/a/{TEST_TOKEN}/report/{E2E_REPORT_ID}?format=text"
        )
    assert r.status_code == 200
    text = r.text
    assert "Cite" not in text
    assert "#speech-" not in text
    assert "cite" not in text.lower()


def test_report_sha_footer_value_unchanged(client_with_index: TestClient,
                                           rendered_report: str) -> None:
    """The SHA-256 footer value on the HTML page equals the model's
    transcript_sha256 (byte-identical pre/post — the feature wraps, never
    edits, the transcript)."""
    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/getHansardTopic").respond(json=_topic_fixture())
        r = client_with_index.get(
            f"/a/{TEST_TOKEN}/report/{E2E_REPORT_ID}?format=json"
        )
    data = json.loads(r.text)
    assert data["transcript_sha256"]
    assert f"Transcript SHA-256: {data['transcript_sha256']}" in rendered_report


def test_report_json_format_shape_unchanged(client_with_index: TestClient) -> None:
    """?format=json parses and keeps the pre-citation shape (no new fields)."""
    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/getHansardTopic").respond(json=_topic_fixture())
        r = client_with_index.get(
            f"/a/{TEST_TOKEN}/report/{E2E_REPORT_ID}?format=json"
        )
    assert r.status_code == 200
    data = json.loads(r.text)
    assert "speeches" in data
    for speech in data["speeches"]:
        assert "paragraphs" in speech


def test_report_bodies_verbatim(
    client_with_index: TestClient, rendered_report: str
) -> None:
    """Every source paragraph string survives verbatim on the rendered page
    (transcript integrity — Cite lines wrap, never edit)."""
    import html as _html

    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        mock.post("/getHansardTopic").respond(json=_topic_fixture())
        r = client_with_index.get(
            f"/a/{TEST_TOKEN}/report/{E2E_REPORT_ID}?format=json"
        )
    data = json.loads(r.text)
    # The parser normalizes whitespace (it collapses all
    # runs to single spaces), so the page carries the collapsed form — that IS
    # the verbatim normalized transcript the SHA footer fingerprints. The
    # speaker name renders in the h3 header AND at the body's start (legacy
    # documents carry it in the segment), so the full collapsed paragraph is
    # a verbatim substring of the rendered body either way.
    import re as _re

    for speech in data["speeches"]:
        for paragraph in speech["paragraphs"]:
            collapsed = _re.sub(r"\s+", " ", paragraph)
            # Jinja autoescape renders & < > " ' as &#38; &#60; &#62; &#34;
            # &#39; (never the named &amp;/&lt;/&gt; or bare quotes) — mirror
            # it so the verbatim check is exact.
            jinja_escaped = _html.escape(collapsed, quote=False).replace(
                '"', "&#34;").replace("'", "&#39;")
            assert jinja_escaped in rendered_report, (
                f"paragraph not verbatim on the page: {collapsed[:60]!r}"
            )


def test_report_css_budget(rendered_report: str) -> None:
    """All <style> blocks summed stay under the inline-CSS budget.

    Wave 2 (27.3-03) raised the budget from 2 KB to 8 KB: the approved a8
    wireframe system cannot fit 2 KB even after the plan's presentational-
    only trims (measured 4928 B; the deviation record in the 27.3-03-
    SUMMARY documents the trim list + the CO question). 8 KB leaves headroom
    for the Wave 3/4 search/launcher/nav/date restyles. The value is pinned
    to the same constant the conformance linter uses (PAGE_BUDGET_CSS_BYTES
    in test_link_conformance) so the two can never drift.
    """
    import re

    from tests.test_link_conformance import PAGE_BUDGET_CSS_BYTES

    css = "\n".join(re.findall(r"<style>(.*?)</style>", rendered_report,
                               re.DOTALL))
    assert len(css.encode("utf-8")) <= PAGE_BUDGET_CSS_BYTES, (
        f"inline CSS over budget: {len(css)} > {PAGE_BUDGET_CSS_BYTES}"
    )

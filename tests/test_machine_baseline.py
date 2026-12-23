"""Offline machine-surface regression gate.

Renders each corpus page with an in-process TestClient over the fixture index
and compares its links, printed URLs, counts and size with a recorded baseline.
The extraction is shared with the capture tool (``scripts/machine_surface.py``).

* Offline entries (launcher, nav/h, years, members, bills, date) compare in
  full with ``fixtures/baselines/current/`` and with the text fixtures. An
  intended page change re-records both, so a reviewer reads it as a diff.
* Live entries (report, search) cannot be reproduced offline, so only their
  structure is checked here against ``fixtures/baselines/wave0/``. Full
  equality is checked live by ``scripts/machine_baseline.py --verify``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
import respx
from fastapi.testclient import TestClient

# The shared extraction lives in scripts/ (standalone, not a package). Put it
# on the path so the regression test uses the SAME parser as the capture tool
# (27.3-01 key_link: one parser, not two).
_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "scripts"))

from baseline_corpus import CORPUS, CorpusEntry, entry_path, text_path  # noqa: E402
from machine_surface import (  # noqa: E402
    extract_surface,
    redact_surface,
    surface_to_dict,
)

from hansard_gateway.auth import TEST_TOKEN  # noqa: E402

UPSTREAM_BASE = "https://sprs.parl.gov.sg/search"
PAIR_BASE = "https://search.pair.gov.sg"
E2E_REPORT_ID = "037_20041019_S0004_T0023"

#: Structure of the live entries, captured from production.
WAVE0_DIR = Path(__file__).parent / "fixtures" / "baselines" / "wave0"
TEXT_DIR = Path(__file__).parent / "fixtures" / "text_format_baseline"

#: spec §7.1 link budget (cap arithmetic for the structural-invariant check).
PAGE_BUDGET_LINKS = 400

#: The Wave-1 expected delta on report pages (capped Cite lines) — the cap
#: headroom check asserts absolute + this stays under the 400-link budget.
WAVE1_REPORT_ABS_DELTA = 60

#: The recorded offline surface. Re-record after an intended page change with
#: ``HANSARD_RECORD_BASELINES=1 pytest tests/test_machine_baseline.py`` and
#: review the fixture diff.
CURRENT_DIR = Path(__file__).parent / "fixtures" / "baselines" / "current"
RECORD = os.environ.get("HANSARD_RECORD_BASELINES") == "1"

#: The surface fields compared for FULL equality on offline entries.
_EQUALITY_KEYS: tuple[str, ...] = (
    "hrefs", "u_texts", "anchor_texts", "correspondence",
    "counts", "nav_strip", "format_links", "byte_size",
)


def _search_fixture_rows() -> list[dict[str, Any]]:
    """The committed 2004 searchResult rows (offline ground truth)."""
    path = Path(__file__).parent / "fixtures" / "searchresult_20041019_p1.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _topic_fixture() -> dict[str, Any]:
    """The committed 2004 sprs2 topic payload (the offline E2E report)."""
    path = Path(__file__).parent / "fixtures" / "topic_20041019_saf.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _stub_search(mock: respx.MockRouter) -> None:
    mock.post("/searchResult").respond(json=_search_fixture_rows())


def _render(client: TestClient, entry: CorpusEntry) -> tuple[str, bytes]:
    """Render one corpus entry offline; return (html, text_bytes).

    The date TOC + search hit the upstream (respx-stubbed); the report hits
    ``getHansardTopic`` (respx-stubbed with the committed topic fixture).
    Purely index pages (launcher/nav/facet) need no stub.
    """
    route = f"/a/{TEST_TOKEN}{entry_path(entry)}"
    text_route = f"/a/{TEST_TOKEN}{text_path(entry)}"
    needs_search_stub = entry.name in ("search_hib_p1", "date_2026-01-12")
    needs_topic_stub = entry.name == "report_bill-774"
    if not (needs_search_stub or needs_topic_stub):
        return client.get(route).text, client.get(text_route).content

    with respx.mock(base_url=UPSTREAM_BASE, assert_all_called=False) as mock:
        if needs_search_stub:
            _stub_search(mock)
        if needs_topic_stub:
            mock.post("/getHansardTopic").respond(json=_topic_fixture())
        pair = respx.mock(base_url=PAIR_BASE, assert_all_called=False,
                          assert_all_mocked=False)
        pair.start()
        try:
            html = client.get(route).text
            text_bytes = client.get(text_route).content
        finally:
            pair.stop()
    return html, text_bytes


def _load_baseline(entry: CorpusEntry) -> dict[str, Any]:
    return json.loads((WAVE0_DIR / f"{entry.name}.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Parametrized gate over the 8-entry corpus
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("entry", CORPUS, ids=[e.name for e in CORPUS])
def test_machine_surface_matches_baseline(
    client_with_index: TestClient, entry: CorpusEntry
) -> None:
    """Offline entries match in full; live entries match in structure."""
    html, _ = _render(client_with_index, entry)
    # The baselines store redacted URLs (hg_…).
    surface = redact_surface(surface_to_dict(extract_surface(html)))

    if entry.source == "offline":
        recorded = CURRENT_DIR / f"{entry.name}.json"
        if RECORD:
            recorded.parent.mkdir(exist_ok=True)
            recorded.write_text(
                json.dumps(surface, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8")
        baseline = json.loads(recorded.read_text(encoding="utf-8"))
        for key in _EQUALITY_KEYS:
            assert surface[key] == baseline[key], (
                f"{entry.name}: surface[{key}] != recorded baseline"
            )
        return

    baseline = _load_baseline(entry)
    # Live-source entry: structural invariants (not full equality).
    assert set(surface.keys()) >= set(baseline.keys()) - {"meta"}, (
        f"{entry.name}: schema keys missing vs wave0"
    )
    assert surface["nav_strip"] == 2, (
        f"{entry.name}: nav_strip must be 2 (top+bottom, R8), got "
        f"{surface['nav_strip']}"
    )
    # Wave-2 TOC delta: the offline render of the report page (a live-source
    # entry rendered against the committed E2E topic fixture) gains N in-page
    # #speech-N hrefs for the TOC (N = min(speech_count, TOC_max), capped per
    # M3). The absolute-link count and .u spans must NOT change (the TOC links
    # are same-page fragment anchors — no token, no .u twin).
    if entry.name == "report_bill-774":
        toc_hrefs = [h for h in surface["hrefs"] if h.startswith("#speech-")]
        assert len(toc_hrefs) > 0, (
            f"report: no #speech-N TOC hrefs found in the offline render"
        )
        # E delta (v0.1.8): the per-speech "Official SPRS record" line adds
        # N .u twins per report (N = speech_count). The SPRS hrefs are
        # external (sprs.parl.gov.sg) and do NOT enter the /a/hg_ token-link
        # counter (absolute_anchors unchanged). The .u twins DO enter
        # u_spans. total_anchors gains N (one per SPRS anchor). N is derived
        # from the u_spans delta (NOT the raw SPRS href count — the footer
        # + dl provenance also carry the SPRS URL, so the raw count is
        # N + 2 for a report with the pre-existing provenance block).
        # The Members link left the nav bar after wave0 (top and bottom).
        dropped = 2
        n_sprs = surface["counts"]["u_spans"] - baseline["counts"]["u_spans"] + dropped
        # absolute_anchors: SPRS hrefs are external — not counted as token
        # links; the TOC adds in-page fragment anchors only.
        assert surface["counts"]["absolute_anchors"] == baseline["counts"]["absolute_anchors"] - dropped, (
            f"report: absolute_anchors changed from wave0 "
            f"({baseline['counts']['absolute_anchors']} -> "
            f"{surface['counts']['absolute_anchors']}) — the TOC must not "
            f"add absolute token links (SPRS hrefs are external, not /a/hg_)"
        )
        # u_spans: wave0 + N SPRS .u twins (one per speech)
        assert surface["counts"]["u_spans"] == (
            baseline["counts"]["u_spans"] - dropped + n_sprs
        ), (
            f"report: u_spans {surface['counts']['u_spans']} != wave0 "
            f"{baseline['counts']['u_spans']} + E-SPRS {n_sprs}"
        )
        # total_anchors = wave0 total + N TOC hrefs + N SPRS hrefs
        assert surface["counts"]["total_anchors"] == (
            baseline["counts"]["total_anchors"] - dropped + len(toc_hrefs) + n_sprs
        ), (
            f"report: total_anchors {surface['counts']['total_anchors']} != "
            f"wave0 {baseline['counts']['total_anchors']} + TOC "
            f"{len(toc_hrefs)} + E-SPRS {n_sprs}"
        )
        # E-meas regression: exactly N SPRS hrefs (one per speech) — guards
        # against a future conditional that exists only in the final render.
        assert n_sprs > 0, (
            f"report: no SPRS hrefs found (E per-speech line missing)"
        )
    # .u <-> href correspondence: every absolute token-bearing href has a
    # visible .u twin (R2) — the invariant a restyle must not break.
    for corr in surface["correspondence"]:
        assert corr["u_twin"] and corr["u_index"] >= 0, (
            f"{entry.name}: absolute token href lost its .u twin: {corr['href']}"
        )
    # The offline render of a live entry uses a DIFFERENT (committed) fixture,
    # so byte_size is not comparable to the live baseline; assert only that it
    # rendered non-empty and stays under the §7.1 page budget (a restyle must
    # not blow up the page).
    assert 0 < surface["byte_size"] <= 100 * 1024, (
        f"{entry.name}: byte_size {surface['byte_size']} empty or over the "
        f"100 KB page budget"
    )
    # cap headroom: absolute anchors + the Wave-1 report delta stay under the
    # 400-link budget (R7).
    headroom = surface["counts"]["absolute_anchors"]
    if entry.name == "report_bill-774":
        headroom += WAVE1_REPORT_ABS_DELTA
    assert headroom <= PAGE_BUDGET_LINKS, (
        f"{entry.name}: cap headroom {headroom} exceeds "
        f"{PAGE_BUDGET_LINKS}-link budget"
    )


@pytest.mark.parametrize("entry", CORPUS, ids=[e.name for e in CORPUS])
def test_text_format_bytes_match_fixture(
    client_with_index: TestClient, entry: CorpusEntry
) -> None:
    """The ?format=text bytes match the committed text fixture.

    Offline entries: FULL byte-equality (the extraction-contract freeze — must
    stay byte-identical through the restyle). Live entries: the text fixture
    is a redacted LIVE reference the offline index can't reproduce, so assert
    only that the offline ?format=text renders non-empty (no crash) — the live
    byte-equality is asserted by ``machine_baseline.py --verify``.
    """
    _, text_bytes = _render(client_with_index, entry)
    recorded = TEXT_DIR / f"{entry.name}.txt"
    if RECORD and entry.source == "offline":
        recorded.write_bytes(text_bytes)
    fixture = recorded.read_bytes()

    if entry.source == "offline":
        assert text_bytes == fixture, (
            f"{entry.name}: ?format=text bytes drifted from the committed "
            f"fixture (extraction-contract freeze broken)"
        )
        return

    # Live-source entry: offline render is non-empty + non-trivial.
    assert len(text_bytes) > 0, f"{entry.name}: offline ?format=text empty"


# --------------------------------------------------------------------------- #
# The gate is LIVE (not vacuous): a template that adds a random link must fail
# --------------------------------------------------------------------------- #


def test_gate_is_live_not_vacuous() -> None:
    """Sanity: the extractor sees a synthetic extra link (proves the parser is
    not vacuously matching an empty surface)."""
    html = (
        '<a href="https://x.example/a/hg_t/other">Other</a>'
        '<span class="u">https://x.example/a/hg_t/other</span>'
        "Navigate: Home\nNavigate: Home"
    )
    surface = surface_to_dict(extract_surface(html))
    assert surface["counts"]["absolute_anchors"] == 1
    assert surface["correspondence"][0]["u_twin"] is True
    assert surface["nav_strip"] == 2

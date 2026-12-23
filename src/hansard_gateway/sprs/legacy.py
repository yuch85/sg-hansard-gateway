"""sprs2 (pre-2012) topic parser: verbatim transcript extraction.

``resultHTML.htmlContent`` is a full HTML document in one of three formats,
told apart by their markup and split into turns by
:mod:`hansard_gateway.sprs.oldformats`:

* bare text with an inline speaker comment (1955 to September 2003);
* ``<!--MP_NAME:...-->`` comments (October 2003 to April 2011);
* ``hcParagraph`` / ``hcMember`` classes (October 2011 to August 2012).

Metadata comes from the header table, then the ``<meta>`` tags
(``Parl_No``, ``Sess_No``, ``Vol_No``, ``Sit_Date``, ``Sect_Name``, ``Title``),
then the payload.

Verbatim integrity (spec 14, Pitfall 8): only whitespace is collapsed. In the
``MP_NAME`` format ``Column: N`` lines stay in the paragraph text.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from typing import Sequence

from bs4 import BeautifulSoup

from hansard_gateway.models import HansardReport, Speech
from hansard_gateway.sprs import oldformats
from hansard_gateway.sprs.names import split_label
from hansard_gateway.sprs.oldformats import OldTranscript
from hansard_gateway.sprs.payload import TopicPayload, spec_style_id_info

#: Meta-tag keys carrying report metadata.
META_TITLE = "Title"
META_SIT_DATE = "Sit_Date"
META_PARL_NO = "Parl_No"
META_SESS_NO = "Sess_No"
META_VOL_NO = "Vol_No"
META_SECT_NAME = "Sect_Name"


def _meta_map(soup: BeautifulSoup) -> dict[str, str]:
    """Collect ``name``->``content`` from the document's meta tags."""
    return {
        m.get("name"): (m.get("content") or "").strip()
        for m in soup.find_all("meta")
        if m.get("name")
    }


def _transcript_sha256(speeches: Sequence[Speech]) -> str:
    """SHA-256 of the normalized transcript (deterministic join order)."""
    lines = [
        paragraph
        for speech in speeches
        for paragraph in speech.paragraphs
    ]
    normalized = "\n".join(lines)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


#: Markup that tells the October 2011 to August 2012 format apart.
_CLASSED_MARKUP = ("hcParagraph", "hcMember")


def _sitting_date(
    header: dict[str, str], payload: TopicPayload, meta: dict[str, str], report_id: str
) -> date:
    """Sitting date from the header, the meta tags, the payload, then the id."""
    for raw, form in (
        (header.get("sitting_date"), "%d-%m-%Y"),
        (meta.get(META_SIT_DATE), "%Y-%m-%d"),
        (payload.sitting_date, "%d-%m-%Y"),
    ):
        if raw:
            try:
                return datetime.strptime(raw, form).date()
            except ValueError:
                pass
    known = spec_style_id_info(report_id)
    if known is not None:
        return date.fromisoformat(known[1])
    raise ValueError("report has no sitting date")


def _speeches_of(transcript: OldTranscript) -> list[Speech]:
    speeches: list[Speech] = []
    for turn in transcript.turns:
        name, role = split_label(turn.label or "", comment=turn.comment)
        stated = turn.basis == "stated"
        speeches.append(
            Speech(
                sequence=len(speeches) + 1,
                speaker_original=turn.label if stated else None,
                speaker_name=name,
                speaker_role=role,
                paragraphs=turn.paragraphs,
                speaker_basis=turn.basis,
                locators=tuple(turn.locators),
            )
        )
    return speeches


def parse(payload: TopicPayload, *, report_id: str) -> HansardReport:
    """Parse an sprs2 ``htmlContent`` payload into a populated HansardReport.

    Computes the verbatim ``transcript_sha256`` fingerprint (D-16) and sets
    ``source_url`` to the official SPRS record URL.
    """
    html = payload.html_content
    if not html:
        raise ValueError("sprs2 payload has no htmlContent")
    if any(mark in html for mark in _CLASSED_MARKUP):
        transcript = oldformats.parse_classed(html)
    elif "MP_NAME" in html:
        transcript = oldformats.parse_marked(html)
    else:
        transcript = oldformats.parse_oldest(html)
    header = transcript.header
    meta = _meta_map(BeautifulSoup(html, "lxml"))
    speeches = _speeches_of(transcript)
    return HansardReport(
        report_id=report_id,
        date=_sitting_date(header, payload, meta, report_id),
        title=(
            header.get("title") or header.get("heading") or meta.get(META_TITLE)
            or payload.title or ""
        ).strip(),
        topic_type=header.get("section") or meta.get(META_SECT_NAME) or None,
        source_url=payload.source_url,
        volume=header.get("volume") or meta.get(META_VOL_NO) or payload.volume_no,
        parliament_no=header.get("parliament_no") or meta.get(META_PARL_NO) or payload.parl_no,
        session_no=header.get("session_no") or meta.get(META_SESS_NO) or payload.session_no,
        sitting_no=header.get("sitting_no") or None,
        speeches=speeches,
        transcript_sha256=_transcript_sha256(speeches),
    )

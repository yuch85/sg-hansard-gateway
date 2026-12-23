"""sprs2 (pre-2012) topic parser — verbatim transcript extraction.

``resultHTML.htmlContent`` is a FULL HTML document in three formats, told apart
by their markup:

* ``hcParagraph`` / ``hcMember`` classes (October 2011 to August 2012) and
  bare text with an inline speaker comment (1955 to September 2003) are split
  into turns by :mod:`hansard_gateway.sprs.oldformats`.
* ``<!--MP_NAME:...-->`` comments (October 2003 to April 2011) delimit
  speakers; an EMPTY comment means procedural text (``speaker_original=None``).
  Metadata comes from the ``<meta>`` tags (``Parl_No``, ``Sess_No``,
  ``Vol_No``, ``Sit_Date`` (YYYY-MM-DD here), ``Sect_Name``, ``Title``) and
  the metadata table's ``Sitting No``.

Verbatim integrity (spec §14, Pitfall 8): in the ``MP_NAME`` format
``Column: N`` marks are KEPT in the paragraph text — only whitespace is
collapsed.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Any, Optional, Sequence

from bs4 import BeautifulSoup

from hansard_gateway.models import HansardReport, Speech
from hansard_gateway.sprs import oldformats
from hansard_gateway.sprs.names import split_label
from hansard_gateway.sprs.oldformats import OldTranscript
from hansard_gateway.sprs.payload import TopicPayload, spec_style_id_info

#: Speaker-comment marker. ``HTMLParser.handle_comment`` delivers the comment
#: TEXT with the ``<!-- -->`` delimiters already stripped, so the regex anchors
#: on the plain marker text; an empty group means procedural text.
MP_NAME_RE = re.compile(r"^\s*MP_NAME:\s*([^<]*?)\s*$")

#: Meta-tag keys carrying report metadata (VERIFIED present, Finding 3).
META_TITLE = "Title"
META_SIT_DATE = "Sit_Date"
META_PARL_NO = "Parl_No"
META_SESS_NO = "Sess_No"
META_VOL_NO = "Vol_No"
META_SECT_NAME = "Sect_Name"
META_SITTING_NO = "Sitting No"
META_SITTING_NO_LABEL = "Sitting No:"

#: Minimum segment length before a walk is considered substantive.
_MIN_SEGMENT_CHARS = 3


class _CommentSplitter(HTMLParser):
    """Walk a raw HTML fragment and collect MP_NAME-comment delimiters.

    ``handle_comment`` receives the comment TEXT (the ``<!-- -->`` delimiters
    are stripped), so ``MP_NAME_RE`` matches the plain marker text. This keeps
    the split deterministic on the raw bytes without re-serialising the parse
    tree (lxml can merge/drop comments on ``str(soup.body)``).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._markers: list[tuple[int, int, str]] = []

    def handle_comment(self, data: str) -> None:
        """Record one MP_NAME marker with its position and speaker text."""
        match = MP_NAME_RE.match(data)
        if match is None:
            return
        line, col = self.getpos()
        self._markers.append((line, col, match.group(1).strip()))

    def markers(self) -> Sequence[tuple[int, int, str]]:
        """Return the recorded ``(line, speaker)`` markers in document order."""
        return self._markers


def _split_segments(html: str) -> list[tuple[Optional[str], str]]:
    """Split raw HTML into ``(speaker, segment_html)`` runs.

    Segments run from just after one MP_NAME comment to the start of the next.
    An empty speaker (``None``) is procedural text.
    """
    parser = _CommentSplitter()
    parser.feed(html)
    parser.close()
    markers = parser.markers()
    if not markers:
        return [(None, html)]

    # Rebuild absolute char offsets from (line, col) positions. HTMLParser's
    # getpos() line index is 1-based and the col points at the comment text
    # start (just after ``<!--``); the segment begins there (the ``MP_NAME:...``
    # text itself is not transcript).
    lines = html.splitlines(keepends=True)
    line_starts = [0]
    for line in lines[:-1]:
        line_starts.append(line_starts[-1] + len(line))

    def _offset(line: int, col: int) -> int:
        return line_starts[line - 1] + col

    segments: list[tuple[Optional[str], str]] = []
    for i, (line, col, speaker) in enumerate(markers):
        seg_start = _offset(line, col)
        next_line, next_col = (
            (markers[i + 1][0], markers[i + 1][1])
            if i + 1 < len(markers)
            else (None, None)
        )
        if next_line is not None:
            seg_end = _offset(next_line, next_col)
        else:
            seg_end = len(html)
        segments.append((speaker or None, html[seg_start:seg_end]))
    return segments


def _clean_text(fragment: str) -> str:
    """Collapse whitespace in a fragment but KEEP ``Column: N`` marks."""
    text = BeautifulSoup(fragment, "lxml").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


#: Tags whose text forms one transcript paragraph (F3 boundary restore).
#: Two eras: pre-2003 payloads use bare <br> line breaks (no block markup —
#: verified live 2026-09-21: the 1993 APPLICATION OF ENGLISH LAW BILL
#: payload is 22 KB, 0 <p> tags, 112 <br>); later payloads use <p> blocks
#: (the 2004 SAF fixture: 45 <p>, 0 <br>). <p> takes precedence when both
#: exist (the 2004-era docs never mix the two).
_LEGACY_PARA_TAGS: tuple[str, ...] = ("p", "br")


def _has_block_markup(fragment: str) -> bool:
    """True if the fragment carries <p> paragraph blocks (2004+ era)."""
    return "<p" in fragment


def _br_paragraph_blocks(fragment: str) -> list[str]:
    """Split a <br>-delimited fragment into cleaned paragraph blocks.

    Bare-<br> era payloads carry no block markup: each <br> is a paragraph
    boundary. The run of text between boundaries is cleaned with the same
    per-paragraph collapse as _clean_text; empty runs (&nbsp; spacers) are
    dropped. The leading ``MP_NAME:`` marker (an artifact of the segment
    slicing, not transcript) is stripped first — the same normalization
    _clean_text gets for free via the comment-based segment walk.
    """
    fragment = re.sub(r"^MP_NAME:\s*", "", fragment)
    soup = BeautifulSoup(fragment, "lxml")
    # The bare-<br> era wraps the transcript in full <html> markup (verified
    # live 2026-09-21: the 1993 payload carries <html><head>…<meta>…</head>
    # <body>…). Only the <body> subtree is transcript — walking the whole
    # soup would swallow <head> (and BeautifulSoup's get_text skips
    # <script>/<style> but not <meta>), so scope the walk to <body>.
    body = soup.body or soup
    blocks: list[str] = []
    current: list[str] = []

    def flush() -> None:
        text = re.sub(r"\s+", " ", " ".join(current)).strip()
        if text:
            blocks.append(text)
        current.clear()

    def walk(node: Any) -> None:
        for child in node.children:
            name = getattr(child, "name", None)
            if name == "br":
                flush()
            elif name is not None:
                walk(child)
            else:
                current.append(str(child))

    walk(body)
    flush()
    return blocks


def _paragraph_blocks(fragment: str) -> list[str]:
    """Split a segment into cleaned paragraph blocks (one per <p>).

    Each block is cleaned with the same per-paragraph collapse as
    ``_clean_text`` (strip entities, collapse whitespace). Empty blocks
    (&nbsp;-only spacers) are dropped. ``Column: N`` marks stay inside
    their paragraph (the <p align=left>Column: N</p> is its own block).
    """
    if _has_block_markup(fragment):
        soup = BeautifulSoup(fragment, "lxml")
        blocks: list[str] = []
        for tag_name in _LEGACY_PARA_TAGS:
            for block in soup.find_all(tag_name):
                text = re.sub(
                    r"\s+", " ", block.get_text(" ", strip=True)
                ).strip()
                if text:
                    blocks.append(text)
        return blocks
    return _br_paragraph_blocks(fragment)


def _sitting_no_from_table(html: str) -> Optional[str]:
    """Read the ``Sitting No`` value from the metadata body table."""
    soup = BeautifulSoup(html, "lxml")
    for row in soup.find_all("tr"):
        cells = row.find_all(["td", "th"])
        if len(cells) < 2:
            continue
        label = cells[0].get_text(" ", strip=True)
        if label == META_SITTING_NO_LABEL:
            return cells[1].get_text(" ", strip=True)
    return None


def _meta_map(soup: BeautifulSoup) -> dict[str, str]:
    """Collect ``name``→``content`` from the document's meta tags."""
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


def _parse_old_debate(
    html: str, payload: TopicPayload, report_id: str
) -> HansardReport:
    """A report in either of the two formats that carry no ``MP_NAME`` comments."""
    classed = any(mark in html for mark in _CLASSED_MARKUP)
    transcript = (
        oldformats.parse_classed(html) if classed else oldformats.parse_oldest(html)
    )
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


def parse(
    payload: TopicPayload, *, report_id: str
) -> HansardReport:
    """Parse an sprs2 ``htmlContent`` payload into a populated HansardReport.

    Computes the verbatim ``transcript_sha256`` fingerprint (D-16) and sets
    ``source_url`` to the official SPRS record URL.
    """
    html = payload.html_content
    if not html:
        raise ValueError("sprs2 payload has no htmlContent")
    if "MP_NAME" not in html or any(mark in html for mark in _CLASSED_MARKUP):
        return _parse_old_debate(html, payload, report_id)

    soup = BeautifulSoup(html, "lxml")
    meta = _meta_map(soup)

    speeches: list[Speech] = []
    for speaker, fragment in _split_segments(html):
        text = _clean_text(fragment)
        if len(text) < _MIN_SEGMENT_CHARS:
            continue
        paragraphs = _paragraph_blocks(fragment)
        if not paragraphs:
            paragraphs = [text]
        speeches.append(
            Speech(
                sequence=len(speeches) + 1,
                speaker_original=speaker,
                speaker_name=None,
                speaker_role=None,
                paragraphs=paragraphs,
            )
        )

    return HansardReport(
        report_id=report_id,
        date=_sitting_date({}, payload, meta, report_id),
        title=meta.get(META_TITLE, "").strip(),
        topic_type=meta.get(META_SECT_NAME, "") or None,
        source_url=payload.source_url,
        volume=meta.get(META_VOL_NO, "") or None,
        parliament_no=meta.get(META_PARL_NO, "") or None,
        session_no=meta.get(META_SESS_NO, "") or None,
        sitting_no=_sitting_no_from_table(html),
        speeches=speeches,
        transcript_sha256=_transcript_sha256(speeches),
    )

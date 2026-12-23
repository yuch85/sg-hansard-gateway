"""Speaker-index entries and the one label rule for a speech's speaker.

Entries link to ``#speech-N`` on the same page, so they carry no token and no
echo. Each preview is a verbatim prefix of the speech's first paragraph.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from hansard_gateway.models import Speech
from hansard_gateway.render.parts import SpeechSlice, clean_paragraph
from hansard_gateway.sprs.names import display_name

#: The label for a turn with no speaker name.
PROCEDURAL_LABEL: str = "[procedural]"

#: Preview length (chars) for a TOC entry's first-word line (G-A8-2: the
#: preview is a verbatim prefix of the first paragraph, truncated to ~60
#: chars at a word boundary).
TOC_PREVIEW_CHARS: int = 60

#: The Speaker-classification bound (a VISUAL heuristic, not a semantic
#: claim): a non-empty ``speaker_original`` that ends with "Speaker" and is
#: at most this long is the Speaker's procedural name (e.g. "Mr Speaker",
#: "Mr Deputy Speaker"); anything else is an MP turn.
TOC_MAX_SPEAKER_NAME_LEN: int = 12

#: The "Speaker" word the procedural-name heuristic keys on.
_SPEAKER_WORD: str = "Speaker"

#: Speaker-class values (a VISUAL class — the text is never changed by it).
TOC_SPEAKER_CLASS_PROCEDURAL: str = "procedural"
TOC_SPEAKER_CLASS_SPEAKER: str = "speaker"
TOC_SPEAKER_CLASS_MP: str = "mp"


@dataclass(frozen=True)
class TocEntry:
    """One TOC row: an in-page anchor to a retained speech."""

    anchor: str
    sequence: int
    speaker_label: str
    preview: str
    speaker_class: str


def speaker_label(*, speech: Speech) -> str:
    """The ONE source for a speech's display name (TOC label AND the speech
    h3 — the two can never drift): the printed label, completed with the
    name when the label lacks it, or the procedural placeholder."""
    return display_name(speech) or PROCEDURAL_LABEL


def classify_speaker(*, speaker_original: str | None) -> str:
    """The VISUAL speaker class (documented heuristic, not a semantic
    change to the text): no/blank name -> procedural; a short name ending in
    "Speaker" (the Speaker's procedural name) -> speaker; anything else ->
    mp."""
    name = (speaker_original or "").strip()
    if not name:
        return TOC_SPEAKER_CLASS_PROCEDURAL
    if (
        name.endswith(_SPEAKER_WORD)
        and len(name) <= TOC_MAX_SPEAKER_NAME_LEN
    ):
        return TOC_SPEAKER_CLASS_SPEAKER
    return TOC_SPEAKER_CLASS_MP


def speech_class(speech: Speech) -> str:
    """The visual class of a turn, from its printed label or, failing that,
    the name or role read for it (a continued turn has no printed label)."""
    return classify_speaker(
        speaker_original=speech.speaker_original
        or speech.speaker_name
        or speech.speaker_role
    )


def _preview_of(paragraph: str) -> str:
    """Verbatim prefix of ``paragraph`` truncated to TOC_PREVIEW_CHARS at a
    word boundary (no mid-word cut; a short paragraph is used whole)."""
    if len(paragraph) <= TOC_PREVIEW_CHARS:
        return paragraph
    cut = paragraph.rfind(" ", 0, TOC_PREVIEW_CHARS + 1)
    if cut <= 0:
        cut = TOC_PREVIEW_CHARS
    return paragraph[:cut].rstrip()


def build_toc_entries(slices: Iterable[SpeechSlice]) -> list[TocEntry]:
    """One speaker-index entry per slice, in sequence order."""
    entries: list[TocEntry] = []
    for part_slice in slices:
        speech = part_slice.speech
        first = clean_paragraph(speech.paragraphs[part_slice.start]) if (
            part_slice.start < len(speech.paragraphs)
        ) else ""
        entries.append(
            TocEntry(
                anchor=f"speech-{speech.sequence}",
                sequence=speech.sequence,
                speaker_label=speaker_label(speech=speech),
                preview=_preview_of(first),
                speaker_class=speech_class(speech),
            )
        )
    return entries

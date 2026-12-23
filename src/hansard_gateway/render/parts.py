"""Split a long report into parts that fit one fetch of a web app."""

from __future__ import annotations

import re
from dataclasses import dataclass

from hansard_gateway.models import HansardReport, Speech

#: Visible characters one part may hold (a web app sees about 44,000).
VISIBLE_CAP = 36_000
#: Characters charged to each speech for its heading, index row and cite line.
SPEECH_OVERHEAD = 450

_MARKUP = re.compile(r"\(proc text\)|<!\[CDATA\[|\]\]>")


@dataclass(frozen=True)
class SpeechSlice:
    speech: Speech
    start: int
    end: int

    @property
    def continued(self) -> bool:
        return self.start > 0


@dataclass(frozen=True)
class ReportPart:
    number: int
    slices: tuple[SpeechSlice, ...]


def split_report(
    report: HansardReport, *, visible_cap: int = VISIBLE_CAP
) -> tuple[ReportPart, ...]:
    """Fill each part up to ``visible_cap``; a long speech continues between
    paragraphs. A single paragraph longer than the cap stays whole."""
    parts: list[ReportPart] = []
    current: list[SpeechSlice] = []
    used = 0

    def close() -> None:
        nonlocal current, used
        if current:
            parts.append(ReportPart(len(parts) + 1, tuple(current)))
        current, used = [], 0

    for speech in sorted(report.speeches, key=lambda s: s.sequence):
        start = 0
        used_by_speech = SPEECH_OVERHEAD
        for i, paragraph in enumerate(speech.paragraphs):
            if used + used_by_speech + len(paragraph) > visible_cap and (
                current or i > start
            ):
                if i > start:
                    current.append(SpeechSlice(speech, start, i))
                close()
                start, used_by_speech = i, SPEECH_OVERHEAD
            used_by_speech += len(paragraph)
        current.append(SpeechSlice(speech, start, len(speech.paragraphs)))
        used += used_by_speech
    close()
    return tuple(parts)


def clean_paragraph(paragraph: str) -> str:
    """Page text without markers that only the digest needs."""
    return _MARKUP.sub("", paragraph).strip().lstrip(":").strip()

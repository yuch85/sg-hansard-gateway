"""The one rule for a reading's stage."""

from __future__ import annotations

import re
from typing import Literal, Optional

Stage = Literal["introduction", "second_reading", "third_reading", "other"]

#: Before this day a Bill's reports were all typed "bill"; the report text says
#: which reading each one is.
MODERN_FROM = "2012-09-10"

_BILL_TYPES = frozenset({"bill", "bill-intro"})

#: Procedural markers in the order they are tried when two start together.
_MARKERS: tuple[tuple[Stage, re.Pattern[str]], ...] = (
    ("introduction", re.compile(
        r"\bread (?:the|a) first time|\bfirst reading\b|\bbills? introduced\b",
        re.IGNORECASE)),
    ("second_reading", re.compile(
        r"\border(?:ed)? for second reading\b|\bbe now read a second time"
        r"|\bbegs? to move.{0,40}second"
        r"|\bdebate resumed\b|\bresumption of debate\b",
        re.IGNORECASE)),
    ("third_reading", re.compile(
        r"\border(?:ed)? for third reading\b", re.IGNORECASE)),
)
_READ_THIRD = re.compile(r"read a third time", re.IGNORECASE)


def is_old_bill(report_type: Optional[str], sitting_date: str) -> bool:
    return report_type in _BILL_TYPES and sitting_date < MODERN_FROM


def stage_of(*, report_type: Optional[str], sitting_date: str,
             text: Optional[str]) -> Optional[Stage]:
    """A modern Bill row is staged by its type. An old Bill row is staged by
    the earliest procedural marker in its text, or "other"; ``None`` text means
    the row was never examined. Anything else has no stage."""
    if report_type not in _BILL_TYPES:
        return None
    if sitting_date >= MODERN_FROM:
        return "introduction" if report_type == "bill-intro" else "second_reading"
    if text is None:
        return None
    found = sorted((m.start(), stage) for stage, pattern in _MARKERS
                   if (m := pattern.search(text)))
    if not found:
        return "other"
    stage = found[0][1]
    if stage == "introduction" and _READ_THIRD.search(text):
        return "second_reading"
    return stage

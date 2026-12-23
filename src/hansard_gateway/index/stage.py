"""The one rule for a reading's stage."""

from __future__ import annotations

import re
from typing import Literal, Optional

Stage = Literal["introduction", "second_reading", "third_reading", "other"]

#: Up to this day a Bill's later readings were all typed "bill"; the report
#: text says which reading each one is.
OLD_THROUGH = "2012-09-10"

#: Procedural markers in the order they are tried when two start together.
_MARKERS: tuple[tuple[Stage, re.Pattern[str]], ...] = (
    ("introduction", re.compile(
        r"\bread (?:the|a) first time|\bfirst reading\b|\bbills? introduced\b",
        re.IGNORECASE)),
    ("second_reading", re.compile(
        r"\border(?:ed)? for second (?:and third )?readings?\b|\bbe now read a second time"
        r"|\bbegs? to move.{0,40}second"
        r"|\bdebate resumed\b|\bresumption of debate\b",
        re.IGNORECASE)),
    ("third_reading", re.compile(
        r"\bthird reading\b", re.IGNORECASE)),
)
_READ_THIRD = re.compile(r"read a third time", re.IGNORECASE)


def is_old_bill(report_type: Optional[str], sitting_date: str) -> bool:
    return report_type == "bill" and sitting_date <= OLD_THROUGH


def stage_of(*, report_type: Optional[str], sitting_date: str,
             text: Optional[str]) -> Optional[Stage]:
    """An introduction is typed so. Any other Bill row is a second reading
    when modern, else staged by the earliest procedural marker in its text, or
    "other"; ``None`` text means the row was never examined. Anything else has
    no stage."""
    if report_type == "bill-intro":
        return "introduction"
    if report_type != "bill":
        return None
    if sitting_date > OLD_THROUGH:
        return "second_reading"
    if text is None:
        return None
    text = " ".join(text.split())
    found = sorted((m.start(), stage) for stage, pattern in _MARKERS
                   if (m := pattern.search(text)))
    if not found:
        return "other"
    stage = found[0][1]
    if stage == "introduction" and _READ_THIRD.search(text):
        return "second_reading"
    return stage

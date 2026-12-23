"""Everything derived from the report rows, built in memory: which reports
carry a given title, and in what order a Bill's reports should be read."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional

from hansard_gateway.index.extract import norm
from hansard_gateway.index.titles import act_key, clean_title, title_key

#: Reports of this type are Bill readings; the rest of a title's rows are not.
_BILL_TYPES = frozenset({"bill", "bill-intro"})

#: A new passage starts after this many days without a report of the Bill.
_PASSAGE_GAP_DAYS = 200

#: Before this day a Bill's reports were all typed "bill".
_MODERN_FROM = "2012-09-10"

_BILL_NUMBER = re.compile(r"bill(?:-intro)?-(\d+)")
_ENDS_IN_BILL = re.compile(r"\bbill\W*$", re.IGNORECASE)


@dataclass(frozen=True)
class IndexedReport:
    report_id: str
    link_id: str
    sitting_date: str
    title: str
    report_type: Optional[str]
    stage: Optional[str] = None


@dataclass(frozen=True)
class ExactMatch:
    """Reports to pin for a query: ``bills`` carry the exact Bill title."""

    bills: tuple[IndexedReport, ...] = ()
    others: tuple[IndexedReport, ...] = ()

    @property
    def reports(self) -> tuple[IndexedReport, ...]:
        return self.bills + self.others


def _is_introduction(report: IndexedReport) -> bool:
    return report.report_type == "bill-intro" or report.stage == "introduction"


def _is_bill_title(report: IndexedReport) -> bool:
    return (report.report_type in _BILL_TYPES
            and _ENDS_IN_BILL.search(clean_title(report.title)) is not None)


def _order(report: IndexedReport) -> tuple[str, int, str]:
    number = _BILL_NUMBER.fullmatch(report.link_id)
    return (report.sitting_date, int(number.group(1)) if number else 0,
            report.link_id)


def _passages(reports: Iterable[IndexedReport]) -> list[list[IndexedReport]]:
    """One Bill's way through Parliament, newest passage first, each oldest
    first. A passage starts at an introduction or after a long gap."""
    passages: list[list[IndexedReport]] = []
    current: list[IndexedReport] = []
    for report in sorted(reports, key=_order):
        if current:
            gap = (date.fromisoformat(report.sitting_date)
                   - date.fromisoformat(current[-1].sitting_date)).days
            same_day_introductions = all(
                _is_introduction(r) and r.sitting_date == report.sitting_date
                for r in current)
            if (_is_introduction(report) and not same_day_introductions
                    or gap > _PASSAGE_GAP_DAYS):
                passages.append(current)
                current = []
        current.append(report)
    if current:
        passages.append(current)
    return passages[::-1]


def ranked(reports: Iterable[IndexedReport]) -> list[IndexedReport]:
    """Readings first, introductions last; passages newest first.

    With no stage recorded, the first of two or more old reports of a passage
    is taken for the introduction, for ordering only."""
    readings: list[IndexedReport] = []
    introductions: list[IndexedReport] = []
    for passage in _passages(reports):
        first_unmarked = (
            len(passage) > 1 and passage[0].stage is None
            and passage[0].report_type == "bill"
            and passage[0].sitting_date < _MODERN_FROM
            and passage[0].sitting_date < passage[1].sitting_date)
        for position, report in enumerate(passage):
            introduction = (_is_introduction(report)
                            or (position == 0 and first_unmarked))
            (introductions if introduction else readings).append(report)
    return readings + introductions


class Catalogue:
    def __init__(self, reports: Iterable[IndexedReport]) -> None:
        self._by_id: dict[str, IndexedReport] = {}
        self._by_key: dict[str, list[IndexedReport]] = defaultdict(list)
        self._acts: dict[str, set[str]] = defaultdict(set)
        for report in reports:
            self._by_id.setdefault(report.link_id, report)
            key = title_key(report.title)
            self._by_key[key].append(report)
            if _is_bill_title(report):
                if act := act_key(report.title):
                    self._acts[act].add(key)
        self._sorted_keys = sorted(self._by_key)

    @classmethod
    def build(cls, rows: Iterable[IndexedReport]) -> "Catalogue":
        return cls(rows)

    def get(self, link_id: str) -> Optional[IndexedReport]:
        return self._by_id.get(link_id)

    def exact(self, query: str) -> ExactMatch:
        """Reports titled like the query, or "<query> Bill"; else the Bills
        of the Act the query names; else the one title that begins with it."""
        wanted = norm(query)
        if not wanted:
            return ExactMatch()
        keys = [k for k in dict.fromkeys((wanted, f"{wanted} bill"))
                if k in self._by_key]
        if keys:
            bills = [r for k in keys for r in self._by_key[k]
                     if _is_bill_title(r)]
            listed = {r.report_id for r in bills}
            others = [r for k in keys for r in self._by_key[k]
                      if r.report_id not in listed]
            return ExactMatch(tuple(ranked(bills)), tuple(ranked(others)))
        if act_keys := self._acts.get(wanted):
            family = [r for k in act_keys for r in self._by_key[k]
                      if _is_bill_title(r)]
            return ExactMatch(others=tuple(ranked(family)))
        prefix = f"{wanted} "
        start = bisect_left(self._sorted_keys, prefix)
        starting = [k for k in self._sorted_keys[start:start + 2]
                    if k.startswith(prefix)]
        if len(starting) == 1:
            return ExactMatch(others=tuple(ranked(self._by_key[starting[0]])))
        return ExactMatch()

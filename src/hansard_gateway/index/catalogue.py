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
from hansard_gateway.index.titles import act_key, act_name, clean_title, title_key

#: Reports of this type are Bill readings; the rest of a title's rows are not.
_BILL_TYPES = frozenset({"bill", "bill-intro"})

#: A new passage starts after this many days without a report of the Bill.
_PASSAGE_GAP_DAYS = 200

#: Readings of one Bill within this many days of the one before are one debate.
_DEBATE_GAP_DAYS = 3

#: Before this day a Bill's reports were all typed "bill".
_MODERN_FROM = "2012-09-10"

_STAGE_LABELS = {
    "introduction": "First reading",
    "second_reading": "Second reading",
    "third_reading": "Third reading",
}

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


@dataclass(frozen=True)
class Passage:
    """One Bill's way through Parliament, oldest report first."""

    title: str
    reports: tuple[IndexedReport, ...]


@dataclass(frozen=True)
class BillEntry:
    title: str
    slug: str
    count: int


@dataclass(frozen=True)
class BillPage:
    """One Bill title, or every Bill of one parent name. ``ranked`` lists the
    readings first and the introductions last; ``passages`` are newest first."""

    title: str
    ranked: tuple[IndexedReport, ...]
    passages: tuple[Passage, ...]
    related: tuple[BillEntry, ...]


def stage_label(*, report_type: Optional[str], sitting_date: str,
                stage: Optional[str]) -> Optional[str]:
    """The reading a report records, or None when it is not known."""
    if stage in _STAGE_LABELS:
        return _STAGE_LABELS[stage]
    if report_type == "bill-intro":
        return "First reading"
    if report_type == "bill" and sitting_date >= _MODERN_FROM:
        return "Second reading"
    return None


def reading_label(report: IndexedReport) -> str:
    return stage_label(report_type=report.report_type,
                       sitting_date=report.sitting_date,
                       stage=report.stage) or "Stage not recorded"


def _is_introduction(report: IndexedReport) -> bool:
    return report.report_type == "bill-intro" or report.stage == "introduction"


def _is_bill_title(report: IndexedReport) -> bool:
    return (report.report_type in _BILL_TYPES
            and _ENDS_IN_BILL.search(clean_title(report.title)) is not None)


def _order(report: IndexedReport) -> tuple[str, int, str]:
    number = _BILL_NUMBER.fullmatch(report.link_id)
    return (report.sitting_date, int(number.group(1)) if number else 0,
            report.link_id)


def _days(earlier: IndexedReport, later: IndexedReport) -> int:
    return (date.fromisoformat(later.sitting_date)
            - date.fromisoformat(earlier.sitting_date)).days


def _passages(reports: Iterable[IndexedReport]) -> list[list[IndexedReport]]:
    """One Bill's way through Parliament, newest passage first, each oldest
    first. A passage starts at an introduction or after a long gap."""
    passages: list[list[IndexedReport]] = []
    current: list[IndexedReport] = []
    for report in sorted(reports, key=_order):
        if current:
            gap = _days(current[-1], report)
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


def _split(passage: list[IndexedReport]
           ) -> tuple[list[IndexedReport], list[IndexedReport]]:
    """The readings and the introductions of one passage.

    With no stage recorded, the first of two or more old reports is taken for
    the introduction, for ordering only."""
    first_unmarked = (
        len(passage) > 1 and passage[0].stage is None
        and passage[0].report_type == "bill"
        and passage[0].sitting_date < _MODERN_FROM
        and passage[0].sitting_date < passage[1].sitting_date)
    readings: list[IndexedReport] = []
    introductions: list[IndexedReport] = []
    for position, report in enumerate(passage):
        introduction = (_is_introduction(report)
                        or (position == 0 and first_unmarked))
        (introductions if introduction else readings).append(report)
    return readings, introductions


def ranked(reports: Iterable[IndexedReport]) -> list[IndexedReport]:
    """Readings first, introductions last; passages newest first."""
    readings: list[IndexedReport] = []
    introductions: list[IndexedReport] = []
    for passage in _passages(reports):
        passage_readings, passage_introductions = _split(passage)
        readings += passage_readings
        introductions += passage_introductions
    return readings + introductions


def _debates(reports: Iterable[IndexedReport]) -> list[tuple[IndexedReport, ...]]:
    """Runs of two or more readings, each within three days of the one before."""
    runs: list[list[IndexedReport]] = []
    for passage in _passages(reports):
        run: list[IndexedReport] = []
        for report in _split(passage)[0]:
            if run and _days(run[-1], report) > _DEBATE_GAP_DAYS:
                runs.append(run)
                run = []
            run.append(report)
        runs.append(run)
    return [tuple(run) for run in runs if len(run) > 1]


class Catalogue:
    def __init__(self, reports: Iterable[IndexedReport]) -> None:
        self._by_id: dict[str, IndexedReport] = {}
        self._by_key: dict[str, list[IndexedReport]] = defaultdict(list)
        self._bills: dict[str, list[IndexedReport]] = defaultdict(list)
        self._acts: dict[str, set[str]] = defaultdict(set)
        self._debate_runs: dict[str, dict[str, tuple[IndexedReport, ...]]] = {}
        for report in reports:
            first_of_id = report.link_id not in self._by_id
            self._by_id.setdefault(report.link_id, report)
            key = title_key(report.title)
            self._by_key[key].append(report)
            if first_of_id and _is_bill_title(report):
                self._bills[key].append(report)
                if act := act_key(report.title):
                    self._acts[act].add(key)
        self._sorted_keys = sorted(self._by_key)
        self._bill_keys = sorted(self._bills)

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

    def _display(self, key: str) -> str:
        """The newest cleaned title of a Bill that is not all capitals."""
        titles = [clean_title(r.title)
                  for r in sorted(self._bills[key], key=_order, reverse=True)]
        return next((t for t in titles if not t.isupper()), titles[0])

    def _entry(self, key: str) -> BillEntry:
        return BillEntry(self._display(key), key.replace(" ", "-"),
                         len(self._bills[key]))

    def _resolve(self, key: str) -> tuple[str, ...]:
        """The Bill title keys that a name stands for: the title, the title
        plus "bill", or else every Bill of that parent name."""
        for candidate in (key, f"{key} bill"):
            if candidate in self._bills:
                return (candidate,)
        return tuple(sorted(self._acts.get(key, ())))

    def bill_slug(self, surface: str) -> Optional[str]:
        """The slug of the Bill page that ``surface`` opens, if there is one."""
        key = norm(surface)
        return key.replace(" ", "-") if key and self._resolve(key) else None

    def bill(self, slug: str) -> Optional[BillPage]:
        keys = self._resolve(slug.replace("-", " "))
        if not keys:
            return None
        title = self._display(keys[0])
        if len(keys) == 1:
            parent = act_key(title)
            related_keys = [k for k in self._acts.get(parent, ()) if k != keys[0]]
        else:
            title = act_name(title) or title
            related_keys = list(keys)
        reports = [r for k in keys for r in self._bills[k]]
        passages = sorted(
            (Passage(self._display(k), tuple(p))
             for k in keys for p in _passages(self._bills[k])),
            key=lambda p: p.reports[-1].sitting_date, reverse=True)
        related = sorted(
            (self._entry(k) for k in related_keys),
            key=lambda e: e.title.lower())
        return BillPage(title, tuple(ranked(reports)), tuple(passages),
                        tuple(related))

    def bills_by_letter(self, letter: str) -> tuple[BillEntry, ...]:
        """Every Bill title that begins with ``letter``, in alphabetical order."""
        return tuple(self._entry(k) for k in self._bill_keys
                     if k.startswith(letter))

    def debate_of(self, link_id: str) -> tuple[IndexedReport, ...]:
        """The reports of the debate that ``link_id`` belongs to, oldest first;
        empty when it is not one of two or more."""
        report = self._by_id.get(link_id)
        key = title_key(report.title) if report else ""
        if key not in self._bills:
            return ()
        if key not in self._debate_runs:
            self._debate_runs[key] = {
                r.link_id: run for run in _debates(self._bills[key]) for r in run}
        return self._debate_runs[key].get(link_id, ())

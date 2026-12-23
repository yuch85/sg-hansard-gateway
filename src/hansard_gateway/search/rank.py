"""One ranked, filtered list of hits, and the pages cut from it.

Order: reports titled like the query, Pair's hits, then SPRS rows. A report
appears once, with the title, date and type the index holds for it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import Iterable, Optional

from hansard_gateway.index.catalogue import Catalogue, IndexedReport
from hansard_gateway.index.titles import clean_title
from hansard_gateway.models import SearchHit


@dataclass(frozen=True)
class Filters:
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    speaker: Optional[str] = None


@dataclass(frozen=True)
class Sweep:
    """The cached upstream result, never a rendered page."""

    rows: tuple[SearchHit, ...]
    total: int
    truncated: bool
    pair: tuple[SearchHit, ...] = ()


@dataclass(frozen=True)
class Ranked:
    hits: tuple[SearchHit, ...]
    #: Size of page one: the page size, or more to hold every report of an
    #: exactly matching Bill title.
    first_page: int
    #: Hits at the top that carry the title searched for.
    pinned: int = 0


def _pin(report: IndexedReport, seen: Optional[SearchHit]) -> SearchHit:
    return SearchHit(
        report_id=report.link_id, link_id=report.link_id,
        date=date.fromisoformat(report.sitting_date),
        title=clean_title(report.title), report_type=report.report_type,
        speaker=seen.speaker if seen else None,
        excerpt=seen.excerpt if seen else None, stage=report.stage)


def _from_index(hit: SearchHit, catalogue: Catalogue) -> SearchHit:
    known = catalogue.get(hit.link_id)
    if known is None:
        return replace(hit, title=clean_title(hit.title))
    return replace(
        hit, title=clean_title(known.title), report_type=known.report_type,
        date=date.fromisoformat(known.sitting_date), stage=known.stage)


def _within(day: Optional[date], filters: Filters) -> bool:
    if day is None:
        return not (filters.date_from or filters.date_to)
    return ((filters.date_from is None or day >= filters.date_from)
            and (filters.date_to is None or day <= filters.date_to))


def rank(
    *, query: str, filters: Filters, sweep: Sweep, catalogue: Catalogue,
    limit: int,
) -> Ranked:
    swept: dict[str, SearchHit] = {}
    for hit in (*sweep.rows, *sweep.pair):
        swept.setdefault(hit.link_id, hit)
    returned = {h.link_id for h in sweep.rows} if filters.speaker else None
    exact = catalogue.exact(query)

    def pins(reports: Iterable[IndexedReport]) -> list[SearchHit]:
        return [
            _pin(r, swept.get(r.link_id)) for r in reports
            if _within(date.fromisoformat(r.sitting_date), filters)
            and (returned is None or r.link_id in returned)]

    bills = pins(exact.bills)
    hits: dict[str, SearchHit] = {}
    for hit in (*bills, *pins(exact.others)):
        hits.setdefault(hit.link_id, hit)
    pinned = len(hits)
    for hit in (*(() if filters.speaker else sweep.pair), *sweep.rows):
        hit = _from_index(hit, catalogue)
        if hit.link_id not in hits and _within(hit.date, filters):
            hits[hit.link_id] = hit
    return Ranked(
        hits=tuple(hits.values()), pinned=pinned,
        first_page=max(limit, len({h.link_id for h in bills})))


def page_slice(ranked: Ranked, *, page: int, limit: int) -> tuple[SearchHit, ...]:
    if page == 1:
        return ranked.hits[:ranked.first_page]
    start = ranked.first_page + (page - 2) * limit
    return ranked.hits[start:start + limit]


def page_count(ranked: Ranked, *, limit: int) -> int:
    if not ranked.hits:
        return 0
    rest = max(0, len(ranked.hits) - ranked.first_page)
    return 1 + -(-rest // limit)

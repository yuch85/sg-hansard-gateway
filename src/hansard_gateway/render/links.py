"""Finished-URL link builders for the existing content routes (spec §4.4).

Pure, keyword-only, typed functions that return lists of
``{"url", "label"}`` dicts (or None-free nav dicts) of ABSOLUTE, token-
bearing URLs — every URL built by the abs_*_url helpers (R1/R3/R5) and
rendered with its R2 visible-URL twin by the templates. No route code, no
I/O: the caller passes index data (already fetched) and hit lists, so no new
upstream calls are introduced (T-27.1-13).

Bounded by design (T-27.1-14): related <= 20, refine speakers <= 20,
pagination window <= 7 numbers — the wave-3 conformance linter re-checks the
page budgets per page.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from hansard_gateway.index.extract import STOPWORDS, norm
from hansard_gateway.render.urls import (
    abs_date_url,
    abs_report_url,
    abs_search_url,
    abs_year_url,
)

#: Refine-by-date: how many latest years to offer on a shortened search.
_RECENT_YEARS_N = 10

#: Refine-by-date: the most year links offered; decades reach the rest.
_YEARS_N = 30

#: Refine-by-speaker: the top-N speakers among the current hits (spec §4.4).
_TOP_SPEAKERS_N = 20

#: Related topics: the maximum number of shared-word terms to offer.
_RELATED_TERMS_N = 20

#: Words too common in titles to relate two topics.
_GENERIC_WORDS = frozenset({"bill", "amendment", "amendments", "act", "no", "miscellaneous"})

#: Report title terms: the maximum number of finished search links (spec §4.4).
_TITLE_TERMS_N = 5

#: Pagination: the bounded numbered-link window centred on the current page.
_PAGE_WINDOW = 7

#: A decade label, e.g. '1990s'.
_DECADAL_LABEL = "{year}s"


def _link(url: str, label: str) -> dict[str, str]:
    """One finished link: absolute URL + descriptive label (R6)."""
    return {"url": url, "label": label}


def self_search_url(
    *, token: str, query: str, date_from: str = "", date_to: str = "",
    speaker: str = "", page: int = 1, limit: int = 50,
) -> str:
    """The absolute URL of the CURRENT search page (R9 format siblings)."""
    return _abs_search_paged(
        token=token, query=query, date_from=date_from, date_to=date_to,
        speaker=speaker, page=page, limit=limit,
    )


def _abs_search_paged(
    *, token: str, query: str, date_from: str = "", date_to: str = "",
    speaker: str = "", page: int = 1, limit: int = 0,
) -> str:
    """abs_search_url extended with page/limit (the client never bumps these
    itself — spec §6.5 — so the params must be in the rendered URL)."""
    url = abs_search_url(
        token=token, query=query, date_from=date_from, date_to=date_to,
        speaker=speaker,
    )
    params: list[tuple[str, str]] = []
    if page > 1:
        params.append(("page", str(page)))
    if limit:
        params.append(("limit", str(limit)))
    if not params:
        return url
    sep = "&" if "?" in url else "?"
    return url + sep + "&".join(f"{k}={v}" for k, v in params)


def _decade_start(date_from: str, date_to: str) -> Optional[int]:
    """The decade a filter spans exactly (1990 for 1990-01-01..1999-12-31)."""
    if re.fullmatch(r"\d{3}0-01-01", date_from) and date_to == f"{date_from[:3]}9-12-31":
        return int(date_from[:4])
    return None


def build_refine_by_date(
    *, token: str, query: str, date_from: str = "", date_to: str = "",
    speaker: str = "", hit_years: list[str], recent_years: list[str],
    complete: bool,
) -> list[dict[str, str]]:
    """Refine by date (spec §4.4): the SAME q re-run per year and decade.

    A complete sweep offers only years that have hits. A shortened one also
    offers the ten latest years, as its hits are only the first of many. At
    most 30 years are offered; a decade page offers its own ten. ``hit_years``
    and ``recent_years`` are 4-digit year strings, most recent first."""
    decade = _decade_start(date_from, date_to)
    if decade is not None:
        years = [str(decade + i) for i in range(9, -1, -1)]
        if complete:
            years = [y for y in years if y in hit_years]
    else:
        recent = [] if complete else recent_years[:_RECENT_YEARS_N]
        years = sorted({*hit_years, *recent}, reverse=True)[:_YEARS_N]
    spans = [(f"{y}-01-01", f"{y}-12-31", y) for y in years]
    decades = sorted({int(y) // 10 * 10 for y in hit_years} - {decade}, reverse=True)
    spans += [(f"{d}-01-01", f"{d + 9}-12-31", _DECADAL_LABEL.format(year=d))
              for d in decades]
    links = [
        _link(_abs_search_paged(token=token, query=query, date_from=lo,
                                date_to=hi, speaker=speaker), label=label)
        for lo, hi, label in spans if (lo, hi) != (date_from, date_to)
    ]
    if date_from or date_to:
        links.append(_link(
            _abs_search_paged(token=token, query=query, speaker=speaker),
            label="Any date"))
    return links


def build_refine_by_speaker(
    *, token: str, query: str, date_from: str = "", date_to: str = "",
    speaker: str = "", speakers: list[str],
) -> list[dict[str, str]]:
    """Refine by speaker (spec §4.4): top-20 speakers among the current
    hits (already frequency-sorted by the caller), finished speaker= links."""
    return [
        _link(
            _abs_search_paged(
                token=token, query=query, date_from=date_from,
                date_to=date_to, speaker=name,
            ),
            label=name,
        )
        for name in speakers[:_TOP_SPEAKERS_N]
    ]


def build_related_terms(
    *, token: str, query: str, terms: list[tuple[str, str, int]],
) -> list[dict[str, str]]:
    """Related topics (spec §4.4 + F-4 tie-break): up to 20 index terms
    sharing a normalised word with the query.

    Ranking: terms whose norm contains ALL query words come first (the
    "exact surface" tier — e.g. 'Health Information Bill' for
    q='Health Information'), then terms sharing only some words; within a
    tier, doc_count (the ``terms`` rows arrive pre-sorted). The all-words
    tier is what stops a single high-volume word like 'bill' (25k docs)
    from flooding the section and burying the 4-doc bill surface (F-4).
    """
    ignored = STOPWORDS | _GENERIC_WORDS
    query_words = {w for w in norm(query).split(" ") if w and w not in ignored}
    if not query_words:
        return []
    full: list[dict[str, str]] = []
    partial: list[dict[str, str]] = []
    for surface, tnorm, _doc_count in terms:
        words = set(tnorm.split(" ")) - _GENERIC_WORDS
        if words & query_words:
            link = _link(abs_search_url(token=token, query=surface), label=surface)
            if query_words <= words:
                full.append(link)
            else:
                partial.append(link)
    return (full + partial)[:_RELATED_TERMS_N]


def build_pagination(
    *, token: str, query: str, date_from: str = "", date_to: str = "",
    speaker: str = "", page: int, limit: int, page_count: int,
) -> list[dict[str, str]]:
    """Pagination (spec §4.4 / §6.5): Previous / numbered / Next as finished
    URLs over a bounded window, only to pages that exist."""
    if page_count <= 1:
        return []
    links: list[dict[str, str]] = []

    def _page_link(n: int, label: str) -> None:
        links.append(_link(
            _abs_search_paged(
                token=token, query=query, date_from=date_from,
                date_to=date_to, speaker=speaker, page=n, limit=limit,
            ),
            label=label,
        ))

    if page > 1:
        _page_link(min(page, page_count + 1) - 1, "Previous")
    start = max(1, page - _PAGE_WINDOW // 2)
    end = min(page_count, start + _PAGE_WINDOW - 1)
    start = max(1, end - _PAGE_WINDOW + 1)
    for n in range(start, end + 1):
        _page_link(n, str(n))
    if page < page_count:
        _page_link(page + 1, "Next")
    return links


def build_prev_next_sittings(
    *, token: str, day_iso: str,
    sittings_around: tuple[Optional[str], Optional[str]],
) -> dict[str, Optional[str]]:
    """Previous/next sitting links for a TOC page (spec §4.4)."""
    prev_day, next_day = sittings_around
    return {
        "prev_sitting_url": (
            abs_date_url(token=token, day_iso=prev_day) if prev_day else None
        ),
        "prev_sitting_label": f"Sitting of {prev_day}" if prev_day else None,
        "next_sitting_url": (
            abs_date_url(token=token, day_iso=next_day) if next_day else None
        ),
        "next_sitting_label": f"Sitting of {next_day}" if next_day else None,
    }


def build_year_link(*, token: str, day_iso: str) -> dict[str, Optional[str]]:
    """The /year/{yyyy} link for a TOC page (spec §4.4)."""
    year = day_iso[:4]
    return {
        "year_url": abs_year_url(token=token, year=year),
        "year_label": f"All sittings of {year}",
    }


def _debate_nav(token: str, report_id: str, debate: tuple) -> Optional[dict[str, Any]]:
    """Where this report stands among the reports of its debate (None when it
    is not one of two or more)."""
    position = next((i for i, r in enumerate(debate) if r.link_id == report_id), None)
    if position is None:
        return None
    nav: dict[str, Any] = {"position": position + 1, "total": len(debate)}
    for key, step, word in (("prev", -1, "Previous"), ("next", 1, "Next")):
        if 0 <= position + step < len(debate):
            other = debate[position + step]
            nav[f"{key}_url"] = abs_report_url(token=token, link_id=other.link_id)
            nav[f"{key}_label"] = f"{word} report in this debate ({other.sitting_date})"
    return nav


def build_report_nav(
    *, token: str, report_id: str, title: str, day_iso: str,
    reports_in_sitting: list[tuple[str, str]],
    terms: list[tuple[str, str, int]],
    debate: tuple = (),
) -> dict[str, Any]:
    """Footer/nav links for one report (spec §4.4): sitting TOC link,
    previous/next report within the sitting (index ordering), up to 5
    title-term search links, and the report's place in its debate."""
    nav: dict[str, Any] = {
        "prev_report_url": None,
        "prev_report_label": None,
        "next_report_url": None,
        "next_report_label": None,
        "sitting_url": abs_date_url(token=token, day_iso=day_iso),
        "title_terms": [],
        "debate": _debate_nav(token, report_id, debate),
    }
    try:
        pos = next(
            i for i, (link_id, _t) in enumerate(reports_in_sitting)
            if link_id == report_id
        )
    except StopIteration:
        return nav
    if pos > 0:
        prev_id, prev_title = reports_in_sitting[pos - 1]
        nav["prev_report_url"] = abs_report_url(token=token, link_id=prev_id)
        nav["prev_report_label"] = f"Previous: {prev_title}"
    if pos < len(reports_in_sitting) - 1:
        next_id, next_title = reports_in_sitting[pos + 1]
        nav["next_report_url"] = abs_report_url(token=token, link_id=next_id)
        nav["next_report_label"] = f"Next: {next_title}"
    title_words = [
        w for w in norm(title).split(" ") if w and w not in STOPWORDS
    ]
    for word in title_words[:_TITLE_TERMS_N]:
        match = next(
            (s for s, t, _c in terms if word in t.split(" ")), None
        )
        surface = match or word
        nav["title_terms"].append(_link(
            abs_search_url(token=token, query=surface), label=surface
        ))
    return nav

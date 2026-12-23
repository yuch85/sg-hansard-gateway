"""Navigation page renderers (Phase 27.1 wave 2) — split from render/__init__
for the 300-LOC rule.

Launcher (spec §4.1), prefix ladder (spec §4.2) and facet (spec §4.3) pages.
Every href is built by the abs_*_url helpers with the REQUEST token (R1/R3);
the templates never construct a URL. The R2 visible-URL twin (``<span class
="u">``) is emitted by the templates for every anchor.
"""

from __future__ import annotations

from typing import Callable, Optional

from hansard_gateway.index.catalogue import BillPage, IndexedReport, reading_label
from hansard_gateway.index.queries import ALPHABET
from hansard_gateway.render.urls import (
    abs_bill_url,
    abs_bills_url,
    abs_date_url,
    abs_format_sibling,
    abs_launcher_url,
    abs_concepts_url,
    abs_nav_url,
    abs_report_url,
    abs_search_url,
    abs_term_url,
    abs_word_url,
    abs_years_url,
)


#: Rows a Bill page shows: the best-first list, then the passage groups. Both
#: fit the page budgets for the longest Bill (125 reports); a longer one says so.
_RANKED_ROWS = 20
_PASSAGE_ROWS = 100


def _bill_row(report: IndexedReport, token: str) -> dict[str, str]:
    return {
        "title": report.title,
        "date": report.sitting_date,
        "reading": reading_label(report),
        "id": report.link_id,
        "url": abs_report_url(token=token, link_id=report.link_id),
    }


def render_bill(*, page: BillPage, slug: str, token: str) -> str:
    """Render one Bill page (spec §4.3): the best-first reports, then every
    passage, then the Bills of the same parent name."""
    budget = _PASSAGE_ROWS
    groups = []
    for passage in page.passages:
        shown = passage.reports[:budget]
        if not shown:
            break
        budget -= len(shown)
        groups.append({
            "title": passage.title,
            "first": passage.reports[0].sitting_date,
            "last": passage.reports[-1].sitting_date,
            "rows": [_bill_row(r, token) for r in shown],
        })
    page_url = abs_bill_url(token=token, slug=slug)
    context = {
        "token": token,
        "title": page.title,
        "total": len(page.ranked),
        "debated": any(reading_label(r) != "First reading" for r in page.ranked),
        "ranked": [_bill_row(r, token) for r in page.ranked[:_RANKED_ROWS]],
        "groups": groups,
        "unlisted": len(page.ranked) - (_PASSAGE_ROWS - budget),
        "related": [
            {"title": e.title, "count": e.count,
             "url": abs_bill_url(token=token, slug=e.slug)}
            for e in page.related
        ],
        "search_url": abs_search_url(token=token, query=page.title),
        "letter_url": abs_bills_url(token=token, letter=slug[0]),
        "bills_url": abs_bills_url(token=token),
        "launcher_url": abs_launcher_url(token=token),
        "json_url": abs_format_sibling(url=page_url, fmt="json"),
        "text_url": abs_format_sibling(url=page_url, fmt="text"),
    }
    return _pkg_render("bill.html", protected=True, **context)


def render_launcher(
    *,
    token: str,
    letter_counts: dict[str, int],
    common_terms: list[tuple[str, int, str]],
    recent_sittings: list[str],
    bill_slug: Callable[[str], Optional[str]],
) -> str:
    """Render the launcher departure board (spec §4.1) — form-free, all 8
    sections in order, every link absolute + token-bearing with the R2
    visible-URL twin."""
    launcher_url = abs_launcher_url(token=token)
    context = {
        "token": token,
        "letter_counts": letter_counts,
        "common_terms": common_terms,
        "recent_sittings": recent_sittings,
        "nav_url": lambda c: abs_nav_url(token=token, prefix=c),
        "term_url": lambda s, kind: abs_term_url(
            token=token, surface=s, kind=kind, bill_slug=bill_slug),
        "date_url": lambda d: abs_date_url(token=token, day_iso=d),
        "years_url": abs_years_url(token=token),
        "concepts_url": abs_concepts_url(token=token),
        "bills_url": abs_bills_url(token=token),
        "launcher_json_url": abs_format_sibling(url=launcher_url, fmt="json"),
        "alphabet": "".join(ALPHABET),
    }
    return _pkg_render("launcher.html", protected=True, **context)


def _term_rows(terms) -> list[dict]:
    return [
        {"surface": t[0], "kind": t[1], "doc_count": t[2],
         "first_date": t[3], "last_date": t[4]}
        for t in terms
    ]


def render_word(*, word: str, total: int, terms, token: str,
                bill_slug: Callable[[str], Optional[str]]) -> str:
    """The topics that hold one whole word, most frequent first."""
    page_url = abs_word_url(token=token, word=word)
    context = {
        "token": token, "word": word, "total": total,
        "terms": _term_rows(terms),
        "term_url": lambda s, kind: abs_term_url(
            token=token, surface=s, kind=kind, bill_slug=bill_slug),
        "search_url": abs_search_url(token=token, query=word),
        "up_url": abs_nav_url(token=token, prefix=word[:5]),
        "launcher_url": abs_launcher_url(token=token),
        "json_url": abs_format_sibling(url=page_url, fmt="json"),
        "text_url": abs_format_sibling(url=page_url, fmt="text"),
    }
    return _pkg_render("word.html", protected=True, **context)


def render_concepts(*, concepts, token: str) -> str:
    """The legal concepts list: one search link per concept."""
    context = {
        "token": token,
        "concepts": [
            {"heading": c.heading,
             "url": abs_search_url(token=token, query=c.query)}
            for c in concepts
        ],
        "launcher_url": abs_launcher_url(token=token),
    }
    return _pkg_render("concepts.html", protected=True, **context)


def render_nav(*, page, token: str,
               bill_slug: Callable[[str], Optional[str]]) -> str:
    """Render one prefix-ladder page (spec §4.2) — Blocks A/B/C with the
    depth-5 / cap rules applied by the route, every href built by the
    abs_*_url helpers with the request token (R1/R3) + the R2 visible-URL
    twin."""
    prefix = page.prefix
    page_url = abs_nav_url(token=token, prefix=prefix)
    json_url = abs_format_sibling(url=page_url, fmt="json")
    text_url = abs_format_sibling(url=page_url, fmt="text")
    context = {
        "token": token,
        "page": page,
        "terms": _term_rows(page.terms),
        "children": [
            {"child": c[0], "n_terms": c[1], "grandchild": c[2],
             "gc_n_terms": c[3]}
            for c in page.children
        ],
        "total": page.total,
        "truncated": page.truncated,
        "words": [{"word": w, "n_terms": n} for w, n in page.words],
        "word_url": lambda w: abs_word_url(token=token, word=w),
        "search_url": abs_search_url(token=token, query=prefix),
        "nav_url": lambda p: abs_nav_url(token=token, prefix=p),
        "term_url": lambda s, kind: abs_term_url(
            token=token, surface=s, kind=kind, bill_slug=bill_slug),
        "up_url": (
            abs_nav_url(token=token, prefix=prefix[:-1])
            if len(prefix) > 1 else None
        ),
        # F-3 (wave 6): the "letter index" escape hatch points at the
        # launcher (it IS the letter index); bare /a/{t}/nav does not exist.
        "letter_index_url": abs_launcher_url(token=token),
        "launcher_url": abs_launcher_url(token=token),
        "json_url": json_url,
        "text_url": text_url,
    }
    return _pkg_render("nav.html", protected=True, **context)


def render_facet(
    *,
    token: str,
    heading: str,
    page_url: str,
    entries: list[dict],
    nav: list[dict],
) -> str:
    """Render one facet index page (spec §4.3) via the shared facets.html —
    every entry is an abs_*_url anchor + the R2 visible-URL twin; ``nav``
    carries the R8 escape-hatch links (parent level + launcher)."""
    context = {
        "token": token,
        "heading": heading,
        "entries": entries,
        "nav": nav,
        "json_url": abs_format_sibling(url=page_url, fmt="json"),
        "text_url": abs_format_sibling(url=page_url, fmt="text"),
    }
    return _pkg_render("facets.html", protected=True, **context)

def _pkg_render(template: str, protected: bool, **context: object) -> str:
    """Defer to the package-level ``_render`` (avoids a circular import at
    module load; the package is fully initialised by call time)."""
    from hansard_gateway.render import _render

    return _render(template, protected, **context)

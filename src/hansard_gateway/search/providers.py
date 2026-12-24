"""Search providers + response helpers (split from search_routes.py,
300-LOC rule).

The SPRS (authoritative) + Pair (discovery) provider pair, the pair-client
builder, the format wrapper, the 422/429/upstream-failed response builders,
and the refine/recovery link-group assembly — everything the /search and
/date/{day} handlers delegate to. No route registration here;
:mod:`search_routes` keeps the handler bodies.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import date
from typing import Optional

import httpx
from fastapi import Response
from fastapi.responses import PlainTextResponse

from hansard_gateway import error_responses
from hansard_gateway.auth import AuthContext
from hansard_gateway.config import settings
from hansard_gateway.index.stage import stage_of
from hansard_gateway.models import SearchHit, SearchPage
from hansard_gateway.rate_limit import AdmissionResult, RateGate
from hansard_gateway.render import links
from hansard_gateway.render.recovery_links import build_zero_result_recovery
from hansard_gateway.search.pair import PairSearchProvider
from hansard_gateway.search.rank import Ranked, Sweep
from hansard_gateway.search.sprs import SprsSearchProvider, normalize_row
from hansard_gateway.sprs.client import SprsClient, UpstreamError
from hansard_gateway.sprs.payload import SPRS3_BOUNDARY_ISO

#: The module logger (upstream failures are logged, never silent).
_LOG = logging.getLogger(__name__)

#: Response headers for protected (token-bearing) responses (addendum §11-13).
_PROTECTED_HEADERS: dict[str, str] = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
}

#: Note for a sweep that stopped before the end of the result set.
_TRUNCATED_NOTE = (
    "Showing the first {n:,} of about {total:,} results: the upstream search "
    "stopped early. Narrow the query with a year or a speaker."
)

#: Note for page one when reports carry the title that was searched for.
_PINNED_NOTE = "The first {n} results carry the title you searched for."

#: Note for a page past the last one.
_PAST_END_NOTE = "This page is past the last page of results."


def format_response(body: str, *, fmt: str) -> Response:
    """Wrap a serialized body with the correct media type (spec §12)."""
    if fmt == "json":
        return Response(content=body, media_type="application/json",
                        headers=_PROTECTED_HEADERS)
    return PlainTextResponse(body, headers=_PROTECTED_HEADERS)


def page_note(*, sweep: Sweep, ranked: Ranked, page: int, page_count: int) -> Optional[str]:
    """The notes that explain this page (None when there is nothing to say)."""
    notes = []
    if page == 1 and ranked.pinned:
        notes.append(_PINNED_NOTE.format(
            n=min(ranked.pinned, ranked.first_page)))
    if sweep.truncated:
        notes.append(_TRUNCATED_NOTE.format(n=len(sweep.rows), total=sweep.total))
    if page_count and page > page_count:
        notes.append(_PAST_END_NOTE)
    return " ".join(notes) or None


def pair_client() -> httpx.AsyncClient:
    """The Pair discovery client (browser-ID header, bounded timeouts).

    F-5 (wave 6): read/write capped at the per-attempt timeout — a stalled
    Pair degrades to an empty discovery page (T-27-19), never a hang."""
    headers = {"Content-Type": settings.upstream_content_type,
               "X-Browser-ID": settings.pair_browser_id}
    timeout = httpx.Timeout(
        connect=settings.connect_timeout_s,
        read=settings.upstream_attempt_timeout_s,
        write=settings.upstream_attempt_timeout_s,
        pool=settings.connect_timeout_s)
    return httpx.AsyncClient(headers=headers, timeout=timeout)


async def run_search(
    *, gate: RateGate, ctx: AuthContext, query: str, date_from: Optional[date],
    date_to: Optional[date], speaker: Optional[str],
    cold_page_budget: Optional[int] = None,
) -> Optional[Sweep]:
    """Run SPRS (authoritative) and Pair (discovery, never with a speaker
    filter, which Pair cannot apply) at the same time.

    The route caches the sweep under the page-agnostic search key, so a
    clicked ?page=N never re-sweeps. None on an SPRS failure; Pair never
    aborts the route (T-27-19). ``cold_page_budget`` stops a large sweep
    after that many pages.
    """
    sprs_client = SprsClient(settings=settings, gate=gate, token_label=ctx.token_label)
    pair_http = None if speaker else pair_client()
    pair_task = None if pair_http is None else asyncio.create_task(
        PairSearchProvider(settings=settings, client=pair_http).search(
            query=query, date_from=date_from, date_to=date_to,
            speaker=None, page=1, limit=settings.pair_max_hits))
    try:
        sprs = SprsSearchProvider(settings=settings, client=sprs_client)
        rows, total, budget_truncated = await sprs.sweep_for(
            query=query, date_from=date_from, date_to=date_to,
            speaker=speaker, cold_budget=cold_page_budget)
        pair = await pair_task if pair_task else None
        return Sweep(
            rows=tuple(normalize_row(row) for row in rows), total=total,
            truncated=budget_truncated or len(rows) < total,
            pair=tuple(pair.hits) if pair else ())
    except UpstreamError as exc:
        _LOG.warning("search upstream failure", extra={"err": exc.detail})
        return None
    finally:
        if pair_task:
            pair_task.cancel()
            await asyncio.wait([pair_task])
        await sprs_client.aclose()
        if pair_http:
            await pair_http.aclose()


def _settled_sitting(*, index, sitting: date) -> list[SearchHit]:
    """One sitting's TOC from the local index ([] unless it is complete)."""
    return [
        SearchHit(report_id=report_id, link_id=link_id, date=sitting,
                  title=title or "(untitled)", report_type=report_type,
                  speaker=speaker, excerpt=None,
                  stage=stage or stage_of(report_type=report_type,
                                          sitting_date=sitting.isoformat(),
                                          text=None))
        for report_id, link_id, title, report_type, speaker, stage
        in index.sitting_reports(
            sitting.isoformat(), settings.date_index_min_crawl_lag_days)
    ]


async def sitting_toc(
    *, index, gate: RateGate, ctx: AuthContext, sitting: date
) -> tuple[Optional[list[SearchHit]], bool]:
    """One sitting's TOC as (hits, cacheable); hits is None on failure.

    The index serves settled sittings. Rows up to the sprs3 boundary carry an
    excerpt that the index does not hold, so for those it only stands in,
    uncached, while SPRS is failing.
    """
    settled = _settled_sitting(index=index, sitting=sitting)
    if settled and sitting.isoformat() > SPRS3_BOUNDARY_ISO:
        return settled, True
    hits = await sweep_sitting(gate=gate, ctx=ctx, sitting=sitting)
    if hits is None:
        return settled or None, False
    catalogue = index.catalogue
    return [
        replace(h, stage=known.stage)
        if h.stage is None and (known := catalogue.get(h.link_id)) else h
        for h in hits
    ], True


async def sweep_sitting(
    *, gate: RateGate, ctx: AuthContext, sitting: date
) -> Optional[list[SearchHit]]:
    """One full dedupe sweep of a single sitting (D-05 TOC source)."""
    sprs_client = SprsClient(settings=settings, gate=gate, token_label=ctx.token_label)
    try:
        provider = SprsSearchProvider(settings=settings, client=sprs_client)
        page = await provider.search(query="", date_from=sitting,
                                     date_to=sitting, speaker=None,
                                     page=1, limit=settings.cache_maxsize)
        return page.hits
    except UpstreamError as exc:
        _LOG.warning("sitting sweep upstream failure", extra={"err": exc.detail})
        return None
    finally:
        await sprs_client.aclose()


def _speaker_counts(hits: tuple[SearchHit, ...]) -> list[str]:
    """Distinct people among the hits, most frequent first (spec §4.4)."""
    counts: dict[str, int] = {}
    for hit in hits:
        for name in (hit.speaker or "").split(";"):
            if name.strip():
                counts[name.strip()] = counts.get(name.strip(), 0) + 1
    return [n for n, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


class TermSnapshot:
    """The stored terms, already read: all the recovery sections need."""

    def __init__(self, terms: list) -> None:
        self._terms = terms

    def terms_by_norm(self) -> list:
        """Same rows as ``IndexService.terms_by_norm``."""
        return self._terms


def search_refine(
    *, index, token: str, page: SearchPage, ranked: Ranked,
) -> dict[str, list[dict[str, str]]]:
    """The spec §4.4 link groups for /search (all from already-fetched data).

    No results at all swap the refine groups for the spec §6.1 recovery
    sections (did-you-mean / broader / ladder entry), never a bare 'no
    results'. Every link repeats the active filters."""
    kw = dict(token=token, query=page.query,
              date_from=page.filters["from"] or "",
              date_to=page.filters["to"] or "",
              speaker=page.filters["speaker"] or "")
    if not page.page_count:
        return build_zero_result_recovery(index=index, **kw)
    return {
        "refine_date": links.build_refine_by_date(
            hit_years=sorted({h.date.isoformat()[:4] for h in ranked.hits if h.date},
                             reverse=True),
            recent_years=[y for y, _n in index.years()],
            complete=not page.truncated, **kw),
        "refine_speaker": links.build_refine_by_speaker(
            speakers=_speaker_counts(ranked.hits), **kw),
        "related": links.build_related_terms(
            terms=index.terms_by_norm(), token=token, query=page.query),
        "pagination": links.build_pagination(
            page=page.page, limit=page.limit, page_count=page.page_count, **kw),
    }


def bad_request(
    *, fmt: str = "html", token: str,
    correction_url: Optional[str] = None, detail: Optional[str] = None,
) -> Response:
    """422 for invalid search parameters (addendum §18), format-aware (R-2a).

    ``token`` is the REQUEST token (R3): the error page's nav links must be
    built from it, never a stored default. ``correction_url`` + ``detail``
    (spec §6.3) carry the inferable corrected form + plain-language line."""
    return error_responses.build_error_response(
        status=settings.http_unprocessable,
        code=error_responses.CODE_INVALID_PARAMETER, fmt=fmt, token=token,
        correction_url=correction_url, detail=detail)


def admission_response(
    admission: AdmissionResult, *, fmt: str = "html", token: str
) -> Response:
    """Rate-gate denial → 429/503 (spec §16/§17), format-aware (R-2a)."""
    return error_responses.build_error_response(
        status=admission.status,
        code=error_responses.CODE_RATE_LIMITED, fmt=fmt, token=token)


def upstream_failed(fmt: str, token: str, detail: str) -> Response:
    """The 502 for a failed search/sitting sweep (delegated to main)."""
    from hansard_gateway.main import _error_response

    exc = UpstreamError(status=settings.http_bad_gateway, detail=detail)
    return _error_response("", token, exc, fmt=fmt)




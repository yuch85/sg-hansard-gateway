"""Search + date TOC routes (Plan 04) — kept out of main.py for the 300-LOC limit.

Both routes are mounted on the SAME protected router as /report (Wave 3
carry-forward): auth gate -> rate gate -> cache -> providers -> render.
SPRS is authoritative; Pair augments discovery (spec §6). The date route is
TOC-only — the local index or one searchResult sweep, no inline topic
fetches (D-05).

Provider/client/refine/response-helper bodies live in
:mod:`hansard_gateway.search.providers` (300-LOC split, Phase 27.1 wave 4).
"""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse

from hansard_gateway.auth import AuthContext, require_capability_token
from hansard_gateway import render
from hansard_gateway.config import Settings, settings
from hansard_gateway.openapi_schemas import date_responses, search_responses
from hansard_gateway.rate_limit import RateGate
from hansard_gateway.render import links
from hansard_gateway.render.recovery_links import corrected_form_for_422
from hansard_gateway.render import parse_iso_date
from hansard_gateway.models import SearchPage
from hansard_gateway.search.providers import (
    _PROTECTED_HEADERS,
    TermSnapshot,
    admission_response,
    bad_request,
    format_response,
    page_note,
    run_search,
    search_refine,
    sitting_toc,
    upstream_failed,
)
from hansard_gateway.search.rank import Filters, page_count, page_slice, rank
from hansard_gateway.sprs.cache import ReportCache

#: Allowed ``format`` query values (spec §12); HTML is the default.
_FORMATS: frozenset[str] = frozenset({"html", "json", "text"})


def register_search_routes(
    protected: APIRouter, *, cfg: Settings, gate: RateGate,
    cache: ReportCache, index,
) -> None:
    """Mount /search and /date/{day} on the shared protected router."""

    @protected.get("/search", responses=search_responses())
    async def search(
        request: Request,
        q: str,
        from_: Optional[str] = None,
        to: Optional[str] = None,
        speaker: Optional[str] = None,
        page: int = settings.search_min_page,
        limit: int = settings.search_max_limit,
        format: str = "html",
        ctx: AuthContext = Depends(require_capability_token),
    ) -> Response:
        """Search Hansard for ``q``; filters ``from_``/``to``/``speaker``/
        ``page``/``limit``. Every result link is token-preserving."""
        limit = max(cfg.search_min_page, min(limit, cfg.search_max_limit))
        from_ = from_ or request.query_params.get("from")
        date_from, date_to = parse_iso_date(from_), parse_iso_date(to)
        if max(len(q), len(speaker or "")) > cfg.search_max_query_len:
            return bad_request(fmt=format, token=ctx.token)
        if page < cfg.search_min_page:
            correction, detail = corrected_form_for_422(
                token=ctx.token, route="search", param="page", value=str(page),
                query=q, date_from=from_ or "", date_to=to or "",
                speaker=speaker or "")
            return bad_request(fmt=format, token=ctx.token,
                               correction_url=correction, detail=detail)
        bad_format = format not in _FORMATS
        if bad_format:
            correction, detail = corrected_form_for_422(
                token=ctx.token, route="search", param="format", value=format,
                query=q)
            return bad_request(fmt="html", token=ctx.token,
                               correction_url=correction, detail=detail)
        if (from_ and date_from is None) or (to and date_to is None):
            correction = detail = None
            if from_ and date_from is None:
                correction, detail = corrected_form_for_422(
                    token=ctx.token, route="search", param="from_",
                    value=from_, query=q, date_from=from_ or "",
                    date_to=to or "", speaker=speaker or "")
            elif to and date_to is None:
                correction, detail = corrected_form_for_422(
                    token=ctx.token, route="search", param="to",
                    value=to, query=q, date_from=from_ or "",
                    date_to=to or "", speaker=speaker or "")
            return bad_request(fmt=format, token=ctx.token,
                               correction_url=correction, detail=detail)

        admission = await gate.admit(token_label=ctx.token_label)
        if not admission.admitted:
            return admission_response(admission, fmt=format, token=ctx.token)

        # The cache key addresses the SWEEP, not the page: ranking and paging
        # are render-time work over the cached sweep, so a clicked ?page=N
        # never re-sweeps (the click-only pagination invariant).
        key = cache.search_key(
            keyword=q,
            date_from=date_from.isoformat() if date_from else "",
            date_to=date_to.isoformat() if date_to else "",
            speaker=speaker or "")
        sweep = cache.get(key=key)
        request.scope["state"]["cache_hit"] = sweep is not None
        if sweep is None:
            # The cold sweep is bounded to cfg.search_cold_page_budget pages
            # when the probed result set is large, so page 1 lands inside the
            # ~5s fetch budget of click-only LLM web tools.
            sweep = await run_search(
                gate=gate, ctx=ctx, query=q, date_from=date_from,
                date_to=date_to, speaker=speaker,
                cold_page_budget=cfg.search_cold_page_budget)
            if sweep is None:
                return upstream_failed(format, ctx.token,
                                       "search upstream failed")
            cache.set(key=key, value=sweep)

        ranked = rank(
            query=q, filters=Filters(date_from, date_to, speaker or None),
            sweep=sweep, catalogue=index.catalogue, limit=limit)
        pages = page_count(ranked, limit=limit)
        result = SearchPage(
            query=q, total=sweep.total, page=page, limit=limit,
            hits=list(page_slice(ranked, page=page, limit=limit)),
            provider="sprs", rendered_total=len(ranked.hits),
            truncated=sweep.truncated, page_count=pages,
            filters={"from": date_from.isoformat() if date_from else None,
                     "to": date_to.isoformat() if date_to else None,
                     "speaker": speaker or None})
        if format in ("json", "text"):
            return format_response(
                render.render_search_format(page=result, fmt=format,
                                            token=ctx.token), fmt=format)
        # The recovery sections compare the query with the whole term table.
        # That runs in a thread so other requests are still answered; the
        # terms are read here because the index is not shared across threads.
        refine = (
            search_refine(index=index, token=ctx.token, page=result,
                          ranked=ranked)
            if pages else
            await asyncio.to_thread(
                search_refine, index=TermSnapshot(index.terms_by_norm()),
                token=ctx.token, page=result, ranked=ranked))
        return HTMLResponse(
            render.render_search(
                page=result, token=ctx.token,
                page_note=page_note(sweep=sweep, ranked=ranked, page=page,
                                    page_count=pages),
                refine=refine),
            headers=_PROTECTED_HEADERS)

    @protected.get("/date/{day}", responses=date_responses())
    async def date_toc(
        request: Request,
        day: str,
        format: str = "html",
        ctx: AuthContext = Depends(require_capability_token),
    ) -> Response:
        """The sitting TOC (``yyyy-mm-dd``): every report for that day."""
        parsed = parse_iso_date(day)
        bad_format = format not in _FORMATS
        if parsed is None or bad_format:
            correction = detail = None
            if bad_format:
                correction, detail = corrected_form_for_422(
                    token=ctx.token, route="date", param="format", value=format)
            else:
                correction, detail = corrected_form_for_422(
                    token=ctx.token, route="date", param="day", value=day)
            return bad_request(fmt="html" if bad_format else format,
                               token=ctx.token,
                               correction_url=correction, detail=detail)
        admission = await gate.admit(token_label=ctx.token_label)
        if not admission.admitted:
            return admission_response(admission, fmt=format, token=ctx.token)
        day_iso = parsed.isoformat()
        key = f"date:{day_iso}"
        hits = cache.get(key=key)
        request.scope["state"]["cache_hit"] = hits is not None
        if hits is None:
            hits, cacheable = await sitting_toc(
                index=index, gate=gate, ctx=ctx, sitting=parsed)
            if hits is None:
                return upstream_failed(format, ctx.token, "sitting sweep failed")
            if cacheable:
                cache.set(key=key, value=hits)

        if format in ("json", "text"):
            return format_response(
                render.render_date_format(hits=hits, date_iso=day_iso,
                                          fmt=format, token=ctx.token),
                fmt=format)
        toc_nav = links.build_prev_next_sittings(
            token=ctx.token, day_iso=day_iso,
            sittings_around=index.sittings_around(day_iso))
        toc_nav.update(links.build_year_link(token=ctx.token, day_iso=day_iso))
        return HTMLResponse(
            render.render_date(hits=hits,
                               date_long=render.date_long(parsed),
                               token=ctx.token, day_iso=day_iso,
                               toc_nav=toc_nav),
            headers=_PROTECTED_HEADERS)

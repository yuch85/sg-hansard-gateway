"""Bill routes: the A-Z index of Bill titles and one page per Bill.

Index-only like the facet routes: zero upstream calls, quota-exempt, the same
token gate and the max-age=300 header.
"""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, Depends, Response
from fastapi.responses import HTMLResponse, PlainTextResponse

from hansard_gateway import error_responses, render
from hansard_gateway.auth import AuthContext, require_capability_token
from hansard_gateway.config import settings
from hansard_gateway.facet_routes import (
    _INDEX_HEADERS,
    _FacetData,
    _bad_request,
    _dispatch,
    _validate_format,
)
from hansard_gateway.index.catalogue import BillPage, reading_label
from hansard_gateway.index.loader import IndexService
from hansard_gateway.render.recovery_links import corrected_form_for_422
from hansard_gateway.render.urls import (
    abs_bill_url,
    abs_bills_url,
    abs_launcher_url,
    abs_report_url,
)

_LETTERS = "abcdefghijklmnopqrstuvwxyz0123456789"
_LETTER_RE = re.compile(r"^[a-z0-9]$")
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: Bill titles on one page of the A-Z index.
_PAGE_SIZE = 120


def _report_json(report, *, token: str) -> dict:
    return {
        "report_id": report.link_id,
        "title": report.title,
        "date": report.sitting_date,
        "reading": reading_label(report),
        "url": abs_report_url(token=token, link_id=report.link_id),
    }


def _bill_json(page: BillPage, *, token: str) -> str:
    return json.dumps({
        "title": page.title,
        "reports": [_report_json(r, token=token) for r in page.ranked],
        "passages": [
            {"title": p.title,
             "report_ids": [r.link_id for r in p.reports]}
            for p in page.passages
        ],
        "related": [
            {"title": e.title, "count": e.count,
             "url": abs_bill_url(token=token, slug=e.slug)}
            for e in page.related
        ],
    }, indent=2)


def _bill_text(page: BillPage, *, token: str) -> str:
    lines = [page.title, "", f"Reports, best first: {len(page.ranked)}"]
    for r in page.ranked:
        lines.append(f"- {r.title}, {r.sitting_date}, {reading_label(r)}")
        lines.append(f"  url: {abs_report_url(token=token, link_id=r.link_id)}")
    lines.append("")
    lines.append("Bills with the same parent name:")
    for e in page.related:
        lines.append(f"- {e.title} ({e.count} reports)")
        lines.append(f"  url: {abs_bill_url(token=token, slug=e.slug)}")
    return "\n".join(lines)


def _not_found(detail: str, *, fmt: str, token: str) -> Response:
    return error_responses.build_error_response(
        status=settings.http_not_found,
        code=error_responses.CODE_NOT_FOUND,
        fmt=fmt, token=token,
        correction_url=abs_bills_url(token=token),
        detail=f"{detail} Use Bills A-Z.",
    )


def register_bill_routes(protected: APIRouter, *, index: IndexService) -> None:
    @protected.get("/bills")
    async def bills_index(
        format: str = "html",
        ctx: AuthContext = Depends(require_capability_token),
    ) -> Response:
        """A-Z letter links to /bills/{letter}, for the letters that have Bills."""
        if not _validate_format(format):
            return _bad_request(fmt=format, token=ctx.token)
        catalogue = index.catalogue
        entries = []
        for letter in _LETTERS:
            if count := len(catalogue.bills_by_letter(letter)):
                entries.append((letter,
                                abs_bills_url(token=ctx.token, letter=letter),
                                count, "Bills"))
        data = _FacetData(
            heading="Bills A-Z",
            page_url=abs_bills_url(token=ctx.token),
            entries=entries,
            nav=[("Back to the launcher", abs_launcher_url(token=ctx.token))],
        )
        return _dispatch(format, data=data, token=ctx.token)

    @protected.get("/bills/{letter}")
    async def bills_letter(
        letter: str,
        page: int = 1,
        format: str = "html",
        ctx: AuthContext = Depends(require_capability_token),
    ) -> Response:
        """Every Bill title under a letter, 120 to a page, each linked to its page."""
        if not _validate_format(format) or not _LETTER_RE.match(letter):
            correction, detail = corrected_form_for_422(
                token=ctx.token, route="bill", param="letter", value=letter)
            return _bad_request(fmt=format, token=ctx.token,
                                correction_url=correction, detail=detail)
        titles = index.catalogue.bills_by_letter(letter)
        if not titles:
            return _not_found(f"No Bill title starts with “{letter}”.",
                              fmt=format, token=ctx.token)
        pages = -(-len(titles) // _PAGE_SIZE)
        if not 1 <= page <= pages:
            return _bad_request(
                fmt=format, token=ctx.token,
                correction_url=abs_bills_url(token=ctx.token, letter=letter),
                detail=f"“{letter}” has {pages} page{'s' if pages != 1 else ''}"
                       f", not page {page}.")
        shown = titles[(page - 1) * _PAGE_SIZE:page * _PAGE_SIZE]
        nav = []
        if page > 1:
            nav.append(("Previous", abs_bills_url(
                token=ctx.token, letter=letter, page=page - 1)))
        if page < pages:
            nav.append(("Next", abs_bills_url(
                token=ctx.token, letter=letter, page=page + 1)))
        nav += [("Back to Bills A-Z", abs_bills_url(token=ctx.token)),
                ("Back to the launcher", abs_launcher_url(token=ctx.token))]
        suffix = f", page {page} of {pages}" if pages > 1 else ""
        data = _FacetData(
            heading=f"Bills starting with “{letter}”{suffix}",
            page_url=abs_bills_url(token=ctx.token, letter=letter, page=page),
            entries=[(e.title, abs_bill_url(token=ctx.token, slug=e.slug),
                      e.count, "reports") for e in shown],
            nav=nav,
        )
        return _dispatch(format, data=data, token=ctx.token)

    @protected.get("/bill/{slug}")
    async def bill(
        slug: str,
        format: str = "html",
        ctx: AuthContext = Depends(require_capability_token),
    ) -> Response:
        """One Bill: its reports best first, then by passage, and the Bills of
        the same parent name. The slug is a title, a title less its "Bill", or a
        parent name."""
        if not _validate_format(format):
            return _bad_request(fmt=format, token=ctx.token)
        page = index.catalogue.bill(slug) if _SLUG_RE.match(slug) else None
        if page is None:
            return _not_found(f"No Bill is listed under “{slug}”.",
                              fmt=format, token=ctx.token)
        if format == "json":
            return Response(_bill_json(page, token=ctx.token),
                            media_type="application/json",
                            headers=_INDEX_HEADERS)
        if format == "text":
            return PlainTextResponse(_bill_text(page, token=ctx.token),
                                     headers=_INDEX_HEADERS)
        return HTMLResponse(
            render.render_bill(page=page, slug=slug, token=ctx.token),
            headers=_INDEX_HEADERS)

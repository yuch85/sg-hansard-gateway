"""Jinja2 rendering layer — server-rendered HTML, autoescaping ON.

The transcript is verbatim upstream markup crossing into the response, so
``autoescape=True`` is mandatory (T-27-13 XSS mitigation). No third-party page
resources are loaded (lock: no third-party resources) — only an inline critical
CSS block.
Protected pages carry a ``noindex,nofollow,noarchive`` robots meta; public pages
do not.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from hansard_gateway.origin import current_base
from hansard_gateway.models import HansardReport, SearchHit, SearchPage
from hansard_gateway.config import settings
from hansard_gateway.render.urls import abs_report_url  # noqa: F401
from hansard_gateway.render.parts import (
    ReportPart,
    SpeechSlice,
    clean_paragraph,
    split_report,
)
from hansard_gateway.render.toc import (
    build_toc_entries,
    classify_speaker,
    speaker_label,
)
# Absolute token-bearing URL builders live in :mod:`.urls` (spec R1/R3/R5);
# re-exported here so existing imports keep working (plan 27.1-02).
from hansard_gateway.render.urls import (  # noqa: F401
    abs_bills_url,
    abs_date_url,
    abs_format_sibling,
    abs_launcher_url,
    abs_members_url,
    abs_nav_url,
    abs_report_url,
    abs_search_url,
    abs_year_url,
    abs_years_url,
)
# Navigation page renderers (launcher/nav/facets) live in :mod:`.pages`;
# re-exported here so existing imports keep working (plan 27.1-02, 300-LOC split).
from hansard_gateway.render.pages import (  # noqa: F401
    render_bill,
    render_facet,
    render_concepts,
    render_launcher,
    render_nav,
    render_word,
)

#: Directory holding the Jinja2 templates (sibling of this package file).
_TEMPLATE_DIR = Path(__file__).parent / "templates"

#: robots meta value for protected (token-bearing) pages (addendum §13).
_PROTECTED_ROBOTS = "noindex,nofollow,noarchive"

#: referrer meta value for every page (addendum §11).
_REFERRER_POLICY = "no-referrer"

#: The ISO timestamp format for the provenance "Retrieved" line (spec §13).
_RETRIEVED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

#: The long form used for the report page's human-readable date.
_DATE_LONG = "%d %B %Y"


def _byline_parts(report: HansardReport, date_long: str) -> str:
    """The masthead byline — SLIMMED (v0.1.7 item A, dedup against the dls).

    The information ``<dl>`` (Date/Section/Source) + the provenance ``<dl>``
    (Report ID/Parliament No/Session No/Sitting No/Volume) OWN all structured
    metadata, so the byline repeats NONE of it (no date, parliament, session,
    sitting, or volume). It carries only what the dls do not: a compact
    descriptor — ``Hansard report — {topic_type}`` (or the bare descriptor
    when the report carries no topic type). HTML-only layout text (the text /
    json serializers never read it).

    ``date_long`` is accepted (not consumed) to keep the call site stable
    through the slimming — the slimmed byline carries no date."""
    del date_long  # unused by the slimmed byline (signature stability)
    if report.topic_type:
        return f"Hansard report — {report.topic_type}"
    return "Hansard report"


def _nav_context(token: Optional[str]) -> dict[str, Any]:
    """Global-nav-bar context (spec §5.1): four absolute token-bearing links.

    Empty for a tokenless page (the invalid-token 404 branch) — the include is
    additionally gated on ``token`` in base.html, so nothing leaks into the
    byte-identical 404 body (T-27.1-11).
    """
    if not token:
        return {}
    return {
        "nav_home_url": abs_launcher_url(token=token),
        # F-3 (wave 6): "Find a topic A-Z" points at the launcher — it IS the
        # letter index (the 36-letter block). The bare /a/{t}/nav path does
        # not exist (the ladder route is /nav/{prefix}, 1-5 chars only), so
        # the old target 404'd.
        "nav_index_url": abs_launcher_url(token=token),
        "nav_years_url": abs_years_url(token=token),
        "nav_bills_url": abs_bills_url(token=token),
    }


def _env() -> Environment:
    """Build the Jinja2 environment (autoescaping on, file loader)."""
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(
            enabled_extensions=("html", "htm", "xml"),
            default_for_string=True,
        ),
        trim_blocks=True,
        lstrip_blocks=True,
    )


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 Zulu string (provenance Retrieved)."""
    return datetime.now(timezone.utc).strftime(_RETRIEVED_FORMAT)


def date_long(day: date) -> str:
    """Human-readable long date (e.g. '19 October 2004')."""
    return day.strftime(_DATE_LONG)


def parse_iso_date(value: Optional[str]) -> Optional[date]:
    """Parse a yyyy-mm-dd query value (None when absent or malformed)."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _render(template: str, protected: bool, token: Optional[str] = None,
            **context: object) -> str:
    """Render a template with the shared base context injected.

    Wave-2 restyle defaults (report.html consumes them; the other page
    templates ignore them): empty TOC context + the shared speaker-label /
    classification helpers (so the template never re-implements the label
    rule the TOC builder uses — TOC and h3 can never drift).
    """
    context.setdefault("toc_entries", [])
    env = _env()
    tmpl = env.get_template(template)
    return tmpl.render(
        robots=_PROTECTED_ROBOTS if protected else None,
        referrer=_REFERRER_POLICY,
        base=current_base(settings.public_base_url),
        token=token,
        speaker_label=speaker_label,
        classify_speaker=classify_speaker,
        **_nav_context(token),
        **context,
    )


def render_index() -> str:
    """Render the public home page (placeholder links only, no auth bypass)."""
    return _render("index.html", protected=False)


def render_about() -> str:
    """Render the public about page (provenance / not-affiliated, spec §25)."""
    return _render("about.html", protected=False)


def _part_links(*, parts: tuple[ReportPart, ...], self_url: str) -> list[dict[str, str]]:
    """One link per part, naming its speeches and its first speakers."""
    links = []
    for part in parts:
        first, last = part.slices[0].speech, part.slices[-1].speech
        names = list(dict.fromkeys(
            speaker_label(speech=s.speech) for s in part.slices
            if classify_speaker(speaker_original=s.speech.speaker_original
                                or s.speech.speaker_name) == "mp"
        ))
        label = f"Part {part.number}: speeches {first.sequence} to {last.sequence}"
        if names:
            label += " (" + ", ".join(names[:4]) + (", and others" if len(names) > 4 else "") + ")"
        links.append({"label": label, "url": f"{self_url}?part={part.number}"})
    return links


def render_report(*, report: HansardReport, token: str, retrieved: str,
                  report_nav: Optional[dict[str, Any]] = None,
                  part: Optional[int] = None) -> str:
    """Render a report page (spec §5 contract) with token-preserving links.

    A report too long for one fetch is split by :func:`split_report`. Its full
    page starts with links to the parts and has no speaker index; with
    ``part`` the page holds that part only. Every speech has a cite link."""
    self_url = abs_report_url(token=token, link_id=report.report_id)
    parts = split_report(report)
    long = len(parts) > 1
    if part is not None:
        slices = parts[part - 1].slices
    else:
        slices = tuple(
            SpeechSlice(s, 0, len(s.paragraphs))
            for s in sorted(report.speeches, key=lambda s: s.sequence)
        )
    part_url = lambda n: f"{self_url}?part={n}" if part and 1 <= n <= len(parts) else None
    return _render(
        "report.html", protected=True, token=token,
        report=report,
        retrieved=retrieved,
        date_long=date_long(report.date),
        byline=_byline_parts(report, date_long=report.date.isoformat()),
        report_nav=report_nav or {},
        sitting_url=abs_date_url(token=token, day_iso=report.date.isoformat()),
        home_url=abs_launcher_url(token=token),
        json_url=abs_format_sibling(url=self_url, fmt="json"),
        text_url=abs_format_sibling(url=self_url, fmt="text"),
        slices=slices,
        part=part,
        part_count=len(parts),
        part_links=_part_links(parts=parts, self_url=self_url) if long and part is None else [],
        prev_part_url=part_url(part - 1) if part else None,
        next_part_url=part_url(part + 1) if part else None,
        self_url=self_url,
        cite_url=lambda sequence: abs_report_url(
            token=token, link_id=report.report_id, fragment=f"speech-{sequence}"),
        clean=clean_paragraph,
        toc_entries=[] if long and part is None else build_toc_entries(slices),
    )


def results_line(*, page: SearchPage, hits: list[SearchHit]) -> str:
    """The honest results header (F-4).

    ``page.rendered_total`` is the exact length of the ranked list. When the
    sweep stopped early ``page.total`` is the upstream's estimate of the full
    result set, and the header says so."""
    shown = len(hits)
    listed = page.rendered_total or shown
    line = (f"Results: {shown}" if shown == listed
            else f"Showing {shown} of {listed:,} results")
    if page.truncated and page.total > listed:
        line += f", about {page.total:,} match upstream"
    if page.page_count > 1:
        line += f" (page {page.page} of {page.page_count})"
    return line


def render_search(*, page: SearchPage, token: str, page_note: Optional[str] = None,
                  refine: Optional[dict[str, Any]] = None) -> str:
    """Render search results (spec §6) with token-preserving links."""
    from hansard_gateway.render.links import self_search_url

    self_url = self_search_url(
        token=token, query=page.query, date_from=page.filters["from"] or "",
        date_to=page.filters["to"] or "", speaker=page.filters["speaker"] or "",
        page=page.page, limit=page.limit,
    )
    context: dict[str, Any] = {
        "query": page.query,
        "total": page.total,
        "results_line": results_line(page=page, hits=page.hits),
        "hits": page.hits,
        "page_note": page_note,
        "refine": refine or {},
        "home_url": abs_launcher_url(token=token),
        "report_url": lambda link_id: abs_report_url(token=token, link_id=link_id),
        "reading": hit_reading,
        "self_url": self_url,
        "json_url": abs_format_sibling(url=self_url, fmt="json"),
        "text_url": abs_format_sibling(url=self_url, fmt="text"),
    }
    return _render("search.html", protected=True, token=token, **context)


def render_date(*, hits: list[SearchHit], date_long: str, token: str,
                query: str = "", day_iso: str = "",
                toc_nav: Optional[dict[str, Any]] = None) -> str:
    """Render a sitting TOC (spec §7) with token-preserving report links."""
    self_url = abs_date_url(token=token, day_iso=day_iso)
    context: dict[str, Any] = {
        "hits": hits,
        "date_long": date_long,
        "day_iso": day_iso,
        "query": query,
        "toc_nav": toc_nav or {},
        "home_url": abs_launcher_url(token=token),
        "report_url": lambda link_id: abs_report_url(token=token, link_id=link_id),
        "reading": hit_reading,
        "self_url": self_url,
        "json_url": abs_format_sibling(url=self_url, fmt="json"),
        "text_url": abs_format_sibling(url=self_url, fmt="text"),
    }
    return _render("date.html", protected=True, token=token, **context)


def render_error(*, report_id: str, token: Optional[str],
                 correction_url: Optional[str] = None,
                 detail: Optional[str] = None,
                 status: int = 0) -> str:
    """Render the two-branch error page (spec §6.2 — no fabrication).

    ``token=None`` renders the byte-identical production body (the
    no-enumeration 404). ``token=<real>`` renders the nav-bar branch with the
    plain-language ``detail`` line (422, spec §6.3), retry guidance
    (429/502/503/504, spec §6.4), and the ``correction_url`` finished link
    where inferable — all only for VALID-token errors."""
    return _render(
        "error.html",
        protected=token is not None,
        token=token,
        report_id=report_id,
        correction_url=correction_url,
        detail=detail,
        status=status,
    )


# The spec §12 format serializers (report / search / date JSON + text) live in
# :mod:`.formats` (300-LOC split, Phase 27.1 wave 6); re-exported here so
# existing ``from hansard_gateway.render import render_*_format`` keeps working.
from hansard_gateway.render.formats import (  # noqa: F401
    hit_reading,
    render_date_format,
    render_report_format,
    render_search_format,
)

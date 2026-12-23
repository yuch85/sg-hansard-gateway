"""Crawl entrypoint: date enumeration, incremental logic, index rebuild.

Run via ``uv run python -m crawl.crawl_main`` — directly, on a host timer
(cron / systemd), or as the in-image ``loop`` action (Phase 27.5). Every run
takes the single-writer flock (``crawl_db.index_lock``; a contender exits 3)
and honors the first-run guard: on a fresh deployment only the recent
``crawl_first_run_days`` window is crawled and persisted as
``meta.crawl_floor``, unless ``--cold`` / ``crawl_full_history`` asks for
full history. Default = incremental: dates already in ``crawl_state`` are
skipped unless they are due again: recent sittings on the
``crawl_recheck_tiers`` schedule (SPRS adds reports after a sitting first
appears), older ones after ``crawl_recrawl_age_days``, and dates without
reports only up to ``crawl_empty_recheck_days``. ``--cold`` forces a full rebuild from ``crawl_start_date`` (the
one-off RUNBOOK step).

A date whose fetch raises :class:`~crawl.crawl_client.CrawlTransientError`
is logged and skipped — NOT recorded as empty — so the next run retries it
(spec §3.1; T-27.1-04 accept: a down week never touches the live index).
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from crawl.crawl_client import CrawlClient, CrawlTransientError
from crawl import crawl_db
from crawl.crawl_db import atomic_swap, build_staging_index, staging_path
from hansard_gateway.config import Settings, settings as _settings
from hansard_gateway.index.stage import is_old_bill, stage_of

logger = logging.getLogger(__name__)

#: UTC timestamp format for crawl_state.crawled_at.
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 Zulu string."""
    return datetime.now(timezone.utc).strftime(_STAMP_FORMAT)


def _recheck_interval_days(
    cfg: Settings, *, sitting_age: int, had_reports: bool
) -> Optional[int]:
    """Days to wait before refetching a sitting date; None = never again.

    ``cfg.crawl_recheck_tiers`` covers recent sittings, whose reports SPRS may
    still be adding. ``crawl_recrawl_age_days`` caps every interval.
    """
    if not had_reports and sitting_age >= cfg.crawl_empty_recheck_days:
        return None
    for max_age, interval in cfg.crawl_recheck_tiers:
        if sitting_age < max_age:
            return min(interval, cfg.crawl_recrawl_age_days)
    return cfg.crawl_recrawl_age_days


def _is_due(
    cfg: Settings, entry: tuple[int, str], *, sitting_age: int, now: datetime
) -> bool:
    """Whether an already-crawled date needs another fetch."""
    had_reports, crawled_at = entry
    interval = _recheck_interval_days(
        cfg, sitting_age=sitting_age, had_reports=bool(had_reports)
    )
    if interval is None:
        return False
    try:
        crawled = datetime.fromisoformat(crawled_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    return (now - crawled).days >= interval


#: Days before a sitting that was due only for its missing stages is tried again.
_STAGE_RETRY_DAYS = 7


def _unstaged_dates(rows: list[dict], attempts: dict[str, str]) -> dict[str, Optional[str]]:
    """Sittings that hold an old Bill report whose stage was never recorded,
    with when their refetch last failed."""
    return {
        r["sitting_date"]: attempts.get(r["sitting_date"]) for r in rows
        if r.get("stage") is None
        and is_old_bill(r.get("report_type"), r["sitting_date"])
    }


def _stage_retry_due(attempted: Optional[str], *, now: datetime) -> bool:
    if attempted is None:
        return True
    try:
        tried = datetime.fromisoformat(attempted.replace("Z", "+00:00"))
    except ValueError:
        return True
    return (now - tried).days >= _STAGE_RETRY_DAYS


def _dates_from_state(
    cfg: Settings,
    state: dict[str, tuple[int, str]],
    *,
    start: date,
    end: date,
    cold: bool,
    unstaged: dict[str, Optional[str]] = {},
) -> list[date]:
    """Sitting dates to fetch: all of them when cold, else unknown or due. A
    sitting with unstaged old Bills is due unless it was tried this week."""
    now = datetime.now(timezone.utc)
    days = (start + timedelta(days=n) for n in range((end - start).days + 1))
    return [
        day
        for day in days
        if cold
        or (entry := state.get(day.isoformat())) is None
        or _is_due(cfg, entry, sitting_age=(end - day).days, now=now)
        or (day.isoformat() in unstaged
            and _stage_retry_due(unstaged[day.isoformat()], now=now))
    ]


def run_crawl(
    *,
    settings: Optional[Settings] = None,
    client: Optional[CrawlClient] = None,
    cold: bool = False,
    today: Optional[date] = None,
) -> int:
    """Execute one crawl run; return a process exit code.

    0 = success, 1 = failure, 3 = skipped because another crawl holds the
    single-writer lock on the index (T-27.5-01: a skip is neither success
    nor failure). The new index is built in a staging file from the live
    index's existing reports (minus the dates re-fetched this run) plus the
    newly fetched ones, and carries the merged ``crawl_state``. Nothing is
    written to the live file until the atomic swap, so any failure leaves
    it untouched.
    """
    cfg = settings or _settings
    index_db = cfg.index_db_path
    end = today or date.today()
    own_client = client is None
    crawl_client = client or CrawlClient(settings=cfg)
    try:
        try:
            with crawl_db.index_lock(index_db):
                return _run_crawl_locked(cfg, crawl_client, cold=cold, end=end)
        except crawl_db.CrawlLockedError:
            logger.warning(
                "another crawl holds the lock on %s — skipping this run", index_db
            )
            return 3
        except OSError:
            # e.g. the index directory does not exist: the pre-27.5 contract
            # was a plain failed run (rc 1), not a traceback out of run_crawl.
            logger.exception("crawl run failed — cannot take the lock on %s", index_db)
            return 1
    finally:
        if own_client:
            crawl_client.close()


def _run_crawl_locked(
    cfg: Settings, crawl_client: CrawlClient, *, cold: bool, end: date
) -> int:
    """The crawl body, run under ``index_lock`` (see :func:`run_crawl`)."""
    index_db = cfg.index_db_path
    old_rows, state, distrusted = crawl_db.read_live(index_db)
    start, floor = crawl_db.crawl_window(
        cfg, state, distrusted, cold=cold, end=end, has_rows=bool(old_rows)
    )
    unstaged = _unstaged_dates(old_rows, crawl_db.read_stage_attempts(index_db))
    failed: dict[str, str] = {}
    dates = _dates_from_state(
        cfg, state, start=start, end=end, cold=cold, unstaged=unstaged
    )
    logger.info(
        "crawl run: %d dates to fetch (%s -> %s, cold=%s, floor=%s), %d existing reports",
        len(dates),
        start.isoformat(),
        end.isoformat(),
        cold,
        floor,
        len(old_rows),
    )
    old_counts = Counter(r["sitting_date"] for r in old_rows)
    new_rows: list[dict] = []
    replaced: set[str] = set()
    updates: dict[str, tuple[int, str]] = {}
    skipped = 0
    for day in dates:
        iso = day.isoformat()
        try:
            fetched = crawl_client.search_sitting(sitting=day)
        except CrawlTransientError as exc:
            # Skip (not empty): the date retries on the next run.
            logger.error(
                "skipping %s — transient upstream failure (will retry)",
                iso,
                extra={"detail": exc.detail, "status": exc.status},
            )
            skipped += 1
            failed[iso] = _now_iso()
            continue
        if len(fetched) < old_counts[iso]:
            # A smaller answer than what is indexed is not trusted to delete
            # reports (keep rows and state, retry later).
            logger.warning(
                "%d reports answered for %s which has %d indexed — kept",
                len(fetched),
                iso,
                old_counts[iso],
            )
            skipped += 1
            failed[iso] = _now_iso()
            continue
        stamped_at = _now_iso()
        updates[iso] = (int(bool(fetched)), stamped_at)
        replaced.add(iso)
        for row in fetched:
            new_rows.append(_to_report_row(row, day=day, stamped_at=stamped_at))
    rows = [r for r in old_rows if r["sitting_date"] not in replaced] + new_rows

    staging = staging_path(index_db)
    try:
        build_staging_index(rows, index_db, settings=cfg)
        crawl_db.write_state(staging, {**state, **updates})
        # The governing floor must be re-written into EVERY staging build it
        # governs (checker 3, defect 1): build_index only writes meta.build_id,
        # so a floor not re-written here would vanish at the swap. A cold /
        # full-history / distrust run clears it (floor None -> delete).
        crawl_db.write_crawl_floor(staging, floor)
        # A refused or failed stage refetch is not retried for a week; the
        # record keeps only sittings that are still unstaged.
        crawl_db.write_stage_attempts(
            staging,
            {d: at for d, at in {**unstaged, **failed}.items()
             if at and d not in replaced and d in unstaged},
        )
    except Exception:
        logger.exception(
            "index build failed — live index untouched (%s)", index_db
        )
        staging.unlink(missing_ok=True)
        return 1
    build_id = atomic_swap(live=index_db, settings=cfg)
    logger.info(
        "crawl run complete: build_id=%s rows=%d new_rows=%d dates_fetched=%d "
        "dates_skipped=%d max_sitting_date=%s",
        build_id,
        len(rows),
        len(new_rows),
        len(updates),
        skipped,
        max((r["sitting_date"] for r in rows), default="none"),
    )
    return 0


def _to_report_row(
    row: dict, *, day: date, stamped_at: str
) -> dict:
    """Map one raw searchResult row onto the index report shape."""
    report_id = str(row.get("reportId") or "")
    html_file = row.get("htmlFileName")
    link_id = str(html_file) if html_file else report_id.rstrip("#")
    return {
        "report_id": report_id,
        "link_id": link_id,
        "sitting_date": day.isoformat(),
        "title": str(row.get("title") or ""),
        "report_type": row.get("reportType"),
        "speaker": row.get("mpNames"),
        "crawled_at": stamped_at,
        "stage": stage_of(report_type=row.get("reportType"),
                          sitting_date=day.isoformat(),
                          text=row.get("reportContent") or ""),
    }


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint: ``python -m crawl.crawl_main [loop] [--cold]``."""
    parser = argparse.ArgumentParser(
        description="Crawl SPRS sitting TOCs into the local term index."
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=("loop",),
        help="'loop': crawl immediately, then every crawl_interval_hours "
        "until signalled (27.5); other flags are ignored in loop mode",
    )
    parser.add_argument(
        "--cold",
        action="store_true",
        help="full rebuild from crawl_start_date (one-off RUNBOOK step)",
    )
    parser.add_argument(
        "--seed-state",
        action="store_true",
        help="one-off, no network: rebuild crawl_state from the live index",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="logging verbosity (default INFO)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    try:
        if args.action == "loop":
            from crawl.crawl_loop import run_loop

            return run_loop()
        if args.seed_state:
            from crawl.crawl_seed import seed_state

            return seed_state()
        return run_crawl(cold=args.cold)
    except Exception:
        logger.exception("crawl run failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

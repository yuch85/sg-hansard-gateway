"""Central configuration for the Hansard Gateway.

Single source of truth for every limit, timeout, TTL, hostname, and port in the
service (STYLE.md: no magic numbers outside config; D-12). All other modules
import the module-level `settings` singleton and never hardcode their own
constants.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# --- Deployment env var names (27.2-REQ-02) ------------------------------------
#: Bind port override (systemd unit / Docker image).
ENV_APP_PORT = "HANSARD_APP_PORT"
#: Term index DB location override (container mount point).
ENV_INDEX_DB_PATH = "HANSARD_INDEX_DB_PATH"
#: Token store location override (container mount point).
ENV_TOKENS_PATH = "HANSARD_TOKENS_PATH"
#: Public origin override (different domain per deployment).
ENV_PUBLIC_BASE_URL = "HANSARD_PUBLIC_BASE_URL"
#: Structured request-log file override (D-09).
ENV_LOG_FILE = "HANSARD_LOG_FILE"
#: robots.txt override file (27.2-REQ-05); unset = the built-in default body.
ENV_ROBOTS_PATH = "HANSARD_ROBOTS_PATH"

# --- Crawl env var names (27.5: crawl settings become env-overridable) ---------
#: Enumeration floor for sitting dates (YYYY-MM-DD).
ENV_CRAWL_START_DATE = "HANSARD_CRAWL_START_DATE"
#: Re-fetch any sitting crawled more than this many days ago.
ENV_CRAWL_RECRAWL_AGE_DAYS = "HANSARD_CRAWL_RECRAWL_AGE_DAYS"
#: Re-check report-less sittings newer than this many days (0 = never).
ENV_CRAWL_EMPTY_RECHECK_DAYS = "HANSARD_CRAWL_EMPTY_RECHECK_DAYS"
#: =1: run the in-image crawl loop alongside the server (off by default).
ENV_CRAWL_ENABLED = "HANSARD_CRAWL_ENABLED"
#: Hours between crawl-loop ticks (the first tick is immediate).
ENV_CRAWL_INTERVAL_HOURS = "HANSARD_CRAWL_INTERVAL_HOURS"
#: =1: crawl full history from crawl_start_date (disables the first-run guard).
ENV_CRAWL_FULL_HISTORY = "HANSARD_CRAWL_FULL_HISTORY"
#: First-run guard: a fresh index crawls only this many days back.
ENV_CRAWL_FIRST_RUN_DAYS = "HANSARD_CRAWL_FIRST_RUN_DAYS"


@dataclass(frozen=True)
class Settings:
    """Immutable runtime configuration. Every field has a locked default."""

    # --- Per-token rate limits (addendum §16) ---
    #: Bumped for the prefix ladder (spec 7.4): a research session now costs
    #: 4-8 extra index-only hops before the first search.
    per_token_rate_per_min: int = 300
    per_token_rate_per_day: int = 5000
    per_token_concurrent_upstream: int = 5

    # --- Global upstream concurrency (addendum §17) ---
    global_upstream_concurrency: int = 15

    # --- Search limits (addendum §18) ---
    search_max_query_len: int = 300
    search_max_limit: int = 50
    #: Zero-result suggestions compare at most this many distinct query words
    #: with the term table, so the cost does not grow with the query length.
    suggest_max_words: int = 8
    search_min_page: int = 1

    # --- In-process upstream-content cache (D-13, spec §15) ---
    cache_ttl_s: int = 600
    #: Upper bound on cached entries; the TTL is the primary eviction policy.
    cache_maxsize: int = 1000

    # --- Upstream timeouts (spec §16; F-5 wave 6 per-attempt cap) ---
    connect_timeout_s: float = 5.0
    #: Per-ATTEMPT read/write cap on every upstream call (F-5). SPRS
    #: occasionally stalls ~35s host-side; with this cap a stall degrades to
    #: a fast 5xx-with-nav (3 attempts x 15s + backoff ≈ 50s worst case)
    #: instead of hanging a client that has a shorter fetch timeout.
    upstream_attempt_timeout_s: float = 15.0

    # --- Retry policy (D-07) ---
    retry_attempts: int = 3
    retry_backoff_s: float = 0.5

    # --- Upstream endpoints / SSRF allowlist (addendum §20) ---
    upstream_base: str = "https://sprs.parl.gov.sg/search"
    upstream_host_allowlist: tuple[str, ...] = (
        "sprs.parl.gov.sg",
        "search.pair.gov.sg",
    )
    pair_host: str = "search.pair.gov.sg"

    # --- Browser-like fixed header set (RESEARCH Finding 2) ---
    upstream_user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )
    upstream_content_type: str = "application/json"
    upstream_referer: str = "https://sprs.parl.gov.sg/search/"
    #: Base of the official public record URL (provenance, spec §13).
    upstream_public_base: str = "https://sprs.parl.gov.sg"

    # --- Self URL (absolute, token-bearing links in responses) ---
    #: Canonical public origin of THIS gateway. Used to build absolute
    #: token-preserving URLs in JSON/HTML so a client (e.g. an LLM web tool)
    #: can follow a server-issued link without reconstructing it.
    public_base_url: str = "https://hansard.example.org"

    # --- Capability-token shape guard (min/max total length of a valid token) ---
    token_min_len: int = 23
    token_max_len: int = 123

    # --- Search sweep parameters (D-06, sgparl algorithm) ---
    #: Rows per upstream searchResult page (the upstream's own page size).
    search_page_size: int = 20
    #: Up to this many probe fetches for maxResult (LB nodes disagree on totals).
    search_max_probes: int = 3
    #: Stop after this many consecutive sweeps gain no new unique rows.
    search_max_no_gain: int = 4
    #: COLD-sweep page budget (27.1-search-hop-rectify). A first-page sweep
    #: whose probed maxResult exceeds budget*page_size stops after `budget`
    #: sweep pages and returns the rows collected so far (a normal 200 page
    #: with the F-4 honest header + a rendered continuation link). 5 pages =
    #: 100 rows ~= 8 upstream POSTs ~= 1-2s of SPRS latency — inside the
    #: ~5s fetch budget of the free-tier LLM web tools that can only click
    #: rendered links. Queries whose probed total fits in the budget sweep to
    #: completion and cache exactly as before.
    search_cold_page_budget: int = 5

    #: Crawl ceiling per sitting day, whatever total the upstream reports.
    #: The busiest indexed day has 198 reports, about 10 pages.
    crawl_max_pages_per_sitting: int = 100

    # --- Request log (one JSON line per request) ---
    #: The log file rolls over at this size and keeps this many old files.
    log_max_bytes: int = 20_000_000
    log_backup_count: int = 5
    #: Longest value taken from a request into one log field.
    log_max_field_len: int = 500

    # --- Pair provider (27-PAIR-SPIKE: X-Browser-ID header, fixed per process) ---
    pair_browser_id: str = "00000000-0000-4000-8000-000000000000"
    #: Pair rows are discovery-only (spec §6); capped below the search limit.
    pair_max_hits: int = 20
    pair_source: str = "hansard"
    #: Pair success status is 201 (verified in the spike), not 200.
    pair_success_status: int = 201
    pair_api_path: str = "/api/v1/search"

    # --- Term index / prefix ladder (Phase 27.1, spec §3 + §4) ---
    #: Local metadata-only index DB (0600, gitignored; built by the offline crawl).
    index_db_path: Path = field(default_factory=lambda: Path("~/.hansard/index.db").expanduser())
    #: Max prefix depth a term is reachable at (spec §4.2; depth 5 confirmed against live SPRS).
    ladder_depth: int = 5
    #: A ladder or word page lists at most this many topics.
    ladder_term_cap: int = 100
    #: Topics kept when a ladder page is over the cap.
    ladder_truncate_at: int = 100
    #: A child holding more than this many terms is "fat": Block B skip-level
    #: renders its grandchildren alongside it (skip-level addition).
    fat_branch_threshold: int = 2000
    #: Launcher "Common topics" count (spec §4.1).
    common_topics_n: int = 150
    #: Launcher "Recent sittings" count (spec §4.1).
    recent_sittings_n: int = 30
    #: Zero-result "Did you mean" count (spec §6.1).
    did_you_mean_n: int = 20
    #: Search "Related topics" count (spec §4.4).
    related_terms_n: int = 20
    #: Report page "top-N title terms" links (spec §4.4).
    report_title_terms_n: int = 5
    #: Search "Refine by speaker" count (spec §4.4).
    refine_speakers_n: int = 20
    #: Search "Refine by date" recent-years count (spec §4.4).
    recent_years_n: int = 10

    # --- Crawl job (Phase 27.1, spec §3.1) ---
    #: Floor for sitting-date enumeration (Parliament's first sitting era).
    crawl_start_date: str = "1955-01-01"
    #: Re-fetch any sitting crawled more than this many days ago.
    crawl_recrawl_age_days: int = 90
    #: Re-check a sitting that had no reports while it is newer than this many
    #: days (late-posted reports); older empty sittings stay skipped. 0 = never.
    crawl_empty_recheck_days: int = 90
    #: (sitting newer than this many days, days between re-fetches), youngest
    #: first; interval 0 = every run. Older sittings: crawl_recrawl_age_days.
    crawl_recheck_tiers: tuple[tuple[int, int], ...] = ((30, 0), (90, 7))

    #: /date/{day} is served from the index once the sitting has been crawled
    #: at least this many days after it sat; earlier crawls may be incomplete.
    date_index_min_crawl_lag_days: int = 30

    # --- In-image crawl loop (Phase 27.5) ---
    #: =1 runs the crawl loop next to the server; off by default so a bare
    #: `docker run` never crawls.
    crawl_enabled: bool = False
    #: Hours between crawl-loop ticks (the first tick runs immediately).
    crawl_interval_hours: float = 24.0
    #: =1 disables the first-run guard: crawl from crawl_start_date and clear
    #: any stored crawl floor.
    crawl_full_history: bool = False
    #: First-run guard window: a fresh deployment crawls only this many days
    #: back (persisted as meta.crawl_floor) instead of full history.
    crawl_first_run_days: int = 31

    # --- Page budgets (spec §7.1) ---
    page_budget_html_bytes: int = 102400
    page_budget_links: int = 400
    page_budget_css_bytes: int = 2048

    # --- Service ---
    app_port: int = 8765
    tokens_path: Path = field(default_factory=lambda: Path("tokens.yaml"))
    parser_version: str = "sprs-1.0"
    #: Structured request-log file (D-09). Empty = stream only (test default);
    #: the systemd unit sets HANSARD_LOG_FILE.
    log_file: str = field(
        default_factory=lambda: os.environ.get("HANSARD_LOG_FILE", "")
    )
    #: Operator-supplied robots.txt override file (27.2-REQ-05). None = serve
    #: the built-in default body; a path to an existing file is served verbatim
    #: (retrieval policy, NOT access control — RFC 9309).
    robots_path: Optional[Path] = field(default=None)

    # --- Sliding-window lengths (derived from the per-minute / per-day limits) ---
    minute_window_s: int = 60
    day_window_s: int = 86400

    # --- HTTP status codes (named, not magic) ---
    http_bad_request: int = 400
    http_not_found: int = 404
    http_unprocessable: int = 422
    http_too_many_requests: int = 429
    http_internal_error: int = 500
    http_bad_gateway: int = 502
    http_unavailable: int = 503
    http_gateway_timeout: int = 504


#: Words that hydrate a boolean env var as True (any case).
_ENV_TRUE_WORDS = frozenset({"1", "true", "yes"})
#: Words that hydrate a boolean env var as False (any case); anything else
#: warns and falls back to the default.
_ENV_FALSE_WORDS = frozenset({"0", "false", "no"})


def _env_bool(name: str, default: bool) -> bool:
    """Hydrate a boolean env var; unrecognised values warn + keep the default.

    27.5 warn-and-default hydration: a malformed HANSARD_CRAWL_* value must
    never raise out of config import — the server imports this module at boot.
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    word = raw.strip().lower()
    if word in _ENV_TRUE_WORDS:
        return True
    if word in _ENV_FALSE_WORDS:
        return False
    logger.warning("ignoring unrecognised boolean %s=%r - using default %s", name, raw, default)
    return default


def _env_int(name: str, default: int, *, positive: bool = False, minimum: Optional[int] = None) -> int:
    """Hydrate an integer env var; malformed/out-of-range warns + default.

    Underscore literals ("1_000") are rejected: Python's int() accepts them,
    but an env var is not a Python literal (review 2, finding 4).
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    if "_" in raw:
        logger.warning("ignoring non-integer %s=%r - using default %s", name, raw, default)
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        logger.warning("ignoring non-integer %s=%r - using default %s", name, raw, default)
        return default
    if positive and value <= 0:
        logger.warning("ignoring non-positive %s=%r - using default %s", name, raw, default)
        return default
    if minimum is not None and value < minimum:
        logger.warning("ignoring out-of-range %s=%r (minimum %d) - using default %s", name, raw, minimum, default)
        return default
    return value


def _env_float(name: str, default: float, *, positive: bool = False) -> float:
    """Hydrate a float env var; malformed/non-positive warns + default."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    import math

    if "_" in raw:
        logger.warning("ignoring non-numeric %s=%r - using default %s", name, raw, default)
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        logger.warning("ignoring non-numeric %s=%r - using default %s", name, raw, default)
        return default
    if not math.isfinite(value):
        logger.warning("ignoring non-finite %s=%r - using default %s", name, raw, default)
        return default
    if positive and value <= 0:
        logger.warning("ignoring non-positive %s=%r - using default %s", name, raw, default)
        return default
    return value


def _env_date(name: str, default: str) -> str:
    """Hydrate a YYYY-MM-DD date env var; malformed warns + default."""
    import datetime as _dt

    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        _dt.datetime.strptime(raw.strip(), "%Y-%m-%d")
    except ValueError:
        logger.warning("ignoring malformed date %s=%r (want YYYY-MM-DD) - using default %s", name, raw, default)
        return default
    return raw.strip()


def _env_settings() -> Settings:
    """Build the Settings singleton from the locked defaults + HANSARD_* env.

    Every deployment-relevant field is overridable (27.2-REQ-02); the
    capability-token shape guard (token_min_len/token_max_len) is deliberately
    NOT overridable — auth.py builds its token regex from those at import.
    Hydrating here (before any consumer import) is what makes a fresh
    container honor its env. The six 27.2 deployment vars keep their strict
    behavior; the seven 27.5 crawl vars hydrate warn-and-default.
    """
    defaults = Settings()
    overrides: dict[str, object] = {}
    if os.environ.get(ENV_APP_PORT):
        overrides["app_port"] = int(os.environ[ENV_APP_PORT])
    if os.environ.get(ENV_INDEX_DB_PATH):
        overrides["index_db_path"] = Path(os.environ[ENV_INDEX_DB_PATH]).expanduser()
    if os.environ.get(ENV_TOKENS_PATH):
        overrides["tokens_path"] = Path(os.environ[ENV_TOKENS_PATH]).expanduser()
    if os.environ.get(ENV_PUBLIC_BASE_URL):
        overrides["public_base_url"] = str(os.environ[ENV_PUBLIC_BASE_URL])
    if os.environ.get(ENV_LOG_FILE):
        overrides["log_file"] = str(os.environ[ENV_LOG_FILE])
    if os.environ.get(ENV_ROBOTS_PATH):
        overrides["robots_path"] = Path(os.environ[ENV_ROBOTS_PATH]).expanduser()
    # 27.5 crawl vars (warn-and-default: never raise out of config import).
    if os.environ.get(ENV_CRAWL_START_DATE):
        overrides["crawl_start_date"] = _env_date(ENV_CRAWL_START_DATE, defaults.crawl_start_date)
    if os.environ.get(ENV_CRAWL_RECRAWL_AGE_DAYS):
        overrides["crawl_recrawl_age_days"] = _env_int(
            ENV_CRAWL_RECRAWL_AGE_DAYS, defaults.crawl_recrawl_age_days, minimum=0
        )
    if os.environ.get(ENV_CRAWL_EMPTY_RECHECK_DAYS):
        overrides["crawl_empty_recheck_days"] = _env_int(
            ENV_CRAWL_EMPTY_RECHECK_DAYS, defaults.crawl_empty_recheck_days, minimum=0
        )
    if os.environ.get(ENV_CRAWL_ENABLED):
        overrides["crawl_enabled"] = _env_bool(ENV_CRAWL_ENABLED, defaults.crawl_enabled)
    if os.environ.get(ENV_CRAWL_INTERVAL_HOURS):
        overrides["crawl_interval_hours"] = _env_float(
            ENV_CRAWL_INTERVAL_HOURS, defaults.crawl_interval_hours, positive=True
        )
    if os.environ.get(ENV_CRAWL_FULL_HISTORY):
        overrides["crawl_full_history"] = _env_bool(ENV_CRAWL_FULL_HISTORY, defaults.crawl_full_history)
    if os.environ.get(ENV_CRAWL_FIRST_RUN_DAYS):
        overrides["crawl_first_run_days"] = _env_int(
            ENV_CRAWL_FIRST_RUN_DAYS, defaults.crawl_first_run_days, positive=True
        )
    return replace(defaults, **overrides)


#: Module-level singleton consumed across the package.
settings = _env_settings()

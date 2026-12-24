# sg-hansard-gateway

**Give any chat app access to Singapore Parliamentary Hansard over plain HTTP — no MCP server, no plugin, no SDK, no browser automation.**

sg-hansard-gateway is a **self-hosted** gateway: a single small Docker
container that your AI client talks to over ordinary `GET` requests. It is
not a hosted SaaS — you run it, you hold the tokens, and the gateway fetches
from the official Singapore Parliamentary Reports Service (SPRS) on your
client's behalf.

## 30-second explanation

1. Run the gateway (one container; it boots in an empty state and serves
   immediately).
2. Generate a capability token (`hg-tokens generate <label>` — the plaintext
   is printed once; only its SHA-256 digest is ever stored).
3. Hand the AI client your gateway URL + the token — and the short
   [client instruction sheet](docs/chat-instructions.md) when the client can
   only open URLs and follow links. That's it: **no client-side
   configuration** — nothing to install, register, or wire up inside the AI
   app.
4. The client searches Hansard, browses sittings by date, and reads full
   verbatim transcripts — each with a SHA-256 provenance footer and a link
   back to the official record.
5. Every result stays traceable to the official Parliamentary source; the
   official record remains the authoritative one.

"Three steps" is about the client. As the operator you do still deploy the
container, set `HANSARD_PUBLIC_BASE_URL`, create a token, and (for the local
term index) run a crawl — the quickstart below covers all of it.

## Demo

[![ChatGPT demo of the Hansard Gateway](docs/demo-poster.png)](https://yuch85.github.io/sg-hansard-gateway/media/demo-chatgpt.mp4)
<sub><b>▶️ Watch the demo</b> (plays in a new tab · ~55 s · [mp4](media/demo-chatgpt.mp4), 7.1 MB)</sub>

The video is a screen recording of the exact documented flow: a constant
start URL pasted into **ChatGPT** (Mode 1), with no headless browser and no
URLs constructed by the client. ChatGPT answers from the gateway and cites
the report ids and SHA-256 footers it read. This is the only AI client
verified end-to-end; the design targets the capability envelope, not
ChatGPT specifically — see [Why two modes?](#why-two-modes).

## Why this exists

The Hansard is publicly available to anyone using a normal browser — but a
chat client's web-fetching capability does not necessarily execute or
interact with the site's JavaScript in the same way. The official
Singapore Parliamentary Reporting System (SPRS) presents Hansard through a
JavaScript-driven web application; a plain HTTP `GET` of a page from it does
not give a fetching client the same usable search and navigation experience
a human gets in a browser. The point is not that SPRS is inaccessible — it
is that a human-accessible web application is not, by itself, an
AI-fetchable web resource.

This gateway closes that gap: it exposes the same Hansard capability as
ordinary server-rendered HTTP — pages with no JavaScript to execute and
links to follow.

### The trick: make Hansard link-navigable

Mode 1 is not "an HTML version of the API." It turns the searchable Hansard
corpus into a **finite, pre-indexed navigation tree**: a start page,
topic-search and A–Z ladder pages, result pages, sitting pages, and report
pages, where every page carries rendered links to the next. The gateway's
local index is what makes the traversal bounded — the client never needs to
invent or construct the next URL. It opens one page, reads it, follows a
link, and repeats:

> start page → ladder / topic link → search results → report link → full
> transcript

A constrained AI does not need API access, URL construction, JavaScript
execution, browser automation, or an MCP integration. It only needs to be
able to open a page and follow links. Mode 1 reduces the problem from
"Can the AI operate this web application?" to "Can the AI follow a link?"

## Why two modes?

Different AI clients have different web capabilities, and the gateway
exposes the same Hansard resource to both ends of that envelope. The design
rule: don't build for the most sophisticated client — identify the smallest
capability that is widely available (open a URL, follow rendered links),
and build the thinnest server-side layer that converts Hansard into that
interaction model. More capable clients skip the constraint and issue direct
`GET`s:

- **Some clients can open a URL and follow rendered links, but cannot
  reliably construct arbitrary URLs** (ChatGPT's web tool is the reference
  case).
- **More capable agents can issue ordinary HTTP GET requests** (coding
  agents, API tools, curl).

Rather than pick one client or bolt on a per-client integration (MCP, a
plugin, an SDK), the gateway adds a thin interoperability layer: two access
modes over the same server-rendered content.

| | **Mode 1 — drop-in (click-only)** | **Mode 2 — direct GET** |
|---|---|---|
| For | Chat apps whose web tool can open a URL and follow links (ChatGPT is the reference client — see the [demo](#demo)) | More capable agents that can issue plain HTTP GETs (code tools, API tools) |
| How | Paste the [instruction sheet](docs/chat-instructions.md) with your URL + token. The client opens the start page `{your-url}/a/{token}/` and moves **only by following rendered links** — the pre-indexed navigation tree described in [The trick](#the-trick-make-hansard-link-navigable) | The same content as plain `GET`s: `/a/{token}/search?q=…`, `/a/{token}/date/YYYY-MM-DD`, `/a/{token}/report/REPORT_ID` |
| Setup | The sample sheet is [`docs/chat-instructions.md`](docs/chat-instructions.md) — paste PART A as-is (it's written to be dropped in as the first message or a system instruction) | Nothing to install; endpoints are documented inline in the sheet and in the public machine contract `{your-url}/openapi.json` |
| Trust | The client is fenced by the instructions ("never invent a URL") | No fence needed — the client is already programmatic |
| Status | **Verified** with ChatGPT (the demo above) | **Verified** at the HTTP level (the offline test suite exercises every endpoint directly); no individual agent product is verified end-to-end |

Mode 2 is a strict superset of Mode 1: every Mode 2 URL is exactly the link
a Mode 1 page renders. If your client can do both, Mode 1 is the proven
path; Mode 2 is the escape hatch for clients whose browsing tool refuses the
start page.

### What a fresh client needs to know

- **Mode 1 clients**: the constant start URL `{BASE_URL}/a/{TOKEN}/` and the
  sheet's navigation rule — open it, then move only by following links. The
  start page lists the endpoint families with token-preserving example
  links, so the client never needs to know any other URL.
- **Mode 2 clients**: the base URL, the token, and the three endpoint
  patterns above (plus `&format=json|text` on any of them). The full machine
  contract — schemas, error envelope, retry semantics — is public at
  `{your-url}/openapi.json` with no token, and an agent handed only the base
  URL + token can self-orient from the guide published inside it.

## Architecture

The gateway is deliberately a thin layer, not a platform:

- **Plain HTTP.** Server-rendered HTML (plus `?format=json` and `?format=text`
  siblings on every content route). No JavaScript, no login forms, no
  third-party resources — which is exactly what link-following clients need.
- **No MCP, no embeddings, no GPU, no headless browser, no RAG.** It is not
  another document store: full transcripts are retrieved live from SPRS per
  request (with a short-lived response cache), not pre-ingested into a
  vector index.
- **A local term index where it helps.** The optional crawl builds a small
  SQLite term index that powers the A-Z topic ladder, the facet pages
  (years, Bills, whole words, legal concepts), title matches first in search, and the report list
  of sittings since September 2012 that have settled. Without it the
  gateway degrades to live upstream retrieval only — it still works.
- **One upstream, host-locked.** Live fetches go only to the allowlisted
  parliamentary hosts (`sprs.parl.gov.sg`, `search.pair.gov.sg`); there is
  no operator-supplied upstream URL.
- **URL security.** The capability token rides in the URL path
  (`/a/{token}/…`); validation is digests-only and constant-time, and an
  invalid or dead token yields a byte-identical 404 on every path.
- **Stateless request handling.** Requests are independent; the only
  persistent state is the `/data` volume (index DB + token store) and the
  response cache in memory.

## Releases

`latest` tracks the newest release — see [RELEASES.md](RELEASES.md) for the
per-version notes. Upgrading is a pull + container recreate; your `/data`
volume (index + tokens) carries over unchanged.

## Quickstart

The minimal end-to-end path, in order:

```bash
# 1. Get the image (a GHCR token with read:packages scope, or `gh auth login`)
docker login ghcr.io
docker pull ghcr.io/yuch85/sg-hansard-gateway:latest

# 2. Generate a token on the host (prints the plaintext ONCE — save it;
#    only its SHA-256 is kept, in tokens.yaml at mode 0600)
git clone https://github.com/yuch85/sg-hansard-gateway.git
cd sg-hansard-gateway
uv sync
uv run hg-tokens generate my-client

# 3. Run the gateway with your token + a persistent volume
docker run --rm -p 127.0.0.1:8000:8000 \
  -e HANSARD_PUBLIC_BASE_URL=https://your-domain.example \
  --mount type=bind,source=./tokens.yaml,target=/data/tokens.yaml,readonly=true \
  ghcr.io/yuch85/sg-hansard-gateway:latest
```

Verify: `curl https://your-domain.example/health` returns
`{"status":"ok"}`. Then give your AI client the sheet from
[docs/chat-instructions.md](docs/chat-instructions.md) with `{BASE_URL}` and
`{TOKEN}` filled in.

The gateway is already answering live upstream queries at this point. Two
optional steps follow: a **reverse proxy** (HTTPS — the
[examples/caddy/](examples/caddy/) reference) and the **term index** crawl
below.

**Build from source instead:**

```bash
git clone https://github.com/yuch85/sg-hansard-gateway.git && cd sg-hansard-gateway
uv sync --extra dev
uv run python -m pytest -m 'not live'   # full offline suite, no secrets needed
docker build -t sg-hansard-gateway:latest .
docker run --rm -p 8000:8000 sg-hansard-gateway:latest   # boots in the empty state
```

### The empty state

The container boots with no index and no tokens and degrades to an empty
state (`/health` still returns `{"status":"ok"}`): search and report routes
serve live upstream retrieval, while the index-backed features (A-Z ladder,
facets, exact-term boosting) return empty until you crawl. Add a token and
an index and the same container serves the full surface.

### Token management — the easy way

Tokens are how your URLs are secured: every content URL embeds one, you can
rotate or revoke any of them, and a client holding a dead token gets a
byte-identical 404 (no enumeration signal).

One CLI in every runtime. The flow is exactly three steps: generate on the
host, mount read-only, start the container.

1. **Generate** on the host: `uv run hg-tokens generate <label>` — prints the
   `hg_…` plaintext exactly once (store it now; only its SHA-256 is kept) and
   writes `tokens.yaml` at mode 0600 next to the invocation.
2. **Mount** the store read-only at the token path (container default
   `/data/tokens.yaml`), e.g. `--mount type=bind,source=./tokens.yaml,
   target=/data/tokens.yaml,readonly=true`.
3. **Start** the container.

Subcommands (the store holds sha256 digests only — the plaintext is never
stored, checks are constant-time, and a malformed store fails closed with
zero valid tokens):

| Command | Effect |
|---|---|
| `hg-tokens list` | label / enabled / last4 — never the plaintext |
| `hg-tokens generate <label>` | new token; plaintext printed once |
| `hg-tokens rotate <label>` | new plaintext printed once; the old token stops working (404s immediately) |
| `hg-tokens disable <label>` | revoke |

In a running container: `docker exec <container> hg-tokens <subcommand>`.
Changes take effect on the next request; no restart is needed. The exception is
a `tokens.yaml` that you mount into the container as a single file: restart the
container after you replace that file on the host.

### Crawl — building the term index

A self-updating index of the whole Hansard. A nightly crawl checks every
sitting day since 1955 and keeps a small SQLite index of every report's
title, date, type and reading stage (~47k reports and growing). From those
titles it derives Bills, topics and report types with plain deterministic
rules (no LLM, no embeddings, no cost), and pre-computes the A-Z browse tree
that Mode 1 clients walk link by link. It catches reports the official site
posts late, retries failed days automatically, and swaps each new build in
atomically, so a running gateway picks it up with no restart and a failed
crawl never touches the live index. Without it the gateway still works (live
retrieval); with it, the whole corpus becomes a browsable tree.

The offline crawl builds the term index (A-Z topic ladder, facets,
exact-term search boost). By default the image does not crawl by itself —
the container CMD is the server only, so a crawl is a separate
invocation, by hand or from a timer (0.2.0 adds an opt-in self-crawling
mode — see "Let the container crawl by itself" below). Three equivalent ways:

- **On the host:** `uv run python -m hansard_gateway crawl once [--cold]`
- **Ad-hoc in a container** (the image has no ENTRYPOINT, so the container
  form is the full module invocation — a bare `crawl once` after the image
  would replace the CMD and fail):
  `docker run --rm -v hansard-index:/data <image> uv run python -m hansard_gateway crawl once [--cold]`
  (in-image `uv run` never syncs: the image sets `UV_NO_SYNC=1` — the
  virtualenv is the build artifact, so no network is needed to START any
  container command, including this one)
- **Scheduled:** the same line from a host timer or cron (nightly is fine: an
  incremental run fetches new dates, every date from the last 30 days, dates
  from the last 90 days once a week, and older sittings every 90 days, so
  late-posted reports are picked up). `--cold` is a full rebuild from the start date; the default is
  incremental and keeps every earlier report and the crawl bookkeeping.
  `crawl once --seed-state` (one-off, no network) rebuilds the bookkeeping
  from an existing index whose bookkeeping was lost.

**First run vs nightly.** The first crawl on an empty index needs `--cold`:
it fetches every day since 1955 — about 26,000 days at a polite
~1 request/second with jitter — so budget the better part of a day for it
(the RUNBOOK's figure is ~1 day). It is a one-off: a failed cold run never
touches the live index, and you re-run `--cold`. Every run after that is
the default incremental described above — minutes, not hours. The index
lives on the `/data` volume, so both forms survive container replacement.

The crawl writes through a staging file and an atomic `os.replace` — a
running container follows the swap without a restart (the loader re-probes
`meta.build_id` on each query and reopens when it changes).

#### Let the container crawl by itself (0.2.0+)

One env var turns the published image into a self-crawling deployment:

```
docker run -e HANSARD_CRAWL_ENABLED=1 -v hansard-index:/data <image>
```

The container then runs two process trees: the server (always) and a
supervised crawl loop that ticks immediately at container start and then
every `HANSARD_CRAWL_INTERVAL_HOURS` (default 24). A loop crash restarts
after `HANSARD_CRAWL_RESTART_SECONDS` (default 30) without touching the
server; `docker stop` shuts both down cleanly. All crawler flags are
documented in [.env.example](.env.example) (the canonical reference — also
shipped inside the image at `/app/.env.example`).

**First-run guard:** on a FRESH volume the first crawl fetches only the last
`HANSARD_CRAWL_FIRST_RUN_DAYS` days (default 31) and records that floor, so
a new deployment is useful in minutes. Full history from 1955 is ~26k daily
requests — many hours at ~1 req/s. Set `HANSARD_CRAWL_FULL_HISTORY=1` (or
run `crawl once --cold`) to backfill everything; both ignore and clear the
floor.

**One writer per volume:** every crawl run takes an exclusive lock on the
index; a concurrent writer skips its run (exit code 3). Use EITHER a host
timer/cron OR the in-image loop for a given /data volume — never both.

The ad-hoc and scheduled forms above are unchanged: the image still has no
ENTRYPOINT, so `docker run … <image> uv run python -m hansard_gateway crawl
once` replaces the CMD (tini included) and runs a one-shot crawl exactly as
on 0.1.x.

## Operator reference

### Docker deployment

Environment variables are documented in [.env.example](.env.example) — every
`HANSARD_*` var with its code default and its container default. The `/data`
volume is the contract: the index (`/data/index.db`) MUST live on a
persistent volume (named volume or bind mount); without it the app simply
degrades to the empty state.

Two vars need operator attention:

- `HANSARD_PUBLIC_BASE_URL` **MUST be set to your domain** (the code default
  is a placeholder — `https://hansard.example.org` — and must never ship
  into a real deployment): absolute token-bearing URLs are built from it.
- `HANSARD_LOG_FILE` + `HANSARD_LOG_STREAM=1` for production logging (the app
  creates the log parent dir itself at boot — no pre-creation step anywhere).

Always run via the module entrypoint (`python -m hansard_gateway`), never
`uvicorn …:app` — the uvicorn CLI path skips the logging setup, which would
silently disable `HANSARD_LOG_FILE` / `HANSARD_LOG_STREAM`.

The image carries a HEALTHCHECK (stdlib-urllib probe of `/health`,
30 s interval, 10 s start period, 3 retries); `docker inspect` reports
`healthy` shortly after boot.

### Quick Docker Compose

A minimal single-service compose (no Caddy — put your own HTTPS reverse
proxy in front, or use the [examples/caddy/](examples/caddy/) reference for
a two-container Caddy setup):

```yaml
services:
  gateway:
    image: ghcr.io/yuch85/sg-hansard-gateway:latest
    ports:
      # Loopback only: the token is in the URL, so clients must come through
      # the HTTPS proxy. Widen this only if your proxy runs on another host.
      - "127.0.0.1:8000:8000"
    environment:
      HANSARD_PUBLIC_BASE_URL: https://your-domain.example   # REQUIRED — your domain
      HANSARD_LOG_STREAM: "1"
    volumes:
      - hansard-data:/data          # index.db + tokens.yaml live here (persistent)
    restart: unless-stopped

volumes:
  hansard-data:
```

**Running without root (recommended).** The image also runs as an ordinary
user. The user must own the data directory and the files in it:

```bash
docker run -d --user 1000:1000 -e HOME=/tmp \
  --cap-drop ALL --security-opt no-new-privileges \
  --memory 2g --pids-limit 256 \
  --log-opt max-size=20m --log-opt max-file=3 \
  -p 127.0.0.1:8000:8000 -v /path/owned/by/1000:/data \
  -e HANSARD_PUBLIC_BASE_URL=https://your-domain.example \
  ghcr.io/yuch85/sg-hansard-gateway:latest
```

Generate a token and place it + an index on the volume before first start
(see [Token management](#token-management--the-easy-way) and
[Crawl](#crawl--building-the-term-index)).

### Reference Docker Compose deployment (Gateway + Caddy)

[examples/caddy/](examples/caddy/) is a two-container reference: the gateway
plus a Caddy reverse proxy with auto-HTTPS. The included Caddy configuration
is a reference reverse-proxy deployment; Caddy is not required by the
application and may be replaced by any HTTPS reverse proxy.

The Caddyfile deliberately carries no access-logging directive: the
capability token rides in the URL path, and access logs record full URIs, so
the proxy must not log token-bearing URIs. Sanitized application-level
structured logging (token label only) is the audit trail.

### robots.txt operator options

The gateway serves a built-in default robots.txt (148 bytes):

```
User-agent: Claude-User
Allow: /a/

User-agent: Claude-SearchBot
Allow: /a/

User-agent: ClaudeBot
Allow: /a/

User-agent: *
Allow: /a/
Disallow: /
```

Set `HANSARD_ROBOTS_PATH` to a file to serve your own body instead (unset =
the default above; the file is served verbatim).

**robots.txt is retrieval policy, NOT access control** (RFC 9309): the token
remains the only gate, and a crawler without one gets the identical byte-404.

The four groups and why the wildcard carries the Allow: user-directed
retrieval agents get explicit `Allow: /a/` groups, but some fetchers do not
expose a distinct product user agent — under RFC 9309 an unknown product
token falls through to the wildcard, so only the wildcard's `Allow: /a/`
makes the policy robust for them. The wildcard then `Disallow: /` for
everything else. Note also that `noindex` (via `X-Robots-Tag` on every
protected page) controls *indexing*, not *fetch permission* — they are
different policies and both are in place.

**Compatibility.** The gateway has been **tested with ChatGPT** (the
link-only client flow in the [demo](#demo) above). It is expected to work
with other chat apps that drive a similar link-only / fetch-then-navigate
environment, though that is not exhaustively verified. Some clients (notably
Claude) have shown inconsistent behavior around robots.txt interpretation; if
a client refuses the site despite a permissive robots file, treat it as a
client-side policy decision, not a gateway defect — the token remains the
only real gate, and the robots file is advisory retrieval policy.

### Security notes

- The token rides in the URL path, so no access logs exist anywhere in the
  documented reference chain — the reference vhost carries no access logging
  and the app logs only the token label (the request path is never logged,
  and a redaction filter scrubs any `hg_…`-shaped value from every log
  field).
- Invalid tokens get a byte-identical 404, not a 401 — there is no
  enumeration signal.
- Upstream requests go only to the host allowlist, never to an operator-
  supplied URL.
- Protected content responses carry `Cache-Control: private, no-store`
  (deterministic index-only nav/facet pages carry `private, max-age=300`
  instead), and every protected response carries
  `X-Robots-Tag: noindex, nofollow, noarchive`.
- Rate limits are per-token: 300 requests/min and 5000/day.

### OpenAPI

`{your-url}/openapi.json` (public, no token) is the machine contract, with
`/docs` as the interactive Swagger UI. It documents the content routes
(search / date / report) with their `format` enum, ISO-date parameters, and
per-route 200/404/422/429/502/503 response schemas — including the
`transcript_sha256` field — and embeds a consumer-facing guide so an agent
handed only the base URL + token can self-orient.

### Search backends

`/search` fans out to two upstream backends and merges the results:

- **SPRS** (`sprs.parl.gov.sg`) — the authoritative sweep: probe the
  load-balanced `maxResult` totals, sweep 20-row pages, dedupe by
  `reportId` until a no-gain budget is reached (the two backend nodes
  disagree on totals and orderings, so a single page is never trusted).
- **PAIR** (`search.pair.gov.sg`) — ranked by relevance, listed before the SPRS
  rows (which are sorted by date) and deduplicated by link id; it never
  aborts the request.

Reports whose title matches the query (when crawled) come first. Reports
(`/report/{id}`) are fetched live from SPRS. Those up to August 2012 come in
three formats (`sprs/oldformats.py`), and later ones in a fourth
(`sprs/current.py`).

## Independent Project Notice

This is an independent, open-source software project and is not
affiliated with, operated by, sponsored by, or endorsed by the
Parliament of Singapore or any Singapore Government agency.

The project provides an interoperability layer for AI-assisted
research against publicly available Singapore Parliamentary Hansard
resources. The official Parliamentary record remains the authoritative
source. Users should verify research results against the official
source before relying on them.

This project does not bypass authentication, access controls,
paywalls, or other technical restrictions.

## Acknowledgements

This project builds on prior work in the Singapore parliamentary data
ecosystem:

- [sgparl](https://github.com/wongpeiting/sgparl) (wongpeiting) — the
  maintained reference implementation for the SPRS API, and the primary
  source for this project's SPRS API model. Ported or derived from it:
  the required request headers (bare requests are rejected upstream);
  the search sweep/dedupe algorithm in
  `hansard_gateway/search/sprs.py` (probe the load-balanced `maxResult`
  totals, sweep 20-row pages, dedupe by `reportId` until a no-gain budget
  is reached — the two backend nodes disagree on totals and orderings);
  the finding that the legacy `getHansardReport` endpoint is retired
  (both eras are served by `searchResult` + `getHansardTopic`, tagged
  `reportVersion` sprs2/sprs3); the upstream retry policy (500s are
  intermittent noise; "No Results Found" 500 is a terminal empty
  result); trailing-`#` stripping of `reportId` before topic fetches;
  and both speaker-extraction parsers (pre-2012 `<!--MP_NAME:...-->`
  HTML comments with `<b>` fallback; post-2012 `<p><strong>` walks with
  carry-forward). Licensed CC0 1.0 (public domain); credited here as good
  practice.
- [singapore-parliament-speeches](https://github.com/parleh-mate/singapore-parliament-speeches)
  and its [dbt model](https://github.com/parleh-mate/singapore-parliament-speeches-dbt)
  (parleh-mate) — raw Hansard extraction; prior art consulted during
  research. Licensed CC0 1.0.
- [parliament-summary](https://github.com/limdingwen/parliament-summary)
  (limdingwen) — oversight/summary site; prior art consulted during
  research. Licensed CC0 1.0.
- [second-reading](https://github.com/isaacyclai/second-reading)
  (isaacyclai) — modern Hansard UI; prior art consulted during research.
  Licensed MIT.

The gateway itself is independent software — no code is vendored from the
above projects.

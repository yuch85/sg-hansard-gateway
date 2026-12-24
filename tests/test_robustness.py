"""Limits that keep one client, one bad reply or one long input from holding
up the shared process."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import date

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from crawl.crawl_client import CrawlClient, CrawlTransientError
from hansard_gateway import auth
from hansard_gateway.config import Settings
from hansard_gateway.logging_setup import RequestLoggerMiddleware, configure_logging
from hansard_gateway.main import create_app
from hansard_gateway.render import did_you_mean
from hansard_gateway.search.pair import PairSearchProvider
from hansard_gateway.search.providers import TermSnapshot


@pytest.fixture(autouse=True)
def _restore_logging():
    gateway, access = logging.getLogger("hansard_gateway"), logging.getLogger("uvicorn.access")
    root = logging.getLogger()
    before = (gateway.handlers[:], gateway.level, gateway.propagate,
              access.disabled, access.handlers[:], root.filters[:])
    yield
    for handler in gateway.handlers:
        if handler not in before[0]:
            handler.close()
    (gateway.handlers[:], gateway.level, gateway.propagate,
     access.disabled, access.handlers[:], root.filters[:]) = before
    logging.Logger.manager._clear_cache()


# --- suggestions -----------------------------------------------------------

def _old_suggest(query, rows, limit):
    """The ranking as it was: every query word against every term word."""
    words = did_you_mean._words(query)
    grams = did_you_mean._three_grams(words)
    out = []
    for surface, tnorm, count in rows:
        if tnorm == did_you_mean.norm(query) or not did_you_mean._in_band(tnorm, words):
            continue
        term = [w for w in tnorm.split(" ") if w]
        if set(term) & set(words):
            tier = 0
        else:
            near = min(did_you_mean.osa_distance(q, t) for q in words for t in term)
            tier = 1 if near <= 2 else 2
        out.append(((tier, -len(grams & did_you_mean._three_grams(term)), -count, surface), surface, count))
    return [(s, c) for _k, s, c in sorted(out)][:limit]


ROWS = [(w.title(), w, n) for n, w in enumerate(
    ["defamation", "deformation", "defence", "housing", "public housing",
     "housing grant", "penal code", "penal reform", "income tax", "taxi"])]


@pytest.mark.parametrize("query", ["defamaton", "publc housng", "penl cod", "xx", "tax"])
def test_suggestions_rank_as_before(query) -> None:
    assert did_you_mean.suggest_terms(
        query=query, index=TermSnapshot(ROWS), limit=5) == _old_suggest(query, ROWS, 5)


def test_suggestion_work_does_not_grow_with_the_query(monkeypatch) -> None:
    calls = []
    real = did_you_mean.osa_distance
    monkeypatch.setattr(did_you_mean, "osa_distance",
                        lambda *a, **k: calls.append(a) or real(*a, **k))
    did_you_mean.suggest_terms(query=" ".join(f"wor{i:02d}" for i in range(60)),
                               index=TermSnapshot(ROWS), limit=5)
    assert len({q for q, _t in calls}) <= Settings().suggest_max_words
    assert len(calls) == len(set(calls)), "a word pair was compared twice"


# --- tokens ----------------------------------------------------------------

def _write(path, enabled):
    path.write_text(json.dumps({"tokens": [{
        "label": "a", "sha256": auth._hash_token(auth.TEST_TOKEN),
        "enabled": enabled, "last4": "cdef"}]}))


async def test_disabled_token_stops_on_the_next_request(tmp_path, monkeypatch) -> None:
    path = tmp_path / "tokens.yaml"
    _write(path, True)
    monkeypatch.setattr(auth, "_store", auth.TokenStore(path=path))
    ctx = await auth.require_capability_token(token=auth.TEST_TOKEN, store=auth.get_token_store())
    assert ctx.token_label == "a"
    _write(path, False)
    with pytest.raises(auth.TokenRejected):
        await auth.require_capability_token(token=auth.TEST_TOKEN, store=auth.get_token_store())


def test_unchanged_store_is_not_read_again(tmp_path, monkeypatch) -> None:
    path = tmp_path / "tokens.yaml"
    _write(path, True)
    store = auth.TokenStore(path=path)
    monkeypatch.setattr(store, "reload", lambda: pytest.fail("read again"))
    store.refresh()


@pytest.mark.parametrize("content", [b"\xff\xfe", b"tokens: [", b"tokens: 3"])
def test_unreadable_edit_admits_nobody(tmp_path, content) -> None:
    path = tmp_path / "tokens.yaml"
    _write(path, True)
    store = auth.TokenStore(path=path)
    path.write_bytes(content)
    store.refresh()
    assert store.enabled_entries() == []


def test_deleted_store_admits_nobody(tmp_path) -> None:
    path = tmp_path / "tokens.yaml"
    _write(path, True)
    store = auth.TokenStore(path=path)
    path.unlink()
    store.refresh()
    assert store.enabled_entries() == []


# --- log -------------------------------------------------------------------

async def _log_one(tmp_path, *, query=b"", headers=(), client=("10.0.0.9", 1), **settings):
    cfg = Settings(**settings)
    log = tmp_path / "gw.log"
    configure_logging(log_file=log, settings=cfg)

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"abc", "more_body": True})
        await send({"type": "http.response.body", "body": b"de"})

    async def send(_message):
        return None

    await RequestLoggerMiddleware(app, settings=cfg)(
        {"type": "http", "path": "/x", "query_string": query,
         "headers": list(headers), "client": client}, None, send)
    return json.loads(log.read_text().splitlines()[-1])


async def test_long_and_undecodable_request_values_are_logged_short(tmp_path) -> None:
    line = await _log_one(tmp_path, query=b"q=" + b"a" * 5000 + b"\xff",
                          headers=[(b"content-encoding", b"z" * 5000)])
    assert len(line["query"]) == len(line["content_encoding"]) == 500
    assert line["response_size"] == 5


async def test_token_at_the_cut_is_still_masked(tmp_path) -> None:
    line = await _log_one(tmp_path, query=b"q=" + b"a" * 480 + b" " + auth.TEST_TOKEN.encode())
    assert "hg_" not in line["query"]


async def test_forged_real_ip_is_visible(tmp_path) -> None:
    line = await _log_one(tmp_path, headers=[(b"x-real-ip", b"192.168.1.1")])
    assert line["peer_addr"] == "10.0.0.9"
    junk = await _log_one(tmp_path, headers=[(b"x-real-ip", b"192.168.junk")])
    assert "junk" not in junk["remote_addr_class"]


def test_message_arguments_survive_redaction(tmp_path) -> None:
    configure_logging(log_file=tmp_path / "gw.log")
    logging.getLogger("hansard_gateway").info("%d of %s", 3, auth.TEST_TOKEN)
    line = json.loads((tmp_path / "gw.log").read_text())
    assert line["message"] == "3 of [REDACTED]"


def test_log_file_rolls_over(tmp_path) -> None:
    configure_logging(log_file=tmp_path / "gw.log",
                      settings=Settings(log_max_bytes=2000, log_backup_count=2))
    for _ in range(100):
        logging.getLogger("hansard_gateway").info("x" * 100)
    files = sorted(tmp_path.iterdir())
    assert [f.name for f in files] == ["gw.log", "gw.log.1", "gw.log.2"]
    assert all(f.stat().st_size <= 2000 for f in files)


# --- upstream replies ------------------------------------------------------

@pytest.mark.parametrize("body", ["[]", "null", '"text"', "7"])
async def test_pair_reply_that_is_not_an_object_degrades(body) -> None:
    cfg = Settings()
    transport = httpx.MockTransport(
        lambda _r: httpx.Response(cfg.pair_success_status, text=body))
    async with httpx.AsyncClient(transport=transport) as client:
        page = await PairSearchProvider(settings=cfg, client=client).search(
            query="x", date_from=None, date_to=None, speaker=None, page=1, limit=20)
    assert page.hits == []


def test_endless_sitting_is_given_up_not_recorded(monkeypatch) -> None:
    cfg = Settings(crawl_max_pages_per_sitting=5)
    client = CrawlClient(settings=cfg)
    pages = []

    def page(**kw):
        pages.append(kw["start_index"])
        return [{"reportId": f"r{kw['start_index']}", "maxResult": "999999"}]

    monkeypatch.setattr(client, "_fetch_page", page)
    with pytest.raises(CrawlTransientError):
        client.search_sitting(sitting=date(2026, 1, 5))
    assert len(pages) <= 6


# --- through the app -------------------------------------------------------

SPRS = "https://sprs.parl.gov.sg/search"
REPORT = "037_20041019_S0004_T0023"


@pytest.fixture()
def build(token_store):
    auth._store = token_store
    return lambda **settings: create_app(app_settings=Settings(**settings))


def test_report_counts_towards_the_limit_but_a_cached_one_does_not(build, fixtures_dir) -> None:
    client = TestClient(build(per_token_rate_per_min=1))
    body = json.loads((fixtures_dir / "topic_20041019_saf.json").read_text())
    with respx.mock(base_url=SPRS) as mock:
        topic = mock.post("/getHansardTopic").respond(json={"resultHTML": body})
        path = f"/a/{auth.TEST_TOKEN}/report/"
        assert [client.get(path + REPORT).status_code for _ in range(3)] == [200] * 3
        assert client.get(path + "bill-1").status_code == 429
        assert topic.call_count == 1


def test_long_speaker_is_refused(build) -> None:
    client = TestClient(build())
    url = f"/a/{auth.TEST_TOKEN}/search?q=x&speaker="
    assert client.get(url + "a" * 301).status_code == 422


async def test_other_requests_are_answered_during_a_slow_suggestion(build, monkeypatch) -> None:
    started, release = threading.Event(), threading.Event()

    def slow(**_kw):
        started.set()
        assert release.wait(10), "nothing else ran while suggestions were worked out"
        return []

    monkeypatch.setattr(did_you_mean, "suggest_terms", slow)
    transport = httpx.ASGITransport(app=build())
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        with respx.mock(assert_all_called=False) as mock:
            mock.route(host="t").pass_through()
            mock.post(f"{SPRS}/searchResult").respond(500, text="No Results Found")
            mock.route(host="search.pair.gov.sg").respond(503)
            search = asyncio.create_task(
                client.get(f"/a/{auth.TEST_TOKEN}/search?q=zzqx"))
            while not started.is_set():
                await asyncio.sleep(0.01)
            assert (await client.get("/health")).status_code == 200
            release.set()
            assert (await search).status_code == 200

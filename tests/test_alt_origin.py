"""Alternate public origin: allowlisted Host only, canonical otherwise."""

from __future__ import annotations

import asyncio
import re

import pytest
from fastapi.testclient import TestClient

import hansard_gateway.auth as auth_mod
from hansard_gateway.auth import TEST_TOKEN
from hansard_gateway.config import settings
from hansard_gateway.main import create_app
from hansard_gateway.origin import (
    AltOriginMiddleware, current_base, parse_alt_origins,
)

ALT = "alias.example.test"
CANON = re.sub(r"^https?://", "", settings.public_base_url.rstrip("/"))
HOSTS = re.compile(r'https?://([^/"\'\s<>\\]+)')
PATHS = ("/", "/years", "/nav/a")


def _client(token_store, index, monkeypatch, alt):
    auth_mod._store = token_store
    if alt is None:
        monkeypatch.delenv("HANSARD_ALT_ORIGINS", raising=False)
    else:
        monkeypatch.setenv("HANSARD_ALT_ORIGINS", alt)
    return TestClient(create_app(index_override=index))


def _hosts(c, host, path):
    r = c.get(f"/a/{TEST_TOKEN}{path}", headers={"Host": host} if host else {})
    assert r.status_code == 200, (path, r.status_code)
    return {h for h in HOSTS.findall(r.text)}


def _own(hosts):
    return {h for h in hosts if h in (ALT, CANON)}


@pytest.mark.parametrize("path", PATHS)
def test_alt_host_gets_alt_links_only(token_store, index, monkeypatch, path):
    c = _client(token_store, index, monkeypatch, f"https://{ALT}")
    assert _own(_hosts(c, ALT, path)) == {ALT}
    assert _own(_hosts(c, ALT.upper() + ":443", path)) == {ALT}
    assert _own(_hosts(c, CANON, path)) == {CANON}
    assert _own(_hosts(c, ALT, path)) == {ALT}


@pytest.mark.parametrize("host", [
    "evil.example.com", f"{ALT}:8443", f"{ALT}.evil.com", f"x@{ALT}", f"{ALT}/x", "",
])
def test_unknown_or_malformed_host_stays_canonical(token_store, index, monkeypatch, host):
    c = _client(token_store, index, monkeypatch, f"https://{ALT}")
    assert _own(_hosts(c, host, "/")) == {CANON}


def test_forwarded_host_headers_ignored(token_store, index, monkeypatch):
    c = _client(token_store, index, monkeypatch, f"https://{ALT}")
    r = c.get(f"/a/{TEST_TOKEN}/", headers={"X-Forwarded-Host": ALT, "Forwarded": f"host={ALT}"})
    assert ALT not in r.text


def test_unset_env_is_identical_to_today(token_store, index, monkeypatch):
    c = _client(token_store, index, monkeypatch, None)
    assert _own(_hosts(c, ALT, "/")) == {CANON}


@pytest.mark.parametrize("bad", [
    "http://a.example.org", "https://a.example.org/p", "https://a.example.org:8443",
    "https://*.example.org", "https://canon.example.org", "a.example.org",
    "https://u@a.example.org",
])
def test_startup_validation_rejects(bad):
    with pytest.raises(ValueError):
        parse_alt_origins(bad, "https://canon.example.org")


def test_concurrent_requests_do_not_share_origin():
    seen = {}

    async def inner(scope, receive, send):
        await asyncio.sleep(0.01)
        seen[scope["headers"][0][1]] = current_base("https://canon.example")

    mw = AltOriginMiddleware(inner, {"a.example": "https://a.example"})

    async def run():
        await asyncio.gather(
            mw({"type": "http", "headers": [(b"host", b"a.example")]}, None, None),
            mw({"type": "http", "headers": [(b"host", b"b.example")]}, None, None),
        )

    asyncio.run(run())
    assert seen == {b"a.example": "https://a.example", b"b.example": "https://canon.example"}
    assert current_base("https://canon.example") == "https://canon.example"

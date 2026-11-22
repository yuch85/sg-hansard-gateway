"""Request-scoped public origin for absolute links.

The canonical origin (``settings.public_base_url``) stays the default. A
request whose Host header exactly matches an operator-allowlisted alternate
origin gets links on that origin instead. Anything else, including a
malformed or unknown Host, keeps the canonical origin, so a client-chosen
Host can never put an arbitrary host into a token-bearing URL.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Mapping
from urllib.parse import urlsplit

ENV_ALT_ORIGINS = "HANSARD_ALT_ORIGINS"

_origin: ContextVar[str | None] = ContextVar("public_origin_override", default=None)


def parse_alt_origins(raw: str | None, canonical: str) -> dict[str, str]:
    """Parse a comma list of ``https://host`` origins into ``{host: origin}``.

    Fails loudly at startup: https only, bare host (no path, query, port or
    userinfo), no duplicates of the canonical origin.
    """
    out: dict[str, str] = {}
    canon_host = (urlsplit(canonical).hostname or "").lower()
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        parts = urlsplit(item)
        host = (parts.hostname or "").lower()
        if (
            parts.scheme != "https"
            or not host
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
            or parts.port is not None
            or parts.username is not None
            or "*" in host
        ):
            raise ValueError(f"{ENV_ALT_ORIGINS}: invalid origin {item!r}")
        if host == canon_host:
            raise ValueError(f"{ENV_ALT_ORIGINS}: {host} is the canonical host")
        out[host] = f"https://{host}"
    return out


def current_base(default: str) -> str:
    """The origin for absolute links in the current request, no trailing slash."""
    return _origin.get() or default.rstrip("/")


def _exact_host(raw: str) -> str:
    """Host header to a bare lowercase host, or "" if not a plain match.

    Only ``host`` or ``host:443`` qualify. Any other port, userinfo, path,
    brackets or whitespace returns "", which selects the canonical origin.
    """
    raw = raw.strip().lower()
    host, sep, port = raw.partition(":")
    if sep and port != "443":
        return ""
    if not host or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-." for c in host):
        return ""
    return host


class AltOriginMiddleware:
    """Pure ASGI: set the request origin from an allowlisted Host header."""

    def __init__(self, app, allowed: Mapping[str, str]) -> None:
        self.app = app
        self._allowed = dict(allowed)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self._allowed:
            await self.app(scope, receive, send)
            return
        host = ""
        for name, value in scope.get("headers", ()):
            if name == b"host":
                host = _exact_host(value.decode("latin-1"))
                break
        origin = self._allowed.get(host)
        if origin is None:
            await self.app(scope, receive, send)
            return
        token = _origin.set(origin)
        try:
            await self.app(scope, receive, send)
        finally:
            _origin.reset(token)

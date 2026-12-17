"""The only HTTP client in Tessella, and the network allowlist it enforces.

Every module that talks to the network (Jira, GitHub, model servers, log servers) gets its
client from here. A request to a host that is not in `network.allow` is refused and logged,
so data cannot go anywhere the user did not name.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("tessella.net")


class EgressBlocked(RuntimeError):
    """A connection to a host that is not on the network allowlist (or not allowed offline)."""


# What a request can raise when the host is down, slow, refused or not allowed. httpx's
# errors are not OSErrors, so catching OSError alone misses every timeout and refused connection.
NETWORK_ERRORS = (httpx.HTTPError, EgressBlocked, OSError)


def _host_key(url: str) -> tuple[str, str]:
    """The host of a URL, and the host with its port when the URL names one."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = f"{host}:{parts.port}" if parts.port else host
    return host, port


# One machine, three spellings: an allowlist entry for any of them admits the others,
# so `localhost:11435` also covers a model server configured as `http://127.0.0.1:11435`.
LOOPBACK = ("localhost", "127.0.0.1", "::1")


def _spellings(host: str) -> tuple[str, ...]:
    """The ways this host may be written in the allowlist: every loopback name for a loopback
    host."""
    return LOOPBACK if host.lower() in LOOPBACK else (host,)


def is_allowed(url: str, allow: list[str]) -> bool:
    """May Tessella connect to this URL? The host, or host:port, must be on the allowlist;
    localhost, 127.0.0.1 and ::1 count as one host."""
    host, host_port = _host_key(url)
    port = host_port[len(host):]  # ":11435" or ""
    for name in _spellings(host):
        bracketed = f"[{name}]{port}" if ":" in name else None  # an IPv6 entry, e.g. [::1]:11435
        if name in allow or f"{name}{port}" in allow or bracketed in allow:
            return True
    return False


class GuardedTransport(httpx.HTTPTransport):
    """An HTTP transport that refuses every request to a host not on the allowlist."""

    def __init__(self, allow: list[str], **kw):
        super().__init__(**kw)
        self.allow = allow

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Send the request if its host is allowed; raise EgressBlocked if not."""
        if not is_allowed(str(request.url), self.allow):
            log.warning("blocked outbound call to %s", request.url.host)
            raise EgressBlocked(f"{request.url.host} is not in network.allow")
        return super().handle_request(request)


def client(allow: list[str], **kw) -> httpx.Client:
    """Return an httpx client that refuses hosts outside the allowlist."""
    return httpx.Client(transport=GuardedTransport(allow), **kw)


def egress_report(allow: list[str], probes: list[str] | None = None) -> list[tuple[str, bool]]:
    """Try well-known external hosts through the guard; every one must be blocked.

    Used by `tessella doctor --egress`. Returns (host, blocked) pairs.
    """
    probes = probes or [
        "https://api.openai.com",
        "https://api.anthropic.com",
        "https://example.com",
        "https://pypi.org",
    ]
    out = []
    with client(allow, timeout=3) as c:
        for url in probes:
            try:
                c.get(url)
                out.append((url, False))
            except EgressBlocked:
                out.append((url, True))
            except httpx.HTTPError:
                out.append((url, not is_allowed(url, allow)))
    return out

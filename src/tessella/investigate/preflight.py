"""Health checks before investigating: is the app under test up at all?

When a health URL fails or its host has no address, every failure gets that as evidence and
is judged an environment problem, instead of becoming one bug draft per failed test."""

from __future__ import annotations

import socket
from urllib.parse import urlsplit

import httpx

from tessella.models import Evidence, EvidenceKind
from tessella.safety import net


def check(urls: list[str], allow: list[str]) -> list[Evidence]:
    """A piece of evidence for each URL that cannot be resolved, reached or answers with an
    error. Empty when all are up."""
    with net.client(allow, timeout=5) as client:
        found = [(url, _problem(client, url)) for url in urls]
    return [Evidence(kind=EvidenceKind.preflight, summary=problem, ref=url)
            for url, problem in found if problem]


def _resolves(host: str) -> bool:
    """Does the host name resolve?"""
    try:
        socket.gethostbyname(host)
    except OSError:
        return False
    return True


def _problem(client, url: str) -> str | None:
    """What is wrong with one URL: its host does not resolve, it cannot be reached, or it
    answers with a server error. None when it is up."""
    host = urlsplit(url).hostname or ""
    if not _resolves(host):
        return f"DNS failed for {host}"
    try:
        response = client.get(url)
    except net.NETWORK_ERRORS as error:
        return f"{url} unreachable: {error}"
    return f"{url} returned {response.status_code}" if response.status_code >= 500 else None


# TODO(v1): check test credentials (log in each identity) and certificate expiry.

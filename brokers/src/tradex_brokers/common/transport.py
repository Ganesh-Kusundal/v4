"""HTTP transport abstraction for broker API calls.

Provides a ``Fetch`` protocol that any HTTP callable must satisfy, and a
minimal ``HttpTransport`` holder carrying the base URL and auth callables
that ``ProviderHttpClient`` reads.  The holder performs no HTTP itself:
production requests flow through the injected ``fetch`` (see
``client_shared.build_provider_client``), never through this class.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class Fetch(Protocol):
    """Minimal callable signature for an HTTP transport."""

    def __call__(
        self,
        method: str,
        url: str,
        *,
        headers: dict | None = None,
        json: Any = None,
        params: dict | None = None,
        timeout: float = 30.0,
        raw_response: bool = False,
    ) -> dict: ...


class HttpTransport:
    """Holder for the base URL and auth callables ``ProviderHttpClient`` reads.

    It issues no requests: the production pipeline routes every call
    through the injected ``fetch`` callable, and this object exists only
    so ``ProviderHttpClient`` can resolve the base URL, re-resolve the
    token on every call (``token_provider``/``auth_headers``), and report
    a rejected token (``on_auth_failure``).
    """

    def __init__(
        self,
        base_url: str = "",
        *,
        token_provider: Callable[[], str] | None = None,
        auth_headers: Callable[[str], Mapping[str, str]] | None = None,
        on_auth_failure: Callable[[str], None] | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token_provider = token_provider
        self._auth_headers = auth_headers
        self._on_auth_failure = on_auth_failure


__all__ = [
    "Fetch",
    "HttpTransport",
]

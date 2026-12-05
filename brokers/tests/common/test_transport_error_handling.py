"""Tests for the ``HttpTransport`` holder attributes.

``HttpTransport`` no longer issues HTTP requests (production routes every
call through the injected ``fetch``); it only carries the base URL and auth
callables ``ProviderHttpClient`` reads.  The former error-wrapping /
URL-building / header-merging tests certified that dead stack and were
replaced by holder-attribute assertions.
"""

from __future__ import annotations

from tradex_brokers.common.transport import HttpTransport


class TestHttpTransportHolder:
    """HttpTransport stores exactly the attributes ProviderHttpClient reads."""

    def test_base_url_trailing_slash_is_stripped(self) -> None:
        transport = HttpTransport(base_url="https://api.example.com/")
        assert transport._base_url == "https://api.example.com"

    def test_auth_callables_default_to_none(self) -> None:
        transport = HttpTransport(base_url="https://api.example.com")
        assert transport._token_provider is None
        assert transport._auth_headers is None
        assert transport._on_auth_failure is None

    def test_auth_callables_are_stored(self) -> None:
        def token_provider() -> str:
            return "tok"

        def auth_headers(token: str) -> dict[str, str]:
            return {"Authorization": f"Bearer {token}"}

        def on_auth_failure(rejected: str) -> None:
            return None

        transport = HttpTransport(
            token_provider=token_provider,
            auth_headers=auth_headers,
            on_auth_failure=on_auth_failure,
        )
        assert transport._token_provider is token_provider
        assert transport._auth_headers is auth_headers
        assert transport._on_auth_failure is on_auth_failure

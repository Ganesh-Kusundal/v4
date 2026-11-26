"""FundamentalsConfig env parsing plus the three fundamentals error codes.

``gateway/tests/test_cache.py`` is the precedent for a support-free unit test
file: ``gateway/tests/conftest.py`` puts this directory on ``sys.path`` for every
test in it, so no import is needed to "activate" it.
"""

from __future__ import annotations

from tradex_gateway.config import FundamentalsConfig
from tradex_gateway.errors import (
    FundamentalsUnavailable,
    ProviderRateLimited,
    UnsupportedField,
)


def test_defaults():
    cfg = FundamentalsConfig.from_env({})
    assert cfg.provider == "auto"
    assert cfg.yahoo_enabled is True and cfg.nse_enabled is True
    assert cfg.stale_after_days == 7
    assert cfg.cache_ttl_seconds == 3600.0
    assert cfg.batch_max == 100


def test_env_overrides():
    cfg = FundamentalsConfig.from_env(
        {
            "FUND_PROVIDER": "nse",
            "FUND_YAHOO_ENABLED": "false",
            "FUND_STALE_AFTER_DAYS": "30",
            "FUND_CACHE_TTL_SECONDS": "60",
            "FUND_BATCH_MAX": "50",
            "FUND_STORE_DIR": "/tmp/fund",
        }
    )
    assert cfg.provider == "nse"
    assert cfg.yahoo_enabled is False
    assert cfg.stale_after_days == 30
    assert cfg.cache_ttl_seconds == 60.0
    assert cfg.batch_max == 50
    assert cfg.store_dir == "/tmp/fund"


def test_new_error_envelopes():
    assert UnsupportedField("x").status == 422
    assert UnsupportedField("x").code == "unsupported_field"
    assert ProviderRateLimited("x").status == 429
    assert ProviderRateLimited("x").retryable is True
    assert ProviderRateLimited("x", retry_after=2).to_envelope()["error"]["retry_after"] == 2
    assert FundamentalsUnavailable("x").status == 503
    assert FundamentalsUnavailable("x").code == "fundamentals_unavailable"


def test_from_env_falls_back_to_os_environ(monkeypatch):
    """``env=None`` reads the real environment; the mapping stays positional."""
    monkeypatch.setenv("FUND_PROVIDER", "YAHOO")
    monkeypatch.setenv("FUND_BATCH_MAX", "25")
    assert FundamentalsConfig.from_env().provider == "yahoo"
    assert FundamentalsConfig.from_env().batch_max == 25
    assert FundamentalsConfig.from_env(None).batch_max == 25
    assert FundamentalsConfig.from_env({"FUND_BATCH_MAX": "9"}).batch_max == 9


def test_blank_and_unknown_values_degrade_to_defaults():
    cfg = FundamentalsConfig.from_env(
        {"FUND_PROVIDER": "groww", "FUND_STORE_DIR": "", "FUND_ENABLED": ""}
    )
    assert cfg.provider == "auto"
    assert cfg.store_dir is None
    assert cfg.enabled is True
    assert FundamentalsConfig.from_env({"FUND_ENABLED": "false"}).enabled is False


def test_retry_after_reaches_the_envelope_unchanged():
    """``app._json`` turns a non-None retry_after into a Retry-After header."""
    envelope = ProviderRateLimited("slow down", retry_after=2.5, broker="yahoo").to_envelope()
    assert envelope == {
        "error": {
            "code": "provider_rate_limited",
            "message": "slow down",
            "broker": "yahoo",
            "retryable": True,
            "retry_after": 2.5,
        }
    }
    assert FundamentalsUnavailable("down").to_envelope()["error"]["retry_after"] is None
    assert UnsupportedField("eps").to_envelope()["error"] == {
        "code": "unsupported_field",
        "message": "eps",
        "broker": None,
        "retryable": False,
        "retry_after": None,
    }


def test_provider_flags_apply_the_single_provider_override():
    """Task 7 asks for (yahoo, nse) once, never re-reads FUND_PROVIDER itself."""
    assert FundamentalsConfig(provider="nse").provider_flags() == (False, True)
    assert FundamentalsConfig(provider="yahoo").provider_flags() == (True, False)
    assert FundamentalsConfig(provider="auto").provider_flags() == (True, True)
    assert FundamentalsConfig(
        provider="auto", yahoo_enabled=False, nse_enabled=True
    ).provider_flags() == (False, True)

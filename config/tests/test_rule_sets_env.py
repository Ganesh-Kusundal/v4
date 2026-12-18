"""``TRADEX_RULE_SETS`` names the rule-set files a session trades."""

from __future__ import annotations

from tradex_config.env import from_env
from tradex_config.schema import ExecutionConfig


def test_rule_sets_env_is_parsed_trimmed_and_deduplicated(monkeypatch) -> None:
    monkeypatch.setenv("TRADEX_RULE_SETS", " orb-long, gap-fade ,orb-long,, ")
    assert from_env().execution.rule_sets == ("orb-long", "gap-fade")
    assert ExecutionConfig(rule_sets=(" a ", "b", "a")).rule_sets == ("a", "b")


def test_rule_sets_default_to_none(monkeypatch) -> None:
    monkeypatch.delenv("TRADEX_RULE_SETS", raising=False)
    assert from_env().execution.rule_sets == ()

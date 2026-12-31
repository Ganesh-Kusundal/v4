"""The lake stores IST with no timezone; every AI-facing surface has to say so."""

from tradex_agent.prompt import SYSTEM_PROMPT
from tradex_interfaces.lake import queries


def test_the_prompt_says_timestamps_are_ist_not_utc():
    assert "IST wall-clock" in SYSTEM_PROMPT
    assert "Never read one as UTC" in SYSTEM_PROMPT


def test_the_lake_schema_names_its_timezone():
    assert "Asia/Kolkata" in queries.LAKE_TIMESTAMP_TIMEZONE

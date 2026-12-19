"""Rule-set files: validation, content-hashed identity, atomic save/load."""

from __future__ import annotations

import json
import re

import pytest
from tradex_application.rule_set_files import (
    RuleSetFile,
    RuleSetFileError,
    brain_store_path,
    list_rule_set_files,
    load_rule_set_file,
    parse_rule_set_file,
    rule_sets_dir,
    save_rule_set_file,
)
from tradex_domain.rule_set import RuleSet


@pytest.fixture
def tmp_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    return tmp_path


def _data(**over):
    base = {
        "name": "tcs-trend-v1",
        "rule_set": RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20}).to_dict(),
        "symbols": ["tcs", "INFY", "TCS"],
        "timeframe": "5m",
    }
    return {**base, **over}


def _file(**over) -> RuleSetFile:
    return parse_rule_set_file(_data(**over))


def test_paths_follow_the_runtime_dir(tmp_runtime):
    assert rule_sets_dir() == tmp_runtime / "brain" / "rule_sets"
    assert brain_store_path() == tmp_runtime / "brain" / "brain.sqlite"


def test_symbols_are_uppercased_and_deduped_in_order():
    assert _file().symbols == ("TCS", "INFY")


def test_identity_format():
    assert re.fullmatch(r"ruleset:tcs-trend-v1@[0-9a-f]{12}", _file().identity)


def test_identity_ignores_note_source_and_name_but_not_content():
    base = _file()
    h = base.identity.split("@")[1]
    other = _file(name="other-name", note="hello", source={"run_id": "r1", "version": 2})
    assert other.identity == f"ruleset:other-name@{h}"
    params = {"fast": 8, "slow": 20}
    changed = [
        _file(rule_set=RuleSet(strategy_id="sma_cross", params=params).to_dict()),
        _file(symbols=["TCS"]),
        _file(timeframe="15m"),
    ]
    hashes = {c.identity.split("@")[1] for c in changed}
    assert h not in hashes and len(hashes) == 3


@pytest.mark.parametrize("name", ["../x", "/abs", "Tcs", "ab", "a" * 41, "a b", "", "-ab", "abc\n"])
def test_bad_name_is_refused(name, tmp_runtime):
    with pytest.raises(RuleSetFileError):
        _file(name=name)
    with pytest.raises(RuleSetFileError):
        load_rule_set_file(name)
    assert not rule_sets_dir().exists()


def test_unknown_key_is_refused():
    with pytest.raises(RuleSetFileError, match="capital"):
        _file(capital=1)


def test_invalid_rule_set_is_refused():
    rs = RuleSet(strategy_id="sma_cross", params={}).to_dict()
    rs["entry_window"] = ["09:30\n", "14:00"]
    with pytest.raises(RuleSetFileError):
        _file(rule_set=rs)


@pytest.mark.parametrize("symbols", [[], ["NOTASYMBOL"], "TCS", [1]])
def test_bad_symbols_are_refused(symbols):
    with pytest.raises(RuleSetFileError):
        _file(symbols=symbols)


def test_duplicates_collapse_before_the_count_check():
    assert _file(symbols=["TCS"] * 11).symbols == ("TCS",)


def test_more_than_ten_distinct_symbols_is_refused():
    from tradex_domain.universe import load_universe

    eleven = [e.symbol for e in load_universe("nifty500")[:11]]
    with pytest.raises(RuleSetFileError):
        _file(symbols=eleven)


def test_bad_timeframe_is_refused():
    with pytest.raises(RuleSetFileError):
        _file(timeframe="1h")


def test_note_is_capped_at_2000_characters():
    assert _file(note="x" * 2000).note == "x" * 2000
    with pytest.raises(RuleSetFileError, match="note"):
        _file(note="x" * 2001)


@pytest.mark.parametrize(
    "source",
    [
        {"run": "r1"},
        {"run_id": "r1", "extra": 1},
        {"run_id": 5},
        {"run_id": "r1", "version": "2"},
        {"run_id": "r1", "version": True},
        {"version": 1.5},
        "r1",
        ["r1"],
    ],
)
def test_source_is_only_a_run_id_and_a_version(source):
    with pytest.raises(RuleSetFileError, match="source"):
        _file(source=source)


@pytest.mark.parametrize("source", [None, {}, {"run_id": "r1"}, {"version": 3}])
def test_source_accepts_the_two_optional_fields(source):
    assert _file(source=source).source == source


def test_save_refuses_an_existing_name(tmp_runtime):
    save_rule_set_file(_file())
    with pytest.raises(RuleSetFileError, match="exists"):
        save_rule_set_file(_file(note="again"))


def test_save_then_load_round_trips(tmp_runtime):
    f = _file(note="n", source={"run_id": "r1", "version": 2})
    path = save_rule_set_file(f)
    assert path == rule_sets_dir() / "tcs-trend-v1.json"
    assert not list(rule_sets_dir().glob("*.tmp"))
    loaded = load_rule_set_file("tcs-trend-v1")
    assert loaded == f and loaded.identity == f.identity


def test_load_refuses_a_file_whose_name_field_differs(tmp_runtime):
    save_rule_set_file(_file())
    path = rule_sets_dir() / "tcs-trend-v1.json"
    path.rename(rule_sets_dir() / "renamed-one.json")
    with pytest.raises(RuleSetFileError, match="renamed-one"):
        load_rule_set_file("renamed-one")


def test_hand_edit_changes_the_identity(tmp_runtime):
    f = _file()
    path = save_rule_set_file(f)
    doc = json.loads(path.read_text())
    doc["rule_set"]["params"]["fast"] = 8
    path.write_text(json.dumps(doc))
    assert load_rule_set_file("tcs-trend-v1").identity != f.identity


def test_load_missing_file_is_a_file_error(tmp_runtime):
    with pytest.raises(RuleSetFileError, match="no-such-set"):
        load_rule_set_file("no-such-set")


def test_list_is_sorted_and_names_an_unreadable_file(tmp_runtime):
    assert list_rule_set_files() == []
    save_rule_set_file(_file(name="bbb"))
    save_rule_set_file(_file(name="aaa"))
    assert [f.name for f in list_rule_set_files()] == ["aaa", "bbb"]
    (rule_sets_dir() / "ccc.json").write_text("{not json")
    with pytest.raises(RuleSetFileError, match="ccc"):
        list_rule_set_files()


def test_rule_set_file_identity_changes_when_selector_differs():
    from tradex_domain.selector import SelectorSpec

    f1 = RuleSetFile(
        name="sel-v1",
        rule_set=RuleSet(
            strategy_id="sma_cross",
            params={"fast": 5, "slow": 20},
            selector=SelectorSpec(top_k=5),
        ),
        symbols=(),
        timeframe="15m",
        universe="nifty500",
    )
    f2 = RuleSetFile(
        name="sel-v1",
        rule_set=RuleSet(
            strategy_id="sma_cross",
            params={"fast": 5, "slow": 20},
            selector=SelectorSpec(top_k=3),
        ),
        symbols=(),
        timeframe="15m",
        universe="nifty500",
    )
    assert f1.identity != f2.identity


def test_rule_set_file_universe_round_trips_and_preserves_legacy_identity(tmp_runtime):
    from tradex_domain.selector import SelectorSpec

    legacy = _file()
    assert legacy.universe is None
    assert "universe" not in legacy.to_dict()

    f = RuleSetFile(
        name="nifty-sel-v1",
        rule_set=RuleSet(
            strategy_id="sma_cross",
            params={"fast": 5, "slow": 20},
            selector=SelectorSpec(top_k=4),
        ),
        symbols=(),
        timeframe="15m",
        universe="nifty500",
    )
    save_rule_set_file(f)
    loaded = load_rule_set_file("nifty-sel-v1")
    assert loaded == f
    assert loaded.identity == f.identity
    assert loaded.universe == "nifty500"


def test_universe_requires_selector_and_rejects_non_empty_symbols():
    with pytest.raises(RuleSetFileError, match="selector"):
        _file(universe="nifty500", symbols=[])

    from tradex_domain.selector import SelectorSpec

    rs_with_sel = RuleSet(
        strategy_id="sma_cross",
        params={"fast": 5, "slow": 20},
        selector=SelectorSpec(top_k=5),
    ).to_dict()
    with pytest.raises(RuleSetFileError, match="symbols"):
        _file(rule_set=rs_with_sel, universe="nifty500", symbols=["TCS"])

    parsed = _file(rule_set=rs_with_sel, universe="nifty500", symbols=[])
    assert parsed.universe == "nifty500"
    assert parsed.symbols == ()


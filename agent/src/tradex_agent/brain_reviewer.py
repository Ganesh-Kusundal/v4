"""The model-backed proposer for the strategy brain, and the one that replays its replies.

A reply from the model can affect a run only as a diff that validates against the
menu: :func:`parse_reply` extracts JSON (first ``{`` to last ``}``, nothing else is
repaired), checks every proposal with ``apply_diff`` against the rule set in force
and against ``context.menu``, and turns anything else into a :class:`Rejected`.
The loop logs a rejected entry as an ``invalid`` proposal with the prompt and the raw
reply (``Proposal.invalid``); it is never run and never a trial.
:func:`replay_proposer` re-parses the stored replies instead of asking a model.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from tradex_domain.rule_set import (
    STRATEGY_PARAM_GRIDS,
    FieldSpec,
    RuleDiff,
    RuleSetError,
    apply_diff,
    diff_between,
)
from tradex_execution.brain_ledger import BrainLedger
from tradex_replay.brain import Proposal, ProposalContext, Proposer

from tradex_agent.llm import ChatMessage, ChatModel

#: Longest reply parsed or stored; a longer one is rejected and kept truncated to this.
MAX_REPLY = 50_000

SYSTEM = (
    "You review one slice of an intraday equity strategy's backtest and suggest changes to "
    "its rule set. You may only change fields listed in the menu, to the values the menu "
    "allows; you cannot add new rules or change anything else. "
    "Answer with a single JSON object and nothing else."
)


@dataclass(frozen=True)
class Rejected:
    reason: str
    raw: str


def _spec(name: str, spec: FieldSpec) -> str:
    if spec.kind == "choice":
        return f"{name}: one of {json.dumps(spec.choices)}"
    if spec.kind == "time_window":
        return (f'{name}: ["HH:MM", "HH:MM"] as [start, end], '
                "09:15 <= start < end <= 15:00")
    text = f"{name}: a number from {spec.low} to {spec.high}"
    return text + (", or null to switch it off" if spec.off_allowed else "")


def _menu_lines(context: ProposalContext) -> list[str]:
    lines = []
    for name, spec in context.menu.items():
        if spec.kind == "params":
            grid = STRATEGY_PARAM_GRIDS[context.rule_set.strategy_id]
            lines += [f"params.{p}: one of {json.dumps(values)}" for p, values in grid.items()]
        else:
            lines.append(_spec(name, spec))
    return lines


def _system(context: ProposalContext) -> str:
    has_selector = context.rule_set.selector is not None or any(
        k.startswith("selector.") for k in context.menu
    )
    is_swing = context.rule_set.strategy_id == "ema_cross_long" or "entry_window" not in context.menu
    if is_swing:
        mode = "a swing equity strategy's"
    elif has_selector:
        mode = "a dynamic-selector intraday equity strategy's"
    else:
        mode = "an intraday equity strategy's"

    parts = [f"You review one slice of {mode} backtest and suggest changes to its rule set."]
    if has_selector:
        parts.append(
            "The strategy selects stocks dynamically each session using the selector "
            "configuration; you may tune selector.* fields if they appear in the menu."
        )
    has_regime = any(
        k in context.menu for k in ("vix_max", "index_trend_filter", "min_breadth_pct")
    ) or any(
        r.get("dimension") in ("vix_regime", "index_trend")
        for r in context.diagnostics.get("rows", ())
    )
    if has_regime:
        parts.append(
            "Market regime diagnostics (VIX, index trend) and regime filters are available "
            "when shown."
        )
    parts.append(
        "You may only change fields listed in the menu, to the values the menu allows; "
        "you cannot add new rules or change anything else. "
        "Answer with a single JSON object and nothing else."
    )
    return " ".join(parts)


def _prompt(context: ProposalContext) -> list[ChatMessage]:
    diagnostics = context.diagnostics
    shown = {"strategy_id", *context.menu}  # what is not on the menu is not the model's to see
    if any(k.startswith("selector.") for k in context.menu):
        shown.add("selector")
    rule_set = {k: v for k, v in context.rule_set.to_dict().items() if k in shown}
    tried = [
        (f'- cycle {t["cycle"]}: {json.dumps(t["diff"])}' if t["diff"]
         else "- the starting rule set")
        + f' -> {t["status"]}'
        + (f' (net P&L {t["net_pnl"]:g})' if t["net_pnl"] is not None else "")
        + (f': {t["reason"]}' if t["reason"] else "")
        for t in context.tried
    ]
    limit = context.max_proposals
    sections = [
        "Rule set in force:\n" + json.dumps(rule_set),
        "Scorecard of the rule set in force on this slice:\n"
        + json.dumps(diagnostics["scorecard"]),
        "Round trips by context (dimension, bucket, n, wins, net_pnl, avg_win, avg_loss, fees, "
        "worst_mae):\n" + "\n".join(json.dumps(r) for r in diagnostics["rows"]),
        "Setups skipped, by reason:\n" + json.dumps(diagnostics["skipped_by_reason"]),
        "Ideas already tried (do not repeat them):\n" + "\n".join(tried),
        "Menu, the only fields you may change:\n" + "\n".join(_menu_lines(context)),
        f"Reply with at most {limit} proposals, each changing at most 2 fields, as JSON:\n"
        '{"proposals": [{"diagnosis": "what the tables show", "hypothesis": "why this change '
        'should help", "diff": {"<field>": <value>}}]}\n'
        'Use {"proposals": []} if nothing is worth trying.',
    ]
    return [ChatMessage(role="system", content=_system(context)),
            ChatMessage(role="user", content="\n\n".join(sections))]


def _one(item: Any, context: ProposalContext) -> Proposal | Rejected:
    raw = json.dumps(item)
    if not isinstance(item, dict):
        return Rejected("a proposal must be an object", raw)
    missing = [k for k in ("diagnosis", "hypothesis")
               if not isinstance(item.get(k), str) or not item[k].strip()]
    if missing:
        return Rejected(f"missing {', '.join(missing)}", raw)
    changes = item.get("diff")
    if not isinstance(changes, dict):
        return Rejected("diff: expected an object of field: value", raw)
    outside = [
        k for k in changes
        if k not in context.menu and not (k.startswith("params.") and "params" in context.menu)
    ]
    if outside:
        return Rejected(f"{outside} not in this run's menu", raw)
    try:
        new = apply_diff(context.rule_set, RuleDiff(changes))
    except RuleSetError as exc:
        return Rejected(str(exc), raw)
    # The diff as the rule set holds it, not as the model spelled it (" 10\n" is 10).
    canonical = {k: float(v) if isinstance(v, Decimal) else v
                 for k, v in diff_between(context.rule_set, new).changes.items()}
    return Proposal(item["diagnosis"].strip(), item["hypothesis"].strip(), RuleDiff(canonical))


def parse_reply(text: str, context: ProposalContext) -> list[Proposal | Rejected]:
    """The proposals a reply holds, each validated, or a :class:`Rejected` for what is not."""
    if len(text) > MAX_REPLY:
        return [Rejected("reply too long", text[:MAX_REPLY])]
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start : end + 1]) if 0 <= start < end else None
    except (ValueError, RecursionError):  # RecursionError: nesting past the parser's depth
        data = None
    if not isinstance(data, dict):
        return [Rejected("not JSON: expected one object with a proposals list", text)]
    items = data.get("proposals")
    if not isinstance(items, list):
        return [Rejected('"proposals" must be a list', text)]
    if len(items) > context.max_proposals:
        return [Rejected(f"{len(items)} proposals, at most {context.max_proposals} allowed", text)]
    return [_one(item, context) for item in items]


def _entries(
    context: ProposalContext, prompt: str, reply: str, error: str = ""
) -> list[Proposal]:
    """What the loop receives for one reply: its proposals, each carrying the prompt and the
    raw reply; every rejection (and an empty answer) as one ``invalid`` entry, so the
    reply is stored whatever it held."""
    parsed = [Rejected(error, reply)] if error else parse_reply(reply, context)
    reply = reply[:MAX_REPLY]  # only a rejected reply can be longer
    if not parsed:
        parsed = [Rejected("the model proposed nothing", reply)]
    return [
        Proposal("", "", RuleDiff({}), prompt, reply, invalid=e.reason)
        if isinstance(e, Rejected)
        else Proposal(e.diagnosis, e.hypothesis, e.diff, prompt, reply)
        for e in parsed
    ]


def model_proposer(chat: ChatModel) -> Proposer:
    """One ``complete()`` call per cycle, no tools; a model error is one rejected entry."""

    def propose(context: ProposalContext) -> Sequence[Proposal]:
        messages = _prompt(context)
        prompt = "\n".join(m.content for m in messages)
        try:
            reply = chat.complete(messages, []).content
        except Exception as exc:  # any provider failure costs this cycle's proposals only
            return _entries(context, prompt, "", f"model error: {type(exc).__name__}: {exc}")
        return _entries(context, prompt, reply)

    propose.__name__ = "model_proposer"
    return propose


def replay_proposer(ledger: BrainLedger, run_id: str) -> Proposer:
    """The stored replies of *run_id*, cycle by cycle in their original order, re-parsed
    against the rule set in force now; no model is called. The source name is the original's."""
    stored: dict[str, list[dict[str, Any]]] = {}
    for row in ledger.proposals(run_id):
        stored.setdefault(row["cycle_id"], []).append(row)
    cycles = iter([c["cycle_id"] for c in ledger.cycles(run_id)])

    def replay(context: ProposalContext) -> Sequence[Proposal]:
        first = stored.get(next(cycles, ""), [None])[0]
        if first is None:  # the original run ended before this cycle asked
            return []
        # An empty stored reply is a model error: there is nothing to re-parse.
        error = first["reason"] if first["reply"] == "" else ""
        return _entries(context, first["prompt"], first["reply"], error)

    first_source = next((r[0]["source"] for r in stored.values()), "replay_proposer")
    replay.__name__ = first_source
    return replay

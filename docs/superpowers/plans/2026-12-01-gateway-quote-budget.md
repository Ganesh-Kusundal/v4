# Gateway Quote Budget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the broker gateway spend its broker request budget on fresh data instead of on repeated polling, and stop treating a spent local budget as a broker outage.

**Architecture:** Three layers change. In `tradex_domain.rate_limiting`, rolling windows can pace a request instead of refusing it, every limiter counts its outcomes, and each provider's limiter is registered for reporting. In `tradex_brokers`, a spent local budget raises `BudgetExhaustedError`, distinct from the broker's `RateLimitError`. In `tradex_gateway`, the router no longer benches a broker for a local refusal, quotes are served from a per-instrument snapshot fed by both the live stream and REST, and budget state is exposed on `/metrics` and `/v1/health`.

**Tech Stack:** Python 3.12+, FastAPI, pytest, ruff (line length 100), uv.

**Spec:** None. There is no separate spec document; the design is fixed by the **Design Decisions** section below. These decisions were ruled by the plan author and must be confirmed by the user before execution starts. The existing gateway contract lives in `docs/superpowers/specs/2026-11-06-broker-data-gateway-design.md` (sections 6 and 9), which Task 8 updates.

## Global Constraints

- Run every Python test from the repository root as `uv run pytest -c pyproject.toml <paths>`. Never run bare `pytest`.
- Never `git add -A` and never `git add .`. Stage files by name. Never stage `uv.lock`.
- Never read, print or log values from `.env.local`. Do not create that file.
- Ruff line length is 100. `uv run ruff check <touched files>` must report `All checks passed!` for every file a task touches.
- Leave these pre-existing failures alone: `tests/test_complexity_gate.py::test_ruff_baseline_matches_the_measured_count`, `tests/test_guardrails.py::test_no_dict_route_bodies`, and the repo-wide ruff ratchet.
- The quote payload is read by clients in other repositories. Only add fields; never remove or rename an existing key.
- Do not change the depth service's `levels > 5` stream-cache condition. It is out of scope.
- Write no comments except where the reason is not obvious, and keep each to one line. One-line docstrings only.
- Work happens in a git worktree cut from branch `analysis/top-down-review-2026-11-21` after the precondition below is satisfied.

## Precondition (done by the controller, not by an implementer)

The working tree holds four uncommitted, already-tested files this plan builds on:

```
brokers/src/tradex_brokers/common/rate_table.py
brokers/src/tradex_brokers/upstox/_marketdata.py
brokers/tests/test_upstox_client.py
brokers/tests/common/test_resilience.py
```

They must be committed to `analysis/top-down-review-2026-11-21` before the worktree is cut, otherwise Tasks 1, 2 and 7 would re-create work. Stage exactly these four paths by name. Other modified files in the tree (`gateway/src/tradex_gateway/market.py`, `gateway/tests/test_market.py`, `uv.lock`, and the rest) belong to the user and are not committed.

## Design Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Pacing is opt-in per rate-table row (`"pace_windows": True`). | Order buckets must keep failing fast; only quotes opt in. |
| D2 | A paced request waits at most 2 seconds (`max_window_wait`). | Waiting longer holds a request worker thread. |
| D3 | A local budget refusal raises `BudgetExhaustedError`, a sibling of `RateLimitError`, not a subclass. | The router's `RateLimitError` policy must not catch it. |
| D4 | The router answers a fully spent budget with HTTP 429 `budget_exhausted`, never 503. | The broker is healthy; only the local budget is empty. |
| D5 | A stored quote is served after a budget refusal only when the caller sends `allow_stale=true`. | A trading app must never receive an old price as if it were fresh. |
| D6 | Snapshot freshness defaults to 1 second; stale-if-error allows up to 30 seconds. | One broker request per instrument per second, however many apps ask. |
| D7 | An explicit `broker=` query parameter bypasses the snapshot. | The caller asked for that broker's own answer. |
| D8 | "Fair share" is a per-caller identity (new optional `X-Client-Id` header) with its own burst bucket and a 600 requests/minute cap. | Once snapshots exist, callers no longer spend broker budget directly; what remains is stopping one app from starving the others at admission. |
| D9 | Upstox validation is extended to LTP, historical candles and news only. | Expired-contract endpoints are not on the gateway's hot path. |

---

### Task 1: Pacing windows, outcome counters and limiter registry

Puts budget behaviour into the domain limiter. Nothing uses it until Task 2.

**Files:**
- Modify: `domain/src/tradex_domain/rate_limiting.py:54-133` (add `in_cooldown`), `:169-208` (add properties and `retry_after`), `:210-253` (`MultiBucketRateLimiter`), `:271-303` (`limiter_from_table`), `:305-316` (`__all__`)
- Test: `brokers/tests/common/test_rate_budget.py` (create)

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `AcquireResult(admitted: bool, reason: str, retry_after: float)`; `reason` is `ok` or `paced` when admitted, `window`, `tokens` or `cooldown` when refused.
  - `MultiBucketRateLimiter.__init__(default, buckets=None, extra_windows=None, pace_windows=None)`
  - `MultiBucketRateLimiter.acquire_detail(category, tokens=1, timeout=None, max_window_wait=None) -> AcquireResult`
  - `MultiBucketRateLimiter.budget_snapshot() -> dict[str, dict[str, Any]]`, keyed by bucket, each `{"admitted": int, "paced": int, "refused": int, "windows": [{"limit": int, "window_seconds": float, "used": int, "retry_after": float}]}`
  - `RollingWindowCounter.retry_after() -> float`
  - `TokenBucketRateLimiter.in_cooldown -> bool`
  - `register_limiter(provider: str, limiter: MultiBucketRateLimiter) -> MultiBucketRateLimiter`
  - `registered_limiter(provider: str) -> MultiBucketRateLimiter | None`
  - `clear_registered_limiters() -> None`
  - Rate-table rows accept `"pace_windows": True`.

- [ ] **Step 1: Write the failing tests**

Create `brokers/tests/common/test_rate_budget.py`:

```python
from __future__ import annotations

import time

from tradex_brokers.common.resilience import limiter_for_provider
from tradex_domain.rate_limiting import (
    MultiBucketRateLimiter,
    RateLimitConfig,
    clear_registered_limiters,
    limiter_from_table,
    register_limiter,
    registered_limiter,
)


def _fast() -> RateLimitConfig:
    return RateLimitConfig(rate_per_second=1000.0, capacity=1000, cooldown_seconds=60.0)


def _windowed(pace: bool) -> MultiBucketRateLimiter:
    return MultiBucketRateLimiter(
        default=_fast(),
        buckets={"quotes": _fast()},
        extra_windows={"quotes": [(2, 0.2)]},
        pace_windows={"quotes"} if pace else None,
    )


def test_full_window_is_paced_when_it_can_wait() -> None:
    limiter = _windowed(pace=True)
    assert limiter.acquire("quotes", timeout=5.0, max_window_wait=1.0) is True
    assert limiter.acquire("quotes", timeout=5.0, max_window_wait=1.0) is True
    started = time.monotonic()
    assert limiter.acquire("quotes", timeout=5.0, max_window_wait=1.0) is True
    assert time.monotonic() - started >= 0.15
    row = limiter.budget_snapshot()["quotes"]
    assert (row["admitted"], row["paced"], row["refused"]) == (2, 1, 0)
    assert row["windows"][0]["limit"] == 2


def test_full_window_is_refused_when_the_wait_exceeds_the_budget() -> None:
    limiter = _windowed(pace=True)
    assert limiter.acquire("quotes", max_window_wait=0.01) is True
    assert limiter.acquire("quotes", max_window_wait=0.01) is True
    outcome = limiter.acquire_detail("quotes", max_window_wait=0.01)
    assert outcome.admitted is False
    assert outcome.reason == "window"
    assert 0.0 < outcome.retry_after <= 0.2
    assert limiter.budget_snapshot()["quotes"]["refused"] == 1


def test_unpaced_window_still_fails_fast() -> None:
    limiter = _windowed(pace=False)
    assert limiter.acquire("quotes", max_window_wait=5.0) is True
    assert limiter.acquire("quotes", max_window_wait=5.0) is True
    started = time.monotonic()
    assert limiter.acquire("quotes", max_window_wait=5.0) is False
    assert time.monotonic() - started < 0.05


def test_failed_acquire_does_not_consume_a_window() -> None:
    slow = RateLimitConfig(rate_per_second=1.0, capacity=1, cooldown_seconds=60.0)
    limiter = MultiBucketRateLimiter(
        default=slow, buckets={"quotes": slow}, extra_windows={"quotes": [(5, 60.0)]}
    )
    assert limiter.acquire("quotes", timeout=0.0) is True
    assert limiter.acquire_detail("quotes", timeout=0.0).reason == "tokens"
    assert limiter.budget_snapshot()["quotes"]["windows"][0]["used"] == 1


def test_cooldown_refusal_reports_cooldown() -> None:
    limiter = _windowed(pace=True)
    limiter.trigger_cooldown("quotes")
    assert limiter.acquire_detail("quotes", timeout=5.0).reason == "cooldown"


def test_table_pacing_flag_reaches_the_limiter() -> None:
    limiter = limiter_from_table(
        {
            "quotes": {
                "rate_per_second": 8.0,
                "capacity": 8,
                "cooldown_seconds": 60.0,
                "extra_windows": ((3, 0.2),),
                "pace_windows": True,
            }
        }
    )
    for _ in range(4):
        assert limiter.acquire("quotes", max_window_wait=1.0) is True
    assert limiter.budget_snapshot()["quotes"]["paced"] == 1


def test_registered_limiter_round_trip() -> None:
    clear_registered_limiters()
    limiter = _windowed(pace=True)
    assert register_limiter("Upstox", limiter) is limiter
    assert registered_limiter("upstox") is limiter
    assert registered_limiter("dhan") is None
    clear_registered_limiters()
    assert registered_limiter("upstox") is None


def test_limiter_for_provider_registers_for_budget_reporting() -> None:
    clear_registered_limiters()
    limiter = limiter_for_provider("upstox")
    assert registered_limiter("upstox") is limiter
    clear_registered_limiters()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest -c pyproject.toml brokers/tests/common/test_rate_budget.py -q`
Expected: a collection error ending in `ImportError: cannot import name 'clear_registered_limiters'`.

- [ ] **Step 3: Add `in_cooldown` to the token bucket**

In `domain/src/tradex_domain/rate_limiting.py`, directly above `def _spaced` in `TokenBucketRateLimiter`, add:

```python
    @property
    def in_cooldown(self) -> bool:
        with self._lock:
            return time.monotonic() < self._cooldown_until
```

- [ ] **Step 4: Add `retry_after` and properties to the rolling window**

Directly above `def _prune` in `RollingWindowCounter`, add:

```python
    @property
    def max_count(self) -> int:
        return self._max_count

    @property
    def window_seconds(self) -> float:
        return self._window

    def retry_after(self) -> float:
        """Seconds until the oldest record leaves the window; 0.0 under the limit."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if len(self._timestamps) < self._max_count:
                return 0.0
            return max(0.0, self._window - (now - self._timestamps[0]))
```

- [ ] **Step 5: Replace `MultiBucketRateLimiter`**

Replace the whole `MultiBucketRateLimiter` class (from `class MultiBucketRateLimiter:` up to but not including `def limiter_from_table(`) with:

```python
@dataclass(frozen=True, slots=True)
class AcquireResult:
    """Outcome of one ``acquire_detail`` call."""

    admitted: bool
    reason: str
    retry_after: float


class MultiBucketRateLimiter:
    """Manages multiple named rate-limit buckets backed by token-bucket limiters.

    Each bucket is configured via a :class:`RateLimitConfig`.  Optional
    *extra_windows* add rolling-window counters on top of the token bucket
    for a given category.  A full window refuses the request at once unless
    the category is in *pace_windows*, when the request waits for room.
    """

    def __init__(
        self,
        default: RateLimitConfig,
        buckets: dict[str, RateLimitConfig] | None = None,
        extra_windows: dict[str, list[tuple[int, float]]] | None = None,
        pace_windows: set[str] | None = None,
    ) -> None:
        self._default_cfg = default
        self._buckets: dict[str, TokenBucketRateLimiter] = {
            name: TokenBucketRateLimiter(config=cfg)
            for name, cfg in (buckets or {}).items()
        }
        self._rolling: dict[str, list[RollingWindowCounter]] = {
            name: [RollingWindowCounter(max_req, window_s) for max_req, window_s in windows]
            for name, windows in (extra_windows or {}).items()
        }
        self._pace = frozenset(pace_windows or ())
        self._counts: dict[tuple[str, str], int] = {}
        self._count_lock = threading.Lock()

    def categories(self) -> list[str]:
        """Return the names of all configured buckets."""
        return list(self._buckets)

    def get_bucket(self, category: str) -> TokenBucketRateLimiter:
        """Return the limiter for *category*, creating a default one if needed."""
        return self._resolve(category)

    def acquire_detail(
        self,
        category: str,
        tokens: int = 1,
        timeout: float | None = None,
        max_window_wait: float | None = None,
    ) -> AcquireResult:
        deadline = None if timeout is None else time.monotonic() + timeout
        paced = False
        while True:
            wait = self._window_wait(category)
            if wait > 0:
                if category not in self._pace or wait > self._wait_budget(
                    deadline, max_window_wait
                ):
                    self._count(category, "refused")
                    return AcquireResult(False, "window", wait)
                time.sleep(min(wait, 0.05))
                paced = True
                continue
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            bucket = self._resolve(category)
            try:
                bucket.acquire(tokens, timeout=remaining)
            except TimeoutError:
                self._count(category, "refused")
                reason = "cooldown" if bucket.in_cooldown else "tokens"
                return AcquireResult(False, reason, 0.0)
            for counter in self._rolling.get(category, ()):
                # Not reserved: a concurrent admission can slip one past a full
                # window here; the table's 5% margin absorbs that race.
                counter.record()
            outcome = "paced" if paced else "ok"
            self._count(category, outcome)
            return AcquireResult(True, outcome, 0.0)

    def acquire(
        self, category: str, tokens: int = 1, timeout: float | None = None
    ) -> bool:
        """Acquire *tokens* from *category*.  Returns ``True`` on success."""
        return self.acquire_detail(category, tokens, timeout).admitted

    def _window_wait(self, category: str) -> float:
        return max(
            (counter.retry_after() for counter in self._rolling.get(category, ())),
            default=0.0,
        )

    def _wait_budget(self, deadline: float | None, max_window_wait: float | None) -> float:
        if max_window_wait is not None:
            return max_window_wait
        if deadline is None:
            return float("inf")
        return max(0.0, deadline - time.monotonic())

    def _count(self, category: str, outcome: str) -> None:
        with self._count_lock:
            key = (category, outcome)
            self._counts[key] = self._counts.get(key, 0) + 1

    def budget_snapshot(self) -> dict[str, dict[str, Any]]:
        """Per-bucket admission counts and rolling-window usage."""
        with self._count_lock:
            counts = dict(self._counts)
        out: dict[str, dict[str, Any]] = {}
        for category in sorted(set(self._buckets) | set(self._rolling)):
            out[category] = {
                "admitted": counts.get((category, "ok"), 0),
                "paced": counts.get((category, "paced"), 0),
                "refused": counts.get((category, "refused"), 0),
                "windows": [
                    {
                        "limit": counter.max_count,
                        "window_seconds": counter.window_seconds,
                        "used": counter.current_count,
                        "retry_after": round(counter.retry_after(), 3),
                    }
                    for counter in self._rolling.get(category, ())
                ],
            }
        return out

    def reduce_rate(self, category: str, factor: float) -> None:
        """Reduce the rate for *category* by *factor*."""
        self._resolve(category).reduce_rate(factor)

    def trigger_cooldown(self, category: str) -> None:
        """Trigger cooldown for *category*."""
        self._resolve(category).trigger_cooldown()

    def _resolve(self, category: str) -> TokenBucketRateLimiter:
        bucket = self._buckets.get(category)
        if bucket is None:
            bucket = TokenBucketRateLimiter(config=self._default_cfg)
            self._buckets[category] = bucket
        return bucket


_REGISTRY: dict[str, MultiBucketRateLimiter] = {}
_REGISTRY_LOCK = threading.Lock()


def register_limiter(provider: str, limiter: MultiBucketRateLimiter) -> MultiBucketRateLimiter:
    """Publish a provider's limiter so the gateway can report its budget."""
    with _REGISTRY_LOCK:
        _REGISTRY[provider.strip().lower()] = limiter
    return limiter


def registered_limiter(provider: str) -> MultiBucketRateLimiter | None:
    return _REGISTRY.get((provider or "").strip().lower())


def clear_registered_limiters() -> None:
    with _REGISTRY_LOCK:
        _REGISTRY.clear()
```

`Any` is used in `budget_snapshot`. If it is not already imported at the top of the file, add it to the existing `from typing import ...` line, or add `from typing import Any` if no such line exists.

- [ ] **Step 6: Teach `limiter_from_table` the `pace_windows` row key**

In `limiter_from_table`, make three changes. After `extra_windows: dict[str, list[tuple[int, float]]] = {}` add:

```python
    pace: set[str] = set()
```

After the `if isinstance(raw_windows, tuple):` block (still inside the `for name, row in table.items():` loop) add:

```python
        if row.get("pace_windows"):
            pace.add(name)
```

Replace the `return MultiBucketRateLimiter(...)` call with:

```python
    return MultiBucketRateLimiter(
        default=RateLimitConfig(),
        buckets=buckets,
        extra_windows=extra_windows if extra_windows else None,
        pace_windows=pace,
    )
```

- [ ] **Step 7: Register the provider limiter**

In `brokers/src/tradex_brokers/common/resilience.py`, replace the body of `limiter_for_provider` with:

```python
def limiter_for_provider(provider: str) -> MultiBucketRateLimiter:
    """Build the provider-tuned limiter (dhan/upstox/paper)."""
    limiter = limiter_from_table(table_for_provider(provider))
    register_limiter(provider, limiter)
    return limiter
```

`register_limiter` must be in the `from tradex_domain.rate_limiting import (...)` block near the top of this file, in sorted position. If `MultiBucketRateLimiter` is re-exported there, also add `register_limiter` to this module's `__all__`.

- [ ] **Step 8: Extend `__all__` in the domain module**

In `domain/src/tradex_domain/rate_limiting.py`, add these names to `__all__` in sorted positions: `"AcquireResult"`, `"clear_registered_limiters"`, `"register_limiter"`, `"registered_limiter"`.

- [ ] **Step 9: Run the tests to verify they pass**

Run: `uv run pytest -c pyproject.toml brokers/tests/common/test_rate_budget.py brokers/tests/common/test_resilience.py -q`
Expected: all pass. If `test_pipeline_orders_rate_then_send` fails, that is expected and is fixed in Task 2 Step 5.

- [ ] **Step 10: Lint**

Run: `uv run ruff check domain/src/tradex_domain/rate_limiting.py brokers/tests/common/test_rate_budget.py brokers/src/tradex_brokers/common/resilience.py`
Expected: `All checks passed!`

- [ ] **Step 11: Commit**

```bash
git add domain/src/tradex_domain/rate_limiting.py brokers/src/tradex_brokers/common/resilience.py brokers/tests/common/test_rate_budget.py
git commit -m "feat(rate-limit): pace full windows, count outcomes, register limiters"
```

---

### Task 2: A spent local budget raises its own error

**Files:**
- Modify: `domain/src/tradex_domain/errors.py:19`, `:57`; `domain/src/tradex_domain/__init__.py:27`, `:138`
- Modify: `brokers/src/tradex_brokers/common/resilience.py:52`, `:693-704`, `:734-747`
- Test: `brokers/tests/common/test_resilience.py:32`, `:527-530` (fix one test), plus two new tests

**Interfaces:**
- Consumes: `AcquireResult`, `MultiBucketRateLimiter.acquire_detail` (Task 1).
- Produces: `BudgetExhaustedError(SDKError)` with attribute `retry_after: float`; `ResiliencePipeline(..., rate_limit_timeout=None, max_window_wait: float = 2.0)`.

- [ ] **Step 1: Write the failing tests**

In `brokers/tests/common/test_resilience.py`, replace the single-line import on line 32 with:

```python
from tradex_domain import (
    BrokerUnavailableError,
    BudgetExhaustedError,
    RateLimitConfig,
    RateLimitError,
)
```

Append at the end of the file:

```python
def test_pipeline_reports_spent_budget_as_a_distinct_error() -> None:
    sent: list[str] = []

    def transport(method: str, url: str, **kwargs: Any):
        sent.append(url)
        return 200, {}

    cfg = RateLimitConfig(rate_per_second=1000.0, capacity=1000, cooldown_seconds=60.0)
    limiter = MultiBucketRateLimiter(
        default=cfg,
        buckets={"quotes": cfg},
        extra_windows={"quotes": [(1, 30.0)]},
        pace_windows={"quotes"},
    )
    pipeline = ResiliencePipeline(
        rate_limiter=limiter,
        retry=_fast_client(transport),
        breaker=CircuitBreaker(),
        max_window_wait=0.01,
    )
    url = "https://x.test/v2/market-quote/quotes"
    pipeline.send("GET", url)
    with pytest.raises(BudgetExhaustedError) as excinfo:
        pipeline.send("GET", url)
    assert 0.0 < excinfo.value.retry_after <= 30.0
    # The refused call never reached the transport.
    assert sent == [url]
    # A spent budget is not a cooldown: nothing was triggered.
    assert limiter.get_bucket("quotes").in_cooldown is False


def test_pipeline_still_reports_a_cooldown_as_rate_limit() -> None:
    def transport(method: str, url: str, **kwargs: Any):
        return 200, {}

    cfg = RateLimitConfig(rate_per_second=1000.0, capacity=1000, cooldown_seconds=60.0)
    limiter = MultiBucketRateLimiter(default=cfg, buckets={"quotes": cfg})
    pipeline = ResiliencePipeline(
        rate_limiter=limiter,
        retry=_fast_client(transport),
        breaker=CircuitBreaker(),
        rate_limit_timeout=0.05,
    )
    limiter.trigger_cooldown("quotes")
    with pytest.raises(RateLimitError):
        pipeline.send("GET", "https://x.test/v2/market-quote/quotes")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest -c pyproject.toml brokers/tests/common/test_resilience.py -q`
Expected: a collection error `ImportError: cannot import name 'BudgetExhaustedError'`.

- [ ] **Step 3: Add the error class**

In `domain/src/tradex_domain/errors.py`, directly above `class RateLimitError(SDKError):` add:

```python
class BudgetExhaustedError(SDKError):
    """The local request budget for a bucket is spent; nothing reached the broker."""

    def __init__(self, message: str, *, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.retry_after = retry_after
```

Add `"BudgetExhaustedError"` to this module's `__all__` in sorted position (after `"AuthenticationError"`).

- [ ] **Step 4: Export it from the package**

In `domain/src/tradex_domain/__init__.py`, add `BudgetExhaustedError,` on its own line directly after `BrokerUnavailableError,` in both the `from tradex_domain.errors import (...)` block and the `__all__` list.

- [ ] **Step 5: Use it in the pipeline**

In `brokers/src/tradex_brokers/common/resilience.py`:

Change line 52 to:

```python
from tradex_domain import BrokerUnavailableError, BudgetExhaustedError, RateLimitError
```

In `ResiliencePipeline.__init__`, add the keyword parameter `max_window_wait: float = 2.0` after `rate_limit_timeout`, and inside the method add:

```python
        self._max_window_wait = max_window_wait
```

Replace the rate-limit gate in `send` (the block from `bucket = bucket_for_path(url, method)` through the `raise RateLimitError(...)`) with:

```python
        bucket = bucket_for_path(url, method)
        outcome = self._rate_limiter.acquire_detail(
            bucket, timeout=rl_timeout, max_window_wait=self._max_window_wait
        )
        if not outcome.admitted:
            if outcome.reason == "cooldown":
                raise RateLimitError(
                    f"Rate limiter could not provide a token within {rl_timeout}s for {url}"
                )
            raise BudgetExhaustedError(
                f"Local rate budget for {bucket} is exhausted; "
                f"retry in {outcome.retry_after:.1f}s",
                retry_after=outcome.retry_after,
            )
```

- [ ] **Step 6: Fix the gate-order test**

In `test_pipeline_orders_rate_then_send`, the `_Gated` subclass overrides `acquire`. Replace that method with:

```python
        def acquire_detail(self, category, tokens=1, timeout=None, max_window_wait=None):
            order.append("gate")
            return super().acquire_detail(category, tokens, timeout, max_window_wait)
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `uv run pytest -c pyproject.toml brokers/tests/common/test_resilience.py brokers/tests/common/test_rate_budget.py -q`
Expected: all pass.

- [ ] **Step 8: Lint and commit**

Run: `uv run ruff check domain/src/tradex_domain/errors.py domain/src/tradex_domain/__init__.py brokers/src/tradex_brokers/common/resilience.py brokers/tests/common/test_resilience.py`
Expected: `All checks passed!`

```bash
git add domain/src/tradex_domain/errors.py domain/src/tradex_domain/__init__.py brokers/src/tradex_brokers/common/resilience.py brokers/tests/common/test_resilience.py
git commit -m "feat(brokers): raise BudgetExhaustedError for a spent local budget"
```

---

### Task 3: The router stops benching a broker for a local refusal

**Files:**
- Modify: `gateway/src/tradex_gateway/errors.py:85-88`; `gateway/src/tradex_gateway/router.py:10-18`, `:22-28`, `:96-112`, `:127-133`
- Test: `gateway/tests/test_router.py:5-14` (imports), plus two new tests

**Interfaces:**
- Consumes: `BudgetExhaustedError` (Task 2).
- Produces: `BudgetExhausted(GatewayError)` with `status = 429`, `code = "budget_exhausted"`, `retryable = True`. `MarketDataRouter.call` raises it when every attempted broker ended in `BudgetExhaustedError`.

- [ ] **Step 1: Write the failing tests**

In `gateway/tests/test_router.py`, add `BudgetExhaustedError,` after `BrokerUnavailableError,` in the `tradex_domain.errors` import block, and change the gateway import to:

```python
from tradex_gateway.errors import BrokerUnavailable, BudgetExhausted, InstrumentNotFound, NoHealthyBroker
```

Append at the end of the file:

```python
def test_spent_budget_does_not_bench_the_broker():
    clock = FakeClock()
    runtimes = {
        name: BrokerRuntime(name, FakeBroker(name), clock=clock) for name in ("dhan", "upstox")
    }
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)

    def call(_):
        raise BudgetExhaustedError("budget", retry_after=42.0)

    with pytest.raises(BudgetExhausted) as excinfo:
        router.call("quotes", call)
    assert excinfo.value.status == 429
    assert excinfo.value.retry_after == 42.0
    for runtime in runtimes.values():
        assert runtime.health.available("quotes") is True
        assert runtime.health.snapshot()["quotes"]["consecutive_failures"] == 0


def test_spent_budget_fails_over_to_the_other_broker():
    clock = FakeClock()
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)

    def call(broker):
        if broker is upstox:
            raise BudgetExhaustedError("budget", retry_after=12.5)
        return "secondary"

    assert router.call("quotes", call) == ("secondary", "dhan")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_router.py -q`
Expected: `ImportError: cannot import name 'BudgetExhausted' from 'tradex_gateway.errors'`.

- [ ] **Step 3: Add the gateway error**

In `gateway/src/tradex_gateway/errors.py`, directly above `class NoHealthyBroker(GatewayError):` add:

```python
class BudgetExhausted(GatewayError):
    status = 429
    code = "budget_exhausted"
    retryable = True
```

- [ ] **Step 4: Teach the router**

In `gateway/src/tradex_gateway/router.py`:

Add `BudgetExhaustedError,` after `AuthenticationError,` in the `tradex_domain.errors` import block, and `BudgetExhausted,` after `BrokerUnavailable,` in the `tradex_gateway.errors` import block.

In `call`, directly after `attempted = False` add:

```python
        budget_retry_after: float | None = None
```

Directly above the existing `except (` line that lists `ValueError`, insert a new clause:

```python
            except BudgetExhaustedError as exc:
                # Nothing reached this broker, so there is nothing to bench.
                last = exc
                if budget_retry_after is None:
                    budget_retry_after = exc.retry_after
                else:
                    budget_retry_after = min(budget_retry_after, exc.retry_after)
                continue
```

Directly after the `if not attempted:` block (which ends with the `raise NoHealthyBroker(...)` for cooling down), add:

```python
        if isinstance(last, BudgetExhaustedError):
            waits = [wait for wait in (retry_after, budget_retry_after) if wait is not None]
            raise BudgetExhausted(
                f"the local request budget for every {capability} broker is spent",
                retry_after=min(waits) if waits else None,
            )
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_router.py gateway/tests/test_health.py gateway/tests/test_market.py -q`
Expected: all pass.

- [ ] **Step 6: Lint and commit**

Run: `uv run ruff check gateway/src/tradex_gateway/errors.py gateway/src/tradex_gateway/router.py gateway/tests/test_router.py`
Expected: `All checks passed!`

```bash
git add gateway/src/tradex_gateway/errors.py gateway/src/tradex_gateway/router.py gateway/tests/test_router.py
git commit -m "feat(gateway): 429 budget_exhausted instead of benching a healthy broker"
```

---

### Task 4: Quote snapshot store shared by REST and the live stream

**Files:**
- Create: `gateway/src/tradex_gateway/snapshots.py`
- Modify: `gateway/src/tradex_gateway/config.py:79-81`, `:112-115`, `:137-138`; `gateway/src/tradex_gateway/market.py:15-22`, `:139-191`; `gateway/src/tradex_gateway/live.py:196-224`, `:345-367`; `gateway/src/tradex_gateway/routes/quotes.py:13-16`; `gateway/src/tradex_gateway/app.py:27`, `:204-205`
- Test: `gateway/tests/test_snapshots.py` (create); `gateway/tests/test_market.py:9`, `:14` (imports), end of file; `gateway/tests/test_live.py` (one new test); `gateway/tests/test_config.py` (two new tests)

**Interfaces:**
- Consumes: `BudgetExhausted` (Task 3).
- Produces:
  - `QuoteSnapshots(*, ttl: float, max_stale: float, maxsize: int = 4096, clock=time.monotonic)` with `put(payload, *, source) -> dict`, `fresh(instrument_id) -> dict | None`, `stale(instrument_id) -> dict | None`.
  - Every stored quote payload gains `"source"` (`"rest"` or `"stream"`) and `"stale"` (`False`); a stale read also carries `"age_seconds"`.
  - `QuoteService(directory, router, fallback_cap=25, *, snapshots=None)`; `QuoteService.quote(instrument_id, broker=None, *, allow_stale=False)`.
  - `LiveHub(..., quote_sink: Callable[[dict], None] | None = None)`.
  - `GatewayConfig.quote_ttl_seconds: float = 1.0` (`GATEWAY_QUOTE_TTL_SECONDS`), `GatewayConfig.stale_if_error_seconds: float = 30.0` (`GATEWAY_STALE_IF_ERROR_SECONDS`).
  - `GET /v1/quote/{instrument_id}?allow_stale=true`.

- [ ] **Step 1: Write the failing unit tests for the store**

Create `gateway/tests/test_snapshots.py`:

```python
from __future__ import annotations

from gateway_support import FakeClock
from tradex_gateway.snapshots import QuoteSnapshots


def _payload(ltp: float = 100.0) -> dict:
    return {"instrument": "IDX:NIFTY", "ltp": ltp}


def test_fresh_inside_ttl_then_gone() -> None:
    clock = FakeClock(10.0)
    snapshots = QuoteSnapshots(ttl=2.0, max_stale=30.0, clock=clock)
    stored = snapshots.put(_payload(), source="stream")
    assert stored == {"instrument": "IDX:NIFTY", "ltp": 100.0, "source": "stream", "stale": False}
    assert snapshots.fresh("IDX:NIFTY") is stored
    clock.advance(2.0)
    assert snapshots.fresh("IDX:NIFTY") is stored
    clock.advance(0.1)
    assert snapshots.fresh("IDX:NIFTY") is None


def test_stale_is_stamped_with_its_age() -> None:
    clock = FakeClock(10.0)
    snapshots = QuoteSnapshots(ttl=1.0, max_stale=30.0, clock=clock)
    snapshots.put(_payload(), source="rest")
    clock.advance(12.5)
    assert snapshots.fresh("IDX:NIFTY") is None
    assert snapshots.stale("IDX:NIFTY") == {
        "instrument": "IDX:NIFTY",
        "ltp": 100.0,
        "source": "rest",
        "stale": True,
        "age_seconds": 12.5,
    }
    clock.advance(18.0)
    assert snapshots.stale("IDX:NIFTY") is None


def test_zero_budget_disables_both_reads() -> None:
    snapshots = QuoteSnapshots(ttl=0.0, max_stale=0.0)
    snapshots.put(_payload(), source="rest")
    assert snapshots.fresh("IDX:NIFTY") is None
    assert snapshots.stale("IDX:NIFTY") is None


def test_newest_wins_and_unknown_is_none() -> None:
    snapshots = QuoteSnapshots(ttl=60.0, max_stale=60.0)
    snapshots.put(_payload(100.0), source="rest")
    snapshots.put(_payload(101.0), source="stream")
    assert snapshots.fresh("IDX:NIFTY")["ltp"] == 101.0
    assert snapshots.fresh("NSE:RELIANCE") is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_snapshots.py -q`
Expected: `ModuleNotFoundError: No module named 'tradex_gateway.snapshots'`.

- [ ] **Step 3: Create the store**

Create `gateway/src/tradex_gateway/snapshots.py`:

```python
"""Latest quote per instrument, shared by every REST reader and the live feed."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any


class QuoteSnapshots:
    """The newest quote payload per instrument plus the moment it arrived.

    ``fresh`` serves reads inside *ttl*, so many callers polling one instrument
    cost the broker one request per TTL rather than one each.  ``stale`` serves
    a read after that, inside *max_stale*, for a caller that asked for it.
    """

    def __init__(
        self,
        *,
        ttl: float,
        max_stale: float,
        maxsize: int = 4096,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl
        self._max_stale = max_stale
        self._maxsize = maxsize
        self._clock = clock
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def put(self, payload: dict[str, Any], *, source: str) -> dict[str, Any]:
        """Store *payload* as the newest quote for its instrument."""
        entry = (self._clock(), {**payload, "source": source, "stale": False})
        with self._lock:
            self._entries[payload["instrument"]] = entry
            if len(self._entries) > self._maxsize:
                oldest = min(self._entries, key=lambda key: self._entries[key][0])
                self._entries.pop(oldest, None)
        return entry[1]

    def fresh(self, instrument_id: str) -> dict[str, Any] | None:
        if self._ttl <= 0:
            return None
        with self._lock:
            entry = self._entries.get(instrument_id)
        if entry is None or self._age(entry) > self._ttl:
            return None
        return entry[1]

    def stale(self, instrument_id: str) -> dict[str, Any] | None:
        if self._max_stale <= 0:
            return None
        with self._lock:
            entry = self._entries.get(instrument_id)
        if entry is None or self._age(entry) > self._max_stale:
            return None
        return {**entry[1], "stale": True, "age_seconds": round(self._age(entry), 3)}

    def _age(self, entry: tuple[float, dict[str, Any]]) -> float:
        return max(0.0, self._clock() - entry[0])
```

- [ ] **Step 4: Run the unit tests to verify they pass**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_snapshots.py -q`
Expected: 4 passed.

- [ ] **Step 5: Write the failing config tests**

Append to `gateway/tests/test_config.py`:

```python
def test_from_env_reads_the_quote_snapshot_budget():
    config = GatewayConfig.from_env(
        {"GATEWAY_QUOTE_TTL_SECONDS": "0.5", "GATEWAY_STALE_IF_ERROR_SECONDS": "10"}
    )
    assert config.quote_ttl_seconds == 0.5
    assert config.stale_if_error_seconds == 10.0


def test_validate_rejects_a_negative_snapshot_budget():
    for field_name in ("quote_ttl_seconds", "stale_if_error_seconds"):
        try:
            GatewayConfig(**{field_name: -1}).validate()
        except ValueError:
            continue
        raise AssertionError(f"validate() accepted a negative {field_name}")
```

- [ ] **Step 6: Run them to verify they fail**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_config.py -q`
Expected: `AttributeError: 'GatewayConfig' object has no attribute 'quote_ttl_seconds'`.

- [ ] **Step 7: Add the config fields**

In `gateway/src/tradex_gateway/config.py`:

Add two fields to `GatewayConfig` directly after `quote_fallback_cap: int = 25`:

```python
    quote_ttl_seconds: float = 1.0
    stale_if_error_seconds: float = 30.0
```

In `from_env`, directly after the `quote_fallback_cap=...` argument add:

```python
            quote_ttl_seconds=_as_float(source.get("GATEWAY_QUOTE_TTL_SECONDS"), 1.0),
            stale_if_error_seconds=_as_float(source.get("GATEWAY_STALE_IF_ERROR_SECONDS"), 30.0),
```

In `validate`, directly after the `quote_fallback_cap` check add:

```python
        if self.quote_ttl_seconds < 0:
            raise ValueError("GATEWAY_QUOTE_TTL_SECONDS must be >= 0")
        if self.stale_if_error_seconds < 0:
            raise ValueError("GATEWAY_STALE_IF_ERROR_SECONDS must be >= 0")
```

- [ ] **Step 8: Run the config tests to verify they pass**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_config.py -q`
Expected: all pass.

- [ ] **Step 9: Write the failing service tests**

In `gateway/tests/test_market.py` change the two import lines to:

```python
from tradex_domain.errors import BudgetExhaustedError, CapabilityNotSupportedError, RateLimitError
```

```python
from tradex_gateway.errors import BudgetExhausted, NoHealthyBroker
```

Add `from tradex_gateway.snapshots import QuoteSnapshots` in sorted position among the `tradex_gateway` imports.

Append at the end of the file:

```python
def test_quote_within_ttl_is_served_from_the_snapshot():
    upstox = FakeBroker("upstox")
    directory, router = _setup(FakeBroker("dhan"), upstox)
    clock = FakeClock()
    quotes = QuoteService(
        directory, router, snapshots=QuoteSnapshots(ttl=1.0, max_stale=30.0, clock=clock)
    )
    first = quotes.quote("IDX:NIFTY")
    assert quotes.quote("IDX:NIFTY") is first
    assert [call[0] for call in upstox.calls] == ["get_quote"]
    clock.advance(1.5)
    assert quotes.quote("IDX:NIFTY") is not first
    assert [call[0] for call in upstox.calls] == ["get_quote", "get_quote"]


def test_quote_snapshot_names_its_source_and_is_not_stale():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    payload = QuoteService(directory, router).quote("IDX:NIFTY")
    assert payload["source"] == "rest"
    assert payload["stale"] is False


def test_explicit_broker_bypasses_the_snapshot():
    upstox = FakeBroker("upstox")
    directory, router = _setup(FakeBroker("dhan"), upstox)
    quotes = QuoteService(
        directory, router, snapshots=QuoteSnapshots(ttl=60.0, max_stale=60.0)
    )
    quotes.quote("IDX:NIFTY")
    quotes.quote("IDX:NIFTY", "upstox")
    assert [call[0] for call in upstox.calls] == ["get_quote", "get_quote"]


def test_stale_quote_is_served_only_on_request_when_budget_is_spent():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    directory, router = _setup(dhan, upstox)
    clock = FakeClock()
    quotes = QuoteService(
        directory, router, snapshots=QuoteSnapshots(ttl=1.0, max_stale=30.0, clock=clock)
    )
    quotes.quote("IDX:NIFTY")
    clock.advance(5.0)
    # Both brokers must refuse, or the router would fail over to the healthy one.
    for broker in (dhan, upstox):
        broker.get_quote = _quote_recording_then_failing(
            broker, BudgetExhaustedError("budget", retry_after=9.0)
        )
    with pytest.raises(BudgetExhausted):
        quotes.quote("IDX:NIFTY")
    stale = quotes.quote("IDX:NIFTY", allow_stale=True)
    assert stale["stale"] is True
    assert stale["age_seconds"] == 5.0
    clock.advance(26.0)
    with pytest.raises(BudgetExhausted):
        quotes.quote("IDX:NIFTY", allow_stale=True)
```

`FakeClock` must be imported from `gateway_support` on line 8 (add it to that import in sorted position).

- [ ] **Step 10: Run them to verify they fail**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_market.py -q`
Expected: `TypeError: QuoteService.__init__() got an unexpected keyword argument 'snapshots'`.

- [ ] **Step 11: Wire the store into `QuoteService`**

In `gateway/src/tradex_gateway/market.py`:

Add `from tradex_gateway.snapshots import QuoteSnapshots` directly after the `from tradex_gateway.router import MarketDataRouter` line, and add `BudgetExhausted` to the `from tradex_gateway.errors import (...)` line in sorted position.

Replace `QuoteService.__init__` and `QuoteService.quote` with:

```python
    def __init__(
        self,
        directory: InstrumentDirectory,
        router: MarketDataRouter,
        fallback_cap: int = 25,
        *,
        snapshots: QuoteSnapshots | None = None,
    ) -> None:
        self._directory = directory
        self._router = router
        self._fallback_cap = fallback_cap
        self._snapshots = snapshots or QuoteSnapshots(ttl=0.0, max_stale=0.0)
        self._flight = SingleFlight()

    def quote(
        self, instrument_id: str, broker: str | None = None, *, allow_stale: bool = False
    ) -> dict[str, Any]:
        resolved = self._directory.resolve(instrument_id)
        key = str(resolved.instrument_id)
        if broker is None:
            cached = self._snapshots.fresh(key)
            if cached is not None:
                return cached
        try:
            with self._flight.lock(key):
                if broker is None:
                    cached = self._snapshots.fresh(key)
                    if cached is not None:
                        return cached
                quote, name = self._router.call(
                    "quotes",
                    lambda adapter: adapter.get_quote(resolved.instrument),
                    preferred=broker,
                )
                return self._snapshots.put(quote_payload(quote, name), source="rest")
        except BudgetExhausted:
            if not allow_stale or broker is not None:
                raise
            stale = self._snapshots.stale(key)
            if stale is None:
                raise
            return stale
```

In `quotes`, replace `quotes[key] = quote_payload(quote, name)` with:

```python
            quotes[key] = self._snapshots.put(quote_payload(quote, name), source="rest")
```

- [ ] **Step 12: Run the service tests to verify they pass**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_market.py gateway/tests/test_snapshots.py -q`
Expected: all pass.

- [ ] **Step 13: Write the failing stream test**

Add `from tradex_gateway.snapshots import QuoteSnapshots` in sorted position among the `tradex_gateway` imports in `gateway/tests/test_live.py`, then append at the end of the file:

```python
def test_stream_tick_lands_in_the_quote_snapshots():
    async def scenario() -> None:
        dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
        runtimes = {
            "dhan": BrokerRuntime("dhan", dhan),
            "upstox": BrokerRuntime("upstox", upstox),
        }
        config = gateway_config()
        directory = InstrumentDirectory(runtimes)
        snapshots = QuoteSnapshots(ttl=1.0, max_stale=30.0)
        hub = LiveHub(
            config,
            MarketDataRouter(config, runtimes),
            directory,
            runtimes,
            quote_sink=lambda payload: snapshots.put(payload, source="stream"),
        )
        loop = asyncio.get_running_loop()
        hub.add_client("c1", loop, asyncio.Queue(), asyncio.Queue())
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        hub._publish_quote(make_quote(equity()), "dhan")
        stored = snapshots.fresh("NSE:RELIANCE")
        assert stored["source"] == "stream"
        assert stored["stale"] is False
        assert stored["ltp"] == float(make_quote(equity()).ltp.value)
        hub.stop()

    asyncio.run(scenario())
```

- [ ] **Step 14: Run it to verify it fails**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_live.py -q`
Expected: `TypeError: LiveHub.__init__() got an unexpected keyword argument 'quote_sink'`.

- [ ] **Step 15: Feed the hub's quotes into the store**

In `gateway/src/tradex_gateway/live.py`:

Add to `LiveHub.__init__` the keyword parameter `quote_sink: Callable[[dict[str, Any]], None] | None = None` after `on_event`, and inside the method add:

```python
        self._quote_sink = quote_sink or (lambda _payload: None)
```

In `_publish_quote`, directly after the closing of the `with self._lock:` block add:

```python
        payload = quote_payload(quote, broker_name)
        self._quote_sink(payload)
```

In the same method, replace `{"op": "quote", **quote_payload(quote, broker_name)}` with:

```python
                    {"op": "quote", **payload}
```

- [ ] **Step 16: Add the route flag and wire the app**

In `gateway/src/tradex_gateway/routes/quotes.py`, change the single-quote route to:

```python
@router.get("/v1/quote/{instrument_id}")
async def quote(
    request: Request,
    instrument_id: str,
    broker: str | None = None,
    allow_stale: bool = False,
) -> dict[str, Any]:
    return await request.app.state.run(
        request.app.state.quotes.quote, instrument_id, broker, allow_stale=allow_stale
    )
```

In `gateway/src/tradex_gateway/app.py`:

Add `from tradex_gateway.snapshots import QuoteSnapshots` directly after the `from tradex_gateway.router import MarketDataRouter` line.

In `_wire`, replace the two lines that build `quotes` and `hub` with:

```python
    snapshots = QuoteSnapshots(
        ttl=cfg.quote_ttl_seconds, max_stale=cfg.stale_if_error_seconds
    )
    quotes = QuoteService(directory, router, cfg.quote_fallback_cap, snapshots=snapshots)
    hub = LiveHub(
        cfg,
        router,
        directory,
        runtimes,
        on_event=app.state.metrics.inc,
        quote_sink=lambda payload: snapshots.put(payload, source="stream"),
    )
```

- [ ] **Step 17: Run the gateway suite to verify everything passes**

Run: `uv run pytest -c pyproject.toml gateway/tests -q`
Expected: all pass. If a test compares a whole quote payload for equality, add `"source": "rest"` and `"stale": False` to its expected dictionary; do not remove the fields from the payload.

- [ ] **Step 18: Lint and commit**

Run: `uv run ruff check gateway/src/tradex_gateway/snapshots.py gateway/src/tradex_gateway/market.py gateway/src/tradex_gateway/live.py gateway/src/tradex_gateway/config.py gateway/src/tradex_gateway/app.py gateway/src/tradex_gateway/routes/quotes.py gateway/tests/test_snapshots.py gateway/tests/test_market.py gateway/tests/test_live.py gateway/tests/test_config.py`
Expected: `All checks passed!`

```bash
git add gateway/src/tradex_gateway/snapshots.py gateway/src/tradex_gateway/market.py gateway/src/tradex_gateway/live.py gateway/src/tradex_gateway/config.py gateway/src/tradex_gateway/app.py gateway/src/tradex_gateway/routes/quotes.py gateway/tests/test_snapshots.py gateway/tests/test_market.py gateway/tests/test_live.py gateway/tests/test_config.py
git commit -m "feat(gateway): serve quotes from a snapshot fed by the stream and REST"
```

---

### Task 5: Budget visibility on `/metrics` and `/v1/health`

**Files:**
- Modify: `gateway/src/tradex_gateway/brokers.py:12`, `:165-175`; `gateway/src/tradex_gateway/app.py:46-60`; `gateway/src/tradex_gateway/routes/metrics.py:12-14`; `gateway/src/tradex_gateway/routes/health.py:29-36`, `:47-56`
- Test: `gateway/tests/test_brokers.py` (one new test); `gateway/tests/test_api.py` (one new test)

**Interfaces:**
- Consumes: `registered_limiter` and `budget_snapshot()` (Task 1).
- Produces: `BrokerRuntime.budget() -> dict | None`; metric lines `tradex_gateway_budget_<broker>_<bucket>_admitted_total`, `..._paced_total`, `..._refused_total`; a `"budget"` key on each broker in `/v1/health` and `/v1/brokers`; `_Metrics.set(name: str, value: float) -> None`.

- [ ] **Step 1: Write the failing tests**

Append to `gateway/tests/test_brokers.py`:

```python
def test_runtime_reports_its_registered_limiter_budget():
    from tradex_domain.rate_limiting import (
        MultiBucketRateLimiter,
        RateLimitConfig,
        clear_registered_limiters,
        register_limiter,
    )

    clear_registered_limiters()
    cfg = RateLimitConfig(rate_per_second=1000.0, capacity=1000)
    limiter = register_limiter(
        "upstox", MultiBucketRateLimiter(default=cfg, buckets={"quotes": cfg})
    )
    limiter.acquire("quotes")
    runtime = BrokerRuntime("upstox", FakeBroker("upstox"))
    assert runtime.budget()["quotes"]["admitted"] == 1
    assert BrokerRuntime("dhan", FakeBroker("dhan")).budget() is None
    clear_registered_limiters()
```

Append to `gateway/tests/test_api.py`:

```python
def test_metrics_and_health_expose_the_outbound_budget():
    from tradex_domain.rate_limiting import (
        MultiBucketRateLimiter,
        RateLimitConfig,
        clear_registered_limiters,
        register_limiter,
    )

    clear_registered_limiters()
    cfg = RateLimitConfig(rate_per_second=1000.0, capacity=1000)
    limiter = register_limiter(
        "upstox", MultiBucketRateLimiter(default=cfg, buckets={"quotes": cfg})
    )
    limiter.acquire("quotes")
    app, _, _ = _app()
    try:
        with TestClient(app) as client:
            text = client.get("/metrics").text
            assert "tradex_gateway_budget_upstox_quotes_admitted_total 1" in text
            brokers = client.get("/v1/health").json()["brokers"]
            upstox_row = next(row for row in brokers if row["name"] == "upstox")
            assert upstox_row["budget"]["quotes"]["admitted"] == 1
    finally:
        clear_registered_limiters()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_brokers.py gateway/tests/test_api.py -q`
Expected: `AttributeError: 'BrokerRuntime' object has no attribute 'budget'`.

- [ ] **Step 3: Add `budget` to the runtime**

In `gateway/src/tradex_gateway/brokers.py` add `from tradex_domain.rate_limiting import registered_limiter` directly after the `from tradex_domain.instruments import Instrument` line, and add this method directly after `known`:

```python
    def budget(self) -> dict[str, Any] | None:
        """Request-budget state of this broker's outbound limiter, if registered."""
        limiter = registered_limiter(self.name)
        return None if limiter is None else limiter.budget_snapshot()
```

- [ ] **Step 4: Let metrics carry values**

In `gateway/src/tradex_gateway/app.py`, change `_Metrics`: add `self._values: dict[str, float] = {}` directly after `self._counts: dict[str, int] = {}`, add this method directly after `inc`:

```python
    def set(self, name: str, value: float) -> None:
        with self._lock:
            self._values[name] = value
```

and replace `render` with:

```python
    def render(self) -> str:
        with self._lock:
            rows = [
                f"tradex_gateway_{name} {value}" for name, value in sorted(self._counts.items())
            ]
            rows = [
                f"tradex_gateway_{name} {value}"
                for name, value in (
                    *sorted(self._counts.items()),
                    *sorted(self._values.items()),
                )
            ]
        return "\n".join(rows) + "\n"
```

- [ ] **Step 5: Publish budget values on scrape and on health**

Replace the body of the `metrics` function in `gateway/src/tradex_gateway/routes/metrics.py` with:

```python
async def metrics(request: Request) -> PlainTextResponse:
    store = request.app.state.metrics
    for name, runtime in (request.app.state.runtimes or {}).items():
        for bucket, row in (runtime.budget() or {}).items():
            for outcome in ("admitted", "paced", "refused"):
                store.set(f"budget_{name}_{bucket}_{outcome}_total", row[outcome])
    return PlainTextResponse(store.render())
```

In `gateway/src/tradex_gateway/routes/health.py`, add `"budget": runtime.budget(),` directly after the `"health": runtime.health.snapshot(),` line in both the `/v1/health` and the `/v1/brokers` handlers.

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_brokers.py gateway/tests/test_api.py gateway/tests/test_health.py -q`
Expected: all pass.

- [ ] **Step 7: Lint and commit**

Run: `uv run ruff check gateway/src/tradex_gateway/brokers.py gateway/src/tradex_gateway/app.py gateway/src/tradex_gateway/routes/metrics.py gateway/src/tradex_gateway/routes/health.py gateway/tests/test_brokers.py gateway/tests/test_api.py`
Expected: `All checks passed!`

```bash
git add gateway/src/tradex_gateway/brokers.py gateway/src/tradex_gateway/app.py gateway/src/tradex_gateway/routes/metrics.py gateway/src/tradex_gateway/routes/health.py gateway/tests/test_brokers.py gateway/tests/test_api.py
git commit -m "feat(gateway): expose outbound budget on metrics and health"
```

---

### Task 6: Per-caller identity and a per-minute admission cap

**Files:**
- Modify: `gateway/src/tradex_gateway/auth.py:3-14`, `:63-64`; `gateway/src/tradex_gateway/config.py:73-74`, `:105-106`, `:124-126`; `gateway/src/tradex_gateway/app.py:116`, `:132-135`
- Test: `gateway/tests/test_auth.py` (create); `gateway/tests/test_api.py` (one new test); `gateway/tests/test_config.py` (one new test)

**Interfaces:**
- Consumes: nothing.
- Produces: `identity_for(api_key, host, client_id=None) -> str`; `SlidingWindow(max_requests, window_seconds=60.0, max_keys=10_000, clock=time.monotonic)` with `consume(key) -> tuple[bool, float]`; `GatewayConfig.rest_per_minute: int = 600` (`GATEWAY_REST_PER_MINUTE`, 0 disables).

- [ ] **Step 1: Write the failing unit tests**

Create `gateway/tests/test_auth.py`:

```python
from __future__ import annotations

from gateway_support import FakeClock
from tradex_gateway.auth import SlidingWindow, identity_for


def test_identity_prefers_key_then_client_id_then_host():
    assert identity_for("secret", "10.0.0.1", "renkosup") == "key:secret"
    assert identity_for(None, "10.0.0.1", "renkosup") == "client:renkosup"
    assert identity_for(None, "10.0.0.1", "bad id!") == "ip:10.0.0.1"
    assert identity_for(None, None, None) == "ip:unknown"


def test_sliding_window_caps_one_caller_without_touching_another():
    clock = FakeClock(0.0)
    window = SlidingWindow(max_requests=3, window_seconds=60.0, clock=clock)
    assert [window.consume("client:a")[0] for _ in range(3)] == [True, True, True]
    allowed, retry_after = window.consume("client:a")
    assert allowed is False
    assert retry_after == 60.0
    assert window.consume("client:b")[0] is True
    clock.advance(60.0)
    assert window.consume("client:a")[0] is True
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_auth.py -q`
Expected: `ImportError: cannot import name 'SlidingWindow' from 'tradex_gateway.auth'`.

- [ ] **Step 3: Implement identity and the sliding window**

In `gateway/src/tradex_gateway/auth.py`:

Add `import re` directly after `import threading` (imports stay alphabetical), change `from collections import OrderedDict` to `from collections import OrderedDict, deque`, and add `SlidingWindow` to the module's `__all__` if one exists.

Replace `identity_for` with:

```python
_CLIENT_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def identity_for(api_key: str | None, host: str | None, client_id: str | None = None) -> str:
    if api_key:
        return f"key:{api_key}"
    if client_id and _CLIENT_ID.match(client_id):
        return f"client:{client_id}"
    return f"ip:{host or 'unknown'}"
```

Append at the end of the file:

```python
class SlidingWindow:
    """Per-key cap on requests inside a sliding window."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: float = 60.0,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_requests = max_requests
        self._window = window_seconds
        self._max_keys = max_keys
        self._clock = clock
        self._stamps: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def consume(self, key: str) -> tuple[bool, float]:
        now = float(self._clock())
        with self._lock:
            stamps = self._stamps.setdefault(key, deque())
            self._stamps.move_to_end(key)
            while stamps and stamps[0] <= now - self._window:
                stamps.popleft()
            if len(stamps) >= self._max_requests:
                return False, max(0.0, stamps[0] + self._window - now)
            stamps.append(now)
            if len(self._stamps) > self._max_keys:
                self._stamps.popitem(last=False)
            return True, 0.0
```

- [ ] **Step 4: Run the unit tests to verify they pass**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_auth.py -q`
Expected: 2 passed.

- [ ] **Step 5: Write the failing route and config tests**

Append to `gateway/tests/test_api.py`:

```python
def test_client_id_header_gives_each_caller_its_own_per_minute_cap():
    app, _, _ = _app(rest_per_minute=3)
    with TestClient(app) as client:
        url = "/v1/quote/IDX:NIFTY"
        for _ in range(3):
            assert client.get(url, headers={"X-Client-Id": "renkosup"}).status_code == 200
        limited = client.get(url, headers={"X-Client-Id": "renkosup"})
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "consumer_rate_limited"
        assert client.get(url, headers={"X-Client-Id": "scalper"}).status_code == 200
```

Append to `gateway/tests/test_config.py`:

```python
def test_rest_per_minute_reads_env_and_rejects_negative():
    assert GatewayConfig.from_env({"GATEWAY_REST_PER_MINUTE": "120"}).rest_per_minute == 120
    try:
        GatewayConfig(rest_per_minute=-5).validate()
    except ValueError:
        return
    raise AssertionError("validate() accepted a negative rest_per_minute")
```

- [ ] **Step 6: Run them to verify they fail**

Run: `uv run pytest -c pyproject.toml gateway/tests/test_api.py gateway/tests/test_config.py -q`
Expected: the api test fails because the fourth request returns 200; the config test fails with `TypeError: unexpected keyword argument 'rest_per_minute'`.

- [ ] **Step 7: Add the config field**

In `gateway/src/tradex_gateway/config.py`:

Add directly after `rest_burst: int = 40`:

```python
    rest_per_minute: int = 600
```

In `from_env`, directly after the `rest_burst=...` argument add:

```python
            rest_per_minute=_as_int(source.get("GATEWAY_REST_PER_MINUTE"), 600),
```

In `validate`, directly after the `rest_burst` check add:

```python
        if self.rest_per_minute < 0:
            raise ValueError("GATEWAY_REST_PER_MINUTE must be >= 0")
```

- [ ] **Step 8: Enforce it in the guard**

In `gateway/src/tradex_gateway/app.py`:

Add `SlidingWindow` to the `from tradex_gateway.auth import ...` line.

Directly after the line that sets `app.state.limiter = TokenBucket(...)` add:

```python
    if cfg.rest_per_minute > 0:
        app.state.minute_limiter = SlidingWindow(cfg.rest_per_minute)
    else:
        app.state.minute_limiter = None
```

Change the `identity_for(...)` call to:

```python
        identity = identity_for(
            provided,
            request.client.host if request.client is not None else None,
            request.headers.get("x-client-id"),
        )
```

Directly after the block that answers `ConsumerRateLimited` for the burst bucket, add:

```python
        if app.state.minute_limiter is not None:
            allowed, retry_after = app.state.minute_limiter.consume(identity)
            if not allowed:
                return _json(
                    ConsumerRateLimited(
                        "consumer rate limit exceeded", retry_after=round(retry_after, 2)
                    )
                )
```

- [ ] **Step 9: Run the gateway suite to verify everything passes**

Run: `uv run pytest -c pyproject.toml gateway/tests -q`
Expected: all pass. If an existing test now returns 429 `consumer_rate_limited`, it sends more than 600 requests through one app; pass `rest_per_minute=0` to that test's `gateway_config(...)` call instead of raising the default.

- [ ] **Step 10: Lint and commit**

Run: `uv run ruff check gateway/src/tradex_gateway/auth.py gateway/src/tradex_gateway/config.py gateway/src/tradex_gateway/app.py gateway/tests/test_auth.py gateway/tests/test_api.py gateway/tests/test_config.py`
Expected: `All checks passed!`

```bash
git add gateway/src/tradex_gateway/auth.py gateway/src/tradex_gateway/config.py gateway/src/tradex_gateway/app.py gateway/tests/test_auth.py gateway/tests/test_api.py gateway/tests/test_config.py
git commit -m "feat(gateway): per-caller identity and per-minute admission cap"
```

---

### Task 7: Upstox validates LTP, historical candles and news

A 429 or 403 body on these paths is currently parsed as an empty result and recorded as a success.

**Files:**
- Modify: `brokers/src/tradex_brokers/upstox/_marketdata.py:119-125`, `:140-143`, `:253-257`, `:461-462`
- Test: `brokers/tests/test_upstox_client.py:493` (class `TestMarketData`), class `TestNewsExtras` (line 744)

**Interfaces:**
- Consumes: the module-level `_validated(body)` helper that already exists in `upstox/_marketdata.py` (from the precondition commit).
- Produces: no new interface. `ltp`, `ltp_batch`, `history`, `intraday_candles` and `get_news` raise `RateLimitError` on a 429 body and `AuthenticationError` on a 403 body.

- [ ] **Step 1: Write the failing tests**

In `brokers/tests/test_upstox_client.py`, inside `class TestMarketData`, directly after `test_ltp` add:

```python
    def test_ltp_raises_on_rate_limit(self):
        response = {"status": "error", "errors": [{"errorCode": "UDAPI10005"}], "_http_status": 429}
        client, _, _ = _make_client([response])
        with pytest.raises(RateLimitError):
            client.ltp(_equity())
```

Directly after `test_ltp_batch` add:

```python
    def test_ltp_batch_raises_on_rate_limit(self):
        response = {"status": "error", "errors": [{"errorCode": "UDAPI10005"}], "_http_status": 429}
        client, _, _ = _make_client([response])
        with pytest.raises(RateLimitError):
            client.ltp_batch([_equity()])
```

Directly after `test_history_daily` add:

```python
    def test_history_raises_on_rate_limit(self):
        response = {"status": "error", "errors": [{"errorCode": "UDAPI10005"}], "_http_status": 429}
        client, _, _ = _make_client([response])
        start = datetime(2026, 8, 1, tzinfo=UTC)
        end = datetime(2026, 8, 5, tzinfo=UTC)
        with pytest.raises(RateLimitError):
            client.history(_equity(), Timeframe.D1, start, end)
```

Inside `class TestNewsExtras`, directly after `test_get_news` add:

```python
    def test_get_news_raises_on_rate_limit(self):
        response = {"status": "error", "errors": [{"errorCode": "UDAPI10005"}], "_http_status": 429}
        client, _, _ = _make_client([response])
        with pytest.raises(RateLimitError):
            client.get_news("instrument_keys", instrument_keys=["NSE_EQ|INE002A01018"])
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest -c pyproject.toml brokers/tests/test_upstox_client.py -q`
Expected: the four new tests fail with `Failed: DID NOT RAISE` (`test_history_raises_on_rate_limit` fails with `SDKError`, which is not a `RateLimitError`).

- [ ] **Step 3: Validate the four read paths**

In `brokers/src/tradex_brokers/upstox/_marketdata.py` make four replacements.

In `ltp`: `row = self._market_row(unwrap_data(body), key)` becomes

```python
        row = self._market_row(unwrap_data(_validated(body)), key)
```

In `ltp_batch`: `raw = unwrap_data(body)` becomes

```python
            raw = unwrap_data(_validated(body))
```

In the v3 candle fetch, replace this block:

```python
        if isinstance(body, dict) and body.get("status") == "error":
            errors = body.get("errors", [])
            msg = errors[0].get("message", "unknown") if errors else "unknown"
            raise SDKError(f"{label} failed: {msg}")
        raw = unwrap_data(body)
```

with

```python
        raw = unwrap_data(_validated(body))
```

`SDKError` may become an unused import in this module; if ruff reports `F401` for it, remove that name from the import.

In `get_news`: `rows = unwrap_data(body)` becomes

```python
        rows = unwrap_data(_validated(body))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest -c pyproject.toml brokers/tests/test_upstox_client.py brokers/tests/test_upstox_adapter.py -q`
Expected: all pass.

- [ ] **Step 5: Lint and commit**

Run: `uv run ruff check brokers/src/tradex_brokers/upstox/_marketdata.py brokers/tests/test_upstox_client.py`
Expected: `All checks passed!`

```bash
git add brokers/src/tradex_brokers/upstox/_marketdata.py brokers/tests/test_upstox_client.py
git commit -m "fix(upstox): validate LTP, historical candle and news responses"
```

---

### Task 8: Turn pacing on for quotes and update the contract docs

**Files:**
- Modify: `brokers/src/tradex_brokers/common/rate_table.py:87-101`, `:102-115`; `brokers/tests/common/test_resilience.py:393-400`
- Modify: `docs/superpowers/specs/2026-11-06-broker-data-gateway-design.md` (section 8 selection table row "REST quotes", section 9 error codes)

**Interfaces:**
- Consumes: `"pace_windows"` row key (Task 1).
- Produces: the Upstox quotes bucket paces a full window up to 2 seconds before refusing.

- [ ] **Step 1: Write the failing test**

In `brokers/tests/common/test_resilience.py`, directly after the line `assert upstox["quotes"]["extra_windows"] == ((475, 60.0), (1900, 1800.0))` add:

```python
    assert upstox["quotes"]["pace_windows"] is True
    assert upstox["orders"].get("pace_windows") is None
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest -c pyproject.toml brokers/tests/common/test_resilience.py -q`
Expected: `KeyError: 'pace_windows'`.

- [ ] **Step 3: Update the rate table**

In `brokers/src/tradex_brokers/common/rate_table.py`, replace the Upstox `"quotes"` row (the comment block and the dictionary) with:

```python
    "quotes": {
        # Upstox documents market quotes at 50 req/s, 500/min and 2,000 per
        # 30 minutes (upstox.com/developer/api-documentation/rate-limiting).
        # The per-second cap is never the binding one: 2,000/30min is ~1.1/s
        # sustained, so a 25/s local bucket let the gateway breach the account
        # window and collect 429s (offending requests with no local trace).
        # A request that exceeds ANY window is rejected, so all three are
        # enforced here with an ~5% margin. A full window paces the request
        # for up to 2s before refusing, so a short burst is absorbed.
        "rate_per_second": 8.0,
        "capacity": 8,
        "min_interval": 0.125,
        "cooldown_seconds": 60.0,
        "extra_windows": ((475, 60.0), (1900, 1800.0)),
        "pace_windows": True,
    },
```

Replace the two `# ponytail:` comment lines inside the Upstox `"historical"` row that read

```
        # ponytail: the 500/min + 2000/30min caps are NOT enforced here —
        # extra_windows fails fast (returns False) instead of throttling, so a
        # long Upstox backfill must self-pace or gain window-aware retry first.
```

with

```
        # The 500/min + 2000/30min caps are not enforced here; a row that adds
        # them must also set pace_windows or its backfill fails fast.
```

- [ ] **Step 4: Run the broker suite to verify everything passes**

Run: `uv run pytest -c pyproject.toml brokers/tests -q`
Expected: all pass.

- [ ] **Step 5: Update the gateway design doc**

In `docs/superpowers/specs/2026-11-06-broker-data-gateway-design.md`:

In the section 6 routing table, change the row

```
| REST quotes | Upstox | Dhan | 25/s vs Dhan 1/s |
```

to

```
| REST quotes | Upstox | Dhan | snapshots (1s TTL) fed by the stream; REST refills are paced inside Upstox 475/min + 1,900/30min, Dhan 0.8/s |
```

In section 9, change `broker_rate_limited\` 503, \`broker_unavailable\` 503, \`no_healthy_broker\` 503,` to read

```
`broker_rate_limited` 503, `budget_exhausted` 429, `broker_unavailable` 503, `no_healthy_broker` 503,
```

and add this paragraph directly after the `Envelope:` line of section 9:

```
Quote payloads carry `source` (`rest` or `stream`) and `stale` (false unless
the caller sent `allow_stale=true` and the broker budget was spent, when
`age_seconds` is also present). `budget_exhausted` means the gateway's own
request budget for every broker is spent; no broker was benched.
```

- [ ] **Step 6: Run the whole verification set**

Run: `uv run pytest -c pyproject.toml gateway/tests brokers/tests domain/tests -q`
Expected: all pass apart from the pre-existing failures listed in Global Constraints, if any of them live in these directories.

Run: `uv run ruff check domain/src/tradex_domain/rate_limiting.py domain/src/tradex_domain/errors.py brokers/src/tradex_brokers gateway/src/tradex_gateway`
Expected: `All checks passed!`

- [ ] **Step 7: Commit**

```bash
git add brokers/src/tradex_brokers/common/rate_table.py brokers/tests/common/test_resilience.py docs/superpowers/specs/2026-11-06-broker-data-gateway-design.md
git commit -m "feat(rate-limit): pace the Upstox quotes window; document the budget contract"
```

---

## Final Verification (controller)

1. All eight commits are on the worktree branch and `git status` is clean apart from untracked files the task did not create.
2. `uv run pytest -c pyproject.toml gateway/tests brokers/tests -q` passes.
3. In a scratch script outside the repository, start the gateway from the worktree on a spare loopback port with `GATEWAY_ALLOW_ANON=true` and a real broker session only if the user approves; otherwise verify against the fake-broker suite only. Confirm:
   - `GET /v1/quote/IDX:NIFTY` twice in one second returns the same `source` and the second read causes no broker call (visible as no increase of `tradex_gateway_budget_upstox_quotes_admitted_total`).
   - `/v1/health` shows a `budget` object for each broker.
   - A quote read with `X-Client-Id: probe` counts against its own minute cap.

## Out of Scope (separate plans)

- renkosup: replace the 800ms stale-poll fallback with one batched `POST /v1/quotes`, backoff and dead-instrument marking.
- The amt scalper: same change; its source could not be read from this machine.
- Closed-market awareness in the gateway.
- Depth over the stream instead of REST at 20 levels.
- Validation on Upstox expired-contract endpoints.

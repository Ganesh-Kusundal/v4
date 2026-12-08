# Inc7 remainder audit (2026-12-08)

> Evidence stamp: HEAD 2732559d on `feat/intraday-edge-rebuild`, 2026-12-08. Expands section (e) of `docs/superpowers/plans/2026-12-07-modernization-remediation.md` Increment 7, cross-checked against `docs/superpowers/plans/2026-12-08-pending-replan.md` section (e). The modernization plan boxes at lines 246 to 249 are checked while its status header (line 5) says the browser and clean-clone items remain open. This note is the reconciled record: the automated recount work is done, the booted evidence below is not.

Inc7 automated work landed in the recount commits (b06d8ccb..28476f02), synced at e68f7e79. What remains is evidence that only a booted stack, a browser, or a runner can produce.

## Findings

1. **Browser golden paths are service-tested, never browser-tested.** The `intradayOrders`, `orderConfirm`, and `uncertainSubmission` suites cover propose, confirm, cancel, and uncertain-submission recovery at service level. No browser has walked the golden path (propose -> confirm -> observed order, uncertain recovery, cancel, subscription acknowledgement, history gaps, honest research unavailable states). The stale-feed indicator has zero coverage at any level. This is the highest defect risk in the remainder.
2. **Recorded-feed replay is in-process only.** Tape replay plus parity suites pass in-process (94 passed on 2026-12-08 per the modernization plan status header). No recorded-feed run has replayed against a booted paper session end to end.
3. **Crash recovery evidence is genuinely proven but split.** SIGKILL reservation recovery is proven by `test_crash_restart_recovery.py`. Epoch-under-kill behaviour (Increment 3) is split evidence across two suites rather than one booted kill-and-restart drill. Accept the split explicitly, or close it with a docker-kill drill on the booted paper stack (step 5).
4. **Clean-clone compose has never booted.** It needs operator secrets by name: `deploy/.env` carrying `TRADEX_API_KEY`, `BFF_TOKEN`, and `GATEWAY_API_KEY`, plus `deploy/secrets/tradex_api_key` at mode 0600. The vibe image has never been built by CI, so the first clean-clone boot is also the first vibe image build.
5. **Python 3.12 alignment is declared, not yet evidenced.** pyproject, CI, and containers are aligned on 3.12, but the evidence must come from a 3.12 CI run. Local 3.13 counts do not satisfy the parity check.
6. **Live and broker exercise is blocked on decision by design.** Inc7 requires explicit approval recorded before any live or broker exercise (modernization plan line 249). Nothing in this audit authorizes it.

## Ordered close checklist

1. **Operator secrets.** Create `deploy/.env` with `TRADEX_API_KEY`, `BFF_TOKEN`, and `GATEWAY_API_KEY` by name, and `deploy/secrets/tradex_api_key` at mode 0600. Operator only; never committed.
2. **CI docker vibe-profile config.** Verify the CI docker build step handles the vibe profile config, and fix it if the vibe image build is skipped or misconfigured.
3. **Clean-clone paper compose boot.** From a clean clone with step 1 secrets in place, boot the paper compose stack and record per-service health, including the vibe image build, against the paper profile only.
4. **Manual browser golden-path walk.** In a real browser: propose -> confirm -> observed order, uncertain-submission recovery, cancel, stale-feed indicator (zero coverage today, highest defect risk), subscription acknowledgement, history gaps, honest research unavailable states. Record defects found, not just passes.
5. **Docker-kill crash drill.** On the booted paper stack, kill the process mid-flight and restart: reservation recovery plus epoch behaviour under one kill. Record the explicit decision to accept the split evidence from two suites, or close the gap with this drill.
6. **Recorded-feed decision.** Decide in-process replay versus booted-stack replay, then run `e2e_smoke.py` against the booted stack and record the outcome.
7. **Python 3.12 CI evidence.** Produce the 3.12 evidence from a CI run (workflow dispatch or PR run). Do not substitute local 3.13 counts.
8. **Fresh battery and sign-off.** Run a fresh date-stamped battery for the touched suites, then coordinator sign-off before any Inc7 box is treated as closed. Reconcile the checked Inc7 boxes against the modernization plan status header at that point.

External inputs: operator (step 1 secrets, live/broker approval decision), coordinator (step 8 sign-off). No code change in this audit; steps 2 and 4 may produce follow-up fixes.

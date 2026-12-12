# Parallel execution map — all pending work (2026-12-12, INT takeover)

Sources: master plan §4 graph, ledger (`.superpowers/sdd/progress.md` lines 138–162
+ handover), briefs in `ws/`. Rule: implementation parallelizes only inside a
wave or on proven-disjoint files from a stated base; anything touching
`startup.py`, `engine.py` gates, or the pipeline is serialized by the graph.

> **Superseded 2026-12-12 — read `wave-5-6-plan.md` for what is pending.**
> Waves 0–6 are tagged, ending at `refactor-wave-6` = `9dca8867`, and `main`
> was pushed on 2026-12-12 (`origin/main` = `df7ff9a7`, 0 ahead). The node
> inventory and the batch lists below are kept as the dispatch plan they were
> on 2026-12-12, not as a list of open work: every "running", "gate", "lane"
> and "wave 6" row has since closed. The owner-decision list at the end is
> current except "push of local commits", which happened.

## Wave chain (critical path)

```mermaid
graph TD
  G3A[Wave 3a gate + tag] --> R7[INT R7 import-contract edits]
  G3A --> LC[Rebase+merge lane C: W3A-G1, G1b, W3C-T1, W4D-A/B/C, W4E-clean, W5B-T1]
  R7 --> W3A[3b: W3A G2/G3 build_pipeline]
  LC --> W3A
  W3A --> W3C[3c: W3C T2-T4 day wiring]
  W3A --> W3D[3c: W3D T1-T3,T5-T7 stream]
  W3BRES[W4B/W4C rebase onto 3a] --> W4A[4a: W4A T2-T8 last]
  W3A --> W4A
  W4A --> W4E[4b: W4E T1-T9 UI]
  W4E --> W4F[4c: deletions incl gateway shell + compat router]
  W4F --> W5[Wave 5: W5A rest, W5B ratchets, W5D docs]
  W3A --> W6[Wave 6: W3E/W3F/W3G, AI tier, W6A]
  W5 --> W6
```

## Node inventory (pending work)

| Node | Depends on | Parallel-safe now? | Base / venue |
|---|---|---|---|
| Wave-3a gate + tag | W3B merged (done) | — (running) | main |
| INT R7 contract edits (`application`→strategy/analytics; `replay`→application) | lint-imports green check | **Yes** — pyproject-only branch | wt from wave-2b |
| Lane C merges (9 branches) | 3a tag | Reviews done; merges serial after tag | rebase onto 3a tag |
| W3A G2/G3 (3b pipeline) | 3a tag + R7 + G1 merged | No | wt from 3a tag |
| W3C T2–T4 (day wiring) | T1 merged + W3A engine gate (T4) | Prep only | wt from 3a tag |
| W3D OPEN‑2 design (per-client seq) | INT ruling | **Yes — read-only design doc** | scratch |
| W3D T1/T2/T3/T5/T6/T7 | OPEN‑2 ruling (T1/T3), W3C day state (T6), W3A pipeline (T2 test) | No (design first) | wt from 3a tag |
| W3D T4/T8 | — | **Running** (branch `refactor/W3D-T48`) | wt from wave-2b |
| W4A T1-partial | — | **Running** (branch `refactor/W4A-T1`) | wt from wave-2b |
| W4A T2/T3 (schema/gen client) | T1 complete + INT dev-dep (D6) | After T1 lands | wt from T1 branch |
| W4A T4 (one error shape) | INT merge edit (not W4A code) | At 4a merge | main |
| W4A T5/T6 (research routes, delete lake economics) | W3A driver (3b) | No | wt from 3b tag |
| W4A T7 (desk/options routes) | W4B + W4C merged | No | last in 4a |
| W4A T8 (D1 ports) | W3B compat (done), W4B heatmap, market-overview owner ruling | Partial (news/expired/CSV routes after 3a) | wt from 3a tag |
| W4B remainder (T4 candidate assembly, T5 rest) | W2A/W2D landed (in main) | **Yes — rebase branch onto current main, resume** | wt-W4B |
| W4C | Fix round done | Merge-ready at 4a (rebase only) | wt-W4C |
| W4D T2 (17 tool ports) | W3A tool surfaces (3b) for live wiring; mapping now | **Prep/mapping yes; code after 3b** | scratch → wt from 3b |
| W4D T7 (recorded conversations) | Wave 6 (D8) | No | — |
| W4E T1–T9 | W4A T2/T3 contracts + W3D stream | No (prep inventory possible) | wt from 4a |
| W4F (4c deletions) | 4b UI done | No | wt from 4b tag |
| W5A remainder | W3A (T1 recording), W3B (T4 gauges — done), 4c (T3) | T4 after 3a merge | wt-W5A rebase |
| W5B ratchets | Per-wave handler clearing by owners | Baseline commit after 3a | main (INT) |
| W5D docs | Final structure (wave 5) | Inventory prep only | scratch |
| Wave 6 (W3E/F/G, AI tier, W6A) | W3A pipeline + W0 T5 baseline ruling | W6A sub-plan draft done; probes later | sub-plans |

## Parallel batches

- **Batch now (running):** gate (main) · W3D‑T48 · W4A‑T1 · W6A draft ✅
- **Batch next (launched with this map):** INT‑R7 branch prep · W3D OPEN‑2 design · W4B resume (rebase+ T4/T5 remainder) · W4D‑T2 mapping prep
- **Batch after 3a tag:** lane‑C rebases/merges (serial INT) · W3A G2/G3 · W3C T2–T3 prep
- **Batch after 3b:** W3C T4 wiring · W3D T1–T3/T5–T7 · W4B/W4C final merges into 4a
- **Batch 4a:** W4A T2/T3/T5/T6/T8 (parallel where files disjoint) → T7 last
- **Batch 4b/4c/5/6:** sequential by wave gate

## Owner decisions still open (none blocks the batches above)

Provider-key storage (plaintext‑0600 vs keychain) · circuit-prone predicate ·
T13 fee schedules · round-trip pairing merge (recommended W3A) · 2027 holiday
circular · push of local commits.

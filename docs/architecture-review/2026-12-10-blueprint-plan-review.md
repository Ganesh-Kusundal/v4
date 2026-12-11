# Review of the convergence blueprint and its related task records

**Date:** 2026-12-10. **Reviewer:** A0, read only. **Tree:** HEAD `6f889923`, `git status --porcelain` 82 entries at the time of writing. This review changed no repository file.

## 1. What was reviewed, and how

Five documents were read in full or in the parts that carry status and structure:

| Document | sha256 prefix | Lines | Modified |
|---|---|---|---|
| `docs/specs/0008-tradex-convergence-execution-blueprint.md` | `7e68853b` | 1578 | 2026-12-09 23:17:14 |
| `docs/architecture-review/2026-12-09-blueprint-task-ledger.md` | `8818bb0c` | 1646 | 2026-12-10 17:26:30 |
| `docs/superpowers/plans/2026-12-10-t08-slices.md` | `c7be3efb` | 706 | 2026-12-10 17:27:01 |
| `docs/superpowers/plans/2026-12-09-gateway-reliability-workstream.md` | `f1133901` | 273 | 2026-12-09 23:19:20 |
| `docs/architecture-review/2026-12-10-t08-review-decisions.md` | `e621ef2c` | 491 | 2026-12-10 17:26:50 |

Method: direct reads, `grep -n` over each file, and four small read only parsers written for this review. The parsers compared the 32 task cards against the dependency graph, the schedule table, the findings traceability table and the acceptance table, and they checked the ledger table's column alignment. Every number quoted below came from one of those runs in this session.

**Disposition, 2026-12-10.** Must-fix findings 1, 2 and 3 were corrected in the blueprint, the ledger and the gateway workstream, recorded in ledger section 44: the blueprint now carries a filled approval record, a dated status correction and a new section 16, the gateway index rows carry their review verdicts including T34's rejection, the ledger states which parts of T08 ran ahead of T06 and that the coverage gate policy belongs to T06, and the workstream's G0, T32, T33 and T34 cards now carry the ledger section 19 verdicts, with T35 to T40 marked as unreviewed. Findings 4 to 12 were corrected later on 2026-12-10, docs only, and recorded in ledger section 47: T41 to T44 are defined in a new blueprint section 17, the ledger purpose line and the catch-all row are corrected, the rowless tasks have a matrix in ledger section 46 (the review's nineteen plus T44), the eight out-of-vocabulary status cells and the three misused-column rows are rewritten, the blueprint's section 12 states the traceability convention with all six reverse citations reconciled, the F20 row names T31, the lease matrix is extended in section 18, the checklist says C01 to C12, and the status snapshot is scoped to the convergence lane. Ledger section 48 records the closure verification with measured counts. The IMPLEMENTED-state choice is recorded as an open engineer decision; T42, T43, the pytest half of T31, T44's owner and decision letters D1 and D-A to D-E remain owed. Every line anchor this review cites still lands on the same line, because the blueprint edits were line neutral, the new sections were appended, and the workstream edits replaced text inside existing lines.

## 2. Verdict

The blueprint's internal engineering is sound: the cards, the dependency graph, the schedule and the effort table agree with each other exactly, and the arithmetic recomputes. What is broken is the link between the plan of record and the execution record. The blueprint still says no task is authorized and no status has advanced, while the ledger records twelve implemented tasks, six verified reviews, one integrated task and one rejection. Three task IDs live only outside the blueprint, one ID means two different things, and the ledger's newest rows no longer use their own columns for what the header says. Fix the authorization record and the registry first; the rest is bookkeeping.

## 3. What holds

These were checked and are correct. They are stated so nobody redoes the work.

1. **Every card is complete.** All 32 cards in `0008-...md:803-1126` carry all 12 field labels (Owner, Findings, AC, Effort, Risk, Dependencies, Contracts, Parallel, Files, Problem/change, Tests/acceptance, Integration). The parser found 384 of 384 expected label instances.
2. **The three dependency statements agree.** Card `Dependencies` fields, the §10.2 graph (`:1180-1238`) and the §10.3 `Dependencies` column describe the same 56 edges, with no edge present in one and absent from another. The graph has no cycle.
3. **The schedule is tight and consistent.** Every one of the 32 rows starts exactly at the latest end of its dependencies, `Days` equals the window length in all 32 rows, and no owner has two overlapping windows.
4. **The effort table reconciles.** Per owner sums from §10.3 are A0 15, A1 12, A2 9, A3 7, A4 11, A5 23, A6 14, A7 8, A8 6, total 105, which is exactly the §10.5 table at `:1316-1326`.
5. **The critical path recomputes.** Longest path 61 working days, Gate 1 at day 53, Gate 2 at day 56, matching `:1331`.
6. **Every acceptance criterion a card names is defined.** §11 defines AC01 through AC14 at `:1349-1362`, and no card cites an undefined one.
7. **The gateway index matches its card source.** §9.2 at `:1133-1141` agrees with the gateway workstream on owners and files, and the renumbering from `T31` and `AC09`/`AC10` is recorded at `:1129`.

## 4. Findings

### Must fix

**1. The plan of record says nothing is authorized, while the ledger records a large implemented surface.**

- **What this is:** the blueprint's approval section still reads as if no work has started.
- **Evidence:** `0008-...md:1516-1521` has six unticked boxes, `:1523` is a blank approval record, and `:1525` says "No task is READY, no agent has been authorized to implement". `:771` says all tasks are PLANNED at document creation, and `:1281` says "no row is VERIFIED or INTEGRATED yet". The ledger contradicts all three: rows at lines 13 to 25, 28 to 31, 38 and 40 to 43 record twelve implemented tasks (T00 to T04, T07, T19, T20, T31, T32 to T34) plus the T07 fix round, six VERIFIED reviews (lines 20, 21, 22, 23, 38, 43) and one INTEGRATED task (line 28, G0). The blueprint file has not changed since 2026-12-09 23:17:14.
- **Why it matters:** these two files are the only authorization trail. The approval you gave in conversation is written down in neither. A reader who opens the blueprint concludes nothing has begun.
- **Fix:** fill the approval record at `:1523` with what was approved and when, and replace `:1525` with a pointer to the ledger. Leave a box unticked only if it is genuinely open, and say which.

**2. T08 is in progress with three slices landed while its card dependency T06 is undecided.**

- **What this is:** T08's card requires T06, and T06 has not been decided.
- **Evidence:** the card at `0008-...md:885` says `Dependencies: T06,T07`, and the schedule row at `:1256` says the same. Ledger line 39 puts T06 at AWAITING DECISION, with its calendar half blocked behind T05. Ledger line 42 puts T08 at IN_PROGRESS with slices 1, 2 and 3 reviewed or landed.
- **Why it matters:** T06 decides which minutes a session owns and how coverage is declared. T08 slice 2 already added a coverage gate to the lake route, and ledger line 42 lists the gate removal plus the `as_of_date` and `has_gap` flip as a separate open decision. The same coverage policy now has two owners and two decision paths.
- **Fix:** one line in the ledger saying which parts of T08 were re-scoped to run without T06, and a statement that the coverage gate decision belongs to T06.

**3. The blueprint's status snapshot hides an independent rejection.**

- **What this is:** `:1281` says no row is VERIFIED or INTEGRATED, and the gateway card source carries no review verdicts.
- **Evidence:** ledger line 30 records T34 as "IMPLEMENTED, A8 review returned REJECT" with AC11 not met, and line 38 records the dispositions G0 APPROVE, T32 APPROVE WITH FINDINGS, T33 APPROVE WITH FINDINGS, T34 REJECT. The gateway workstream does not carry them: `:186` says T34 is "PARTIAL, remainder reassigned to T36", and `:170` says T32 is "not yet reviewed by A8" although ledger line 38 records an A8 review of T32.
- **Why it matters:** the gateway workstream is the card source for T32 to T40. Read alone, it says T34 is a settled partial and T32 is unreviewed.
- **Fix:** in the gateway workstream, replace each card's `Status` line with a pointer to the ledger section, or add the verdict.

### Should fix

**4. Three task IDs exist only outside the blueprint, and two IDs each mean two things.**

- **Evidence:** a `grep` over the whole blueprint returns 0 hits for `T41`, 0 for `T42` and 0 for `T43`. T41's only card is `docs/superpowers/plans/2026-12-10-t08-slices.md:249`. T42 and T43 have no card anywhere, only ledger rows at lines 44 and 45. The ledger's own purpose line 5 still says it covers T00 to T31 and T32 to T40. `T43` is used twice in the ledger: line 795 says A0 "has not created a T43 row" for the nifty500 universe fallback, while line 45 defines T43 as retiring the synthetic lake suites.
- **`T38` also means two things.** Blueprint `:1139` and ledger line 35 make T38 the gateway readiness task owned by A9 on `routes/health.py` and `routes/metrics.py`. The T08 readiness memo `:462-467`, ledger lines 42, 43 and 795, and the slices plan `:277` route the `nifty500_technical.py` fallback to "T38 versus T08". The gateway T38 writes no scanner file, so that collision cannot be with the blueprint's T38.
- **Fix:** add T41, T42 and T43 to the blueprint registry as cards or as an appendix of ledger owned items, correct the ledger purpose line, give the universe fallback its own ID, and stop routing it to T38.

**5. The ledger's catch-all row contradicts the rows above it and hides nineteen tasks.**

- **Evidence:** ledger line 46 reads "T03 to T18, T20 to T30 | various | PLANNED | ... apart from T04, T11 and T13 which have their own rows above". T03 (line 18), T20 (line 19), T06 (line 39), T07 (line 25) and T08 (line 42) also have their own rows and sit inside that range, and the exception list names only three of the seven. Nineteen tasks have no row of their own: T05, T09, T10, T12, T14 to T18, T21 to T30. T05 is described at line 39 as blocked, yet its only status anywhere is PLANNED.
- **Fix:** replace the catch-all with nineteen one line rows, or a compact matrix of task, owner, status, blocker.

**6. The status column is free text, and the vocabulary has grown a word you did not ask for.**

- **Evidence:** ledger line 7 defines eight states. Eight of the 34 rows carry something else: lines 24, 25, 30, 39, 40, 41, 44 and 45, for example "IMPLEMENTED, then corrected by A0", "AWAITING DECISION" and "A0-VERIFIED AGAINST ITS CARD". Separately, `IMPLEMENTED` appears in both the blueprint state machine (`:773-786`) and the ledger, and it is not among the seven states you listed (PLANNED, READY, IN_PROGRESS, BLOCKED, REVIEW_REQUIRED, VERIFIED, INTEGRATED).
- **Fix:** split Status into a vocabulary word plus a note column, and decide whether `IMPLEMENTED` stays a state or becomes a note under IN_PROGRESS. That one is yours to choose.

**7. The newest ledger rows do not use their last three columns for what the header says.**

- **Evidence:** the header at line 11 is Task, Owner, Status, Files changed, Tests executed, Integration, Review, Blockers. Line 40 (T41) puts a sentence about the no synthetic data rule in Review and the approved scope in Blockers. Line 42 (T08) puts "the two memos below plus §26" in Integration, the decision list in Review, and two file paths in Blockers. Line 44 (T42) puts "§23" in Integration and the live state hazard in Review. All 34 rows do have exactly eight cells, so a parser will not break, but a reader scanning the Review or Blockers column reads the wrong thing.
- **Fix:** move the narrative into a note cell or a section, and leave Integration, Review and Blockers as short states.

**8. Findings traceability is one-way in 39 places, and the convention is not written down.**

- **Evidence:** comparing the 32 cards with the 20 rows of §12, expanding range fields such as T26's "F1 through F12", finds 33 citations where a card names a finding whose §12 row does not list that card, and 6 where a §12 row lists a card that does not name the finding. The six are F1 to T07, F2 to T12, F9 to T12, F9 to T24, F11 to T15 and F14 to T24. On the other side, T01 names nine findings that no row lists it for, T02 six, T21 seven, and T26's F9 is the one finding its row omits.
- **Why it matters:** some of this is deliberate, because a schema task enables findings it does not fix and a gate task accepts findings it does not own. Nothing in the document says so, so a reader cannot tell a deliberate omission from a slip.
- **Fix:** add one sentence to §12 stating the convention, then reconcile the 39.

**9. The F20 row still says a card is required, although T31 is that card.**

- **Evidence:** §12's F20 row says "New task card required before the next batch; candidates are a runtime root resolution card ... and a test configuration card". Card T31 at `:1113` is exactly that card and names F20. Ledger line 17 records T31 as implemented with the pytest configuration half open.
- **Fix:** point the F20 row at T31 and name the open half.

**10. The lease matrix does not cover the files the scanner and interface lanes actually write.**

- **Evidence:** the matrix at `0008-...md:739-763` has no row for `strategy/core/scanner.py`, none for `interfaces/.../contracts.py` or `spec_validator.py`, and none for the golden directory or `capture_lake_goldens.py`. T07's card at `:875` claims an "exclusive chart/scanner lease" in prose only. The ledger records writes to all of those: line 25 (`scanner.py`, `chart.py`, `contracts.py`), line 41 (the same plus `spec_validator.py`) and line 40 (the three parity files plus `capture_lake_goldens.py`, which the slices plan at `:267` says its own card marked read only).
- **Fix:** add the scanner, contracts and golden rows to the matrix with the owners the ledger already shows.

### Nice to have

**11. The approval checklist is stale in two details.** `:1516` says "C01 through C10" although §5 defines C11 at `:499` and C12 at `:511`. And `:1520` authorizes "T00/T01 foundation and the named first parallel batch", while §10.4's batch adjustment at `:1310` names T03, T20 and T31 as the batch that actually launched, and the ledger records work well beyond that. Say C01 through C12, and either name the batches that were authorized or point at the ledger.

**12. The blueprint says nothing in this cycle is committed, while the same file records commits.** `:1281` says "nothing in this cycle is integrated or committed". §9.2 at `:1129` and `:1134` records G0 as completed in commits `bfc2e9da` and `372adbaf` and T33 as landed in `d21619e0`, and ledger lines 28 to 30 record those plus `cc5659c0` for T34. Scope the `:1281` sentence to the convergence lane T00 to T31.

## 5. Three corrections to my own earlier notes

1. I had recorded that AC11 to AC14 were referenced but not defined in the blueprint. That was wrong. §11 defines all fourteen at `:1349-1362`.
2. My first parse of the dependency graph reported a missing `T27 --> T28` edge. That was my parse window ending one line early. The edge is at `:1237`, and a re-parse over the exact block bounds gives 56 edges matching the cards exactly.
3. My first traceability count was 46. That was inflated because the parser read range fields such as "F1 through F12" as two findings instead of twelve. With ranges expanded the total is 39, and finding 8 states the corrected figure.

## 6. Not checked

- No test was run, no service was started, and no production code was read for this review. It is a review of the documents, not of the code they describe.
- The ledger's own numbers (test counts, hashes, line anchors) were not re-verified against the repository here. Those belong to the ledger's own sections and to the verification already recorded in them.
- The gateway workstream was read only at its status lines, its lease section and its card headers, not card by card.
- The three T08 memos were checked only for their `T38` and `T43` references, not for internal consistency.
- The tree moved during the review: `git status --porcelain` went from 79 entries to 82. This review wrote nothing, so that is the other writer.

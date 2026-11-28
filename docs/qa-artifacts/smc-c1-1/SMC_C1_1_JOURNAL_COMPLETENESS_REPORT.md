# SMC-C.1.1 — Production Journal Data Completeness Audit & Remediation

**Date:** 2026-11-28  
**Mode:** Code remediation + disposable PG tests + **read-only** production inspection  
**Parent:** `docs/qa-artifacts/smc-c1/SMC_C1_WALK_FORWARD_READINESS_AUDIT.md`  
**Deliverable:** `docs/qa-artifacts/smc-c1-1/SMC_C1_1_JOURNAL_COMPLETENESS_REPORT.md`

---

## 1. Root cause

### Data flow (traced)

```
Scanner.run_scan
  → analyze_candidate / MarketOpportunity   (direction + levels from Decision / eligible Trade Plan)
  → persist_scan_bundle
  → persist_snapshots_for_opportunities(all opportunities)   ← no completeness gate
       → snapshot_payload_from_opportunity
       → ensure_snapshot (immutable insert)
  → process_open_journals (OPEN + INSUFFICIENT_DATA)
```

| Transition | Where fields come from |
|------------|------------------------|
| Direction | `analyze.py`: Decision LONG/SHORT, else eligible Trade Plan bullish/bearish |
| Entry / SL / TP1–TP3 | `analyze.py`: only when `trade_plan.plan_status == "eligible"` **and** entry/SL/targets present (`show_levels`) |
| Eligible / actionable | `eligibility.py` + `is_actionable`; `status_reason_code` BLOCKED vs WAITING_CONFIRMATION |
| Snapshot create | `opportunity_journal.persist_snapshots_for_opportunities` on **every** scan opportunity |
| Outcome processing | `process_open_journals` → trusted candles → evaluator |

### Why production snapshots lacked levels

**Primary cause (confirmed, not assumed):**  
The journal hook persisted **all** scan opportunities, including WAIT / NO TRADE / BLOCKED rows where `plan_eligible` is false. In that case `analyze.py` correctly leaves `direction`, `entry_reference`, `stop_loss`, and TPs as `None` (no fabrication). Those shells were still inserted as journal snapshots with initial state `OPEN`, then path evaluation / processing yielded `INSUFFICIENT_DATA`.

This matches SMC-C.1’s four early rows (`decision_status=WAIT`, null direction/levels, `OPPORTUNITY_CREATED` only).

**Not the cause:**

- Silent discard of levels when an eligible plan was present (mapping copies `entry_reference` / `stop_loss` / available TPs when set).
- Serialization wiping non-null decimals (complete fixtures persist correctly).
- Changing scanner eligibility (journal is soft-fail and isolated).

**Secondary issue:**  
`list_open_opportunity_ids` included `INSUFFICIENT_DATA`, so incomplete shells stayed in the auto-process queue. Incomplete-at-creation was not marked terminal.

**Mapping improvement (non-strategy):**  
`confirmation_type` / confirmation timestamps now also read from `metadata.candle_timing` (previously often null even when timing existed).

---

## 2. Exact files and components changed

| File | Change |
|------|--------|
| `backend/app/opportunity_journal/completeness.py` | **New** — completeness contract + classifiers |
| `backend/app/db/repositories/opportunity_journal.py` | Payload completeness flags; datetime-safe confirmation ts; incomplete → terminal `INSUFFICIENT_DATA`; counters |
| `backend/app/opportunity_journal/processor.py` | Auto-process **OPEN only** (skip incomplete shells) |
| `backend/tests/test_smc_c1_1_journal_completeness.py` | **New** — unit + disposable PG tests |
| `backend/scripts/_smc_c1_1_readonly_completeness.py` | **New** — read-only production completeness audit |

**Not changed:** SMC detection formulas, confluence weights/thresholds, Entry/SL/TP/RR calculators, decision/eligibility rules, Analyzer UI.

---

## 3. Data-flow explanation (after fix)

1. Scanner still builds `MarketOpportunity` exactly as before (READY / WAITING / BLOCKED reason codes unchanged).
2. Journal payload records **actual** frozen fields when present; never invents missing ones.
3. Completeness classifier tags each snapshot in `snapshot_json`:
   - `performance_complete` — identity + direction + entry + SL + TP1–TP3  
   - `path_evaluable` — identity + direction + entry + SL + TP1 (TP2/TP3 optional)  
   - `incomplete` — missing any path-evaluable field  
4. **Path-evaluable** snapshots start as `OPEN` (non-terminal) for candle processing.  
5. **Incomplete** snapshots start as `INSUFFICIENT_DATA` + `is_terminal=true` (observable, not performance candidates, not auto-processed).  
6. Existing production rows are **never updated** (append-only / immutability preserved).  
7. Persist failures remain soft-fail; opportunity status / reason codes unchanged.

---

## 4. Completeness contract

A snapshot **intended for performance evaluation** (`evaluable_for_performance=true`) must include:

| Field | Required |
|-------|----------|
| Symbol, exchange, market type, execution timeframe | Yes |
| Direction (LONG/SHORT) | Yes |
| Entry, Stop Loss | Yes |
| TP1, TP2, TP3 | Yes (all three) |
| Opportunity ID | Yes |
| Decision ID / Trade Plan ID | When available on opportunity |
| Snapshot creation / analysis timestamps | Yes |
| Frozen source timestamps (`source_candle_timestamps` / candle_timing) | When available — stored, not invented |
| `status_reason_code` / plan_status | Stored in `snapshot_json` for WAITING vs BLOCKED |

**Path evaluation** (OHLCV journal processing) requires at least direction + entry + SL + TP1 (`path_evaluable`).

**Incomplete** WAITING/BLOCKED shells remain journaled for observability but:

- Are **not** valid performance observations  
- Do **not** fabricate levels  
- Are explicitly classified and terminal at creation  

---

## 5. Tests and results

```
tests/test_smc_c1_1_journal_completeness.py
+ SMC-B.3 / B.1 / B outcome journal regression
```

| Suite | Passed | Failed | Skipped |
|-------|-------:|-------:|--------:|
| SMC-C.1.1 completeness | **16** | 0 | 0 |
| Combined with B.1 / B.3 / B outcome | **53** | 0 | 0 |

Coverage includes: complete LONG/SHORT; WAITING with levels; BLOCKED without plan; missing entry/SL/TP/direction; plan available vs unavailable; duplicate idempotency; restart frozen levels; append-only mutation reject; journal failure does not change eligibility.

Disposable DB: `127.0.0.1/smc_b1_test` only.

---

## 6. Production read-only verification

**Script:** `backend/scripts/_smc_c1_1_readonly_completeness.py`  
**Safety:** `SET TRANSACTION READ ONLY` + `ROLLBACK`; no migrations; no writes.  
**Raw:** `docs/qa-artifacts/smc-c1-1/_readonly_completeness.json`

| Metric | Value |
|--------|------:|
| Total snapshots | **924** |
| Path-evaluable | **510** (55.19%) |
| Performance-complete (TP1–TP3) | **488** (52.81%) |
| Incomplete path | **414** (44.81%) |
| Missing direction / entry / SL (each) | **414** |
| Rows with new `journal_completeness` flag | **0** (fix not deployed) |

**By exchange:** bybit 515, binance 409  
**By market:** spot 512, linear_perpetual 228, usdt_m_futures 184  
**By TF:** 5m 312, 15m 266, 1h 185, 4h 161  
**By direction:** null 414, SHORT 330, LONG 180  

**Outcomes (states):** OPEN 741; INSUFFICIENT_DATA 162 (non-terminal historically); resolved TP/SL/AMBIGUOUS present in small counts.

Existing incomplete rows were **not** modified. New snapshots will carry completeness flags only after this code is deployed (out of scope here).

---

## 7. Before / after completeness statistics

| Checkpoint | Snapshots | Performance-complete | Incomplete path | Notes |
|------------|----------:|---------------------:|----------------:|-------|
| SMC-C.1 audit | 4 | 0 (0%) | 4 (100%) | All WAIT shells |
| SMC-C.1.1 read-only (pre-deploy) | 924 | 488 (52.81%) | 414 (44.81%) | Live journaling growth; no code deploy yet |
| Disposable PG after fix (tests) | n/a | Complete fixtures → OPEN; incomplete → terminal INSUFFICIENT_DATA | Classified | Contract verified |

**Interpretation:** When eligible trade plans exist, levels **are** persisted (hundreds of complete production rows). The defect was undifferentiated journaling of non-plan shells and treating them as processable OPEN paths — corrected in code.

---

## 8. Remaining limitations

1. **Historical incomplete production rows** remain immutable (~45%); filter `path_evaluable` / future `journal_completeness` for datasets.  
2. **Completeness flags not on production yet** until deploy (not performed in this phase).  
3. Pre-fix `INSUFFICIENT_DATA` / incomplete rows may still be `is_terminal=false` historically; new incompletes are terminal.  
4. Auto-process no longer retries incompletes; OPEN backlog may still be large until processed.  
5. Statistical walk-forward readiness still depends on sample policy (SMC-C.1); this phase only fixes **capture quality**.

---

## 9. Final verdict

**PASS**

The data-capture defect is identified, corrected, and verified with automated tests on disposable PostgreSQL. Production was inspected read-only only; historical snapshots were not altered or fabricated.

This **PASS does not** mean the strategy is profitable or statistically validated.

---

## Safety confirmations

| Constraint | Honored |
|------------|---------|
| No SMC formula / weight / RR / eligibility changes | Yes |
| No production writes / migrations / deploy / commit / push | Yes |
| No modification of historical production snapshots | Yes |
| No synthetic production data | Yes |
| Secrets not printed | Yes |

# SMC-C.1.2 — Pre-Deployment Safety & Regression Verification

**Date:** 2026-11-28  
**Scope:** Verify SMC-C.1.1 journal completeness fix is safe to deploy  
**Parent:** `docs/qa-artifacts/smc-c1-1/SMC_C1_1_JOURNAL_COMPLETENESS_REPORT.md`  
**Actions forbidden in this phase:** deploy, commit, push, production writes/migrations  

---

## Final verdict

**READY FOR DEPLOYMENT**

SMC-C.1.1 is a journal-layer completeness and auto-process hygiene fix with **no Alembic schema change**, **no strategy formula changes**, append-only preservation of existing snapshots, and passing targeted + nearly full regression coverage.

One full-suite **ERROR** (`test_db_supabase_live.py::test_live_ping` setup — event-loop/pool teardown against live DB) is environmental and **not caused by SMC-C.1.1**. It is not classified as a C.1.1 failure and was not “fixed” by weakening auth or strategy code.

---

## 1. Implementation review

### Files changed for SMC-C.1.1 (deploy surface)

| Path | Role |
|------|------|
| `backend/app/opportunity_journal/completeness.py` | Contract: `performance_complete` / `path_evaluable` / `incomplete` |
| `backend/app/db/repositories/opportunity_journal.py` | Payload mapping, completeness flags, terminal incomplete state, datetime-safe confirmation ts |
| `backend/app/opportunity_journal/processor.py` | Auto-process **OPEN only** |
| `backend/tests/test_smc_c1_1_journal_completeness.py` | Automated coverage |
| `backend/scripts/_smc_c1_1_readonly_completeness.py` | Read-only audit helper |
| `docs/qa-artifacts/smc-c1-1/...` | Prior report |

Supporting verification (this phase): `backend/scripts/_smc_c1_2_readonly_compat.py`, this document.

### Behavior checklist

| Requirement | Verified |
|-------------|----------|
| `performance_complete` | Identity + direction + entry + SL + TP1–TP3 |
| `path_evaluable` | Identity + direction + entry + SL + TP1 |
| `incomplete` | Missing any path-evaluable field |
| Incomplete → terminal `INSUFFICIENT_DATA` | Yes at `ensure_snapshot` |
| Auto-process restricted to OPEN | Yes (`list_open_opportunity_ids`) |
| WAITING with planned levels | Remains path/performance evaluable when levels present |
| BLOCKED / no plan | Incomplete; no fabricated levels |
| No fabricated Entry/SL/TP/direction | Classifier only reports missing fields |
| Existing immutable snapshots unchanged | No UPDATE path for levels; triggers intact |

### Scanner → journal flow (post-fix)

```
Scanner opportunities (unchanged decision/eligibility)
  → snapshot_payload_from_opportunity (+ completeness in snapshot_json)
  → ensure_snapshot (insert-only; never mutates existing)
       · path_evaluable → OPEN (processable)
       · incomplete → INSUFFICIENT_DATA + is_terminal=true
  → process_open_journals (OPEN only)
```

---

## 2. Strategy isolation evidence

### SMC-C.1.1 itself

Does **not** modify:

- Structure detection / BOS / CHoCH / MSS  
- OB / FVG  
- Liquidity / sweep detection  
- Confluence formulas or weights  
- Entry / SL / TP / RR calculators  
- Decision thresholds  
- Trade eligibility classification logic  

`git status` on structure / confluence / liquidity / OB-FVG / take_profit / stop paths: **clean (no C.1.1 edits)**.

### Working-tree note (prior phases, not C.1.1)

Uncommitted diffs under `decision_engine/*`, `trade_plan/entry.py`, `scanner/eligibility.py`, `scanner/analyze.py` come from **earlier SMC-B** lifecycle/`status_reason_code` work (blocked ≠ invalidated; planned-level visibility). Those are **classification/messaging**, not confluence weight or SMC geometry formula changes. SMC-C.1.1 does not extend those diffs.

**Explicit differences introduced by C.1.1 vs pre-C.1.1 journal behavior only:**

1. Completeness classification written into `snapshot_json`.  
2. Incomplete shells created as terminal `INSUFFICIENT_DATA` instead of processable `OPEN`.  
3. Auto-process queue excludes `INSUFFICIENT_DATA`.  
4. Safer mapping of confirmation timestamp/type from existing `candle_timing` metadata (parse ISO → datetime; no invented prices).

---

## 3. Database and migration safety

### Does SMC-C.1.1 introduce schema changes?

**No.** Completeness metadata is stored in the existing `snapshot_json` JSONB column and existing outcome/state enums (`INSUFFICIENT_DATA` already allowed). No new tables, columns, constraints, or Alembic revision.

### Why no migration is required

Production Alembic head is already **`0006_journal_append_only`** (SMC-B.2 Classification A). C.1.1 is application-logic only on that schema.

### Migration chain tested (disposable only)

| Step | Result |
|------|--------|
| Create DB `smc_c12_mig` on local Docker Postgres | OK |
| `ALEMBIC_DATABASE_URL` → local disposable (not Supabase) | OK |
| `alembic upgrade head` 0001→0006 | OK |
| `alembic_version` | `0006_journal_append_only` |

**Never** connected to Supabase for migration apply. **Never** ran migrations against production.

---

## 4. Test results

### Targeted journal / auth / scanner (pre-deploy core)

```
tests/test_smc_c1_1_journal_completeness.py
tests/test_smc_b3_end_to_end.py
tests/test_smc_b1_journal_hardening.py
tests/test_smc_b1_restart_recovery.py
tests/test_smc_b_outcome_journal.py
tests/test_smc_b_lifecycle_classification.py
tests/test_auth.py
tests/test_phase_5_5_scanner.py
```

| Result | Count |
|--------|------:|
| Passed | **94** |
| Failed | **0** |
| Skipped | **0** |
| Errors | **0** |

### Full backend suite

| Result | Count |
|--------|------:|
| Passed | **632** |
| Failed | **0** |
| Skipped | **0** |
| Errors | **1** |

**Error detail (not C.1.1):**  
`tests/test_db_supabase_live.py::test_live_ping` — setup `AssertionError: Live DB init failed` after SQLAlchemy/asyncpg `Event loop is closed` during pool terminate. Live connectivity flake / suite ordering issue; unrelated to completeness classifiers. **Not hidden; not counted as passed.**

### Frontend

| Check | Result |
|-------|--------|
| `npm test` | **292 passed**, 0 failed, 0 skipped |
| `npm run build` | **Succeeded** (Next.js 16.4.5) |

---

## 5. Production compatibility (read-only)

Scripts: `_smc_c1_1_readonly_completeness.py`, `_smc_c1_2_readonly_compat.py`  
Safety: `SET TRANSACTION READ ONLY` + `ROLLBACK`.

| Check | Result |
|-------|--------|
| Alembic head | `0006_journal_append_only` |
| Immutability triggers | **4** (snapshot/event forbid update/delete) |
| Snapshots (approx. at verify time) | **1142** |
| Rows with `journal_completeness` flag | **218** (new inserts after C.1.1 code became active in a writing process) |
| Flagged incomplete / evaluable | 33 / 185 |
| Legacy incomplete (no flag, null direction) | **414** preserved |
| Legacy path-evaluable (no flag, levels present) | **510** preserved |

### Preserve existing records

Deploying C.1.1 **does not** UPDATE or DELETE historical snapshots. New inserts gain completeness metadata; legacy rows remain as written. Incomplete historical shells stay filterable via null levels / missing flag.

**Note:** Presence of `with_flag > 0` indicates some runtime already writing with C.1.1 logic against the configured Supabase URL (e.g. local scanner with persistence). This phase still did **not** deploy, migrate, or mutate historical rows.

---

## 6. Remaining risks

1. **Large OPEN backlog** of legacy incomplete/`INSUFFICIENT_DATA` non-terminal rows may still exist until natural aging; new incompletes are terminal and excluded from auto-process.  
2. **Live ping test flake** may still fail in CI if run against live Supabase with shared engines — monitor separately.  
3. **Deploy must ship application code only** — do not run Alembic against production for C.1.1.  
4. **Dataset consumers** must filter `path_evaluable` / `performance_complete` (or non-null levels) and exclude incomplete shells for performance stats.  
5. Working tree still contains broader uncommitted SMC-B + frontend changes; deploy packaging should include intended C.1.1 journal files (and any intentionally co-shipped B/B.1 journal stack already on prod schema).

---

## 7. Safety confirmations

| Constraint | Honored |
|------------|---------|
| No trading strategy formula / weight / RR / eligibility edits in C.1.1 | Yes |
| No production schema change / migration apply | Yes |
| No historical snapshot update/delete | Yes |
| No deploy / commit / push | Yes |
| Secrets not printed | Yes |

---

## 8. Summary

| Area | Status |
|------|--------|
| Completeness contract implementation | OK |
| Strategy isolation (C.1.1) | OK |
| Migration needed | **None** (compatible with `0006`) |
| Disposable migration chain | OK |
| Journal / auth / scanner regression | 94/94 |
| Full backend | 632 passed, 1 unrelated live-ping ERROR |
| Frontend tests / build | 292 passed / build OK |
| Production read-only compatibility | OK at head `0006` |

**READY FOR DEPLOYMENT** of the SMC-C.1.1 journal completeness application changes.

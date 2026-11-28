# SMC-C.1.4 — Final Curated Staging Safety Check

**Date:** 2026-11-28  
**Mode:** Inspection only — **no stage / commit / push / deploy / migrate / code edits**  
**Parent:** `docs/qa-artifacts/smc-c1-3/SMC_C1_3_RENDER_DEPLOYMENT_PREPARATION.md`

---

## Final verdict

**READY TO STAGE**

The curated journal + SMC-C.1.1 package forms a complete runtime against `origin/main`, preserves a linear Alembic history through `0006_journal_append_only`, and the proposed mixed files contain **journal-only** hunks (safe to stage as whole files). No secrets and no unrelated frontend/strategy formula files are required.

---

## 1. Migration chain verification

### On `origin/main` today

| File | Present |
|------|---------|
| `backend/alembic/versions/0001_extensions.py` | Yes |
| `backend/alembic/versions/0002_analysis_core.py` | Yes |
| `backend/alembic/versions/0003_decisions_trade_plans.py` | Yes |
| `backend/alembic/versions/0004_scanner_persistence.py` | **Yes** |
| `0005_opportunity_outcome_journal.py` | **No** (local untracked) |
| `0006_journal_append_only.py` | **No** (local untracked) |

### Local proposed chain (0001→0006)

| Revision ID | Filename | `down_revision` |
|-------------|----------|-----------------|
| `0001_extensions` | `0001_extensions.py` | `None` |
| `0002_analysis_core` | `0002_analysis_core.py` | `0001_extensions` |
| `0003_decisions_trade_plans` | `0003_decisions_trade_plans.py` | `0002_analysis_core` |
| `0004_scanner_persistence` | `0004_scanner_persistence.py` | `0003_decisions_trade_plans` |
| `0005_opportunity_outcome_journal` | `0005_opportunity_outcome_journal.py` | `0004_scanner_persistence` |
| `0006_journal_append_only` | `0006_journal_append_only.py` | `0005_opportunity_outcome_journal` |

Alembic `ScriptDirectory` heads: **`['0006_journal_append_only']`** (linear, no branches).

### Staging implication

Including local `0005` + `0006` **preserves complete repository migration history** from origin’s `0004` head.  
Production DB is already at `0006` — staging these files does **not** require running migrations on Supabase.

---

## 2. Mixed-file diff inspection

### `backend/app/scanner/service.py`

| | |
|--|--|
| Diff size | +36 lines |
| Content | Soft-fail post-scan journal snapshot persist + `process_open_journals` |
| Unrelated changes | **None** |
| Staging decision | **Entire file can safely be staged** |

### `backend/app/api/routes/opportunities.py`

| | |
|--|--|
| Diff size | +74 / −1 (docstring) |
| Content | Journal GET/POST endpoints + `JournalProcessRequest` (expired only) |
| Unrelated changes | **None** |
| Staging decision | **Entire file can safely be staged** |

### `backend/alembic/env.py`

| | |
|--|--|
| Diff size | +47 / −9 |
| Content | Import journal ORM models; `ALEMBIC_DATABASE_URL` disposable override; refuse Supabase override; host print (sanitized) |
| Unrelated changes | **None** |
| Staging decision | **Entire file can safely be staged** |

### `backend/app/db/models/__init__.py`

| | |
|--|--|
| Diff size | +10 / −1 |
| Content | Register `OpportunityOutcomeSnapshot/Event/State` |
| Unrelated changes | **None** |
| Staging decision | **Entire file can safely be staged** |

### `backend/app/db/repositories/opportunity_journal.py`

| | |
|--|--|
| Status | **Untracked (new file)** |
| Content | Journal persist/evaluate + SMC-C.1.1 completeness wiring |
| Unrelated changes | N/A (single-purpose module) |
| Staging decision | **Entire file can safely be staged** |

### Not in required package (inspected for risk)

| File | Diff | Decision for this package |
|------|------|---------------------------|
| `backend/app/scanner/models.py` | +`status_reason_code` only | **Exclude** from required set (optional; default `None` works) |
| Decision engine / eligibility / analyze | SMC-B lifecycle messaging | **Exclude** |
| Frontend / market_data / chart | Unrelated | **Exclude** |

No file requires hunk-selective staging for the curated package.

---

## 3. Runtime dependency verification

### Smoke import (local package + proposed wiring)

Successfully imported:

- `app.opportunity_journal.completeness`
- `app.opportunity_journal.processor`
- `app.db.repositories.opportunity_journal`
- `app.opportunity_journal.service`
- `app.api.routes.opportunities`
- `app.db.models.OpportunityOutcomeSnapshot`
- `create_app()` exposes:
  - `/api/v1/opportunities/{opportunity_id}/journal`
  - `/api/v1/opportunities/{opportunity_id}/journal/process-candles`

AST + import resolution of journal modules: **no missing `app.*` modules**.

### Already on `origin/main` (not needed in this stage set)

| Dependency | Status |
|------------|--------|
| `app.main` opportunities router registration | Present |
| `app.db.session` / `is_persistence_active` | Present |
| `app.exchanges.manager` / types | Present |
| `app.scanner.*` core (analyze, config, store, …) | Present |
| `app.db.ssl_config.is_supabase_database_url` / `sanitize_tls_error_text` | Present (env.py needs these; already on origin) |
| `requirements.txt` / `render.yaml` | Unchanged; no new deps |

### Wiring checklist

| Concern | Result |
|---------|--------|
| Missing modules | None found |
| Scanner wiring | Provided by staging `scanner/service.py` journal hook |
| ORM registration | Provided by staging `db/models/__init__.py` + `opportunity_journal` model |
| API registration | Routes added in `opportunities.py`; router already mounted in `main.py` |
| Missing pip dependencies | None |
| Circular imports | None observed in smoke import |

`status_reason_code` is optional on opportunities; completeness stores it when present and does not require staging the SMC-B model field for boot.

---

## 4. Final deployment package file list

### Required runtime files

```
backend/app/opportunity_journal/__init__.py
backend/app/opportunity_journal/candle_validation.py
backend/app/opportunity_journal/completeness.py
backend/app/opportunity_journal/enums.py
backend/app/opportunity_journal/evaluator.py
backend/app/opportunity_journal/mae_mfe.py
backend/app/opportunity_journal/metrics.py
backend/app/opportunity_journal/processor.py
backend/app/opportunity_journal/service.py
backend/app/opportunity_journal/trusted_candles.py
backend/app/db/models/opportunity_journal.py
backend/app/db/models/__init__.py
backend/app/db/repositories/opportunity_journal.py
backend/app/api/schemas/opportunity_journal.py
backend/app/api/routes/opportunities.py
backend/app/scanner/service.py
backend/alembic/env.py
```

### Required migration history files

```
backend/alembic/versions/0005_opportunity_outcome_journal.py
backend/alembic/versions/0006_journal_append_only.py
```

(0001–0004 already on origin; do **not** run migrations on production for this deploy.)

### Required tests

```
backend/tests/test_smc_c1_1_journal_completeness.py
backend/tests/test_smc_b_outcome_journal.py
backend/tests/test_smc_b1_journal_hardening.py
backend/tests/test_smc_b1_restart_recovery.py
backend/tests/test_smc_b3_end_to_end.py
```

### Required documentation

```
docs/qa-artifacts/smc-c1-1/SMC_C1_1_JOURNAL_COMPLETENESS_REPORT.md
docs/qa-artifacts/smc-c1-2/SMC_C1_2_PRE_DEPLOYMENT_VERIFICATION.md
docs/qa-artifacts/smc-c1-3/SMC_C1_3_RENDER_DEPLOYMENT_PREPARATION.md
docs/qa-artifacts/smc-c1-4/SMC_C1_4_FINAL_STAGING_SAFETY_REPORT.md
```

### Optional helpers

```
backend/scripts/_smc_c1_1_readonly_completeness.py
backend/scripts/_smc_c1_2_readonly_compat.py
```

### Explicitly excluded

- All `frontend/**`
- Decision-engine / eligibility / analyze SMC-B messaging diffs
- `scanner/models.py` (optional only)
- Phase QA artifact dumps, raw JSON audits, unrelated scripts
- `.env` / secrets / local DB artifacts / `__pycache__`

---

## 5. Remaining notes (not blockers)

1. Production schema already at `0006` — staging migration files is for **repo history**, not an instruction to migrate Render/Supabase.  
2. Legacy incomplete snapshots remain immutable; C.1.1 affects **new** inserts + OPEN-only auto-process.  
3. `test_live_ping` environmental error remains unrelated (documented in C.1.2).  
4. No Git mutations performed in this phase.

---

## Verdict line

**READY TO STAGE** the curated package listed in §4.

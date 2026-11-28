# SMC-C.1.3 — Render Deployment Preparation (No Push)

**Date:** 2026-11-28  
**Mode:** Preparation only — **no stage / commit / push / deploy / migrate**  
**Parents:** SMC-C.1.1 PASS, SMC-C.1.2 READY FOR DEPLOYMENT  

---

## Final verdict

**READY TO COMMIT** — curated **backend journal runtime + SMC-C.1.1** package only  
(see §Exact files to include).

**NOT READY** to commit the entire dirty working tree (frontend, unrelated phases, secrets, audit noise).

**NOT READY** to commit a C.1.1-only slice (`completeness.py` alone): `origin/main` has **no** `opportunity_journal` package or scanner journal hook, so that slice is not deployable on Render.

---

## 1. Current branch and Git status

| Item | Value |
|------|--------|
| Branch | `main` (did not switch) |
| Tracking | `main...origin/main` |
| Ahead / behind | **0 / 0** (in sync with `origin/main` at tip) |
| Latest commit | `1403875feb5dc0bee4dda8a2af547ee1934bf740` — `fix(auth): support Supabase ES256 signing keys` (2026-11-21) |
| Working tree | **Dirty** — many modified + untracked files beyond C.1.1 |

### Critical remote fact

`origin/main` contains `backend/app/scanner/service.py` and opportunities routes **without** journal persistence / journal API.  
Local untracked `backend/app/opportunity_journal/` and related wiring are **not** on origin.

Production Supabase is already at Alembic **`0006_journal_append_only`** (schema present). Application code for the journal stack must be committed before a Render deploy from git can use SMC-C.1.1.

---

## 2. Exact files to include (curated deploy package)

### 2.1 SMC-C.1.1 delta (completeness fix)

| Path | Why |
|------|-----|
| `backend/app/opportunity_journal/completeness.py` | Completeness contract |
| `backend/app/db/repositories/opportunity_journal.py` | Snapshot mapping + terminal incomplete + flags |
| `backend/app/opportunity_journal/processor.py` | OPEN-only auto-process |
| `backend/tests/test_smc_c1_1_journal_completeness.py` | Regression tests |
| `docs/qa-artifacts/smc-c1-1/SMC_C1_1_JOURNAL_COMPLETENESS_REPORT.md` | Audit trail |
| `docs/qa-artifacts/smc-c1-2/SMC_C1_2_PRE_DEPLOYMENT_VERIFICATION.md` | Pre-deploy verification |
| `docs/qa-artifacts/smc-c1-3/SMC_C1_3_RENDER_DEPLOYMENT_PREPARATION.md` | This checklist |

Optional helpers (safe, no runtime dependency):

- `backend/scripts/_smc_c1_1_readonly_completeness.py`
- `backend/scripts/_smc_c1_2_readonly_compat.py`

### 2.2 Required journal runtime dependencies (must ship with C.1.1)

Without these, Render cannot import or invoke completeness:

| Path | Why |
|------|-----|
| `backend/app/opportunity_journal/__init__.py` | Package |
| `backend/app/opportunity_journal/enums.py` | Outcomes |
| `backend/app/opportunity_journal/evaluator.py` | Path evaluation |
| `backend/app/opportunity_journal/mae_mfe.py` | MAE/MFE |
| `backend/app/opportunity_journal/metrics.py` | Observability |
| `backend/app/opportunity_journal/candle_validation.py` | Candle sanitize |
| `backend/app/opportunity_journal/trusted_candles.py` | Server-side OHLCV |
| `backend/app/opportunity_journal/service.py` | API/service facade |
| `backend/app/db/models/opportunity_journal.py` | ORM |
| `backend/app/db/models/__init__.py` | Model registration |
| `backend/app/api/schemas/opportunity_journal.py` | API schemas |
| `backend/app/api/routes/opportunities.py` | Journal GET/POST routes |
| `backend/app/scanner/service.py` | Post-scan snapshot + auto-process hook |
| `backend/alembic/versions/0005_opportunity_outcome_journal.py` | Repo consistency (do **not** run on prod) |
| `backend/alembic/versions/0006_journal_append_only.py` | Repo consistency (do **not** run on prod) |
| `backend/alembic/env.py` | `ALEMBIC_DATABASE_URL` safety override |

### 2.3 Strongly recommended companion tests (journal stack)

| Path |
|------|
| `backend/tests/test_smc_b_outcome_journal.py` |
| `backend/tests/test_smc_b1_journal_hardening.py` |
| `backend/tests/test_smc_b1_restart_recovery.py` |
| `backend/tests/test_smc_b3_end_to_end.py` |

### 2.4 Optional (only if co-shipping SMC-B lifecycle classification)

Not required for completeness classification itself, but currently modified locally and used by scanner reason codes / WAITING vs BLOCKED messaging:

- `backend/app/scanner/models.py` (`status_reason_code`)
- `backend/app/scanner/eligibility.py`
- `backend/app/scanner/analyze.py`
- `backend/app/analysis/decision_engine/*` (blocked lifecycle)
- Related SMC-B docs under `docs/qa-artifacts/smc-b*`

**Recommendation for this Render deploy:** prefer the **minimal journal runtime + C.1.1** set (§2.1–2.3). Defer SMC-B decision-engine/frontend diffs to a separate commit unless you explicitly want them in the same release.

---

## 3. Exact files to exclude

| Exclude | Reason |
|---------|--------|
| All `frontend/**` changes | Unrelated to journal completeness; Analyzer UI protected |
| `docs/qa-artifacts/phase-*`, `ui-ux-dashboard`, `system-integrity-audit`, etc. | Unrelated phase noise |
| `docs/qa-artifacts/smc-c1/_*.json`, `smc-c1-1/_*.json` raw dumps | Local audit artifacts / optional |
| `backend/scripts/_audit_phase_551_*.py`, `_smc_c1_candle_*`, `_smc_c1_readonly_*`, `_smc_c1_remote_*`, `_smc_b2_*`, `_smc_b3_*` (except optional C.1.1/C.1.2 helpers above) | Local inspection tools |
| `backend/tests/test_phase_candle_*`, `test_binance_futures_*`, candle_events/timing analysis modules | Unrelated |
| `.env`, `backend/.env`, credentials, CA private material | Secrets |
| Local Docker DB data, `__pycache__`, `.pytest_cache`, logs | Local-only |
| Unrelated modified market_data / websocket / chart overlay work | Not C.1.1 |

---

## 4. Test confirmation (SMC-C.1.2; no C.1.1 code edits after)

| Suite | Result |
|-------|--------|
| Targeted journal/auth/scanner | **94 passed** / 0 failed / 0 skipped |
| Full backend | **632 passed** / 0 failed / 0 skipped / **1 error** |
| Frontend tests | **292 passed** / 0 failed / 0 skipped |
| Frontend `npm run build` | **Passed** |

### `test_live_ping` (unrelated)

- File: `backend/tests/test_db_supabase_live.py`
- Failure mode: fixture `live_db` → `init_db` asserted false after asyncpg/SQLAlchemy **“Event loop is closed”** during pool terminate in a full-suite run.
- Requires live persistence credentials; not part of journal completeness logic.
- **Conclusion:** Environmental / suite-ordering flake against live DB — **unrelated to SMC-C.1.1**. Do not suppress or xfail for this deploy.

No SMC-C.1.1 implementation files were changed after those test runs (only this preparation doc).

---

## 5. Database migration assessment

| Question | Answer |
|----------|--------|
| New migration in C.1.1? | **No** |
| Production Alembic head | `0006_journal_append_only` |
| Schema change required for deploy? | **No** |
| Production write/migrate for this release? | **No — do not run Alembic against Supabase** |
| Why include 0005/0006 in git? | Repo/history consistency; Render app code expects journal tables that already exist |

Completeness flags live in existing `snapshot_json` JSONB.

---

## 6. Render deployment configuration assessment

From `render.yaml`:

| Setting | Value | C.1.1 impact |
|---------|-------|--------------|
| Service | `ai-chart-analyzer-api` | Unchanged |
| `rootDir` | `backend` | Unchanged |
| Runtime | `python` | Compatible |
| `buildCommand` | `pip install -r requirements.txt` | No new deps for C.1.1 |
| `startCommand` | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` | Correct; unchanged |
| `healthCheckPath` | `/api/v1/health` | Unchanged |
| Env | `PERSISTENCE_ENABLED=true`, auth, CORS, `DATABASE_URL` / Supabase keys via dashboard | **No new env vars required** |
| Secrets | Dashboard `sync: false` keys | Do not commit |

Supabase connection configuration remains untouched in this preparation. No `.env` should be staged.

---

## 7. Remaining risks

1. **`origin/main` lacks journal code** — deploy must include §2.2, not only `completeness.py`.  
2. **Dirty working tree temptation** — staging everything would ship unrelated frontend/strategy-adjacent diffs.  
3. **Do not migrate production** — already at 0006; accidental migrate is unsafe.  
4. **Legacy incomplete snapshots** remain; C.1.1 only improves **new** inserts + auto-process hygiene.  
5. **`test_live_ping` flake** may still appear in CI if live credentials + shared engines collide.  
6. Local processes may already write completeness-flagged rows to Supabase; Render will align once this package is deployed from git.

---

## 8. Exact recommended Git commands

**Do not run until you explicitly ask to commit.** Preparation only.

```bash
# 1) Confirm branch
git branch --show-current
# expect: main

# 2) Stage curated package only (adjust path quoting for your shell)
git add \
  backend/app/opportunity_journal/ \
  backend/app/db/repositories/opportunity_journal.py \
  backend/app/db/models/opportunity_journal.py \
  backend/app/db/models/__init__.py \
  backend/app/api/schemas/opportunity_journal.py \
  backend/app/api/routes/opportunities.py \
  backend/app/scanner/service.py \
  backend/alembic/env.py \
  backend/alembic/versions/0005_opportunity_outcome_journal.py \
  backend/alembic/versions/0006_journal_append_only.py \
  backend/tests/test_smc_c1_1_journal_completeness.py \
  backend/tests/test_smc_b_outcome_journal.py \
  backend/tests/test_smc_b1_journal_hardening.py \
  backend/tests/test_smc_b1_restart_recovery.py \
  backend/tests/test_smc_b3_end_to_end.py \
  docs/qa-artifacts/smc-c1-1/SMC_C1_1_JOURNAL_COMPLETENESS_REPORT.md \
  docs/qa-artifacts/smc-c1-2/SMC_C1_2_PRE_DEPLOYMENT_VERIFICATION.md \
  docs/qa-artifacts/smc-c1-3/SMC_C1_3_RENDER_DEPLOYMENT_PREPARATION.md

# Optional audit helpers:
# git add backend/scripts/_smc_c1_1_readonly_completeness.py backend/scripts/_smc_c1_2_readonly_compat.py

# 3) Review staged set before commit
git status
git diff --cached --stat

# 4) Commit (ONLY when explicitly requested later)
# git commit -m "$(cat <<'EOF'
# fix(journal): classify incomplete snapshots and gate auto-process (SMC-C.1.1)
#
# Persist completeness metadata for new journal rows, mark incomplete shells
# terminal, and process OPEN journals only. No schema migration; prod remains on 0006.
# EOF
# )"

# 5) Push / Render deploy — NOT in this phase
# git push origin main
```

**After push (future operator steps — not now):**

1. Confirm Render auto-deploy or manual deploy of `ai-chart-analyzer-api`.  
2. Confirm health check `/api/v1/health`.  
3. Confirm **no** Alembic job against Supabase.  
4. Read-only check that new snapshots carry `snapshot_json.journal_completeness`.

---

## 9. Safety checklist

| Rule | Status |
|------|--------|
| No staging performed in this phase | Yes |
| No commit / push / deploy | Yes |
| No migrations / Supabase writes | Yes |
| No trading logic changes for this prep | Yes |
| Secrets not recommended for staging | Yes (`.env` excluded) |

---

## Verdict line

**READY TO COMMIT** the curated backend journal + SMC-C.1.1 package listed above.  
Stop here until an explicit commit request.

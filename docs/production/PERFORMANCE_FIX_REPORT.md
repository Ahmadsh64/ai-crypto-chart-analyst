# Production Performance — Fix Report

**Date:** 2026-11-28  
**Companion:** `PERFORMANCE_ROOT_CAUSE_REPORT.md`, `PRODUCTION_DEPLOYMENT_CHECKLIST.md`  
**Deploy status:** Code ready in workspace — **not pushed / not deployed** (per instructions)

---

## Summary of fixes

| Area | Change |
|------|--------|
| Health | Parallel exchange pings with 2s caps, 4s budget, 3s response cache; separate Binance/Bybit/scanner/freshness/DB components |
| Startup | DB `init_db` moved to background task; scanner startup delay before first scan |
| Scan API | `POST /scan` returns immediately via `request_scan()` background task |
| Scanner lock | Journal/DB post-processing moved **outside** scan lock |
| Incremental results | Opportunities `merge_opportunities` during scan; final `replace` at end |
| CORS | Explicit ACAO on unhandled 500 responses for allowed origins; preflight covered by middleware |
| Frontend | 15s REST timeouts; debounced search; preserve last list on failure; data age; faster poll while scanning |
| Docs / Render | CORS origin comment on `render.yaml` |

Trading analysis thresholds and engines were **not** changed.

---

## Files changed

### Backend
- `backend/app/main.py` — non-blocking DB init; CORS headers on 500; persistence logging
- `backend/app/api/routes/health.py` — fast multi-component health
- `backend/app/api/routes/opportunities.py` — non-blocking scan; data age on list
- `backend/app/api/schemas/opportunities.py` — `data_age_seconds`, `scanner_state`
- `backend/app/exchanges/manager.py` — `ping_all_fast`
- `backend/app/scanner/config.py` — `startup_delay_seconds` (default 15)
- `backend/app/scanner/service.py` — delay, `request_scan`, incremental merge, post-lock persist
- `backend/app/scanner/store.py` — `merge_opportunities`
- `render.yaml` — CORS ops comment
- `backend/tests/test_health.py` — component assertions
- `backend/tests/test_auth.py` — scan stub → `request_scan`
- `backend/tests/test_production_performance.py` — **new** reliability suite

### Frontend
- `frontend/services/api.ts` — timeouts, `ApiTimeoutError`
- `frontend/types/api.ts` — list response age fields
- `frontend/components/opportunities/market-opportunities-dashboard.tsx` — debounce, preserve, age, scan polling
- `frontend/lib/api-resilience.test.ts` — **new**

### Docs
- `docs/production/PERFORMANCE_ROOT_CAUSE_REPORT.md`
- `docs/production/PERFORMANCE_FIX_REPORT.md`
- `docs/production/PRODUCTION_DEPLOYMENT_CHECKLIST.md`

---

## Behavior after fix

### Health (`GET /api/v1/health`)
- Always returns **200** JSON when the process is up.
- Components: `api`, `database`, `binance`, `bybit`, `scanner`, `data_freshness`, `openai`, `exchanges`.
- Exchange or DB outage → overall **`degraded`**, API component stays **`ok`**.
- Cached ~3s to absorb Render + frontend polling.

### Opportunities
- `GET /opportunities` / `GET /status` — in-memory, fast; includes `data_age_seconds`.
- `POST /scan` — accepts background work; `skipped` if already running.
- Prior valid opportunities remain visible while a scan runs; partial merges publish early.

### Frontend Market Opportunities
- Shows cached list immediately after first success.
- Temporary timeout/network failure → error banner, **list retained**.
- Search debounced 300ms.
- While `scanning`, polls every 5s for incremental results.

---

## Measured timings (local warm instance)

Mocks used for exchange/DB on health to isolate handler cost (realistic after deploy once pings succeed quickly):

| Operation | Measured |
|-----------|---------:|
| Health (uncached, mocked deps) | **~35 ms** |
| Health (cached) | **~6 ms** |
| GET `/opportunities` | **~8 ms** |
| GET `/opportunities/status` | **~5 ms** |

**Engineering targets:** health / cached opportunities / status **&lt; 500 ms** on warm instance — **met locally**.

### Production / infrastructure caveats

| Condition | Expected |
|-----------|----------|
| Render Free **cold start** | Multi-second to tens of seconds before first 200 — **infrastructure limit**, not app logic |
| `x-render-routing: no-deploy` | Entire API 502 until a successful deploy exists |
| First scheduled scan | Starts after **~15s** startup delay, then ~300s interval; duration depends on exchange rate limits (~150 pairs × 4 TFs, concurrency 2/exchange) |
| Journal drain | Still bounded (25/cycle); backlog can grow under high intake (SMC-C.1.18) — unchanged by design |

---

## Tests executed

| Suite | Result |
|-------|--------|
| Backend full `pytest` | **659 passed**, 2 warnings |
| Frontend `npm test` | **295 passed** |
| Frontend `npm run build` | **Success** |
| New production performance tests | Included in backend suite (health outages, CORS, dedupe, stale freshness, startup delay) |
| Existing SMC / trade-plan regressions | Covered by full backend suite (no engine code changes) |

---

## Persistence verification (code-level)

| Check | Result |
|-------|--------|
| `PERSISTENCE_ENABLED` default in code | `false` (safe local default) |
| `render.yaml` | `PERSISTENCE_ENABLED=true` |
| Disabled path log | `Persistence disabled — skipping DB init` |
| Enabled + reachable | Health `database` detail `Supabase/PostgreSQL reachable` |
| Soft-fail | Scan in-memory retained if DB soft-fails |

**Production DB connectivity** must be confirmed **after** redeploy with dashboard env (`DATABASE_URL`, CA file). Not verified live while API returns `no-deploy`.

---

## Market data freshness

| Layer | Behavior |
|-------|----------|
| WebSocket streams | Prefer live; stale after 15s silence (`stream_manager` / frontend WS) |
| Health `data_freshness` | Reports live vs stale vs disconnected streams; never labels stale as live |
| Opportunities list | Exposes `data_age_seconds` from last **successful** scan — UI shows age, not “live price” |
| REST | Remains snapshot/recovery path; scanner OHLCV TTL cache 90s reused across TF matrix |

---

## Remaining limitations

1. Render Free sleep/cold start latency.
2. Single uvicorn worker — heavy scan still shares the event loop (mitigated by bounded concurrency + non-blocking HTTP scan trigger).
3. Journal queue may still grow faster than 25/cycle drain under high opportunity intake.
4. In-memory opportunity store resets on process restart until persistence is confirmed healthy.
5. No automatic deploy performed; production remains down until operators redeploy.

---

## What operators must do next

Follow `PRODUCTION_DEPLOYMENT_CHECKLIST.md`: confirm Render service exists and is deployed, set env vars (especially `CORS_ORIGINS`, `PERSISTENCE_ENABLED`, `DATABASE_URL`, auth keys), redeploy backend, then Vercel if frontend env needs refresh. Do **not** expect CORS-only changes to fix `no-deploy` 502s.

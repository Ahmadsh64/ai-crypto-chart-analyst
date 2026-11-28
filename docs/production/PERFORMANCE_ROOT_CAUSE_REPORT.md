# Production Performance — Root Cause Report

**Date:** 2026-11-28  
**Scope:** Frontend `https://ai-crypto-chart-analyst.vercel.app`, Backend `https://ai-chart-analyzer-api.onrender.com`  
**Mode:** Code + live probe investigation; fixes implemented in-repo (no push/deploy)

---

## Executive verdict

The browser “CORS errors” on `/api/v1/health`, `/opportunities`, and `/scan` are **symptoms**, not the primary failure.

Live production probes on 2026-11-28 returned **HTTP 502 Bad Gateway** with Render header:

```http
x-render-routing: no-deploy
```

That means **there is currently no active Render deploy routing traffic to a healthy uvicorn process**. Proxy HTML 502 responses omit CORS headers, so the browser reports CORS failures even though the origin policy never ran.

Independently, the backend architecture had several reliability defects that would recreate 502 / “API offline” / stale UX **after** a successful redeploy (especially on Render Free cold starts).

---

## Live evidence (before fix deploy)

| Probe | Result |
|-------|--------|
| `GET /` | **502**, ~0.39s, HTML body, `x-render-routing: no-deploy` |
| `GET /api/v1/health` | **502**, ~0.17s, HTML body |
| `GET /api/v1/opportunities` | Connection closed / 502 |
| `GET /api/v1/opportunities/status` | Connection closed / 502 |

PowerShell/`curl` both confirmed gateway failure. No JSON health payload was reachable.

---

## Root causes (ranked)

### RC-1 — No active Render deployment (immediate outage)

**Evidence:** `x-render-routing: no-deploy` on all routes.  
**Effect:** Total API unavailability → frontend “API offline”, failed opportunities loads, CORS noise on every preflight/GET.  
**Fix type:** **Operations / redeploy** (cannot be fixed by application code alone). Checklist in `PRODUCTION_DEPLOYMENT_CHECKLIST.md`.

### RC-2 — Health endpoint could stall Render probes

**Before:** `GET /api/v1/health` called `ping_all()` **sequentially**, each exchange `ping()` using httpx **20s** timeout × **3 retries**. Worst case: tens of seconds.  
**Effect:** Render `healthCheckPath: /api/v1/health` can time out → instance marked unhealthy → **502**. Browser again sees CORS-less HTML.  
**Files:** `backend/app/api/routes/health.py`, `backend/app/exchanges/manager.py`, `backend/app/exchanges/http.py`.

### RC-3 — Startup blocked on DB init + immediate scan contention

**Before:** Lifespan `await init_db()` before `yield` (up to ~10s connect). Scanner `_loop()` started a **full scheduled scan immediately**, competing with health on a **single uvicorn worker** (Render Free).  
**Effect:** Cold start windows where health and first requests fail or hang.  
**Files:** `backend/app/main.py`, `backend/app/scanner/service.py`.

### RC-4 — `POST /opportunities/scan` awaited the full scan

**Before:** Route `await get_scanner().run_scan()` held the HTTP request for the entire universe × TF matrix (+ journal post-processing under the same lock).  
**Effect:** Frontend “Refresh scan” blocked for minutes; duplicate clients piled up; worker saturation.  
**Files:** `backend/app/api/routes/opportunities.py`, `backend/app/scanner/service.py`.

### RC-5 — Scan lock held through journal drain

**Before:** `persist_scan_bundle` + `persist_snapshots` + `process_open_journals` (25 OPEN rows) ran **inside** `async with self._lock`.  
**Effect:** Long “scanning” windows; duplicate scans skipped; API responsiveness degraded during post-scan DB/exchange work. Aligns with production journal backlog pressure documented in SMC-C.1.18.  
**Files:** `backend/app/scanner/service.py`, `backend/app/opportunity_journal/processor.py`.

### RC-6 — Persistence misconfiguration risk

**Code default:** `PERSISTENCE_ENABLED=false` → log `Persistence disabled — skipping DB init`.  
**Blueprint:** `render.yaml` sets `PERSISTENCE_ENABLED=true`.  
**Effect:** If dashboard env drifts from blueprint, scans stay in-memory only; restarts lose opportunities; historical “persistence_disabled” logs.  
**Files:** `backend/app/core/config.py`, `backend/app/db/session.py`, `render.yaml`.

### RC-7 — Frontend had no REST timeouts / search refetch storms

**Before:** `fetch` with no timeout; opportunities search keystroke refetch; manual scan waited on POST completion.  
**Effect:** Hung UI during 502/cold start; extra load; error banners without clarifying cache age.  
**Files:** `frontend/services/api.ts`, `frontend/components/opportunities/market-opportunities-dashboard.tsx`.

### Not root causes (clarifications)

| Symptom | Actual meaning |
|---------|----------------|
| Browser CORS errors on 502 | Missing ACAO on **proxy HTML**, not missing middleware alone |
| “Binance · Stale Data” | Live **WebSocket** silence &gt;15s (`market-websocket.ts`), not opportunities REST |
| Wildcard CORS | Not used; credentials require explicit origins |

---

## Architecture notes (unchanged trading logic)

Trading engines (SMC, BOS/CHoCH, OB/FVG, liquidity, MTF, confluence, Entry/SL/TP, WAITING/NO TRADE) were **not** modified. Changes are orchestration, health, CORS error headers, caching presentation, and client resilience only.

---

## Related prior artifacts

- `docs/qa-artifacts/smc-c1-9-1/SMC_C1_9_1_PERSISTENCE_CONFIGURATION_DIAGNOSIS.md`
- `docs/qa-artifacts/smc-c1-16/` / `smc-c1-17/` (post-deploy 502 / cold start)
- `docs/qa-artifacts/smc-c1-18/SMC_C1_18_JOURNAL_QUEUE_THROUGHPUT.md` (journal drain vs intake)
- `docs/FINAL_DEPLOYMENT_GUIDE.md` §11 (CORS vs upstream failure)

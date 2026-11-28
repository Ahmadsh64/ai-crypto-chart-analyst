# Production Deployment Checklist — Performance Fix

**Date:** 2026-11-28  
**Important:** Do **not** auto-push, migrate production data, or deploy from this agent session. Operators execute the steps below.

---

## 0. Blocking production finding (do first)

Live API currently returns:

```text
HTTP/1.1 502 Bad Gateway
x-render-routing: no-deploy
```

**Action:** In the [Render dashboard](https://dashboard.render.com), open service `ai-chart-analyzer-api` and confirm:

1. The service **exists** and is not deleted/suspended.
2. There is a **successful** deploy (not failed/cancelled).
3. The service is **not** stuck in a failed health-check restart loop.
4. Custom domain / service URL still matches `https://ai-chart-analyzer-api.onrender.com`.

Until routing leaves `no-deploy`, no application fix can restore the live API.

---

## 1. Environment variables (Render — backend)

Set or verify in the Render dashboard. **Never paste secrets into chat/logs.**

| Variable | Required value / notes |
|----------|-------------------------|
| `ENVIRONMENT` | `production` |
| `DEBUG` | `false` |
| `AUTH_ENABLED` | `true` |
| `DOCS_ENABLED` | `false` |
| `PERSISTENCE_ENABLED` | **`true`** (absence → `Persistence disabled — skipping DB init`) |
| `DATABASE_URL` | Supabase Postgres URL (asyncpg-compatible; app normalizes `postgres://`) |
| `SUPABASE_SSL_CA_FILE` | `prod-ca-2021.crt` (file present under `backend/`) |
| `SUPABASE_URL` | Project URL for Auth JWKS |
| `SUPABASE_ANON_KEY` | Anon/publishable key (server-side Auth lookup) |
| `AUTH_ALLOWED_EMAILS` | Comma-separated owner emails |
| `CORS_ORIGINS` | **Exact** origin: `https://ai-crypto-chart-analyst.vercel.app` (comma-separate extras; **no** trailing slash; **no** `*`) |
| `OPENAI_API_KEY` | Optional; AI features only |
| `HOST` | `0.0.0.0` |

### Optional scanner knobs (only if needed)

| Variable | Default behavior |
|----------|------------------|
| (code) `startup_delay_seconds` | 15s before first scheduled scan |
| (code) `scan_interval_seconds` | 300 |
| (code) `max_concurrent_per_exchange` | 2 |

No env wiring for scanner knobs unless you add them later — defaults are in `ScannerConfig`.

---

## 2. Environment variables (Vercel — frontend)

| Variable | Required value |
|----------|----------------|
| `NEXT_PUBLIC_API_URL` | `https://ai-chart-analyzer-api.onrender.com` (no trailing slash) |
| `NEXT_PUBLIC_SUPABASE_URL` | Same project as backend Auth |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | Public anon key |

Redeploy Vercel after changing `NEXT_PUBLIC_*` (build-time inlined).

---

## 3. Runtime / build settings (Render)

Align with `render.yaml`:

| Setting | Value |
|---------|-------|
| Runtime | Python |
| Root directory | `backend` |
| Build | `pip install -r requirements.txt` |
| Start | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/api/v1/health` |
| Plan | `free` (cold starts expected) |

Confirm Python version matches project requirements (`requirements.txt` / runtime.txt if present).

---

## 4. Deploy steps (backend)

1. Merge/commit the performance fix branch locally (operator decision).
2. Push to the Git remote connected to Render (**manual**).
3. Trigger Render deploy; wait until status is **Live**.
4. Confirm response headers no longer show `x-render-routing: no-deploy`.
5. Warm probe:

```bash
curl -sS -D - -o /tmp/health.json -w "\nHTTP %{http_code} time %{time_total}\n" \
  "https://ai-chart-analyzer-api.onrender.com/api/v1/health"
```

Expect: **200**, JSON with `components` including `api`, `binance`, `bybit`, `scanner`, `database`.

6. CORS preflight:

```bash
curl -sS -D - -o /dev/null \
  -X OPTIONS "https://ai-chart-analyzer-api.onrender.com/api/v1/opportunities/status" \
  -H "Origin: https://ai-crypto-chart-analyst.vercel.app" \
  -H "Access-Control-Request-Method: GET" \
  -H "Access-Control-Request-Headers: authorization,content-type"
```

Expect: `access-control-allow-origin: https://ai-crypto-chart-analyst.vercel.app`.

7. Authenticated checks (with owner Bearer token):

- `GET /api/v1/opportunities/status` → 200, fast
- `GET /api/v1/opportunities` → 200, may be empty until first scan finishes
- `POST /api/v1/opportunities/scan` → 200 quickly with `status: running` or `skipped`

8. Persistence check: health `database.detail` should **not** say “Persistence disabled” when `PERSISTENCE_ENABLED=true`.

---

## 5. Deploy steps (frontend)

1. Ensure `NEXT_PUBLIC_API_URL` points at the live Render URL.
2. Deploy Vercel (manual).
3. Open `https://ai-crypto-chart-analyst.vercel.app`:
   - Header should leave “API offline” once health returns 200.
   - Market Opportunities should show last results / empty state without full-page hang.
   - “Refresh scan” should return quickly; list updates while scanner state is `scanning`.

---

## 6. Post-deploy acceptance criteria

| Check | Pass criteria |
|-------|---------------|
| No `no-deploy` | Health returns JSON 200 |
| Warm health | Typically &lt; 500 ms once warm (cold start excluded) |
| Cached opportunities | Warm GET &lt; 500 ms |
| Scan non-blocking | POST returns without waiting for full universe |
| Duplicate scan | Second POST while running → `skipped` |
| Exchange outage | API still 200; health `degraded` |
| CORS | Preflight + authenticated GET from Vercel origin succeed |
| Data age | UI shows age; does not label scan cache as live WS price |
| Trading integrity | READY/WAITING/NO TRADE / levels unchanged in behavior |

---

## 7. Rollback

1. Render → previous successful deploy.
2. Vercel → previous deployment if frontend changes misbehave.
3. Do not toggle `PERSISTENCE_ENABLED` off casually in production (loses durable journal/scan writes; in-memory still works).

---

## 8. Secrets hygiene

- Do not commit `.env`, database passwords, or service role keys.
- Do not print `DATABASE_URL` or keys in logs/tickets.
- Rotate credentials if they were ever exposed in screenshots/chat.

# TradePilot

Decision-support co-pilot for one intraday NSE trader. Design: [docs/TradePilot_HLD.md](docs/TradePilot_HLD.md).

## Status

**Milestone 1 — recording (HLD §5.1.5, §5.1.6).** The ingestor records NSE filings (website JSON with
date-range catch-up, plus the official RSS), media news (ET Markets, Mint, Business Standard, NDTV Profit)
and policy feeds (RBI, SEBI, PIB) into `news_item` with the point-in-time timestamps, and announces each new
item on the Redis stream `news.raw`.

**Milestone 2 — market data (HLD §5.1.3, §11).** Daily F&O universe (218 stocks) with current-month futures
and 12 indices; Kite WebSocket stream (own asyncio client) building 1 / 5 / 15-minute candles, LTP in Redis,
`candle.closed` events, a no-tick watchdog, gap-fill from Kite historical after (re)connects, and an EOD
reconcile that replaces live-built candles with Kite's and stores daily candles. Fyers is the bulk history
source for backfill.

**Dashboard foundation (HLD §4, §10).** FastAPI (`/api/v1`, problem+json errors, single-user password login
with a signed HttpOnly cookie) and a React + MUI dashboard behind Nginx: System (session tier, feed, broker
logins, per-source health, data coverage), News (live filtered feed with timestamp quality) and Market
(universe with LTP and change, candle chart 1m / 5m / 15m / 1d). Nothing downstream (dedup, sentiment,
cards) exists yet; those tabs are shown disabled.

## Run

```bash
cp .env.example .env
docker compose up -d --build        # postgres, redis, migrate (one-shot), ingestor, api, web
docker compose logs -f ingestor
```

Dashboard: <http://127.0.0.1:8080>. The password is `TP_DASHBOARD_PASSWORD` in `.env`; `TP_API_SECRET`
signs the session cookie (changing it signs everyone out). All ports bind to 127.0.0.1 only. Set
`TP_COOKIE_SECURE=true` if you ever serve it over HTTPS.

### Broker setup (once)

1. In `.env`, fill `TP_KITE_API_KEY`, `TP_KITE_API_SECRET`, `TP_FYERS_CLIENT_ID`, `TP_FYERS_SECRET_KEY`.
   `TP_TOKEN_KEY` encrypts stored tokens (generate with `uv run python -m app.ingest.login genkey`).
2. Set the redirect URL of the Kite app to `http://127.0.0.1:8080/api/v1/broker/kite/callback` and of the
   Fyers app to `http://127.0.0.1:8080/api/v1/broker/fyers/callback` (the dashboard receives the login).
3. `docker compose up -d --force-recreate api ingestor` so the containers pick up the keys.

### Every trading morning (before 09:00 IST)

Open the dashboard's **System** page and click **Log in to Kite**. Sign in on Zerodha's page (password and
TOTP go to Zerodha only); you land back on the dashboard and the market feed starts within a minute. Click
**Log in to Fyers** only on days you run a backfill. Tokens expire at 06:00 IST.

Without a Kite session the stream stays off, the System page shows a warning, and an alert is logged
(HLD §11). Fallback without the dashboard: `uv run python -m app.ingest.login kite|fyers`.

### History backfill

```bash
uv run python -m app.ingest.backfill --days 1095          # 3 years, Fyers, universe + indices; resumable
uv run python -m app.ingest.backfill --source kite --days 60 --futures   # futures with OI, from Kite
```

Development without the ingestor container:

```bash
uv sync
docker compose up -d postgres redis
uv run alembic upgrade head
uv run python -m app.ingest
uv run pytest                       # DB tests are skipped if Postgres is not running
uv run ruff check . && uv run lint-imports

uv run uvicorn app.api.main:app --reload    # API on :8000
cd web && npm install && npm run dev        # dashboard on :5173, proxies /api to :8000
npm run gen:api                             # after any API change: regenerate src/api/schema.d.ts
```

## Layout

| Path | What |
|---|---|
| `config/tradepilot.yaml` | Sources, polling tiers, intervals, budgets. Its hash is the `config_version` |
| `app/core/` | Config, IST clock and polling tiers, `pit.as_of()` point-in-time reads, JSON logging |
| `app/ingest/` | Polite HTTP client, RSS and NSE JSON collectors, trading calendar, health, per-source loops |
| `app/ingest/kite*.py`, `fyers.py` | Read-only broker clients (no order methods; a test enforces it) and the tick parser |
| `app/ingest/candles.py`, `market_data.py` | Tick → candle building, resampling, live service, supervisor, EOD jobs |
| `app/ingest/login.py`, `backfill.py` | Daily login and history backfill commands |
| `app/api/` | FastAPI app: auth, routers (system, news, market), schemas; reads only via module services |
| `web/` | React dashboard (Vite, MUI, TanStack Query, lightweight-charts), Nginx config |
| `app/db/` | SQLAlchemy models, repositories, Alembic migrations (TimescaleDB + pgvector) |
| `tests/fixtures/` | Real feed samples captured 2026-12-12 |

## Recording rules worth knowing

- Every item is recorded, linked to a symbol or not. Entity linking runs later and sets `processed_at` /
  `available_at`; until then `available_at` is NULL and no decision can see the item.
- `ts_quality`: `exchange_exact` (NSE dissemination time), `feed` (feed time with zone), `inferred`
  (no zone, date only, missing or future), `backfill_assumed` (backfill, later).
- Moneycontrol RSS is disabled: its feeds stopped updating in April 2024. BSE's announcement API blocks
  automated clients (HTTP 403), so BSE is not collected; the F&O universe is fully covered by NSE.

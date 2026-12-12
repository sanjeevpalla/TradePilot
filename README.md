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

**Milestone 3 — exchange data, derivatives and macro (HLD §5.1, §5.1.2).** All free sources that can be
collected automatically. News-like (to `news_item`): NSE bulk / block / short deals, Finnhub news (key),
MoSPI release calendar. Datasets (own tables, scheduled in `datasets:` of the config):

| Group | Datasets | Tables |
|---|---|---|
| Exchange | F&O ban list, MWPL usage, ASM / GSM surveillance, event calendar, corporate actions (split / bonus factors), index constituents (sets sector and sector index), bhavcopy with delivery % | `fo_ban`, `mwpl`, `surveillance`, `corporate_event`, `corporate_action`, `index_constituent`, `eq_bhavcopy` |
| Derivatives | Option chain snapshots (3 indices every 3 min, universe stocks every 15 min), F&O bhavcopy (futures, option OI per expiry), participant-wise OI | `oi_snapshot`, `fo_bhavcopy`, `participant_oi` |
| Macro | GIFT Nifty, FII / DII cash, NSDL FPI flows, Yahoo (US futures, Brent, gold, DXY, USD/INR, US 10Y, ADRs), FRED (US 10Y, dollar, Fed funds), EIA crude stocks (key), GDELT conflict / tone every 15 min | `macro_snapshot` |

The day's ban list, MWPL % and ASM / GSM stage are copied onto the `universe` row. Not collected: BSE (blocks
automated clients), Moneycontrol (feed frozen), MoSPI's calendar API (refuses automated clients; the
releases arrive through PIB), and the paid or no-access sources of HLD §5.1.1. Candle back-adjustment from
corporate actions is stored (factors) but applied in the pipeline milestone.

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

### Free API keys (optional)

`TP_FINNHUB_API_KEY` (finnhub.io) and `TP_EIA_API_KEY` (eia.gov/opendata) in `.env`, then
`docker compose up -d --force-recreate ingestor api`. Until set, the dashboard shows them as "needs key".

### History backfill

```bash
uv run python -m app.ingest.backfill --days 1095          # 3 years, Fyers, universe + indices; resumable
uv run python -m app.ingest.backfill --source kite --days 60 --futures   # futures with OI, from Kite
```

Dated NSE archives (bhavcopy with delivery, F&O bhavcopy, participant OI, MWPL) for past days; stored days are
skipped, one request a second, and each day counts as available from its publication time (HLD §5.1.6):

```bash
uv run python -m app.ingest.datasets_cli backfill nse_bhavcopy nse_fo_bhavcopy nse_participant_oi --days 1095
uv run python -m app.ingest.datasets_cli run all       # run every dataset once now, ignoring the schedule
```

### If the PC loses power or network

Nothing to do by hand. Each source works out its own gap from the data it has already stored and fills it on
its next run, whether the cause was a power cut, the internet dropping, a crash or a restart. The System page
shows **Recorder uptime**, listing each period the recorder was down.

| Source | How the gap is filled | Reaches back |
|---|---|---|
| NSE filings (JSON) | Date-range API, one request per day since the last filing seen | 30 days |
| ET, Mint, Business Standard | Publisher's news sitemaps (headline and publication time; no summary) | about 2 days |
| NDTV Profit, PIB, SEBI | Google News search, one query per day of the gap | 7 days |
| NSE bulk / block / short deals | NSE deals history API, re-read for every day since the last poll | 30 days |
| Candles (Kite) | Same day: re-fetched on reconnect. Missed days: re-fetched once the day's Kite login is done (missing daily candles found automatically) | 10 trading days |
| Option chain | Rebuilt at 16:00 from Kite 1-minute candles with OI (strikes near the price; `source = kite`, IV empty) | 5 trading days, live contracts only |
| Bhavcopy, F&O bhavcopy, participant OI, MWPL, F&O ban list | NSE dated archives | 10 trading days |
| NSDL FPI flows | Month archive (report form) | 40 days |
| FII / DII (NSE provisional) | NSE shows the last day until the next evening; runs at 08:00, 12:00, 18:30 and 20:30, weekends too | about 1 day |
| Yahoo (global futures, FX, ADRs) | 5-minute bars since the last stored value | 1 month |
| GDELT | Every missed 15-minute file | 4 days |
| FRED, EIA | Each run re-reads the last 30 days / 12 weeks | — |
| Corporate actions, event calendar | Each run re-reads −7 / +60 days; the calendar lists future events | — |

Recovered rows carry their real publication time, but `fetched_at` is when TradePilot actually got them, so a
replay never sees them earlier than it could have (HLD §5.1.6).

**What a single PC still cannot recover:**
- GIFT Nifty snapshots (no public history).
- Option IV for rebuilt rows, and chains of contracts that have expired since.
- ASM/GSM list changes on a missed day (the previous list is used).
- RBI items beyond its feed's depth of a few days.
- Finnhub items beyond its latest 100.
- Outages longer than the windows above; for those, run the backfill commands.

Closing these needs the HLD's always-on cloud news recorder (§13.1), which is not built yet.

**So that recording restarts after a power cut without you:**
1. In the BIOS, set *Restore on AC power loss* to *Power On*.
2. Set up Windows automatic sign-in (Sysinternals Autologon).
3. Keep Docker Desktop's *Start when you sign in* on.

The containers restart by themselves (`restart: unless-stopped`). A UPS covers short cuts.

### Database backups

The `backup` container runs a compressed `pg_dump` every night at 01:30 IST into `./backups`. If the PC was off
at 01:30, it backs up as soon as it starts again. Each dump is checked by reading it back. It keeps the 14
newest dumps plus one per month for 6 months. The System page shows the last good backup; one older than 26 h,
or a failed one, marks health as degraded.

**Keep a copy off this disk.** A backup on the same drive is lost with it. In `.env`, set `TP_BACKUP_DIR` to
another physical disk or a folder that OneDrive / Google Drive syncs, e.g. `TP_BACKUP_DIR=E:/TradePilotBackups`,
then run `docker compose up -d backup api`.

```bash
docker compose run --rm backup now                                  # back up now
docker compose run --rm backup restore tradepilot_YYYYMMDD_HHMM.dump  # into a scratch DB, tradepilot_restore
# Replace the live database (stops recording while it runs):
docker compose stop ingestor api
docker compose run --rm backup restore tradepilot_YYYYMMDD_HHMM.dump --into tradepilot --replace
docker compose start ingestor api
```

After a restore, the sources catch up whatever was recorded after the backup was taken (see above).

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
| `app/ingest/jobs.py`, `datasets.py` | Dataset scheduler (interval or daily slots, retries, catch-up) and registry |
| `scripts/pg_backup.py` | Nightly database backup, rotation and restore (runs in the `backup` container) |
| `app/ingest/catchup.py`, `option_repair.py`, `run_log.py` | Outage recovery: RSS catch-up from sitemaps / Google News, option-chain rebuild from Kite, ingestor heartbeat |
| `app/ingest/exchange_data.py`, `option_chain.py`, `macro.py`, `extra_sources.py` | Milestone 3 parsers and datasets |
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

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
(universe with LTP and change, candle chart 1m / 5m / 15m / 1d).

**Milestone 4 — gatekeeper (HLD §5.2, §5.1.4).** The `worker` container turns recorded items into event
clusters, one per real-world event:

1. **Entity linking.** Exchange filings and deals carry their symbol; media headlines are matched against
   `config/aliases.yaml` (company names, abbreviations such as RIL or L&T, and an `_ignore` list such as
   "Reliance Power"). Regulator feeds (RBI, SEBI, PIB) and headlines with a macro keyword are tagged macro.
   Items about non-F&O companies, round-ups naming more than 3 stocks, non-English items and everything
   else are dropped (kept in `news_item`, never clustered).
2. **Exact** (same canonical URL, or same headline for media) within 24 h: NSE's RSS copy of a filing ends
   here. **Near-duplicate** (headline 5-gram Jaccard ≥ 0.80, media only): a syndicated copy, which never
   raises the source count. **Semantic** (bge-small cosine ≥ 0.88, same ticker, 6 h): a new source for the
   event. Filings and regulator releases are events in themselves and never merge with each other.
3. Each change appends an `event_cluster_version` (point in time). Filings get their event type by rule from
   `config/filing_categories.yaml`; default materiality, credibility w, source tier and the
   independent-source count are filled here. Direction, novelty, facts and the evidence grade come with
   the Researcher (milestone 5).

The `nlp` container serves the embeddings (bge-small, ONNX on the CPU; the model downloads once into the
`models` volume). Dashboard: an **Events** tab (one row per event, with its versions and items) and a
Gatekeeper tile on System (queue, last 24 h, filing categories missing from the map).

**Milestone 5a — Researcher (HLD §5.3, §5.3.1; Spec v2 §7.1–7.4).** The `worker` also assesses every new
cluster version:

1. **FinBERT** (ProsusAI/finbert, ONNX int8 in the `nlp` container) reads each source's headline:
   direction when P(positive) − P(negative) is beyond ±0.35.
2. **LLM `extract_event`** (Claude Haiku 5.5, 8 s timeout): direction per stock, minor/standard magnitude,
   up to 5 facts, and the event type for media news (filings keep their rule type). Every call is stored in
   `llm_call` and reused for the same input, so rebuilds and replays cost nothing. **Needs
   `TP_ANTHROPIC_API_KEY` in `.env`**; without it the LLM is off and FinBERT's direction is used, which
   caps the evidence grade at B (conviction Medium).
3. **Fact check**: every number in a fact must appear in a source; failing facts are dropped.
4. **Novelty** 0.5 for a repeat (same stock and event type within 72 h), **evidence grade** A / B / C in
   code (provisional accuracies in `tradepilot.yaml` until the labelled set exists).
5. The result is a new cluster version (`stage = research`). **S** per stock is computed when read, because
   it decays: `S = clip(Σ d·m·n·w · c · 0.5^(t/120 min))`, with overnight news aged from 09:15.

Dashboard: a **Sentiment** tab (S per stock with each event's contribution), direction, grade and facts on
the Events tab, and a Researcher tile on System showing whether the LLM is on. API: `GET /sentiment`
(`as_of` for any past time).

**Milestone 5b — Quant indicators and T (Spec v2 §8).** `app/quant/` computes VWAP, EMA 9/21, RSI 14,
ATR 14, ADX 14, opening range, RVOL, swing pivots, CPR and floor pivots, gap, relative strength vs Nifty
and futures OI buildup from closed 5-minute candles (TradingView definitions: Wilder smoothing for RSI,
ATR and ADX), and the technical strength score T with the weights in `quant:`. API:
`GET /market/technicals/{symbol}` (`as_of` optional). It needs candles, so it returns 404 until Kite is
logged in and the first 5-minute candle of the day has closed. Cards do not exist yet.

**Milestone 5c — Global Analyst, Daily Market Bias (Spec v2 §7.6).** At 08:45, 11:00 and 13:00 IST on
trading days the worker scores six inputs (US futures, GIFT Nifty premium, India VIX, USD/INR, Brent,
FII flow) into B and a label: bullish, neutral, bearish, or risk-off (VIX up more than 10%, S&P futures down
more than 1.5%, or a major geopolitical event flagged by the LLM over recent macro news). A newly assessed
macro story re-runs it, at most every 10 minutes. Inputs older than `max_age_h` score 0 and are listed as
missing. After an outage only the latest missed slot runs. Every run is a row in `market_bias`, used from
its run time. Without the LLM the geopolitical check is skipped and marked, which caps conviction at
Medium. The bias is shown at the top of the Sentiment tab; System has a Global Analyst tile. API:
`GET /bias/today` (`as_of` optional).

**Milestone 5d — Reaction and Regime (HLD §5.3.2, §5.3.3).** For each stock event, `app/reaction/`
measures how the price has responded from closed candles: move since the first report, pre-event drift
(last hour and 5 days, net of Nifty), abnormal return net of the sector index or Nifty, RVOL since the
news, opening gap, RS vs sector and VWAP position, all in ATR units. The state is `priced_in`,
`confirming`, `contradicting` or `unreacted`, and `late` marks a move of more than 2 ATR with the news
(Spec v2 §7.5: the card's S is halved, unless T confirms the news). The regime is `risk_off`, `high_vol` (India VIX above its 1-year
80th percentile), `trending` (Nifty ADX 14 on 15-minute bars ≥ 25 on the trend side of EMA 20) or
`range`, plus an `event_day` flag from policy and budget headlines or a major geopolitical flag. Both are
logged for analysis and never change the score in v1; thresholds are provisional (`reaction:`,
`regime:`). Both need Kite candles. API: `GET /events/{id}/reaction`, `GET /regime`. Dashboard: reaction
table in the event drawer, regime chip beside the market bias.

**Milestone 6 — Strategy, vetoes and Trade Cards (Spec v2 §9–11).** In session on trading days the worker
runs the pipeline at every 5-minute candle close (whole universe) and as soon as stock news is assessed
(its tickers only), one run at a time. Every ticker with news sentiment becomes a candidate: Score =
0.6·S + 0.4·T (S halved when the move is already "late" and T does not confirm it); Long needs S ≥ +0.30 and T ≥ +0.20 (Short the
mirror), grade C evidence is dropped, and the best per side goes through the battle plan (pullback to
EMA9/VWAP or opening-range breakout, SL, a target ladder: TP1 at 2R, then one every 0.5R up to the
first PDH/R1/R2/CPR level past TP1 (at most 6), valid 45 min, flat by 15:15; veto 11 rejects the plan
when such a level sits before TP1) and the 11 vetoes in order. The first to pass becomes a card (1 Long and 1 Short a
day by default), sized from `strategy.capital` × risk % ÷ R and capped by MIS margin and liquidity;
conviction follows Spec v2 §9.2 and is capped at Medium unless the evidence is grade A. Every candidate is
stored with its reason, reaction, regime, technicals, plan and all veto results. **Set
`strategy.capital` in `config/tradepilot.yaml` to your trading capital.** The "Why" line is a template
sentence; milestone 7 replaces it with the LLM sentence when that is on time and grounded. API:
`GET /cards`, `GET /cards/{id}`, `POST /cards/{id}/seen`, `GET /candidates`, `GET /pipeline/runs`.
Dashboard: the Cards tab (now the home page) with today's cards and every candidate with why it stopped.

**Milestone 7 — Delivery: card lifecycle, Telegram, live dashboard, journal (HLD §5.6, §7.3).** After each
pipeline run, outside its lock, every new card gets an LLM "Why" (`explain_card`, 8 s budget; any number
not in the card's facts rejects it and the template stays), goes to Telegram and is pushed to the
dashboard over `/ws/cards`. Every minute the worker replays each open card over closed 1-minute candles:
New → Triggered (entry zone touched within 45 min) → TP1, TP2, ... (an equal part booked at each; the SL
moves to entry after TP1, then to the previous target) → Target (all booked), or SL, Break-even, Trailing
stop, Expired, 15:15 exit; the stop is assumed first when SL and a target fall in the same minute,
and R is from the worst fill in the zone. Each change is stored once (`card_event`), sent to Telegram and
pushed live. After 15:15 every candidate that had a plan but was not issued is priced the same way, so the
metrics can show what each veto cost or saved. Telegram also gets system alerts on a transition (source
stale, Kite feed down in session, Kite not logged in at 09:00, a worker down, then "recovered") and the
No-Trade Day note when the bias is risk-off at 09:20. Journal: every minute in session the worker reads the
day's Kite fills (`GET /trades`, read-only; TradePilot never places orders), matches them to cards (same
stock, entry side from the card's approval to 90 min after, exits after a matched entry) and fills in entry,
exit, P&L and R; unmatched fills can be linked by hand or marked manual. **Telegram:** create a bot with
@BotFather, send it a message, read your chat id from `https://api.telegram.org/bot<token>/getUpdates`, and
set `TP_TELEGRAM_BOT_TOKEN` and `TP_TELEGRAM_CHAT_ID` in `.env`. API: `GET /journal`,
`GET|PUT /cards/{id}/journal`, `GET /journal/trades`, `POST /journal/trades/{broker}/{trade_id}/link`,
`/ws/cards`; `/health` reports delivery. Dashboard: live chip in the header, each card's chart with entry,
SL and targets, its lifecycle, Taken / Skipped and notes; the Journal tab; the "If taken" column on
candidates; a Delivery tile on the System page.

**Milestone 8 — Replay, metrics and the kill switch (Spec v2 §14, HLD §10.2).** A replay re-runs recorded
days through the same pipeline, point in time: a run at every 5-minute close and a scoped run when a stock
cluster's assessment became available, using only news fetched by that minute and the current config. Its
runs, candidates and cards carry a `replay_id` and never mix with live ones; cards are tracked and every
candidate priced as live. Queue one from the Metrics tab or `POST /api/v1/replays` (`202` + job id; it runs
after the close), or run it now: `docker compose exec worker python -m app.replay run --start 2026-12-14
--end 2026-12-18`. Every result is in R after 0.05% slippage a side and Zerodha intraday charges
(`metrics.costs`; check them against your broker). The Metrics tab shows expectancy, win rate, profit factor,
drawdown, the equity curve, months and the go-live gates (≥ 100 trades, > +0.15 R, PF > 1.3, drawdown < 8 R,
2 of 3 months positive, beats technical-only by 0.05 R); the system against technical-only, sentiment-only,
random and the alternative scorers (every candidate has battle plans in both directions priced after 15:15;
baselines skip vetoes and rank the news universe only); cards by regime, evidence grade, reaction,
conviction; and what each veto rejected, flagged when its rejections average above +0.1 R over 50. The
kill switch pauses new cards after a closed card when the last 20 average below 0 R, the drawdown passes
8 R or 5 stops come in a row; it sends Telegram and needs a review note to resume. API:
`GET /metrics/performance|baselines|breakdowns|vetoes`, `GET /strategy/state`, `POST /strategy/resume`,
`POST|GET /replays`, `GET /replays/{id}`, `POST /replays/{id}/cancel`; `replay_id` on `/cards`,
`/candidates`, `/pipeline/runs`.


**Milestone 9a — Card reviews (HLD §10.3).** Every card that was entered and has closed gets a review in the
pipeline-worker (`learning.reviews`). The facts are built from stored data only: the trade's best and worst
move in R, minutes from news to card to entry, the Nifty move during the trade, the reaction state at the
decision, and the trader's fill from the journal. A rule-based first guess picks the cause (execution, macro
shock, priced in, too slow, sentiment wrong, technical failure, normal variance); for a losing card
`draft_card_review` (Claude Opus 5.5) drafts the cause and a short reason, which must use only numbers from the
facts. Winning cards get the light review (as stated, market drift, other reason) without the LLM. Nothing
changes automatically: the trader confirms or corrects the cause on the Reviews tab. API:
`GET /reviews?status=pending|done|all`, `PUT /reviews/{card_id}`, `GET /reviews/summary`.

**Milestone 9b — Champion and challenger (HLD §10.3).** The YAML file stays the base; an approved change is
a set of learned overrides stored with its version (`model_version`), and the pipeline runs the file plus
the champion's overrides, picked up at the next run (its config version is a hash of both). Only a
whitelist can be learned: S/T weights and minimums, conviction cut-offs, stop and entry-zone ATR multiples,
card validity, priced-in and reaction thresholds, RSI and directionless vetoes. Risk, sizing, the kill
switch, session times and the target ladder never are. A proposal (manual from the Proposals tab, or from
the quarterly walk-forward re-fit) is replayed next to the champion on the same recorded days after the
close (`challenger_run`, two replays) and becomes eligible only if its expectancy after costs beats the
champion's by 0.05R on at least 30 entered cards with no deeper drawdown. Only the trader approves; any
former champion, or the plain file, can be restored with one action. The re-fit re-scores every priced
candidate with other S/T weights and minimums, fitting on 4 months and testing on the next, and waits for
100 closed paper cards. API: `GET /config/learned`, `GET|POST /proposals`, `POST /proposals/{id}/approve`,
`POST /proposals/{id}/reject`, `POST /config/restore`, `GET|POST /refit`.

**Milestone 10 — Evaluation set, evidence calibration and alpha decay (HLD §10.0, §10.2, §5.3.1).** The
Evaluation tab serves researched news blind, mixed across source tiers and event types: the trader labels
the direction for the stock, the event type, the materiality and the listed company it is really about,
and only then sees what the system read. Labels that differ from the system go to a second pass. The report
measures direction (positive vs negative), event type and entity accuracy against the targets (75%, 80%,
95%), LLM and FinBERT apart. Outside market hours the learning loop rebuilds `evidence_calibration` from the
labels (per source tier × event-type origin × model agreement, falling back to coarser cells below 30
labels), and the Researcher grades evidence from it instead of the provisional per-tier values. After each
month ends it runs the alpha-decay study: for every event type, how much of the 60-minute move (net of
Nifty) is left after an entry delay of 30 s to 15 min, judged at the trader's own p75 delay from the
journal. Types that are too fast can be listed in `strategy.excluded_event_types`. API: `/eval/queue`,
`/eval/labels`, `/eval/second-pass`, `/eval/report`, `/eval/calibration`, `/eval/export`, `/eval/alpha-decay`.

**Milestone 11 — Latency budget and realistic fills (HLD §10.0).** Each live card's timing is rebuilt from
stored timestamps: news published and fetched, clustered, researched, run start and end, card sent, seen,
order and fill. `GET /metrics/latency` reports p50 and p95 per processing stage against its budget (`latency.budgets_s`;
under 60 s from fetched to sent), the same per news source, source lag per source, and the trader's whole
chain to the entry with the average price move in ATR each segment cost. Cards are now tracked as a manual
trader can trade them: only from the sent time plus the trader's p75 delay from sent to fill (120 s until
20 journal fills exist); an entry zone touched only before then is `missed`, not a trade. Vetoed
candidates, baselines and replays are priced the same way. The Metrics tab shows the latency section.

**Milestone 12 — Failure handling (HLD §11).** A system guard pauses new cards, as the kill switch does
(candidates are still scored and priced), while Kite is not logged in, the live feed is down or no candle
has closed for 3 minutes, no news source has polled successfully for 10 minutes, or there is no market bias
for today. It lifts by itself once the cause is fixed; the Cards tab shows why (`GET /strategy/guard`).
A stock that opens more than 15% from its previous close with no corporate action going ex today is excluded
for the day. New Telegram alerts: an 08:30 Kite login reminder, cards paused by the guard, 2 failed
pipeline runs in a row, clock drift over 1 s (SNTP to `pool.ntp.org`), a source suddenly delivering items
without a usable timestamp, LLM fact-check failures or FinBERT-LLM disagreement at twice their 30-day
average, the database unreachable, and each excluded gap. Settings: `guard:` in `config/tradepilot.yaml`.

**Milestone 13 — Reference data correctness.** Splits and bonuses are back-adjusted when candles are read
(stored candles stay as recorded): bars before the ex-date are divided by the factor and volumes multiplied,
from the ex-date on, so indicators, RVOL and the chart never see a split as a crash. History a source already
delivered adjusted is detected from the data (no jump across the ex-date) and left alone. The Market tab's
change % uses yesterday's close on today's share count. Each universe row now carries `adv_cr`, the average
daily traded value over the last 30 sessions (NSE bhavcopy turnover, else daily candles; at least 5
sessions), so veto 6 (liquidity, Rs 100 crore minimum) is active.

**Milestone 14 — Observability (HLD §10).** The API serves Prometheus metrics at `/metrics` (internal network
only): feed, Kite session, sources, worker heartbeats, guard and kill switch, pipeline runs and durations,
cards, stage latency p95 against budget, LLM calls, cost and latency per task, clock offset and backup. The
`prometheus` container keeps 90 days and evaluates alert rules (`ops/prometheus/alerts.yml`); the phone alerts
stay the worker's Telegram ones. Grafana at <http://127.0.0.1:3000> opens on the TradePilot dashboard
(view-only without login; admin password `TP_GRAFANA_PASSWORD`, default `tradepilot`). LLM traces are the
`llm_call` table itself, shown in Grafana through the read-only role `tp_readonly` (migration 0017, password
`TP_GRAFANA_DB_PASSWORD`), instead of a separate Langfuse stack. Prompt inputs are hardened: news text can no
longer open or close the `<report>`, `<headlines>`, `<card>` or `<review>` blocks the prompts use.

**Milestone 15 — CI.** GitHub Actions (`.github/workflows/ci.yml`) runs on every push to `main` and every pull
request: ruff format and lint, the import contracts, all migrations and the full test suite on an empty
TimescaleDB and Redis, a check that `web/openapi.json` and the Grafana dashboard are regenerated, the web type
check and build, and both Docker images. Nothing is pushed or deployed.

**Milestone 16 — Indicator correctness (Spec v2 §8.1).** Every indicator is tested bar by bar against a port of
TradingView's Pine definitions (`tests/pine_ref.py`: EMA, RMA, true range, ATR, RSI, DMI / ADX, VWAP) on random
candles with gaps and flat bars, to 1e-9. ADX now starts on the second bar as `ta.dmi` does. To compare with a
TradingView 5-minute chart (EMA 9 / 21, RSI 14, ATR 14, DMI 14 / 14, session VWAP):
`uv run python -m app.quant RELIANCE --at "2026-12-14 11:00" --bars 12`.

**Milestone 17 — Special sessions.** The Muhurat day NSE marks with "*" in its holiday list is stored as a
special session. When NSE's circular gives the times, add them to `calendar.special_sessions` in
`config/tradepilot.yaml` (format: `- {date: 2026-11-08, open: "18:00", close: "19:00", description: Muhurat}`),
then restart the ingestor: the live feed records the session (log in to Kite that day too). No cards are
issued in special sessions. A Telegram alert reminds you a week ahead if a marked session has no times.

**Daily card limit: until 2 trades are taken.** With `strategy.card_limit: taken` (the default now), every
candidate that passes the selection and the vetoes becomes a card, Long or Short, with no limit on cards
waiting for entry, until `max_taken` (2) trades are taken today. A trade counts as taken when its entry fill
appears in the journal (Kite fills, synced every minute, or a fill entered by hand); replays, which have no
journal, count a card whose entry triggered. The 09:30-13:30 window, the daily loss limit (2 stop-losses or
2R), one card per stock a day and the kill switch still apply. `card_limit: per_side` restores the old
1 Long + 1 Short a day (`cards_per_side`). Baselines and the re-fit still compare scorers on N per side.

**One capital pool.** With `strategy.capital_pool: true`, a card's position value is capped at
`capital × pool_leverage` (₹5 L × 1) less what open trades hold: positions filled in the journal and not
yet exited, at their entry fill. Exits free the capital again; cards still waiting for entry hold none. So if
card 1 holds ₹3 L, card 2 can be at most ₹2 L, and while a trade holds the whole pool new candidates are
vetoed ("capital: ₹… of ₹… in open trades"). The risk-based quantity still applies under the cap. Each card
shows its value and the pool left when it was sized; if you fill another waiting card first, cut the
quantity to fit.

**Settings page.** The dashboard's Settings tab edits the trader's settings without touching the YAML:
the card limit and max trades, the daily loss limit, capital, the capital pool, risk per conviction, the
MIS and liquidity caps, the target ladder and flat-by time, the entry window, vetoes 5-7 and which of
vetoes 4, 9 and 10 are off, and the safety pause. Each has bounds; a bad value or combination (entry
window ending after the flat-by time, Low risk above High) is refused. Saved values sit over the config
file in the database and the strategy worker uses them from its next pipeline run; each run records a
config version that includes them, every change is logged with a note, and one click puts a setting (or
all) back to the file. Learned values (score cut-offs, stop distance, RSI) still change only through
Proposals; replays and challengers run with the current settings, which never become part of a champion.

**Paper trading: cards taken automatically.** With `delivery.paper_auto_take` on (Settings → Execution;
on in the shipped config), the delivery loop journals each live card as Taken the moment the tracker
triggers it: the whole quantity at the worst fill of the zone, then out with the card at the ladder's
average exit, so the journal's P&L and R match the tracker. These rows are marked `paper`. They count for
the card limit and the capital pool like real fills, but not for the trader-delay estimate, the alpha-decay
study or the latency report. Marking a card Taken / Skipped yourself, or a Kite fill for it, takes the row
over. Turn it off before trading real money: you take cards yourself again.

## Run

```bash
cp .env.example .env
docker compose up -d --build        # postgres, redis, migrate (one-shot), ingestor, nlp, worker, api, web,
                                    # prometheus, grafana
docker compose logs -f ingestor
```

Dashboard: <http://127.0.0.1:8080>; system metrics in Grafana: <http://127.0.0.1:3000>. The password is `TP_DASHBOARD_PASSWORD` in `.env`; `TP_API_SECRET`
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

`TP_FINNHUB_API_KEY` (finnhub.io), `TP_EIA_API_KEY` (eia.gov/opendata) and `TP_FRED_API_KEY`
(fred.stlouisfed.org/docs/api/api_key.html) in `.env`, then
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

### Gatekeeper maintenance

```bash
# After editing config/aliases.yaml, filing_categories.yaml or the gatekeeper thresholds: re-cluster.
docker compose stop worker
docker compose run --rm --no-deps worker python -m app.gatekeeper rebuild --all   # or --since 2026-12-14T09:00
docker compose up -d worker

docker compose exec worker python -m app.gatekeeper stats     # last 24 h by outcome and link method
uv run python -m app.gatekeeper aliases                       # add name candidates for a new universe
```

A rebuild gives the same clusters as the live run: windows are measured from each item's `fetched_at`, and
items processed more than 2 minutes after they were fetched count as available at `fetched_at` + 10 s, so
a worker outage or a rebuild never moves an item later in time.

### Researcher maintenance

```bash
docker compose exec worker python -m app.research sentiment            # S per stock now (--as-of, --symbol)
docker compose exec worker python -m app.research stats                # assessments in the last 24 h
docker compose exec worker python -m app.research reassess --since 2026-12-01   # after adding the LLM key
```

After a gatekeeper rebuild every cluster is assessed again automatically. Stored LLM answers are reused,
so only new inputs are billed. Prompts live in `app/llm/prompts/<task>.<version>.md`; a changed prompt gets
a new version in `llm.tasks` (it is part of the stored call's identity).

If Anthropic rejects the key, the LLM turns itself off until the worker restarts and the Researcher tile
says "key rejected". Fix `TP_ANTHROPIC_API_KEY` in `.env` (it starts with `sk-ant-`), then
`docker compose up -d worker` and `reassess`.

### Market bias

```bash
docker compose exec worker python -m app.intel bias      # compute and store a run now (trigger "manual")
docker compose exec worker python -m app.intel show      # today's runs with each input (--day DATE)
docker compose exec worker python -m app.intel regime    # regime label and why (--as-of ISO)
docker compose exec worker python -m app.reaction 1234   # price reaction to event 1234 (--symbol, --as-of)
docker compose exec worker python -m app.strategy run    # one pipeline run now (--as-of ISO replays a past time)
docker compose exec worker python -m app.strategy show   # today's cards and why each candidate stopped
```

### Database backups

The `backup` container runs a compressed `pg_dump` every night at 01:30 IST into `./backups`. If the PC was off
at 01:30, it backs up as soon as it starts again. Each dump is checked by reading it back. It keeps the 14
newest dumps plus one per month for 6 months. The System page shows the last good backup; one older than 26 h,
or a failed one, marks health as degraded.

**Off-site copy (Google Drive, encrypted).** A backup on the same PC is lost with it. Set up once, in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\offsite_setup.ps1
```

First make your own Google sign-in client (free, once; rclone's shared one is rate-limited):

1. https://console.cloud.google.com → create a project (e.g. `TradePilot backup`).
2. APIs & Services → Library → **Google Drive API** → Enable.
3. Google Auth Platform (OAuth consent screen) → Get started: app name `TradePilot backup`, your email,
   audience **External** → Create. Under **Audience**, click **Publish app** (in "Testing" Google expires the
   sign-in after 7 days; `drive.file` needs no Google review).
4. Clients → Create client → type **Desktop app** → Create. Keep the client ID and secret for the script.

The script asks for the client ID and secret. It installs rclone if needed, signs in to Google in your browser (rclone can only see the files it creates),
and writes `./rclone/rclone.conf` (git-ignored) with an encrypted folder, `TradePilot-backups` in your Drive.
**Save the two passwords from `./rclone/RECOVERY-KEYS.txt` in your password manager**: without them the copies
cannot be read. Within 5 minutes the `backup` container copies the newest dump; then after every nightly
backup. Each copy is encrypted before it leaves the PC and checked against the dump (`rclone cryptcheck`).
Off-site keeps 30 daily dumps plus one per month for 24 months (`TP_OFFSITE_KEEP_DAILY` /
`TP_OFFSITE_KEEP_MONTHLY`). A failed copy is retried every 30 min; two failures in a row, or no copy of last
night's backup, send a Telegram alert. The System page shows the off-site copy under the backup.

Restore on a new PC: clone TradePilot, copy `.env`, run `scripts\offsite_setup.ps1 -Recover` (it asks for the
two passwords), then `docker compose run --rm backup fetch` (the newest copy, or name one from
`docker compose run --rm backup offsite-list`) and restore it as below.

You can also point `TP_BACKUP_DIR` at another physical disk, e.g. `TP_BACKUP_DIR=E:/TradePilotBackups`.

```bash
docker compose run --rm backup now                                  # back up now
docker compose run --rm backup offsite                              # copy the newest dump off-site now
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
| `scripts/pg_backup.py` | Nightly database backup, rotation, off-site copy and restore (runs in the `backup` container) |
| `scripts/offsite_setup.ps1` | One-time set-up of the encrypted off-site copy in Google Drive (rclone) |
| `app/ingest/catchup.py`, `option_repair.py`, `run_log.py` | Outage recovery: RSS catch-up from sitemaps / Google News, option-chain rebuild from Kite, ingestor heartbeat |
| `app/ingest/exchange_data.py`, `option_chain.py`, `macro.py`, `extra_sources.py` | Milestone 3 parsers and datasets |
| `config/aliases.yaml`, `config/filing_categories.yaml` | Company aliases and filing category → event type; part of the `config_version` |
| `app/gatekeeper/` | Entity linking, exact / near-duplicate / semantic dedup, cluster versions, maintenance CLI |
| `app/nlp/` | nlp-service (embeddings, FinBERT) and its client |
| `app/llm/` | LLM client (Anthropic), `llm_call` store and reuse, grounding check, task methods, versioned prompts |
| `app/research/` | Researcher: FinBERT + `extract_event`, fact check, novelty, evidence grade, S formula, CLI |
| `app/quant/` | Quant agent: indicators (numpy, TradingView definitions), technical strength score T, point-in-time read |
| `app/intel/` | Global Analyst: Daily Market Bias rules, point-in-time inputs, geo check, schedule; market regime; CLI |
| `app/strategy/` | Ranker, selector, battle plan, sizer, conviction, the 11 vetoes, pipeline run and its worker loop, CLI |
| `app/reaction/` | Market reaction per (event, stock): features in ATR units and the reaction state, CLI |
| `app/worker/` | Pipeline-worker process (gatekeeper, Researcher, Global Analyst, strategy pipeline) |
| `app/api/` | FastAPI app: auth, routers (system, news, events, sentiment, market, bias, cards), schemas; reads only via module services |
| `web/` | React dashboard (Vite, MUI, TanStack Query, lightweight-charts), Nginx config |
| `app/db/` | SQLAlchemy models, repositories, Alembic migrations (TimescaleDB + pgvector) |
| `tests/fixtures/` | Real feed samples captured 2026-12-12 |

## Recording rules worth knowing

- Every item is recorded, linked to a symbol or not. The gatekeeper sets `processed_at` / `available_at`;
  until then `available_at` is NULL and no decision can see the item.
- `ts_quality`: `exchange_exact` (NSE dissemination time), `feed` (feed time with zone), `inferred`
  (no zone, date only, missing or future), `backfill_assumed` (backfill, later).
- Moneycontrol RSS is disabled: its feeds stopped updating in April 2024. BSE's announcement API blocks
  automated clients (HTTP 403), so BSE is not collected; the F&O universe is fully covered by NSE.

# TradePilot — Implementation Status

Status of the build against [TradePilot_HLD.md](TradePilot_HLD.md) (v1.3), section by section.

| | |
|---|---|
| **As of** | 2026-12-17 (stream-read fix, sizing limit on cards, entry after the card's candle, waiting cards cancelled at the trade limit, gap-fill over a restart, capital pool at the fill, late cards not penalised when T confirms, grounding check accepts the report date, Fyers and NSE archive backfills done, 2023–2025 holidays in the calendar, closing-auction bars, MWPL fixes, Telegram live, ICICILIFE history under one symbol, NSE symbol changes applied automatically, News page linked-only filter, Fyers backup live feed, conviction cap during an LLM outage, price bands and spreads for vetoes V6 / V7, V5 event windows, pre-market watchlist, point-in-time leak test and `pre_cutoff` flag, results XBRL parsing, LLM entity linking and alias suggestions, broker token check, early-login warning and Telegram alerts for anything down, 5 more filing categories, LLM quality alert without flapping, V9 derivative OI veto with the option chain and FII positioning, Fact Merge (`merge_facts`): every phase 1 item of the HLD built; encrypted off-site backup copy to Google Drive, early-login warning cleared once the token works at the open, a new card after one with no entry, entry zone capped at 0.5R, entry modes compared on every plan, live entry follow+guard+confirm from a one-year study, option-flow query 600× faster, geo-risk flag changes only when two runs agree) |
| **Phase** | Build complete through the HLD's v1 scope; recording live and paper trading next (HLD §10.3) |
| **Deployment** | Phase 1, local workstation, Docker Compose (HLD §13.1) |
| **Checks** | 394 tests pass (unit, parser fixtures from real payloads, DB and API integration); ruff clean; 2 import-linter contracts kept; frontend type-check and build clean; all of it in GitHub Actions on every push (M15) |

**Legend:** ✅ Done · 🟡 Partial · ⬜ Not started · ⛔ Blocked or excluded · 🔑 Built, waiting for a key or login

---

## 1. Summary

| HLD layer / area | Status | Notes |
|---|---|---|
| Ingestion: news, filings, policy (§5.1) | ✅ | 16 sources running (Finnhub key set 2026-12-13) |
| Ingestion: market data, Kite + Fyers (§5.1.3) | ✅ | Kite live (daily login from the dashboard), 90-day candle backfill from Kite done; Fyers keys set and login working (2026-12-15), 1-year Fyers backfill done (230 instruments); Fyers backup live feed ✅ (2026-12-15, news stocks within the Standard plan's 100 symbols) |
| Ingestion: exchange data, derivatives, macro (§5.1, §5.1.2) | ✅ | 18 datasets running (EIA key set 2026-12-13; NSE symbol changes added 2026-12-15) |
| Point-in-time data model (§5.1.6) | ✅ | Timestamps, `as_of` reads, append-only cluster versions, point-in-time replays, planted-future-data leak test, `pre_cutoff` flag |
| Gatekeeper / dedup (§5.2) | ✅ | Entity linking (alias table, LLM fallback, review queue), exact / near-duplicate / semantic dedup, cluster versions running; Fact Merge (LLM, run by the Researcher) since 2026-12-17 |
| Intelligence: agents, evidence, reaction, regime (§5.3) | ✅ | Researcher (FinBERT, `extract_event` (LLM live since 2026-12-13), fact check, novelty, evidence grade from calibration, S), Quant (indicators exact to TradingView's Pine, T), Global Analyst (daily bias), Reaction, Regime (M5a–5d, M10, M16) |
| Strategy (§5.4) and vetoes (§5.5) | ✅ | Live on Kite candles: score, selector, target ladder, sizer with the capital pool, card limit by trades taken, 11 vetoes; `adv_cr` filled (M13); price bands (V7) and live bid-ask spreads (V6) fed since 2026-12-16 (replays have no spreads); V9 reads the stock's option chain and FII positioning since 2026-12-16 |
| Delivery: cards, tracker, notifier, journal sync (§5.6) | ✅ | Tracker, `explain_card`, Telegram (live since 2026-12-15), `/ws/cards`, Kite fills matched to cards (M7) |
| Dashboard (§5.6) | ✅ | 12 pages (Cards, Journal, Market, News, Events, Sentiment, Metrics, Reviews, Proposals, Evaluation, Settings, System) plus login; sidebar layout, light and slate-dark themes; watchlist panel on Cards |
| Orchestration (§6) | ✅ | Plain async steps instead of LangGraph (the graph is linear); `pipeline_run` is the checkpoint; Redis lock, coalesced triggers; replay of whole days via `python -m app.replay` or `POST /replays` (M8) |
| REST API (§9.1) | ✅ | 66 routes under `/api/v1` plus `/ws/cards`; every HLD endpoint |
| LLM interface (§9.2) | 🟡 | Client, `llm_call` store with reuse, grounding check; tasks `extract_event`, `flag_geo_risk`, `explain_card`, `draft_card_review`, `link_entity`, `suggest_aliases`, `merge_facts` built, each with a fallback; live since 2026-12-13 (`TP_ANTHROPIC_API_KEY` set). `extract_commentary` ⬜ (v2) |
| Non-functional: latency, observability, edge validation, learning (§10) | 🟡 | Edge validation ✅ M8; card reviews, champion / challenger, re-fit ✅ M9; eval set, calibration, alpha decay ✅ M10; latency ✅ M11; observability ✅ M14; FinBERT fine-tune and prompt tuning wait for data |
| Failure handling (§11) | 🟡 | Ingestion rules and the system guard that pauses cards ✅ (M12); Fyers failover ✅ (2026-12-15); LLM-outage conviction cap ✅ (2026-12-16); UPS ⬜ |
| Security (§12) | 🟡 | Secrets, read-only Kite, encrypted tokens, auth, prompt-injection handling (M14) done; HTTPS ⬜ (phase 2) |
| Deployment (§13) | 🟡 | Compose stack running locally; nightly local backups ✅; off-site copy to Google Drive ✅ (2026-12-17); CI ✅ (M15); cloud recorder ⬜ |

---

## 2. Milestones delivered

| # | Milestone | Commit | Contents |
|---|---|---|---|
| 1 | News and filings recording | `1973ab3` | Polite HTTP client, polling tiers, NSE filings JSON + RSS fallback, media and policy RSS, trading calendar, source health, `news.raw` stream, point-in-time timestamps |
| 2 | Market data | `1973ab3` | Kite REST and WebSocket clients (read-only), tick → 1/5/15-min candles, LTP in Redis, `candle.closed`, no-tick watchdog, gap-fill, EOD reconcile, daily F&O universe, Fyers backfill, encrypted daily broker sessions |
| — | Dashboard foundation | `1973ab3`, `d5ec6d2` | FastAPI `/api/v1`, single-user login, React + MUI dashboard behind Nginx: System, News, Market pages |
| — | Broker login from the dashboard | `5b29912` | Log in to Kite / Fyers buttons; redirect callback protected by a one-time state |
| 3 | Exchange data, derivatives, macro | `ffa93e3` | Dataset scheduler and 17 datasets, 3 new news-like sources, migration 0003, dataset health on the dashboard |
| — | Outage recovery, nightly backup | `44d36df`, `1430cf2` | Every source fills its own gap; nightly `pg_dump` with restore |
| 4 | Gatekeeper | `1164bbb` | `aliases.yaml` (218 stocks, hand-curated), `filing_categories.yaml`, entity linking, exact / near-duplicate / semantic dedup, append-only cluster versions, nlp-service (bge-small embeddings), pipeline-worker, migration 0005, Events page |
| 5a | Researcher | `1164bbb` | FinBERT (ONNX) in nlp-service, `app/llm` client with `llm_call` store and reuse, `extract_event` prompt v1, grounding check, novelty, evidence grade, S formula with overnight aging, `GET /sentiment`, migration 0007, Sentiment page |
| 5b | Quant | `1164bbb` | `app/quant`: indicators (EMA, RMA/Wilder RSI, ATR, ADX, VWAP, opening range, RVOL, pivots, CPR, gap, RS, OI buildup), T per Spec v2 §8.2, point-in-time `technicals_as_of`, `GET /market/technicals/{symbol}` |
| 5c | Global Analyst | `1164bbb` | Daily Market Bias per Spec v2 §7.6 (`app/intel`), PIT macro inputs with staleness, `flag_geo_risk` risk-off, schedule 08:45/11:00/13:00 with latest-slot catch-up and macro reruns, `market_bias` (migration 0008), `GET /bias/today`, bias panel, LLM turns off on a rejected key |
| 5d | Reaction, Regime | `b6b4dde` | `app/reaction`: per (cluster, ticker) features (pre-drift, abnormal return vs Nifty and sector, RVOL since the news, gap, RS, VWAP, all in ATR) and state priced_in / confirming / contradicting / unreacted, `late` per Spec v2 §7.5; `app/intel/regime.py`: risk_off / high_vol / trending / range / unknown + event_day; `GET /events/{id}/reaction`, `GET /regime`; computed point in time on read, stored on candidates from M6 |
| 6 | Strategy, vetoes, cards | `efd2ff5` | `app/strategy`: Score 0.6·S + 0.4·T (late halves S; since `e5a2bc7` only when T does not confirm, likewise the Low conviction), selector (minimums, grade C dropped, stopped-out and already-carded stocks skipped, N per side), battle plan (pullback / breakout, SL, TP1/TP2 (since replaced by the target ladder, see below), 45-min validity, 15:15 exit), sizer (risk %, MIS margin, 1% of 5-min traded value), conviction (§9.2, grade cap), 11 vetoes with overrides for 4/9/10 only; pipeline run on candle close and new stock news under a Redis lock; `pipeline_run`, `candidate` (every ticker, all veto results, reaction, regime), `trade_card` (migration 0009); Cards tab; LangGraph replaced by plain steps (linear graph, `pipeline_run` as checkpoint) |
| 7 | Delivery | `0d64ae9` | `app/delivery`: pure tracker (`track`), lifecycle service and counterfactuals, `explain_card` prompt v1 (grounded, 8 s), Telegram notifier with once-only keys and alert transitions, Kite `/trades` read-only and the fill matcher, delivery loop in the worker; migration 0010 (`card_event`, `journal`, `broker_trade`, card and candidate outcome columns); `/ws/cards`, journal endpoints, delivery in `/health`; Journal tab, card chart with levels, live updates |
| 8 | Replay and metrics | `8a7b00f` | `app/replay`: whole-day replays point in time (5-min closes + news assessment times), kept apart by `replay_id`, tracked and priced, queued via `POST /replays` and run after the close; `app/metrics`: Zerodha costs + 0.05% slippage in R, performance, months, go-live gates, baselines and scorers on shadow plans priced both ways, breakdowns, veto value, kill switch (`strategy_state`, pause on rolling expectancy / drawdown / 5 SL, resume with a note); migration 0011; Metrics tab |
| 8b | Target ladder | `d900898` | RRR changed to 1:2 at TP1: targets every 0.5R from 2R (`strategy.plan.tp1_r`, `tp_step_r`, `max_targets` 6), as many as fit up to the first chart level past TP1; veto 11 rejects a plan with a level before TP1; equal parts booked at each target, SL to entry after TP1 and to the previous target after each later one (statuses tp1..tp9, target, trail_stop); costs count one exit order per target booked; migration 0012 (`trade_card.targets`, `targets_basis`, `targets_hit`, old cards backfilled) |
| 9a | Card reviews | `945d44b` | `app/learning`: review facts of each closed, entered card (best / worst move in R, news → card → entry minutes, Nifty during the trade, reaction state, journal fill and slippage), rule-based first guess of the cause, `draft_card_review` (Claude Opus 5.5, high effort, 60 s, grounded reason) for losing cards, light review for winners; background loop in the pipeline-worker; `card_review` (migration 0013); `/reviews` endpoints; Reviews tab |
| 9b | Champion and challenger | `3b82fe7` | `app/learning/overrides.py` (whitelisted, bounded learned overrides over the YAML file; effective config version), `challenger.py` (propose → paired replays of champion and challenger on the same days → judged after costs: +0.05R expectancy, ≥ 30 cards, no deeper drawdown; approve / reject / restore), `refit.py` (walk-forward re-fit of S/T weights and minimums on all priced candidates, 4 months fit / 1 month test, gated on 100 closed paper cards, quarterly); strategy worker runs the champion from its next run; replays carry their overrides; `model_version`, `challenger_run` (migration 0014); Proposals tab |
| 10 | Evaluation set, calibration, alpha decay | `b04a577` | `app/evaluation/` (blind stratified labelling queue, second pass, accuracy vs the §10.2 targets with LLM and FinBERT apart, calibration cells, JSONL export; alpha-decay study per event type and tier with the trader's p75 delay from the journal); Researcher grades from `evidence_calibration` when a cell has ≥ 30 labels; learning loop rebuilds calibration and studies last month outside market hours; `strategy.excluded_event_types`; fix: `reaction.late_s_multiplier` now reaches `decide()`; `eval_label`, `evidence_calibration`, `alpha_decay_result` (migration 0015); Evaluation tab |
| 11 | Latency budget and realistic fills | `f81d407` | `app/metrics/latency.py` (stage and segment percentiles against `latency.budgets_s`, trader delay), `latency_report.py` (chain per live card from news item, cluster versions, run, card and journal; source lag per source); `GET /metrics/latency`; tracker fills only from `tradable_from` (sent + trader p75 delay, 120 s assumed until 20 fills), `missed` status; counterfactuals, baselines and replays use the same delay; `trade_card.tradable_from` (migration 0016); latency section on the Metrics tab |
| 12 | Failure handling | `fa0504c` | `app/strategy/guard.py`: system guard pauses cards (no Kite session, feed down or no candle for 3 min, no news source polled for 10 min, no market bias) and lifts by itself; reasons on the run and each candidate (`system pause`), `GET /strategy/guard`, Cards banner; unexplained gap > 15% with no corporate action ex today → stock excluded for the day; alerts (`app/delivery/alerts.health_problems`): 08:30 Kite reminder, guard pause, 2 failed runs, clock drift (`app/core/ntp.py`), inferred timestamps vs the source's own 14 days, LLM quality vs 30 days, database unreachable, excluded gaps; `guard:` config |
| 13 | Reference data correctness | `1604b2b` | Split / bonus back-adjustment on read (`market_repo.adjust`, `candles_as_of`, `candles_range`), applied only where the stored series still jumps across the ex-date (already-adjusted history left alone); change % on the ex-date against the adjusted close; `universe.adv_cr` = 30-session average traded value (bhavcopy turnover, else daily candles, ≥ 5 sessions), so veto 6 is active |
| 14 | Observability | `ffd7294` | `/metrics` (Prometheus, `app/metrics/exporter.py`, built per scrape from Redis and Postgres), `prometheus` (90 days, alert rules in `ops/prometheus/alerts.yml`) and `grafana` (provisioned TradePilot dashboard, `scripts/build_grafana_dashboard.py`) containers; LLM traces from `llm_call` through the read-only role `tp_readonly` (migration 0017) instead of Langfuse; prompt delimiters can no longer be opened or closed by news text |
| 15 | CI | `4563500` | `.github/workflows/ci.yml`: ruff format and lint, import contracts, migrations and the full test suite on an empty TimescaleDB + Redis, committed OpenAPI schema and Grafana dashboard up to date, web type check and build, both Docker images built (nothing pushed or deployed) |
| 16 | Indicator correctness | `b279057` | `tests/pine_ref.py` ports TradingView's Pine definitions bar by bar (`ta.ema`, `ta.rma`, `ta.tr`, `ta.atr`, `ta.rsi`, `ta.dmi`, `ta.vwap`); every indicator held to it at 1e-9 on random candles with gaps and flat bars; fix: RMA seeds on the first full window without a gap and DMI / ADX start on the second bar with `fixnan`, as in Pine (ADX moved up to 0.34% on a 60-bar window, unchanged on the 225-bar and 22-day windows used live); `python -m app.quant SYMBOL` prints the values bar by bar for the side-by-side check on a TradingView chart |
| 17 | Special sessions | `8ca7c6a` | NSE's holiday list marks the Muhurat day ("*"): stored as `session_type = special`; times from `calendar.special_sessions` (NSE's circular), also for sessions not in the list (a weekend budget day); the live feed streams the special session's hours and builds bars as usual; no pipeline runs or cards in it (not a trading day, HLD default); Telegram alert when a marked session within 7 days has no times |
| — | Card limit by trades taken | `df43baf` | `strategy.card_limit: taken` (default): cards in any direction, no limit on waiting cards, until `max_taken` (2) journal entry fills today; replays count triggered entries; `per_side` keeps 1 Long + 1 Short. Since `9877613` the cards still waiting are cancelled when the limit fills (below) |
| — | Capital pool | `be3ef65` | `strategy.capital_pool: true`: position value ≤ `capital × pool_leverage` (1) less open trades (journal fills not yet exited; replays: triggered, not closed); freed on exit; waiting cards hold none; `trade_card.capital_free` (migration 0018) shown on the card and in Telegram |
| — | Settings page | `be3ef65` | 29 trader settings (`learning.overrides.SETTINGS`: card limits, loss limits, capital and sizing, ladder and flat-by, entry window, vetoes 5-7 and 4/9/10 off, safety pause) edited on the dashboard; tables `setting` / `setting_change` (migration 0019); `effective()` = file + settings + champion (disjoint keys), live from the next run; `GET/PUT /api/v1/settings`, `POST /settings/reset` |
| — | Dashboard redesign | `4a182fd` | Light (default) and slate-dark themes with a toggle kept in the browser, charts follow the theme; sidebar grouped Trading / Analysis / System with status chips and IST clock; card levels as tiles; Settings panels with changed values highlighted; new login; Metrics panels no longer overflow; Date column in the Journal; Inter font; `TP_API_TARGET` for the dev proxy |
| — | Shares per target, type | `90a5fe2` | Each target tile and the Telegram ladder show the whole shares to book there (equal parts, odd shares first); Manrope font, larger type |
| — | Paper auto-take | `62a82a6` | `delivery.paper_auto_take` (Settings → Execution, on while paper trading): each live card journalled as Taken at the tracker's fills, source `paper`; counts for the card limit and capital pool, not for the trader's delay; the trader's own Taken / Skipped and Kite fills win |
| — | Stack health | `b8de1d9`, `92a936a`, `de1b57e` | One shared image `tradepilot-app` for migrate, ingestor, nlp, worker and api, so a partial rebuild can no longer leave a service on old code (the ingestor had crash-looped on new config keys); the start-up catch-up backup waits for Postgres and retries until done (after a reboot Docker starts every container at once); 8 more NSE filing categories mapped |
| — | Stream reads | `3a07df0` | Fix: redis-py's default 5 s socket timeout cut every quiet XREAD short (strategy and delivery block 5 s, Global Analyst 30 s) and the loops, reading from `$`, lost every event published while they backed off: no `candle_close` runs on 2026-12-15 until 09:35. The worker's client now has a 60 s timeout and the loops start from the stream's last id (`app/core/streams.stream_tail`), so a failed read loses nothing |
| — | Sizing limit on cards | `4923067` | `trade_card.qty_capped_by` (migration 0020): the limit that set the quantity (risk per trade, MIS margin, liquidity, capital pool), shown under the quantity on the card ("set by liquidity", with a tooltip) and on the Telegram card line |
| — | Entry after the card's candle | `34106a4` | `strategy.plan.entry_after_candle_min: 5` (also on the Settings page; 0 = at once): a card fills only once the 5-minute candle in progress when it was issued has closed (09:35 → 09:40); earlier candles are ignored, so a spike right after the card neither fills it nor makes it `missed`. `trade_card.entry_from` (migration 0021), shown as "entry 09:40 – 10:20" on the card and in Telegram; replays and candidate counterfactuals use the plan's `entry_from` |
| — | Gap-fill over a restart | `34106a4` | Fix: the stream drops the minute it joins mid-way and the start-up gap-fill stopped just before it, so every restart or reconnect lost that minute (10:11 on 2026-12-15). The fill now runs to the end of that minute once it has closed (`gapfill_window`); checked live on a restart at 10:45 |
| — | Evaluation queue as of a time | `2add9aa` | Fix: the labelling queue had no upper bound on `first_seen`, so a queue as of an earlier time took every later cluster (the evaluation DB test failed once live clusters piled up); it now stops at `now` |
| — | Waiting cards cancelled at the trade limit | `9877613` | With `card_limit: taken`, once `max_taken` entries have filled (journal fills live, paper ones included; triggered entries in replays) every card still waiting closes as `cancelled` at that moment, 0R; ties in the same minute go to the earlier card (`tracker.daily_cutoff`, `apply_cutoff`, applied in `track_cards` before paper auto-take writes the journal), so paper trading takes at most 2 trades a day. Status `cancelled` (migration 0022) on the card, in Telegram and counted on the Metrics page |
| — | Capital pool at the fill | `968ef4d` | Fix: cards are sized when issued, against the trades open then, and waiting cards hold no capital, so cards issued close together could together fill more than the pool. Where the system fills (paper auto-take, replays) each new entry, in fill order, is cut to what the pool has left at that minute (`tracker.fit_qty`; the card's quantity and risk updated, `qty_capped_by` capital); with nothing left the card is `cancelled` at the fill, not a trade. Manual fills are unchanged (the trader cuts the quantity from the card's note) |
| — | Late cards not penalised when T confirms | `e5a2bc7` | A stock that moved more than 2 ATR with its news (`late`, Spec v2 §7.5) keeps its full S and its normal conviction when T confirms the news (\|T\| ≥ `t_min` in the news direction, `Decision.t_confirms`); S is halved and conviction set to Low only when T does not confirm. So a reaction that comes after the news can still make a card on the earlier news, sized as usual; the card is still marked late (card, Telegram, reviews) so late cards can be judged in paper trading |
| — | Grounding check accepts the report date | `27fc7dd` | Fix: `extract_event` is shown each report's `published_at` and the model began citing it ("per Mint, 2026-12-15"); the date is not in the headline or body, so correct facts were dropped and `llm:fact_check` fired on evening macro items (11% vs 3.8%). Each report's date (`research.engine.report_dates`) is now accepted as a whole string, taken out of the fact before its numbers are checked, so its parts cannot ground another number |
| — | Fyers history and categories | `61690ec`, `3e8f411` | Fyers API app set up on the Standard plan (Standard: 1-minute history from 2025, 50 requests a minute, 5,000 a day; Prime only needed for multi-year history or a full-universe backup socket): `fyers.history_rps` 0.8; 1-year backfill (`--days 365 --no-resume`: resume would start after the newest stored candle) of 230 instruments, about 92,000 one-minute bars each. Filing categories `Public Announcement-Open Offer` (mna) and `Notice Of Shareholders Meetings` (routine) mapped |
| — | Past holidays in the calendar | `531c60e` | NSE's holiday API returns the current year only, so replays and backfills of 2023–2025 treated every weekday as a trading day (and the archive backfill asked NSE for holiday files). `calendar.past_holidays` lists the 46 holidays of 2023–2025, Diwali Muhurat days marked special; checked against Kite's NIFTY daily candles (every weekday without a candle listed, nothing else; Bakri Id 2023 was 29 June). The ingestor stores them on every calendar refresh, before NSE's list, which wins on overlap; 2026 from NSE checked the same way |
| — | Closing-auction bars in backfills | `4b3b016` | NSE's closing auction (from 2026-08-03) has not covered every stock on every day: on an auction day Kite and the live feed have no stock bars from 15:15, Fyers has flat zero-volume bars and the auction print, which distorted VWAP, RVOL and ATR. The backfill drops a stock's bars from 15:15 only on a day that window is at least 80% flat (`backfill.auction_days`); indices are never cut. Data: 348,821 Fyers auction-window bars deleted (217 stocks, 3 Aug – 4 Dec), then the real ones restored for the 14 stocks that traded on (e.g. COROMANDEL); from 2026-12-07 every stock trades to 15:30 |
| — | MWPL history | `3856755` | Fix: files before about December 2025 have no future-equivalent OI column, so the parser stored nothing for them; NSE then measured the ban limit on plain open interest, which is now used. A damaged archive on NSE's side (combineoi of 2025-06-30) aborted every run: a corrupt dated file is now skipped with a warning, like a missing one |
| — | NSE symbol changes | `39072c8` | Dataset `nse_symbol_change` (daily 06:15) stores NSE's symbolchange.csv (`symbol_change`, migration 0023, 1,080 changes) and `repos.symbols.apply_symbol_changes` renames the old symbol's rows dated before each change, oldest first (chains follow), in candle, oi_snapshot, eq_bhavcopy, fo_bhavcopy, mwpl, fo_ban, surveillance, universe, index_constituent, corporate_action and corporate_event; rows from the effective date on are untouched (a reused symbol), and where a row exists under both names the new one wins. Also run at the end of both backfill commands. Trading records (candidates, cards, journal, broker trades, news) keep the symbol of the day. First run: 175 renamed companies' bhavcopy history (56,176 rows), 9 universe stocks now one history each (e.g. ZOMATO→ETERNAL, TATAMOTORS→TMPV, LTIM→LTM, ICICIPRULI→ICICILIFE) |
| — | News page: linked-only filter | `011b7da` | A "Linked only" switch hides items the gatekeeper did not link to a universe stock or to market-wide news ("not linked", or not yet processed). About 75% of a day's items are not linked, mostly NSE filings from companies outside the F&O universe and from debt issuers (credit ratings, Regulation 51). Filtered in the query (`/api/v1/news?linked=true`), so paging returns full pages; off by default |
| — | Fyers backup live feed | `784b0ad` | HLD §11. Kite silent for 90 s in session and Fyers logged in: the ingestor streams from Fyers' data socket (`fyers_stream`, the binary protocol ported from the official SDK) and Fyers owns the candles from the next minute; Kite takes them back after 5 minutes without a gap, at the next 15-minute boundary (1m / 5m / 15m all close there); a drop before then cancels the hand-back. `feed_failover.FeedArbiter` gives each candle to the feed owning the instant it closes; only the owner writes candles, `candle.closed` events and LTP; Fyers-built candles are `source = fyers`. Fyers Standard allows **100 symbols** on the socket (code 51001 above that), so the backup streams the 12 indices, stocks with a live card, stocks with news in the last 3 hours (newest first), then their futures, re-chosen each minute (19–66 news stocks over 2026-12-15). New rule for all cards: no card when the newest 5-minute candle closed more than 10 minutes ago (`quant.max_bar_age_s`): stocks outside the backup, halts, feed gaps. Feed status names its source ("Feed up · Fyers backup"), Telegram alerts while on the backup and when Kite is down with no Fyers login. Checked against Fyers (38 symbols, prices for all, takeover, status); not yet exercised by a real Kite outage in session |
| — | Conviction cap during an LLM outage | `8b0cfd4` | HLD §11. High conviction is capped at Medium (a) while the LLM is down: the latest call in the last 30 minutes (`llm.outage_window_min`) failed with an error or a timeout, until a call succeeds or 30 minutes pass with none; refusals, bad output and an LLM switched off by choice do not count; (b) while the market bias in use has no geo-risk flag (`geo_available = false`): the Global Analyst documented this cap but the engine never read the flag. A single cluster's failed `extract_event` was already covered (FinBERT-only cannot be grade A). Point in time, so replays see their day's outages; each run stores the reason (`conviction_cap`). No past card changed: every bias since the key was set (2026-12-13) has the flag |
| — | Price bands and spreads for V6 / V7 | `f269bfb` | The vetoes were written but nothing fed them, so both passed with "not recorded". **V7**: the ingestor reads the universe's circuit limits from Kite quotes (NSE's dynamic bands for F&O stocks) from 09:00 and every 5 minutes until the close (`market_data.band_refresh_s`), one request for all 218 stocks; `price_band` (migration 0024) gets a row only when a band changes and the pipeline reads the band in force at t, so replays see it too. Checked against Kite: bands for all 218, each ±10%. **V6**: Kite full-mode ticks carry the order book; the parser now reads the best bid and ask (Fyers ticks too); each stock's spread is the median over its last 20 two-sided ticks, written to Redis by the feed that owns the candles (2-minute expiry); live runs only, replays still say "not recorded". Real spreads not yet seen in session: check V6 rejections at 0.05% after the first day |
| — | V5 event windows | `f5097fd` | `vetoes.event_windows` was empty, so V5 only blocked results days. It now holds the RBI policy decisions (4 Dec 2026, 5 Feb 2027, 10:00 IST) and the Union Budget (1 Feb 2027, 11:00–12:45, expected, not yet confirmed by the government); no cards from 30 minutes before to 30 minutes after, and an event may carry an `until` for long ones such as the Budget speech. Times must carry a time zone. US CPI and FOMC are left out: they land after the NSE close (about 18:00–19:00 and 23:30 IST). Alert `vetoes:events` when nothing is configured for the next 75 days (`vetoes.event_warn_days`): add the 2027-28 RBI calendar when it is published (usually March) |
| — | Pre-market watchlist | `19ed121` | HLD §7.1. At 09:05 on trading days the delivery worker stores the top 10 stocks by |S| (`delivery.watchlist_size`; |S| below 0.05 left out as noise, `watchlist_min_s`) with the bias in force, in `watchlist` (migration 0025), and sends it to Telegram once: direction, S, evidence grade, strongest headline, results today, and a No-Trade warning on a risk-off bias. Point in time as of 09:05, so a late start builds the same list (not sent after the close). `GET /watchlist/today` gives the stored list, or a preview before 09:05 (`?day=` for past days); a Watchlist panel sits under the bias on Cards. Informational only: every stock is still scanned all day |
| — | Point-in-time leak test and `pre_cutoff` flag | `09e32f8` | HLD §5.1.6, §10.2. **Leak test**: the synthetic day is replayed twice, the second time with future data of every kind planted (available from 11:00); everything before 11:00 must match, and breaking any of the six point-in-time filters fails it. **`pre_cutoff`**: training cutoffs set (June 2026), required for `extract_event`'s model. **Metrics**: a card is flagged when its news version is `pre_cutoff` or its earliest report's time is `backfill_assumed`; performance reports the split, the go-live gates use the trades without flags, a "Point in time" breakdown, the same in replay summaries and a note on the Metrics page. Live: 0 of 1 trade flagged |
| — | Results XBRL parsing | `92a41ce` | HLD §5.3.1. Results since the March 2025 quarter are NSE "Integrated Filing (Financials)" (the old financial-results API ends at December 2024). Ingestor job `results_xbrl`: a universe stock with results news in the last 48 h or a results board meeting today or yesterday is checked on its filing list (at most every 5 min, doubling to 1 h while nothing new); the quarter's XBRL goes into `financial_result` (migration 0026, append-only) with the year-ago and previous quarters (`ts_assumed`), and the stock's results clusters are queued again. Researcher: revenue, EBITDA and margin, net profit, diluted EPS (banks: total income, NII, operating profit before provisions, provisions, net profit) against a year ago and the previous quarter become facts (`source: xbrl`, marked on the Events page), are shown to the LLM as a report and ground its numbers; a version is never available before its XBRL was. Checked read-only on RELIANCE and HDFCBANK Q2 FY27; first live filings in the Q3 season (mid-January 2027) |
| — | LLM entity linking and alias suggestions | `eb71be7` | HLD §5.1.4, §9.2. A news item the alias table missed goes to `link_entity` (Claude Haiku 5.5) only when a capitalised headline word is a distinctive word of a universe company's aliases ("Kotak", "Hyundai"; generic words such as Bank, Power, Shares never count): about 40 of 843 unmatched items over 3 days, ~400 calls a month, capped at 300 a day. The LLM picks one of those candidates or none; a symbol outside them or a name not in the item is discarded. Linked items cluster with entity confidence `llm` (grade C: can move S, never makes a card); no answer (LLM off, error, cap) drops the item and queues it with its candidates. Review queue `entity_review` (migration 0027) on the new Entities page: confirm (new cluster version as `alias`, graded again), link a waiting item by hand, or reject (item out; a cluster left empty is retracted with direction 0), each applied by the gatekeeper as of the decision time. Approved aliases link news from their approval on (point in time); `suggest_aliases` runs every 6 h for stocks with no alias or with LLM links, filters group names and other stocks' names, and queues the rest; nothing is added without approval. A rebuild keeps review decisions. `GET /entities/reviews`, `POST /entities/reviews/{id}`, `GET /entities/aliases` |
| — | Broker token check and alerts for anything down | `fd6d408` | HLD §11, §12. A stored token counts as valid until 06:00 IST the next day, but a broker can cancel it before that: on 2026-12-16 a Kite login at 06:01 IST (during Zerodha's morning reset) was refused at 09:00 and no alert went out. Now the worker checks the Kite and Fyers tokens with a profile call every 10 min (`guard.broker_check_every_min`) on trading days from 06:00 to the close, and the ingestor records a refusal the moment the live feed is refused; the result is stored on the login row (`checked_at`, `rejected_at`, `check_detail`, migration 0028). A refused token is not valid (cards pause), shows as **rejected** on the System page, and goes to Telegram at once, before 09:00 too. `POST /broker/{broker}/check` and a Check now button. A Kite login from 06:00 to 07:30 IST (`guard.kite_safe_login_after`) is flagged with a warning after login, on the Kite tile and in the CLI. New Telegram alerts (on start and end): token rejected, ingestor heartbeat lost for 3 min, API not answering; the API's watchdog (`app/delivery/watchdog.py`) reports the delivery worker down (it sends every other alert) and a failed or stale backup; every alert-flagged log record from api, ingestor and worker is forwarded through Redis (`AlertForwarder` in `app/core/logging.py`), the same message at most hourly, except those a dedicated alert already covers (`"notify": False`). nlp-service has no Redis: its outages reach Telegram through the gatekeeper's alert |
| — | 5 more filing categories | `5d81560` | Key licenses / regulatory approvals (both NSE forms) → `regulatory`; Dividend, giving guarantees / indemnity / surety → `other` (the LLM sets type and direction, as for bonus and split); NOC / no dues certificate → `routine`. The unmapped-category count was never cleared: the gatekeeper now drops categories the map covers at start, so the System page warning clears after the map grows |
| — | LLM quality alert without flapping | `4bc54cf` | The FinBERT-LLM disagreement rate was taken over the last 100 researched cluster versions, but most have only one direction: on 2026-12-16 the window held 15 comparisons (10 disagreeing, shown as 67%), so the rate swung across the 2× line and Telegram got an alert and a recovery every few minutes while the day stood at 29% against a 27% month (in 9 of the 10 the LLM rightly gave no direction where FinBERT read headline tone). Disagreement is now measured over the last 100 versions with both directions (at least 50 needed), and an open alert ends only below `guard.llm_recover_ratio` (1.5) × the average. Replayed at the morning's alert times: 28–30%, no alert |
| — | V9 derivative OI veto | `86139f9` | HLD §5.5, §5.1.2, §11. Long rules, Short the mirror. Futures short buildup since the previous close: reject (Spec v2, as before). The stock's NSE option chain (10 strikes nearest the price, nearest expiry, latest snapshot fetched by the decision time, at most 45 min old): today's OI change leaning ≥ 80% to calls written with ≥ 5% of those strikes' OI moved means option writers are against the Long: reject unless the futures confirm it (long buildup, short covering), else conviction one step lower; on the last 8 days that fires for about 9% of stocks bearish and 3% bullish. FII long share of index futures (participant OI, previous days only, so point in time) in the bottom 10% of its own last 60 trading days: one step lower, never a reject (FIIs hedge: median long share ~20% over 3 years, so only their own extremes count). No fresh chain: futures only. A V9 modify lowers conviction exactly one step. Values behind each decision stored on the candidate; `vetoes.oc_*`, `vetoes.fii_*`. The 8 real candidates that reached V9 in the week before would all still pass; not yet seen rejecting live |
| — | Fact Merge | `a60c62b` | HLD §5.2, §9.2; the last phase 1 item. After `extract_event` and the fact check, the Researcher merges facts on a cluster with ≥ 2 independent sources (`researcher.merge_min_sources`), only when the reading adds a fact the last merge does not cover (its numbers all in one merged fact, or most of its words); otherwise the last merge is kept without a call. `merge_facts` (Claude Sonnet 5.5, medium, 8 s, prompt v1): a neutral canonical headline and up to 6 facts, duplicates merged, each with the reports that state it, differing figures side by side and marked as a conflict. Each merged fact must be grounded in its own reports (failures dropped and counted; a material one keeps the cluster from grade A); the headline only when grounded; no answer keeps the extracted facts and retries on the next update. Facts carry `sources` and `conflict`, `evidence.merge` the call's result; the canonical headline carries into the next gatekeeper version. Events page: outlets per fact, "sources disagree" tag. About 5–10 calls a day (≈ $2 a month, against the HLD's $15–35). Tried on three real clusters (Vedanta, Maruti, a macro story): every fact grounded and attributed; a bare filing title ("Amalgamation/ Merger") became a full headline |
| — | Off-site backup copy | `188f08b` | HLD §13. After each nightly dump the `backup` container (now its own image: the database image plus rclone 1.76.1, `docker/backup.Dockerfile`) copies it to an rclone crypt remote (`tpbackup:`) over a Google Drive folder, `TradePilot-backups`: contents and file names encrypted on the PC, checked against the dump with `rclone cryptcheck` (a copy that differs is deleted). Off-site keeps 30 daily + 24 monthly dumps (`TP_OFFSITE_KEEP_DAILY` / `_MONTHLY`, about 27 GB at today's 550 MB); a failed copy is retried every 30 min; one copy at a time across containers (lock file); `offsite`, `offsite-list` and `fetch` commands for a restore. `status.json` carries the off-site result: `BackupStatus.offsite`, an Off-site line on the System page backup tile, `tp_backup_offsite_ok`, and a Telegram alert after two failures in a row or when last night's dump was not copied. `scripts/offsite_setup.ps1` sets it up once: installs rclone, signs in to Google with your own OAuth client (rclone's shared client is rate-limited: it was refused on 2026-12-17; scope `drive.file`, app published so the sign-in does not expire after 7 days), generates the two encryption passwords into `rclone/RECOVERY-KEYS.txt` (git-ignored; keep them in a password manager), `-Recover` on a new PC. First copy 2026-12-17: `tradepilot_20261217_0130.dump`, 547 MB in 19 min (about 0.45 MB/s upload); round trip (upload, cryptcheck, fetch, `pg_restore --list`) tested on the 2026-12-16 dump |
| — | Early-login warning clears at the open | `5083f17` | HLD §11. The warning for a Kite login during Zerodha's 06:00–07:30 reset went by login time only, so it stayed all day even after the token was proven. On 2026-12-17 a 06:02 login was cancelled at 06:10 (caught by the token check and alerted), the 06:11 re-login worked all session, and the warning still showed at 10:05. Now it clears after a check at or after 09:15 the same day finds the token working (`broker_check.early_risk`; on 2026-12-16 a cancelled token was refused only at 09:00); it stays while unchecked or refused |
| — | A new card after one with no entry; zone cap | `c16d543` | Found on ZYDUSLIFE 2026-12-17: a 10:57 pullback card (zone 1262–1272.7) expired at 11:42 after the price dipped only to 1273.2 at 11:01, then ran to about 1338; every later signal (11:00–13:07, RVOL up to 4) was blocked by "already has a card today". Now a card that **expired or was missed** with no entry no longer blocks its stock (`strategy.recard_after_no_entry`), up to `max_cards_per_stock` (2) a day; live, traded and cancelled cards still block, judged point in time so replays follow it. The same card had its **stop inside the entry zone** (SL 1264.7 in 1262–1272.7): a pullback zone EMA9–VWAP wider than the 1.5 ATR stop distance holds the stop (4 of 6 pullback plans so far, 2 of 4 cards). The zone is now at most 0.5R deep from the worst fill (`plan.max_zone_r`): 1268.7–1272.7 here; stop, R, targets and sizing unchanged. A replay of the day with both: the stock got a card at 11:25 (expired, price never came back) and after it every new signal was rejected by V8 (RSI 76–90 > 75): the rules would not chase that run either. Two findings from it: the live 10:57 card sat on R2 (1280.13) at a 1280.3 tick price (the replay's candle close was below R2, so V11 rejected it), and the geo-risk flag turned the bias risk-off for one minute at 08:45 and 10:59 (flapping; fixed in `de668ee`) |
| — | Entry modes | `4cdb920` | `strategy.entry`: how a card's entry fills. `fixed` (live default): the zone as made; `tolerance`: top raised by 0.1 ATR (R from the higher fill, targets keep their R); `follow`: a pullback zone moves with max(EMA9, VWAP) at each 5-minute close until it fills, stop and targets with it (R unchanged), the card shows the levels in force and Telegram sends "entry zone moved"; `+guard`: a 5-minute close below VWAP or EMA21 while waiting cancels the card ("trend broke"); `+confirm`: the touching 1-minute candle must close back above the zone's top. `app/delivery/entry_modes.py` (pure) hands the fill to the tracker, so exits are unchanged; `quant.trend_points` gives EMA9 / EMA21 / VWAP at each close, point in time. Every priced candidate also carries its plan under 8 shadow variants and whether the price ran 2R: Metrics page **Entry modes** (and `GET /metrics/entry-modes`, `python -m app.metrics entry-modes`) compares fills, runs caught, false entries (stopped before TP1), win rate and R per fill / per plan after costs, for cards and every distinct setup. First numbers, 14–17 Dec (4 cards, 6 setups, too few to decide): cards R per plan fixed +0.11, tolerance +0.53, follow +0.86; ZYDUSLIFE fills under follow at 11:01 for about +3R after costs. Next: a one-year study of the variants on candles; live stays `fixed` until a mode wins over enough plans |
| — | Entry study; live entry follow+guard+confirm; option-flow query | `aa60cc1` | `python -m app.metrics entry-study` (`app/metrics/entry_study.py`): for every universe stock and day, the first technical setup per side as the strategy would see it at a 5-minute close (T ≥ `t_min` in the trade's direction, inside the V1 window, passing V8 and V11, point in time), its battle plan priced under every entry variant on the day's 1-minute candles from the trader's delay, after costs; no news, so it compares ways of entering, not the news edge. Stocks run in parallel processes (12 workers: about 20 minutes). 2026-01-19 to 2026-12-17, 218 stocks, 69,446 setups, R per plan after costs: fixed −0.25 (56% filled, 17,103 of 41,780 runs caught, 63% false entries), fixed+confirm −0.14, tolerance −0.25, follow −0.35 (82% filled, 30,608 caught, 62% false), **follow+guard+confirm −0.15 (57% filled, 23,027 caught, 56% false)**: against fixed 35% more runs caught, fewer false entries and +0.10R per plan, the same in pullback / breakout, long / short and both halves of the year. Live `strategy.entry` is now follow+guard+confirm. Every row is negative: technical setups alone lose after costs, so the edge has to come from the news score and the other vetoes. The full test run also found the V9 option-flow query scanning all of `oi_snapshot` (about 1M rows) with a per-row nearest-expiry subquery: over 20 s for three stocks, so the live derivative veto was slowed in every run; the join now carries the symbol and `since` filters (same result) and takes 31 ms |
| — | Geo-risk flag with hysteresis | `de668ee` | The LLM (`flag_geo_risk`) graded the same Hormuz tanker story "elevated" on most runs and "major" on an odd one, and one "major" turned the whole market bias risk-off until the next run (2026-12-17 08:45 and 10:59; 2026-12-14 17:12, 19:17, 20:01). The flag now turns on, or off, only when `global_analyst.geo_confirm_runs` (2) runs in a row with an LLM answer agree (`bias.geo_flag`, pure); a run without one keeps the flag as it was; 1 is the old rule. Each run stores the flag in force as `geo.confirmed` (earlier runs: read from their risk-off reasons); the regime's event-day check reads it instead of the raw grade; the Bias panel notes when the grade and the flag differ ("not risk-off until the next run agrees"). Replayed over every stored run: the 6 one-run blips are gone; the real escalations (14 Dec evening, 17 Dec night) stay risk-off, starting and ending one run later. Stored runs keep their labels, so past replays do not change |

---

## 3. Architecture (§3, §4)

### 3.1 Design principles (§3.2)

| Principle | Status | How |
|---|---|---|
| 1. LLMs classify, code decides | ✅ | LLM tasks return validated JSON (event, geo flag, card "Why", review); score, vetoes, plan and size are code |
| 2. One event, one signal | ✅ | Clusters (§5.2); one S per cluster and ticker |
| 3. Replayable, point in time | ✅ | Whole-day replays (M8); leak test and `pre_cutoff` flag (§4.7) |
| 4. Measure before scoring | ✅ | Baselines, scorers, veto value, go-live gates (M8); eval set and calibration (M10) |
| 5. Fail safe | ✅ | Ingestion stale marking and cool-off; system guard and kill switch withhold cards (M8, M12) |
| 6. "No trade" is valid | ✅ | Minimums and vetoes leave days empty; No-Trade Day message on Telegram |
| 7. Config over code | ✅ | `config/tradepilot.yaml` + trader settings from the dashboard + champion overrides; the effective version is stored with each run |

### 3.2 Modular monolith (§3.3)

| Item | Status | Notes |
|---|---|---|
| One package, process roles | ✅ | `python -m app.ingest`, `python -m app.worker`, `uvicorn app.api.main:app` |
| Module public interface (`service.py`) | ✅ | `app/ingest/service.py` is the API's only entry to ingest data |
| Layering router → service → repository | ✅ | Only `app/db/repos/` issues SQL |
| import-linter in CI | ✅ | 2 contracts, run in CI (M15) |

### 3.3 Containers (§4)

| Container | Status | Notes |
|---|---|---|
| ingestor | ✅ | All collectors, datasets and (with keys) the Kite stream and daily market jobs |
| api | ✅ | FastAPI behind Nginx; healthcheck on `/healthz` |
| dashboard (web) | ✅ | Nginx serves the React build, proxies `/api` and `/ws`, sets security headers; bound to 127.0.0.1:8080 |
| PostgreSQL 16 + TimescaleDB + pgvector | ✅ | `timescale/timescaledb-ha:pg16`; migrations 0001–0028 via a one-shot `migrate` container |
| Redis | ✅ | AOF on |
| scheduler | ➖ | Not a separate container: schedules run inside the ingestor (datasets, daily market jobs) and the worker (bias, learning loop, replays after the close) |
| pipeline-worker | ✅ | `python -m app.worker`: gatekeeper, Researcher, Global Analyst, strategy pipeline, delivery loop, learning loop, replays |
| nlp-service (FinBERT, embeddings) | 🟡 | Embeddings (bge-small) and FinBERT, both ONNX on the CPU; GPU ⬜ |
| notifier (Telegram) | ✅ | Runs in the worker's delivery loop, not its own container; `TP_TELEGRAM_BOT_TOKEN` / `TP_TELEGRAM_CHAT_ID` set 2026-12-15, test message delivered |
| observability | ✅ | `prometheus`, `grafana` containers (M14); structured JSON logs |

---

## 4. Ingestion (§5.1)

### 4.1 Source catalogue (§5.1.1, 21 sources)

| # | Source | Status | Notes |
|---|---|---|---|
| 1 | NSE India | ✅ | Filings JSON (15 s in session) + official RSS fallback; plus all NSE datasets in §4.3 |
| 2 | BSE India | ⛔ | Website returns 403 to automated clients (checked 2026-12-12); most F&O stocks also file on NSE |
| 3 | Screener.in | ⛔ | Paid, no API; open item |
| 4 | Trendlyne | ⛔ | Paid, no REST API; open item |
| 5 | Moneycontrol | ⛔ | RSS configured but disabled: feed frozen since 2024-04 |
| 6 | ET Markets | ✅ | 2 feeds (markets, stocks) |
| 7 | Live Mint | ✅ | 2 feeds (markets, companies) |
| 8 | Bloomberg | ⛔ | Licensed feed only (v3) |
| 9 | Reuters | ⛔ | Licensed feed only (v3) |
| 10 | Zerodha Pulse | ➖ | No feed; publishers are pulled directly |
| 11 | NDTV Business / Profit | ✅ | |
| 12 | Briefing.com | ⛔ | Access to confirm |
| 13 | MarketMojo | ⛔ | Access to confirm |
| 14 | Equitymaster | ⛔ | Access to confirm |
| 15 | Investing.com | ⛔ | No API; blocks bots |
| 16 | Trading Economics | ⛔ | Paid API |
| 17 | StockTwits | ⛔ | API closed to new users |
| 18 | X (Twitter) | ⛔ | Paid API; open item |
| 19 | Chartink | ⛔ | Access to confirm |
| 20 | TradingView | ➖ | Manual reference only (not ingested) |
| 21 | Sensibull | ⛔ | Access to confirm; replaced by NSE option chain + participant OI (below) |

### 4.2 Additional free sources (§5.1.2, #22–37)

| # | Source | Status | Implementation |
|---|---|---|---|
| 22 | NSE archives | ✅ | Bhavcopy with delivery %, F&O bhavcopy, participant-wise OI, MWPL; bulk/block/short deals |
| 23 | F&O ban list and MWPL | ✅ | `fo_ban`, `mwpl`; copied onto `universe.in_ban`, `mwpl_pct` |
| 24 | ASM / GSM surveillance | 🟡 | NSE lists done (`surveillance`, `universe.asm_stage` / `gsm_stage`); BSE lists ⛔ |
| 25 | NSE event calendar | ✅ | `corporate_event` |
| 26 | NSDL FPI flows | ✅ | Daily report → `macro_snapshot` (FPI_*_NET_CR) |
| 27 | RBI | ✅ | Press releases + notifications RSS |
| 28 | SEBI | ✅ | RSS |
| 29 | PIB | ✅ | RSS (also carries MoSPI releases) |
| 30 | MOSPI | 🟡 | Release-calendar document recorded when it changes; MoSPI's calendar API refuses automated clients, so release dates are not parsed |
| 31 | US-listed ADRs | ✅ | INFY, WIT, HDB, IBN, RDY via Yahoo chart API |
| 32 | FRED | ✅ | US 10Y, broad dollar index, Fed funds; official API with `TP_FRED_API_KEY` (the keyless CSV download was firewalled for this network 2026-12-18); history from 2015 |
| 33 | US EIA | ✅ | Weekly crude stocks; `TP_EIA_API_KEY` set 2026-12-13; sent with a `python-httpx` User-Agent (api.eia.gov refuses the browser-style one since 2026-12-18) |
| 34 | GDELT | ✅ | 15-min event export → conflict, severe, India-conflict counts and average tone |
| 35 | Business Standard | ✅ | 2 feeds |
| 36 | Finnhub | ✅ | General news; `TP_FINNHUB_API_KEY` set 2026-12-13 (recording); parser tested on the documented shape only. Economic calendar not built (premium on Finnhub) |
| 37 | yfinance | ✅ | Direct Yahoo chart API (same data, no pandas dependency): S&P 500 and Nasdaq futures, Brent, gold, DXY, USD/INR, US 10Y |

Of the HLD's 22 free sources meant for automatic collection, **20 are built** (BSE and Moneycontrol ⛔): 18 are running now and Finnhub and EIA wait for their keys. MOSPI is partial.

### 4.3 Collectors by HLD §5.1 table

| Collector | Status | Notes |
|---|---|---|
| Filings | ✅ | NSE only (BSE ⛔) |
| News | 🟡 | ET, Mint, BS, NDTV, Finnhub ✅; Moneycontrol ⛔; Reuters/Bloomberg v3 |
| Policy | ✅ | RBI ×2, SEBI, PIB, MoSPI calendar |
| Research | ⛔ | All "access to confirm" |
| Social | ⛔ | Optional; paid |
| Macro | 🟡 | All listed inputs except India VIX in `macro_snapshot` (it comes via the Kite stream) and the economic calendar (Investing.com / Trading Economics ⛔) |
| Fundamentals | ⛔ | Screener / Trendlyne paid |
| Market data | ✅ | Kite WebSocket for universe stocks, current-month futures (full mode, with OI) and 12 indices; REST historical |
| Derivatives | ✅ | NSE option chain: NIFTY, BANKNIFTY, FINNIFTY every 3 min (2 expiries), universe stocks every 15 min (nearest expiry) |
| Participant OI | ✅ | Daily after close |
| EOD archives | ✅ | Bhavcopy, delivery, F&O bhavcopy, bulk/block deals |
| Screeners | ⛔ | Chartink, access to confirm |
| Reference | ✅ | Instrument master, F&O list, universe ✅; F&O ban / MWPL / ASM / GSM ✅; NSE symbol changes ✅; sector and sector index from NSE index files ✅; 30-day ADV ✅ (M13); price bands ✅ (Kite quotes, 2026-12-16) |
| Trading calendar | ✅ | NSE holiday list (current year), refreshed daily; 2023–2025 from `calendar.past_holidays`; special sessions (Muhurat) marked, times from config, recorded by the live feed, no cards (M17) |
| Corporate actions | ✅ | Split / bonus adjustment applied on read where the stored series still jumps (M13) |
| Corporate events | ✅ | |

### 4.4 Market data (§5.1.3)

| Item | Status | Notes |
|---|---|---|
| Kite REST client, read-only | ✅ | Own httpx client instead of the `kiteconnect` SDK; a test asserts no order methods exist |
| Kite WebSocket | ✅ | Own asyncio client; binary packet parser per Kite's layout |
| Candles 1/5/15-min, daily | ✅ | Partial first bar dropped; pre-open ticks counted |
| Gap-fill after reconnect, EOD reconcile | ✅ | The fill on a (re)connect also covers the minute the stream joins, once it has closed; live tick-built candles can miss a short high or low by a tick or two (ticks are snapshots), the 15:45 EOD reconcile replaces them with Kite's |
| Fyers bulk history backfill | ✅ | `python -m app.ingest.backfill`; first run 2026-12-15 (1 year, Standard plan) |
| Fyers backup live feed (`fyers_stream.py`) | ✅ | `784b0ad`: failover after 90 s of Kite silence, hand-back at a 15-minute boundary; up to 100 symbols (Standard plan) chosen from live cards and recent news |
| Futures quotes with OI | ✅ | Full-mode ticks |
| Live run against Kite / Fyers | 🟡 | Kite live ✅; Fyers login and history ✅ (2026-12-15); Fyers live feed checked against Fyers after hours, a real failover in session not yet seen |

### 4.5 Collector rules (§5.1.4)

| Rule | Status |
|---|---|
| Normalized schema, four timestamps, `ts_quality` | ✅ |
| Exchange filing category stored as `source_category` | ✅ |
| `config/filing_categories.yaml` (category → event type) | ✅ 150+ NSE categories; RSS suffixes (`-XBRL`, `(Sub-para …)`) normalized; unmapped ones counted on the System page, and dropped from the count at the worker's start once the map covers them |
| Entity linking (`config/aliases.yaml`, LLM fallback) | 🟡 Alias table ✅ (all 218 universe stocks, `_ignore` list, case-sensitive acronyms, longest match first, headline only); macro tagging by source and keyword ✅; non-English items dropped ✅; LLM fallback ✅ (`link_entity` on candidate items, grade C until confirmed on the Entities page; approved aliases from their approval time; `suggest_aliases` every 6 h, reviewed by hand) |
| Publish to `news.raw` | ✅ |
| Health: 3 failures → stale + alert | ✅ (news sources and datasets) |
| Exchange JSON cool-off: 3 failures or 401/403/429 → RSS, retry after 15 min | ✅ |
| Polite polling: per-host concurrency 1, backoff with jitter, Retry-After, ETag / If-Modified-Since, honest UA, daily budgets | ✅ |
| NSE session cookie | ✅ Fetched from the home page on 401/403 and reused |
| Polling tiers (session / off-hours / holiday) | ✅ |
| Trading calendar checked before jobs | ✅ |
| Corporate action back-adjustment; unexplained gap > 15% → exclude | ✅ M13, M12 |

### 4.6 Recording and backfill (§5.1.5)

| Item | Status |
|---|---|
| Record from week 1 | ✅ Recording since 2026-12-12 |
| Candles backfill (Fyers, Kite cross-check) | 🟡 1 year (15 Dec 2025 – 15 Dec 2026) for all 230 instruments: Fyers, Kite for ICICILIFE (renamed from ICICIPRULI on 2026-10-23; Fyers has no history under the new symbol, Kite fetches by token); more than 1 year of 1-minute history needs Fyers Prime |
| Daily prices, delivery, participant OI, F&O backfill | ✅ `python -m app.ingest.datasets_cli backfill … --days N`; 3 years done 2026-12-15: bhavcopy 738 days and participant OI 734 (from 18 Dec 2023; NSE has no participant OI file for 2025-09-19), F&O bhavcopy 726 (from 1 Jan 2024: the older format is not at the dated URL), MWPL 733 (NSE's file for 2025-06-30 is damaged) |
| Macro backfill | ✅ FRED from 2015 on first run; Yahoo 5-minute bars since the last value (up to 1 month); GDELT missed files (4 days); NSDL month archive (40 days) |
| Filings archive backfill (NSE announcements history) | 🟡 Automatic catch-up of up to 30 days (one day per request); longer history ⬜ |
| GDELT history backfill | 🟡 Catch-up of up to 4 days of missed files; older history ⬜ |

### 4.7 Point-in-time model (§5.1.6)

| Item | Status | Notes |
|---|---|---|
| Four timestamps + `ts_quality` on `news_item` | ✅ | `available_at` stays NULL until the pipeline processes an item, so no decision can see it early |
| `app/core/pit.as_of()` | ✅ | Used by the PIT reads for news and candles |
| Candles available at close + delay | ✅ | |
| Daily data available at publication time | ✅ | Every dataset row carries `fetched_at` (or `first_seen_at`); backfilled days are stamped at their scheduled publication time; GDELT, FRED and EIA history at release time |
| Values never revised back in time | ✅ | Macro values are immutable once stored |
| Universe, ban list, surveillance read as of date | ✅ | Dated tables |
| Append-only cluster versions | ✅ | `event_cluster_version`; read with `gatekeeper.service.clusters_as_of(t)` |
| PIT leak test (planted future item) | ✅ | `tests/test_pit_leak_db.py`: the synthetic day replayed before and after planting future data of every kind the pipeline reads (cluster revision, late old news, candles, bias, results, price band, failed LLM call), all available from 11:00; every candidate and run before 11:00 must be identical, and the planted data must show after. Checked by breaking each filter in turn: all six caught |
| `pre_cutoff` LLM flag | ✅ | Set on a version when its news was published on or before the training cutoff of the model that read it (`llm.training_cutoff`: June 2026 for Haiku, Sonnet and Opus 5.5); config refuses to load without a cutoff for `extract_event`'s model; a model with no known cutoff is flagged. No recorded news predates July 2026, so nothing is flagged yet |

---

## 5. Pipeline layers (§5.2–§5.6, §6, §7)

| Section | Status | Prerequisites now in place |
|---|---|---|
| §5.2 Gatekeeper | ✅ | Exact, near-duplicate, semantic ✅; syndicated copies count once ✅; social-only hold ✅ (no social sources yet); Fact check ✅ (Researcher); Fact Merge (LLM) ✅ (Researcher, 2026-12-17) |
| §5.3 Intelligence agents | ✅ | Researcher ✅ (FinBERT + `extract_event`, S recomputed at read time with overnight aging from 09:15); Quant ✅ (indicators and T, exact to Pine, M16); Global Analyst ✅ (Daily Market Bias, schedule, geo flag changing only when two runs agree); Reaction ✅ and Regime ✅ on Kite candles |
| §5.3.1 Evidence model | ✅ | Rule event type for filings ✅, fact check ✅, model agreement ✅, grade A/B/C ✅ from `evidence_calibration` (M10) once a cell has 30 labels, provisional per-tier accuracies until then; XBRL results parsing ✅ (revenue, EBITDA, profit, margins from NSE's integrated filing XBRL as facts and LLM input) |
| §5.3.2 Market reaction | ✅ | M5d; stored on every candidate |
| §5.3.3 Market regime | ✅ | M5d; stored on every candidate |
| §5.4 Strategy | ✅ | Ranker, selector, battle plan with target ladder, sizer with capital pool (entries cut to what the pool has left at the fill, or cancelled), conviction, card limit by trades taken (waiting cards cancelled once it fills), entry only after the card's own 5-minute candle, entry zone at most 0.5R deep, a new card after one that expired or was missed (at most 2 a stock a day), entry modes (fixed / tolerance / follow, trend guard, confirmed fill) priced on every plan, live follow+guard+confirm chosen by a one-year study; reaction, regime and evidence stored on every candidate; limits editable on the Settings page |
| §5.5 Vetoes | ✅ | 11 vetoes, short-circuit, results stored per candidate; V5 macro windows from `vetoes.event_windows` (RBI policy and Budget dates, kept by hand with an alert when none is due in 75 days); V6 spread (live, from the feed's order book) and V7 price band (point in time, `price_band`) fed since 2026-12-16; V9 derivative OI: futures buildup against the trade rejects (Spec v2), option writers against it reject unless the futures confirm (else one step lower), FII index futures positioning at its own 60-day extreme lowers conviction, futures only when the option chain is stale or missing (2026-12-16) |
| §5.6 Delivery (cards, tracker, notifier, journal sync) | ✅ | `app/delivery`: LLM "Why" (`explain_card`, 8 s, grounded, template fallback), Telegram (cards, status, No-Trade Day, system alerts on transitions), `/ws/cards`, Kite fills read-only and matched to cards; Telegram live since 2026-12-15 |
| §6 Orchestration | ✅ | Plain steps (see above); the LLM explainer runs outside the lock (M7 delivery loop) |
| §7.1 Pre-market flow | ✅ | 06:00 reference refresh, corporate actions, event calendar, index constituents, 08:45 bias, 08:30 Kite reminder, 09:05 watchlist ✅ |
| §7.2 Intraday card generation | ✅ | Ticks → candles → `candle.closed` → pipeline run (M6) → delivery (M7) |
| §7.3 Card lifecycle | ✅ | New → (entry from the close of the card's 5-minute candle) Triggered → TP1..TPn (equal parts; SL to entry, then to the previous target) → Target / Break-even / Trailing stop, SL, Expired, Missed (zone touched only within the trader's delay), Cancelled (still waiting when the day's last allowed trade filled, or no capital left in the pool at its fill), Force-exit on closed 1-minute candles, stop first within a candle, R from the worst fill; `card_event` once per status; vetoed candidates priced after 15:15 (counterfactuals) |

---

## 6. Data design (§8)

### 6.1 Tables (§8.2)

| Table | Status | Notes |
|---|---|---|
| instrument | ✅ | Plus `instrument_type`, `exchange`, `underlying`, `expiry`, `tick_size`, `exchange_token`; `sector` / `sector_index` filled; `aliases` empty |
| universe | ✅ | `in_ban`, `mwpl_pct`, `asm_stage`, `gsm_stage`, `adv_cr` filled |
| trading_calendar | ✅ | |
| corporate_action | ✅ | |
| candle | ✅ | Hypertable, compression after 7 days |
| news_item | ✅ | |
| macro_snapshot | ✅ | Hypertable |
| participant_oi | ✅ | |
| corporate_event | ✅ | |
| **Added beyond §8.2** | ✅ | `oi_snapshot` (hypertable; named in §3.3), `fo_ban`, `mwpl`, `surveillance`, `price_band` (0024), `watchlist` (0025), `financial_result` (0026), `entity_review` (0027), `index_constituent`, `eq_bhavcopy`, `fo_bhavcopy`, `broker_session` (encrypted tokens; token check columns 0028), `ingest_run` (heartbeat for downtime); `oi_snapshot.source` (nse / kite-rebuilt) |
| fundamental_snapshot | ⛔ | Sources paid |
| event_cluster, event_cluster_version | ✅ | Plus `news_item.url_hash`, `dedup_kind`, `link` |
| event_reaction | ➖ | Computed point in time on read and stored on each candidate instead |
| market_bias, pipeline_run, candidate, trade_card, journal | ✅ | Migrations 0008–0010; also `card_event`, `broker_trade`; `trade_card.capital_free` (0018), `qty_capped_by` (0020), `entry_from` (0021), status `cancelled` (0022) |
| llm_call, baseline_result | 🟡 | `llm_call` ✅; baselines priced on read from shadow plans (no table) |
| strategy_state, card_review, model_version, challenger_run | ✅ | M8, M9a, M9b |
| eval_label, evidence_calibration, alpha_decay_result | ✅ | M10 |
| config_version | ✅ | Written at startup and for each effective (settings + champion) version |
| setting, setting_change | ✅ | Trader settings and their history (migration 0019) |

### 6.2 Redis (§8.3)

| Key / stream | Status |
|---|---|
| `ltp:{symbol}` | ✅ |
| `news.raw`, `candle.closed` | ✅ |
| `health:{source}` | ✅ (sources and datasets) |
| `feed:kite`, `broker_login:{state}`, `dataset:{name}:{date}:{slot}`, `job:*` | ✅ (added) |
| `clusters.updated` | ✅ |
| `dedup:*` | ➖ Exact keys are looked up in Postgres instead (see §12) |
| `ind:{symbol}`, `cards.new`, `lock:pipeline` | 🟡 `cards.new`, `cards.events`, `lock:pipeline` ✅; indicators are computed on read (no `ind:` cache) |

---

## 7. Interfaces (§9)

### 7.1 REST API (§9.1)

| Convention | Status |
|---|---|
| `/api/v1`, plural resources, query filters | ✅ |
| RFC 9457 problem details | ✅ |
| Single-user session cookie (HMAC-signed, HttpOnly, SameSite=Strict, login throttle) | ✅ |
| HTTPS | ⬜ Phase 1 serves http on 127.0.0.1 only; `TP_COOKIE_SECURE` ready |
| OpenAPI → generated TypeScript types | ✅ |
| `202` + job ID, WebSocket push | ✅ `/ws/cards`; `POST /replays` returns `202` + `job_id` |

| HLD endpoint | Status |
|---|---|
| `GET /health` | ✅ Sources, datasets, feed, broker sessions, session tier |
| All other §9.1 endpoints (bias, watchlist, cards, candidates, metrics ×7, strategy, journal, reviews, proposals, config, replays, `/ws/cards`) | ✅ watchlist (`/watchlist/today`), bias, cards, candidates, journal, `/ws/cards`, metrics (performance, baselines, breakdowns incl. regimes, vetoes), strategy state/resume, replays ✅; reviews (M9a), proposals and config (M9b), alpha-decay and evidence (`/eval/*`, M10), metrics latency (M11) ✅; watchlist ⬜ |

Endpoints added for the foundation: `POST /auth/login`, `/auth/logout`, `GET /auth/me`, `GET /news`, `GET /market/universe`, `GET /market/candles/{symbol}`, `GET /data/coverage`, `GET /data/datasets`, `POST /broker/{broker}/login`, `GET /broker/{broker}/callback`. Milestone 4: `GET /events`, `GET /events/{id}`; `/health` reports the gatekeeper. Milestone 5a: `GET /sentiment` (point-in-time `as_of`); `/health` reports the Researcher and LLM mode. Milestone 5b: `GET /market/technicals/{symbol}`. Milestone 5c: `GET /bias/today`; `/health` reports the Global Analyst. Milestone 5d: `GET /events/{id}/reaction`, `GET /regime`. Milestone 6: `GET /cards`, `GET /cards/{id}`, `POST /cards/{id}/seen`, `GET /candidates`, `GET /pipeline/runs`; `/health` reports the strategy pipeline. Milestone 8: `GET /metrics/performance|baselines|breakdowns|vetoes`, `GET /strategy/state`, `POST /strategy/resume`, `POST /replays` (202), `GET /replays`, `GET /replays/{id}`, `POST /replays/{id}/cancel`; `replay_id` on `/cards`, `/candidates`, `/pipeline/runs`. Milestone 7: `GET /journal`, `GET|PUT /cards/{id}/journal`, `GET /journal/trades`, `POST /journal/trades/{broker}/{trade_id}/link`, `/ws/cards`; `/health` reports delivery. Milestone 12: `GET /strategy/guard`. Milestone 14: `/metrics` (Prometheus). Settings: `GET|PUT /settings`, `POST /settings/reset`. Entity review: `GET /entities/reviews`, `POST /entities/reviews/{id}`, `GET /entities/aliases`. Token check: `POST /broker/{broker}/check`.

### 7.2 LLM interface (§9.2)

✅ `app/llm/client.py` (live since 2026-12-13): one client (Anthropic SDK), structured JSON output validated with pydantic, per-task model / effort / timeout from `llm.tasks`, every call stored in `llm_call` and an `ok` answer reused for the same task + model + prompt version + input hash; `replay_only` answers only from the store. Grounding check in `app/llm/grounding.py`. Tasks built: `extract_event`, `link_entity`, `suggest_aliases` (Claude Haiku 5.5), `flag_geo_risk`, `merge_facts` (Claude Sonnet 5.5), `explain_card`, `draft_card_review` (Claude Opus 5.5), all prompt v1. Not built: `extract_commentary` (v2). OpenAI adapter not built. Training cutoffs for `pre_cutoff` are set for all three models (2026-06-30).

### 7.3 Dashboard (§5.6)

| Screen | Status |
|---|---|
| Login | ✅ |
| System: session, feed, broker logins with Log in and Check now buttons (rejected tokens, early-login warning), news sources, datasets, recorded tables, candle coverage | ✅ |
| News: live feed, filters (type, source, symbol, headline, linked only), timestamp quality and source lag | ✅ |
| Market: universe with LTP and change, candle chart 1m / 5m / 15m / 1d | ✅ |
| Events: one row per cluster, filters, drawer with versions and items | ✅ |
| Entities: review queue for LLM stock links and alias suggestions (confirm, link by hand, reject, approve or edit an alias) | ✅ |
| Bias, watchlist, cards (with levels on chart, Seen button), candidates, journal, metrics, reviews, proposals, kill switch | ✅ bias, cards (levels as tiles, capital free, the limit that set the quantity), candidates, journal with date, metrics (gates, equity, baselines, breakdowns, vetoes, latency, replays), reviews, proposals, evaluation, kill switch, watchlist ✅ |
| Settings: 31 trader settings in groups, changed values highlighted, reset to file, change history | ✅ |
| Look: sidebar navigation, status chips, IST clock, light and slate-dark themes with a toggle, Inter font | ✅ |

---

## 8. Non-functional (§10)

| Item | Status |
|---|---|
| §10.0 Latency budget and stage timestamps | ✅ M11: every stage rebuilt from stored timestamps, p50 / p95 against budgets, trader chain with ATR cost, realistic fills; exported to Prometheus (M14) |
| §10.1 Budget | ✅ Running cost so far: ₹0 (all sources free; Kite ₹500/month once subscribed) |
| §10.2 Edge validation (baselines, scorers, veto counterfactuals, eval set, kill switch) | 🟡 Baselines (technical-only on the news universe, sentiment-only, random), scorers A/B/D (C needs walk-forward fitting, M9), breakdowns, veto value, kill switch, go-live gates ✅; point-in-time split ✅ (cards relying on `pre_cutoff` or `backfill_assumed` news reported apart, gates on the rest, "Point in time" breakdown); labelled eval set built (M10), labels accumulate at about 50 a month |
| §10.3 Learning loop | 🟡 Card reviews (M9a), champion and challenger with walk-forward re-fit (M9b), labelled evaluation set, evidence calibration and the monthly alpha-decay study (M10) built; FinBERT fine-tune, prompt tuning and the success-probability model wait for data; the filing-category map is built and extended as new categories appear |
| Observability (Prometheus, Grafana, Langfuse) | ✅ M14: Prometheus `/metrics` + alert rules, Grafana dashboard, LLM traces from `llm_call` (Langfuse not deployed: the table already holds every call's input, output, tokens, cost and latency) |
| Correctness: indicators within ±0.5% of TradingView | 🟡 Exact against a bar-by-bar port of TradingView's Pine definitions (M16); a side-by-side check on a TradingView chart with `python -m app.quant SYMBOL` is the trader's (TradingView has no API) |

---

## 9. Failure handling (§11)

| Failure | Status | Notes |
|---|---|---|
| Kite not logged in | ✅ | 08:30 Telegram reminder, 09:00 alert, cards paused by the guard until login (M12) |
| Kite or Fyers token cancelled before it expires | ✅ | Token checked every 10 min from 06:00 on trading days and on a refused stream; Telegram alert at once, token shown as rejected, cards paused until a new login; warning for a Kite login before 07:30 IST (2026-12-16) |
| Kite token expired / WebSocket down | ✅ | 30 s no-tick alert, reconnect with backoff, gap-fill, cards paused while the feed is down or no candle closes for 3 min ✅ (M12); switch to Fyers after 60 s more (90 s in all) when logged in to Fyers, back to Kite after 5 clean minutes at a 15-minute boundary ✅ (2026-12-15) |
| Fyers backup also down | ✅ | Cards stay paused while the live feed is down (M12); the combined status shows both feeds; no Fyers login: alert that there is no backup (2026-12-15) |
| Exchange website JSON blocked | ✅ | |
| Option chain unavailable | ✅ | Failures counted and shown; V9 uses futures OI only while the stock's chain is older than 45 min or missing (2026-12-16) |
| Unexplained price gap | ✅ | Open > 15% from the previous close, no corporate action ex today: excluded for the day, alert (M12) |
| Trading calendar missing | ✅ | Alert on fetch failure; weekdays treated as trading days |
| News source down | ✅ | Stale after 3 failures; others continue |
| All news sources stale > 10 min | ✅ | No successful poll from any source for 10 min pauses cards (M12) |
| Item without a usable timestamp | ✅ | Stored as `inferred` with `published_at = fetched_at`; alert when a source passes 5% today but was below it over 14 days (deals, filings RSS, RBI and PIB are dated by day only, so inferred by design) (M12) |
| LLM failures, market bias missing, pipeline crash, kill switch, journal sync | ✅ | Template "Why" on LLM failure, failed runs stored, kill switch pause + Telegram, journal sync errors logged; no cards without today's market bias, alert after 2 failed runs, LLM quality alert (fact-check failures or FinBERT-LLM disagreement at 2× the 30-day average) ✅ (M12), disagreement measured over the last 100 clusters read by both models and an open alert ending only below 1.5× ✅ (2026-12-16); conviction capped at Medium while the LLM is down or the bias has no geo-risk flag ✅ (2026-12-16) |
| A service down (ingestor, API, pipeline worker) or the backup failing | ✅ | Telegram on start and end: ingestor heartbeat lost 3 min, API health check, the API's watchdog for the pipeline worker and the backup; alert-flagged errors from every service forwarded at most hourly (2026-12-16) |
| Database unavailable | ✅ | Collectors record a failed poll and retry; feeds that keep recent items lose nothing; no run can issue a card; Telegram alert (M12) |
| Clock drift | ✅ | SNTP check every 15 min, alert over 1 s (M12) |
| Power loss, internet down, reboot (phase 1) | 🟡 | Every source fills its own gap from what it stored (README "If the PC loses power or network"): filings 30 days, RSS via sitemaps / Google News, deals history, missed trading days' candles from Kite, option-chain gaps rebuilt from Kite, archives 10 days, NSDL archive, Yahoo bars, GDELT files. Ingestor run log and **Recorder uptime** on the System page. Not recoverable on one PC: GIFT Nifty, option IV, ASM/GSM daily changes, RBI beyond feed depth. UPS / NUT integration ⬜ |

---

## 10. Security and compliance (§12)

| Item | Status |
|---|---|
| Secrets in `.env` (git-ignored), `SecretStr`, never logged | ✅ |
| Kite: read-only client, no order methods (tested) | ✅ |
| Kite session: manual daily login, token encrypted (Fernet), expiry monitored, token checked during the day | ✅ |
| Dashboard and API behind single-user auth | ✅ |
| Postgres, Redis and dashboard bound to 127.0.0.1 | ✅ |
| HTTPS reverse proxy | ⬜ Phase 2 |
| Prompt-injection handling | ✅ News text passed as data in delimited blocks it cannot open or close (M14), every prompt says to ignore instructions inside it, outputs schema-validated and grounded, never executed |
| Data licensing: official APIs, RSS, exports; NSE website JSON exception; "access to confirm" sources disabled | ✅ BSE and MoSPI API not used because they refuse automated clients |
| Regulatory: personal use, manual execution | ✅ |

---

## 11. Deployment (§13)

| Item | Status |
|---|---|
| Docker Compose stack on the workstation | ✅ postgres, redis, migrate, ingestor, nlp, worker, api, web, backup, prometheus, grafana; the Python services share one image (`tradepilot-app`), so any rebuild updates them all and the next `docker compose up -d` recreates every container still on the old one |
| `restart: unless-stopped`, health checks | ✅ |
| GPU passthrough for nlp-service | ⬜ |
| Git repository | ✅ github.com/sanjeevpalla/TradePilot, `main` |
| CI (tests, lint, image build), container registry | ✅ GitHub Actions on every push and pull request (M15); container registry ⬜ (images are built on the workstation, phase 1) |
| Nightly Postgres backup to object storage | ✅ Nightly `pg_dump` at 01:30 IST by the `backup` container (checked, 14 nightly + 6 monthly kept, catch-up at start once Postgres accepts connections, retried until done, status on the System page; restore tested). Stored on this PC (`TP_BACKUP_DIR`) and copied, encrypted, to Google Drive after each backup (30 daily + 24 monthly kept off-site; `188f08b`, first copy 2026-12-17) |
| Cloud news recorder (Oracle free tier) and nightly sync | ⬜ |
| Shared GPU schedule (heavy jobs 02:00–06:00) | n/a until heavy jobs exist |

---

## 12. Technology stack and layout differences (§14, §15)

| HLD | Implemented | Reason |
|---|---|---|
| Python 3.11+ | Python 3.12 | |
| `kiteconnect` SDK | Own httpx REST + asyncio WebSocket client | Async end to end; no order methods exist at all |
| yfinance | Direct Yahoo chart API over the polite client | Same data, no pandas dependency, polite-polling rules apply |
| FRED API key | ~~Keyless FRED CSV download~~ | Akamai began refusing the CSV download 2026-12-18; switched to the official API (free key) 2026-12-19 |
| APScheduler | Own asyncio scheduler in the ingestor (`app/ingest/jobs.py`) | Ingestion schedules only; the HLD scheduler container comes with the pipeline |
| React + TS (Vite), MUI, TanStack Query, Zustand, Lightweight Charts, generated API types | Same (React 19, MUI 9, TypeScript 5.9) | TypeScript held at 5.9 because openapi-typescript does not support 7 |
| `app/ingest/` file names (§15) | `nse_filings.py`, `rss.py`, `exchange_data.py` (archives, surveillance, events, corporate actions, indices), `option_chain.py`, `macro.py` (global macro, NSDL, GDELT), `extra_sources.py` (deals, Finnhub, MoSPI), `jobs.py`, `datasets.py` | Grouped by data shape; same responsibilities |
| `config/aliases.yaml`, `config/filing_categories.yaml` | Created; hashed into `config_version` with the main file | |
| Exact dedup keys in Redis (`dedup:*`, 24 h TTL) | Postgres lookup on `url_hash` / `content_hash` over the 24 h before the item's `fetched_at` | A rebuild or replay gives the same result; nothing lost if Redis is flushed |
| SimHash / MinHash near-duplicates | Exact character 5-gram Jaccard over a 24 h in-memory window | A few thousand items a day: exact is cheap and has no false matches from hashing |
| sentence-transformers | fastembed (ONNX runtime), same bge-small model | No PyTorch in the image; fast on the CPU |
| Gatekeeper `fact_merge.py`, `fact_check.py` | Moved | Fact check is `app/llm/grounding.py` and Fact Merge is `Researcher._merge` with the `merge_facts` task, both run by the Researcher: the facts are read there by `extract_event`, so the merge follows it |
| `backtest/`, `eval/` | `app/replay`, `app/metrics`, `app/evaluation`, `app/learning` | Named by what they do |

---

## 13. Open items (§17) affected by the build

| Open item | Finding |
|---|---|
| Confirm access to the additional free sources, especially NSE archives | Checked 2026-12-12: NSE website APIs and archives, NSDL, Yahoo, FRED, GDELT, RBI, SEBI, PIB reachable; BSE returns 403; MoSPI's calendar API refuses automated clients; Moneycontrol RSS frozen |
| NSE participant OI enough to replace Sensibull? | Used in V9 since 2026-12-16: the stock's option chain is the stock-level check, participant OI (FII index futures) only lowers conviction at its own extremes. Judge from the weekly veto-value report once paper trading has enough V9 decisions |
| Kite historical candles adjusted for splits and bonuses? | No longer matters (M13): each action is applied on read only where the stored series still jumps across the ex-date |
| Fyers API limits and terms | Standard plan: 5 requests a second, 50 a minute, 5,000 a day; 1-minute history from 2025. 100-day chunks for 1-minute bars work (first backfill 2026-12-15). Live socket: **100 symbols** on Standard, 5,000 on Prime (checked 2026-12-15); the backup follows the news within 100 |
| Filing-category map | Built from the recorded categories (2026-12-13), 8 more added 2026-12-15 (capacity addition, PIT trading plan, strategic tie-ups, record date updates, debt servicing and ALM statements), then 2 more (open offer public announcement, notice of shareholders meetings), then 5 more on 2026-12-16 (key licenses / regulatory approvals in both NSE forms → regulatory; dividend, guarantees / indemnity / surety → other; NOC / no dues → routine); unmapped ones are counted on the System page until the map covers them |
| Symbol changes | ✅ Applied automatically since 2026-12-15 (`nse_symbol_change`, `repos.symbols`). A rename with a demerger (TATAMOTORS→TMPV, Oct 2025) gives one history with the price step at the demerger, adjusted on read by the corporate-action back-adjustment (M13) |
| Semantic threshold 0.88 | bge-small scores same-event paraphrases 0.81–0.96 and unrelated same-company headlines up to 0.69 (checked 2026-12-13): 0.88 misses some paraphrases; tune on the weekly 50-cluster review (Spec v2 §6) |
| Delay for backfilled news | Source lag is measured per item from day one (News page) |

---

## 14. What's needed from the trader

1. ~~Kite keys~~ (set 2026-12-13); ~~Fyers keys~~ (set 2026-12-15).
2. ~~Finnhub, EIA keys~~ (set 2026-12-13).
3. Daily: **Log in to Kite** on the dashboard before 09:00 IST.
4. ~~Fyers login and candle backfill~~ (1 year, 2026-12-15); ~~NSE archive backfill~~ (3 years, 2026-12-15). Log in to Fyers again only on days a backfill runs.
5. ~~Anthropic API key~~ (set 2026-12-13, LLM live); ~~Telegram bot~~ (set 2026-12-15).

## 15. Suggested next steps

1. **Paper trading**: run the cards on paper until the go-live gates on the Metrics page pass; move to a cloud server only if the paper results justify it.
1a. **Entry modes**: ~~one-year study~~ done; live is follow+guard+confirm since 2026-12-17. Watch the Metrics page's Entry modes section over the paper period and go back to `fixed` (or fixed+confirm) if the cards show more false entries or a lower R per plan. ~~Geo-risk flag flapping~~ fixed (`de668ee`).
2. ~~Off-site backup copy~~ (encrypted to Google Drive after each nightly backup, 2026-12-17). Keep the two passwords from `rclone/RECOVERY-KEYS.txt` in a password manager.
3. ~~Go live on market data~~ (Kite live, 90-day backfill done); ~~Fyers keys and backfill~~ (1 year, 2026-12-15).
4. **Reference gaps**: ~~30-day ADV in `universe`~~, ~~candle back-adjustment from corporate actions~~ (M13); ~~special sessions (Muhurat) in the calendar~~ (M17); ~~price bands~~ (2026-12-16).
5. ~~Gatekeeper (§5.2)~~ done in milestone 4. ~~FinBERT, LLM client, Researcher (S)~~ done in milestone 5a; ~~Quant (T)~~ done in 5b; ~~Global Analyst (market bias)~~ done in 5c; ~~Reaction, Regime~~ done in 5d; ~~strategy layer, vetoes, cards~~ done in 6; ~~delivery (tracker, `explain_card`, Telegram, `/ws/cards`, journal)~~ done in 7; ~~replay and metrics~~ done in 8. ~~card reviews~~ done in 9a; ~~champion and challenger, walk-forward re-fit~~ done in 9b; ~~labelled evaluation set, evidence calibration, alpha decay~~ done in 10; ~~latency budget and realistic fills~~ done in 11; ~~failure handling~~ done in 12; ~~observability, CI, indicator correctness, special sessions~~ done in 14–17. ~~V9 derivative OI veto, Fact Merge~~ done 2026-12-16 / 17: every phase 1 item of the HLD is built. Next: paper trading; label about 50 items a month; map new filing categories as they appear; FinBERT fine-tuning after about 3 months of recorded news and enough labels.
6. ~~Telegram~~ (live 2026-12-15).

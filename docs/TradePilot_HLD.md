# TradePilot — High-Level Design (HLD)

| Item | Value |
|---|---|
| Document | High-Level Design |
| Version | 1.3 |
| Date | 2026-12-12 |
| Based on | TradePilot System Specification v2 (**master** for rules, formulas and thresholds). Source list taken from *TradePilot: AI Trading Co-Pilot Spec*; where the two conflict, Spec v2 wins. |
| Status | Draft for review |

**Change log**

| Version | Date | Changes |
|---|---|---|
| 1.0 | 2026-12-08 | • First draft from Spec v2.<br>• Source catalogue with access method and cost (§5.1.1–5.1.3).<br>• Collector rules: exchange website JSON with RSS fallback, polite polling (§5.1.4).<br>• Trading calendar, corporate actions, index and sector data; new tables.<br>• Kite login reminder.<br>• Monthly budget (§10.1).<br>• Data recording from week 1 and history backfill (§5.1.5).<br>• Entity alias file.<br>• Journal auto-fill from Kite (read-only).<br>• LLM output store for deterministic replay.<br>• Edge validation: baselines, veto counterfactuals, sentiment accuracy target, strategy kill switch (§10.2).<br>• Learning loop: card reviews with root-cause taxonomy, FinBERT fine-tuning, prompt tuning, scheduled re-fits, champion and challenger, trader approval and rollback; tables, endpoints, `learning` module, decision 12 (§10.3).<br>• Small language models: LLM API in v1, no self-hosted SLM (decision 13); v3 distilled event extractor as a challenger with acceptance criteria (§10.3). |
| 1.1 | 2026-12-09 | • Fuzz (askfuzz.ai) recorded as considered and not added.<br>• Earnings-call transcripts from NSE/BSE filings planned for v2 (§5.1.2). |
| 1.2 | 2026-12-10 | • Polling tiers: session, off-hours, weekends and holidays (§5.1, §5.1.4).<br>• Watchlist is informational and does not limit the intraday scan (§7.1).<br>• News triggers an immediate run for the affected tickers (§7.2).<br>• Card explanation generated after the run lock is released (§6.2).<br>• Latency budget with a defined start point and per-stage targets (§10).<br>• Two-phase deployment: local workstation through paper trading, Mumbai VPS only if paper results justify it (§13, decision 14).<br>• Workstation hardware, power backup and network fallback (§13.1); cloud move criteria (§13.2).<br>• Cloud news recorder as a second copy; phase budgets (§10.1); power, network and reboot failures (§11).<br>• FinBERT and embeddings on the GPU at all times, with CPU fallback (§4, §13.1).<br>• Daily schedule for the shared workstation: video generation 16:00–02:00, TradePilot heavy jobs 02:00–06:00 (§13.1).<br>• LLM interface covers every LLM call: eight task methods with caller, trigger, default model, effort, timeout and fallback (§9.2); LLM cost by task (§10.1).<br>• Table of contents.<br>• React dashboard from v1 instead of Streamlit (§4, §5.6, §14, §15, decision 7).<br>• Docker Desktop GPU support replaces the NVIDIA Container Toolkit note (§13.1).<br>• Fyers as a free backup feed and bulk history source; Kite Connect stays the main feed (§5.1.3, §5.1.5, §8.2, §11, decision 15). |
| 1.3 | 2026-12-12 | *Design review response*<br>• Point-in-time data model: four timestamps and timestamp quality per item, append-only cluster versions, `as_of()` read layer, LLM knowledge leakage on backfill (§5.1.6, decision 16).<br>• Evidence model: rule-based event type for exchange filings, fact check on extracted facts, evidence grade calibrated from the labelled set, not from LLM self-reported confidence (§5.3.1, decision 17).<br>• Market reaction features and reaction state (§5.3.2) and market regime label (§5.3.3), logged on every candidate from v1 but not scored until benchmarked (decision 18).<br>• Latency measured to the trade entry, alpha-decay study, realistic backtest fills (§10.0).<br>• Alternative scorers and regime breakdowns in edge validation (§10.2); expected-value ranking as the v3 target (§10.3).<br>• Tables, endpoints, repository layout, failure handling and open items updated. |

---

## Contents

- [1. Purpose and scope](#1-purpose-and-scope)
- [2. System context](#2-system-context)
- [3. Architecture overview](#3-architecture-overview)
  - [3.1 Logical layers](#31-logical-layers)
  - [3.2 Design principles](#32-design-principles)
  - [3.3 Architecture style: modular monolith](#33-architecture-style-modular-monolith)
- [4. Container (deployment-unit) view](#4-container-deployment-unit-view)
- [5. Component design](#5-component-design)
  - [5.1 Ingestion](#51-ingestion)
    - [5.1.1 Source catalogue](#511-source-catalogue)
    - [5.1.2 Additional free sources](#512-additional-free-sources)
    - [5.1.3 Market data source (required, paid)](#513-market-data-source-required-paid)
    - [5.1.4 Collector rules](#514-collector-rules)
    - [5.1.5 Data recording and history backfill](#515-data-recording-and-history-backfill)
    - [5.1.6 Point-in-time data model](#516-point-in-time-data-model)
  - [5.2 Gatekeeper (deduplication)](#52-gatekeeper-deduplication)
  - [5.3 Intelligence layer (agents)](#53-intelligence-layer-agents)
    - [5.3.1 Evidence model](#531-evidence-model)
    - [5.3.2 Market reaction](#532-market-reaction)
    - [5.3.3 Market regime](#533-market-regime)
  - [5.4 Strategy layer](#54-strategy-layer)
  - [5.5 Veto layer (Risk Officer)](#55-veto-layer-risk-officer)
  - [5.6 Delivery](#56-delivery)
- [6. Orchestration (LangGraph)](#6-orchestration-langgraph)
  - [6.1 Graph](#61-graph)
  - [6.2 Graph state](#62-graph-state)
- [7. Key flows](#7-key-flows)
  - [7.1 Pre-market (06:00–09:05 IST)](#71-pre-market-06000905-ist)
  - [7.2 Intraday card generation](#72-intraday-card-generation)
  - [7.3 Card lifecycle](#73-card-lifecycle)
- [8. Data design](#8-data-design)
  - [8.1 Entity relationships](#81-entity-relationships)
  - [8.2 Tables](#82-tables)
  - [8.3 Redis keys and streams](#83-redis-keys-and-streams)
- [9. Interfaces](#9-interfaces)
  - [9.1 REST API (FastAPI)](#91-rest-api-fastapi)
  - [9.2 LLM interface](#92-llm-interface)
- [10. Non-functional design](#10-non-functional-design)
  - [10.0 Latency budget](#100-latency-budget)
  - [10.1 Monthly budget (v1)](#101-monthly-budget-v1)
  - [10.2 Edge validation](#102-edge-validation)
  - [10.3 Learning loop](#103-learning-loop)
- [11. Failure handling](#11-failure-handling)
- [12. Security and compliance](#12-security-and-compliance)
- [13. Deployment](#13-deployment)
  - [13.1 Phase 1: local workstation](#131-phase-1-local-workstation)
  - [13.2 Cloud move criteria](#132-cloud-move-criteria)
- [14. Technology stack](#14-technology-stack)
- [15. Proposed repository layout](#15-proposed-repository-layout)
- [16. Key design decisions](#16-key-design-decisions)
- [17. Open items](#17-open-items)

---

## 1. Purpose and scope

TradePilot is a decision-support system for one intraday trader on NSE. It combines news sentiment and technical indicators, applies risk vetoes, and publishes 0–2 fully planned **Trade Cards** a day. The trader places every order manually.

This HLD describes the system's components, how they interact, its data flows, its data stores, deployment, and how it meets the non-functional requirements. Detailed algorithms (formulas, thresholds) are defined in Spec v2 and are referenced here by section.

**In scope:** ingestion, deduplication, sentiment, indicators, ranking, vetoes, Trade Cards, alerts, journal, backtest and replay.
**Out of scope (v1):** automated order placement, options strategies, multi-user access, US markets.

---

## 2. System context

```mermaid
flowchart LR
    Trader([Trader])
    subgraph External["External systems"]
        NSE[NSE / BSE<br/>filings, VIX, option chain, FII data]
        Kite[KiteConnect<br/>ticks, candles, OI]
        RSS[News RSS<br/>Moneycontrol, ET, Mint, BS, NDTV Profit, Pulse]
        Finnhub[Finnhub / yfinance<br/>global news, indices, FX, commodities]
        Fund[Fundamentals & research<br/>Screener, Trendlyne, Briefing.com,<br/>MarketMojo, Equitymaster]
        Macro[Global macro<br/>Investing.com, Trading Economics]
        Social[Social<br/>StockTwits, X]
        Deriv[Technical & derivative flow<br/>Chartink, TradingView, Sensibull]
        Free[Additional free sources<br/>NSE archives, RBI, SEBI, PIB, NSDL,<br/>MOSPI, FRED, EIA, GDELT, ADRs]
        LLM[LLM API<br/>classification, merge, explanation]
        TG[Telegram Bot API]
        Broker[Broker terminal]
    end
    TP[[TradePilot]]

    NSE --> TP
    Kite --> TP
    RSS --> TP
    Finnhub --> TP
    Fund --> TP
    Macro --> TP
    Social --> TP
    Deriv --> TP
    Free --> TP
    TP <--> LLM
    TP --> TG --> Trader
    TP -- dashboard --> Trader
    Trader -- journal: taken / skipped --> TP
    Trader -- manual orders --> Broker
```

TradePilot never sends orders to the broker. The only link from a Trade Card to a real order is the trader.

---

## 3. Architecture overview

### 3.1 Logical layers

```mermaid
flowchart TB
    subgraph L1["1. Ingestion"]
        A1[Macro collector]
        A2[News & filings collector]
        A3[Market data streamer]
    end
    subgraph L2["2. Gatekeeper (dedup)"]
        B1[Exact match]
        B2[Near-duplicate]
        B3[Semantic cluster]
        B4[Fact Merge]
    end
    subgraph L3["3. Intelligence"]
        C1[Global Analyst<br/>Daily Market Bias]
        C2[Researcher<br/>sentiment S]
        C3[Quant<br/>technical T]
        C4[Reaction + Regime<br/>logged, not scored in v1]
    end
    subgraph L4["4. Strategy"]
        D1[Ranker<br/>0.6·S + 0.4·T]
        D2[Selector]
        D3[Battle plan + sizing]
    end
    subgraph L5["5. Veto"]
        E1[Risk Officer<br/>11 ordered vetoes]
    end
    subgraph L6["6. Delivery"]
        F1[Explainer]
        F2[Trade Card service]
        F3[Alerts]
        F4[Dashboard]
    end
    AUD[(Audit log)]

    A2 --> B1 --> B2 --> B3 --> B4 --> C2
    A1 --> C1
    A3 --> C3
    A3 --> C4
    B4 --> C4
    C4 -. features on every candidate .-> D2
    C1 --> D1
    C2 --> D1
    C3 --> D1
    D1 --> D2 --> D3 --> E1
    E1 -- approved --> F1 --> F2
    E1 -- rejected --> AUD
    F2 --> F3
    F2 --> F4
```

### 3.2 Design principles

1. **LLMs classify, merge and explain; code decides.** Prices, scores, levels, quantities and vetoes are deterministic Python. The LLM never outputs a number used for trading.
2. **One event, one signal.** Sentiment is computed per event cluster, never per article (anti-inflation).
3. **Everything is replayable, point in time.** Every input is stored with the time it became available to TradePilot; any card can be rebuilt from stored data plus the config version, and a replay at time *t* sees only what was available at *t* (§5.1.6).
4. **Measure before scoring.** A new signal (market reaction, regime, evidence quality) is recorded on every candidate first and enters the score only after it beats the current champion out-of-sample (§10.2, §10.3).
5. **Fail safe, not fail open.** If prices, the market bias or the veto chain are unavailable, no card is issued.
6. **"No trade" is a valid output.**
7. **Config over code.** All weights, thresholds and times live in one versioned YAML file.

### 3.3 Architecture style: modular monolith

TradePilot is a **modular monolith**, not a microservice system: one codebase, one PostgreSQL database, strict module boundaries, deployed as a few processes that each play a role.

**Why not microservices**

| Factor | TradePilot | Implication |
|---|---|---|
| Team | 1 developer | No need for independent team deployments |
| Users | 1 trader | No independent scaling needs |
| Load | ~200 stocks, a few thousand news items/day, 0–2 cards/day | One host is enough (§13) |
| Data | News, candles, scores and cards all join on ticker and time | One shared database; no cross-service joins |
| Consistency | A card must match the exact inputs and config it was built from | Local transactions, not distributed calls |
| Operations | One host, one operator | Fewer moving parts is safer |

Microservices would add service discovery, network calls between services, data spread across databases, harder debugging and more deployment work, with no benefit at this scale.

**Processes are roles, not services.** The containers in section 4 run the same package with different entry points:

```
tradepilot (one Python package, one repo, one Postgres)
├─ python -m app.ingest       → ingestor
├─ python -m app.scheduler    → scheduler
├─ python -m app.worker       → pipeline-worker
├─ python -m app.notify       → notifier
└─ uvicorn app.api.main:app   → api
```

They are separated only so that slow work (LLM calls, pipeline runs) never blocks the API or the tick stream. They share code, models and the database, and pass events through Redis streams.

**Module boundaries**

| Module | Owns (tables) | Accessed by other modules via |
|---|---|---|
| ingest | news_item, candle, macro_snapshot, oi_snapshot, instrument, universe, trading_calendar, corporate_action, corporate_event, fundamental_snapshot, participant_oi | Events + read service |
| gatekeeper | event_cluster, event_cluster_version | Events (`clusters.updated`) |
| intelligence | market_bias, event_reaction, sentiment, indicator and regime state | Service functions |
| strategy + veto | pipeline_run, candidate | Service functions |
| cards | trade_card, card lifecycle, strategy_state (kill switch) | Service + events (`cards.new`) |
| journal | journal, performance metrics, baseline_result | Service |
| llm | llm_call | `LLMClient` (§9.2) |
| learning | card_review, model_version, challenger_run, evidence_calibration, alpha_decay_result | Service; publishes approved changes through `config` |
| config | config_version | Service |

Rules:

1. A module never reads or writes another module's tables directly; it calls that module's service or consumes its events. Read services for time-stamped data take an `as_of` time (§5.1.6).
2. No circular imports between modules (enforced with `import-linter` in CI).
3. Each module exposes a small public interface (`service.py`, event schemas); everything else is internal.

**API internal structure (layered)**

```
HTTP / WebSocket
      │
  Routers       app/api/routers/      request/response models (Pydantic), auth, validation
      │
  Services      app/<module>/service.py   business logic, the only cross-module entry point
      │
  Repositories  app/db/repos/          SQL only (SQLAlchemy)
      │
  PostgreSQL / Redis
```

- Routers are thin: no business logic.
- Only repositories touch the database.
- The API never runs the pipeline in-request. Long actions (replay, recompute) are queued for the worker and return `202 Accepted` with a job ID.

**When to extract a service.** Only with a concrete trigger:

| Candidate | Trigger |
|---|---|
| nlp-service | Already separate: FinBERT/embeddings may need a GPU host |
| ingest | Many more markets or sources that need independent scaling |
| Whole system | Multi-user product (which also requires SEBI registration) |

Because module boundaries are already enforced, extraction means moving a module behind an HTTP or queue interface, not rewriting it.

---

## 4. Container (deployment-unit) view

Each application container below is a process role of the same codebase (section 3.3), not an independent service.

```mermaid
flowchart TB
    subgraph VPS["Host: workstation (phase 1) or VPS Mumbai (phase 2), Docker Compose"]
        ING[ingestor<br/>Python, asyncio<br/>pollers + Kite WebSocket]
        WRK[pipeline-worker<br/>LangGraph runtime<br/>agents + strategy + vetoes]
        SCH[scheduler<br/>APScheduler<br/>session clock, jobs]
        API[api<br/>FastAPI REST + WebSocket]
        UI[dashboard<br/>React SPA, served by Nginx]
        BOT[notifier<br/>Telegram]
        NLP[nlp-service<br/>FinBERT + embeddings<br/>GPU inference, CPU fallback]
        PG[(PostgreSQL 16<br/>TimescaleDB + pgvector)]
        RD[(Redis<br/>cache, streams, dedup keys)]
        OBS[observability<br/>Prometheus, Grafana, Langfuse]
    end
    EXT[External APIs]
    LLMX[LLM API]
    TR([Trader])

    EXT --> ING
    ING --> RD
    ING --> PG
    SCH --> WRK
    RD --> WRK
    WRK <--> NLP
    WRK <--> LLMX
    WRK --> PG
    WRK --> RD
    API --> PG
    RD --> API
    UI --> API
    RD --> BOT
    BOT --> TR
    TR --> UI
    ING -.metrics.-> OBS
    WRK -.metrics, traces.-> OBS
```

| Container | Responsibility | Scaling note |
|---|---|---|
| ingestor | All external polling and the Kite tick stream; normalizes and writes raw items and candles | Single instance; one async task per source |
| scheduler | Owns the IST session clock; triggers pre-market jobs, candle-close runs, time-out, EOD | Single instance (leader) |
| pipeline-worker | Runs the LangGraph pipeline: dedup, agents, ranking, vetoes, explainer | Can run 2 replicas consuming Redis streams |
| nlp-service | Local FinBERT sentiment and sentence embeddings | GPU (CUDA) on the workstation, CPU fallback; batch inference. On a CPU-only VPS (phase 2), CPU (§13) |
| api | REST for cards, journal, config, audit; WebSocket for live card push | Stateless |
| dashboard | React single-page app: static build served by Nginx, which also proxies `/api` and `/ws` to the api container | Stateless |
| notifier | Telegram alerts on new/changed cards and system health | Stateless |
| PostgreSQL | System of record: news, clusters, candles, candidates, cards, journal | Daily backup |
| Redis | Live LTP and indicator state, 24 h dedup keys, event streams between containers | Persistence on (AOF) |
| observability | Metrics, dashboards, LLM traces, alert rules | — |

---

## 5. Component design

### 5.1 Ingestion

| Collector | Sources | Interval | Output |
|---|---|---|---|
| Filings | NSE/BSE corporate announcements: website JSON (primary), official RSS (fallback; §5.1.4) | JSON: 15 s in session, 5 min otherwise; RSS: 60 s in session, 5 min otherwise (tiers in §5.1.4) | `news_item` (source_type = filing) |
| News | RSS (Moneycontrol, ET Markets, Mint, Business Standard, NDTV Profit, Zerodha Pulse), Finnhub; Reuters / Bloomberg via licensed feed (v3) | 60 s in session, 5 min off-hours, 15 min on weekends and holidays (§5.1.4) | `news_item` |
| Policy | RBI, SEBI, PIB (RSS) | 5 min | `news_item` (source_type = policy) |
| Research | Briefing.com, MarketMojo, Equitymaster | 15 min | `news_item` (source_type = research) |
| Social (optional) | StockTwits / X official API | 5 min | `news_item` (low weight) |
| Macro | S&P/Nasdaq futures, Brent, Gold, DXY, USD/INR, US 10Y, India VIX, GIFT Nifty, FII/DII; NSDL FPI flows; US-listed ADRs of Indian stocks (overnight); FRED (US 10Y, DXY, Fed rate); EIA crude inventories; MOSPI releases (CPI, IIP, GDP); GDELT geopolitical events; economic calendar (Investing.com, Trading Economics) | 5 min / daily | `macro_snapshot` |
| Fundamentals | Screener.in, Trendlyne (consensus estimates, fundamentals) | Daily | `fundamental_snapshot` |
| Market data | KiteConnect WebSocket ticks for universe stocks, their current-month futures, **Nifty 50, Nifty Bank and the NSE sector indices** (IT, Bank, Auto, Pharma, FMCG, Metal, Energy, Realty, PSU Bank, Financial Services); REST historical candles; futures quotes with OI | Streaming | Redis LTP, `candle` (1/5/15 min, daily) |
| Derivatives | NSE option chain; Sensibull (OI confirmation) | 3 min | `oi_snapshot` |
| Participant OI | NSE archives: participant-wise OI (FII, DII, Pro, Client) | Daily, after close | `participant_oi` |
| EOD archives | NSE archives: cash and F&O bhavcopy, delivery %, bulk and block deals | Daily, after close | `candle` (daily), `news_item` (deals) |
| Screeners | Chartink (technical scans) | 5 min | candidate hints |
| Reference | Instrument master, F&O list, F&O ban list and MWPL usage, ASM/GSM surveillance lists, price bands, 30-day ADV; NSE index constituent files (sets each stock's sector and sector index) | Daily 06:00 | `instrument`, `universe` |
| Trading calendar | NSE trading holidays and special sessions (e.g. Muhurat trading) from NSE's holiday list and circulars | Yearly, re-checked weekly | `trading_calendar` |
| Corporate actions | NSE corporate actions: splits, bonuses, dividends, rights | Daily 06:00 | `corporate_action`; adjusts stored candles (§5.1.4) |
| Corporate events | NSE event calendar (results dates, board meetings) | Daily 06:00 | `corporate_event` |

#### 5.1.1 Source catalogue

The full list of 21 websites named in *TradePilot: AI Trading Co-Pilot Spec*, grouped by role. Every source must pass the licensing rule in §12: a source marked **access to confirm** is not ingested until an official API, RSS feed, export or licence is in place.

Cost is what TradePilot would pay for data access, not for reading the website. Prices for Screener.in, Trendlyne, Trading Economics and X come from late-2026 vendor pages and reviews; the rest are expected and not yet checked. Confirm on each vendor's pricing page before paying.

| # | Group | Source | URL | Role in TradePilot | Access method | Cost |
|---|---|---|---|---|---|---|
| 1 | Regulatory & fundamental | NSE India | nseindia.com | Filings, option chain, India VIX, FII/DII; primary trigger | Website JSON (unofficial, primary) with official RSS fallback (§5.1.4) | **Free** |
| 2 | Regulatory & fundamental | BSE India | bseindia.com | Filings and announcements; primary trigger | Website JSON (unofficial, primary) with official RSS fallback (§5.1.4) | **Free** |
| 3 | Regulatory & fundamental | Screener.in | screener.in | Fundamentals | Excel/CSV export (Premium); no API, manual or semi-manual | **Paid:** ₹4,999/year incl. GST |
| 4 | Regulatory & fundamental | Trendlyne | trendlyne.com | Consensus estimates for earnings surprise | No REST API; MCP connector for AI assistants only (Pro: 400 calls/day, 2,000/month) | **Paid:** ₹299/month (Pro), ₹499/month (Max); Enterprise on request |
| 5 | News & sentiment | Moneycontrol | moneycontrol.com | Market news | RSS | **Free** |
| 6 | News & sentiment | ET Markets | economictimes.indiatimes.com/markets | Market news | RSS | **Free** |
| 7 | News & sentiment | Live Mint | livemint.com | Market news | RSS | **Free** |
| 8 | News & sentiment | Bloomberg | bloomberg.com | Wire news | Licensed feed only, Terminal or B-PIPE (v3) | **Paid:** enterprise licence, thousands of USD/month |
| 9 | News & sentiment | Reuters | reuters.com | Wire news | Licensed feed only, via LSEG (v3); free RSS ended in 2020 | **Paid:** enterprise licence, price on request |
| 10 | News & sentiment | Zerodha Pulse | pulse.zerodha.com | Aggregated headlines; coverage backstop | No official feed; pull the original publishers' RSS instead | **Free** |
| 11 | News & sentiment | NDTV Business | ndtv.com/business | Market news | RSS | **Free** |
| 12 | Professional research | Briefing.com | briefing.com | Professional confirmation before final sentiment score | Subscription website; data feeds licensed to institutions; access to confirm | **Paid:** subscription; feed price on request |
| 13 | Professional research | MarketMojo | marketmojo.com | Stock research and ratings | No public API; access to confirm | **Freemium** website; no data access offered |
| 14 | Professional research | Equitymaster | equitymaster.com | Stock research | No public API; access to confirm | **Freemium** website; no data access offered |
| 15 | Global macro | Investing.com | investing.com | Global indices, commodities, FX, economic calendar | No official API; blocks bots; access to confirm | **Free** website; no data access offered |
| 16 | Global macro | Trading Economics | tradingeconomics.com | Economic indicators and calendar | Official API; no free API tier; calendar API needs Enterprise | **Paid:** $199/month Standard (500 requests), $399/month Professional (5,000 requests); about 25% less billed yearly |
| 17 | Social | StockTwits | stocktwits.com | Retail sentiment (low weight) | Official API closed to new registrations; enterprise data via sales | **Paid:** price on request |
| 18 | Social | X (Twitter) | x.com | Retail sentiment (low weight) | Official API, pay-per-use | **Paid:** about $0.005 per post read (≈ $150/month at 1,000 reads/day) |
| 19 | Technical & derivative | Chartink | chartink.com | Technical screener scans | No API; access to confirm | **Freemium** website; no data access offered |
| 20 | Technical & derivative | TradingView | tradingview.com | Reference for indicator accuracy (±0.5%, §11) | Manual reference; not ingested | **Free** (manual use) |
| 21 | Technical & derivative | Sensibull | sensibull.com | OI confirmation for the derivative veto | No public API; access to confirm. Fallback: NSE option chain and participant-wise OI (§5.1.2) | **Freemium** website; no data access offered |

Summary: 8 free (NSE, BSE, Moneycontrol, ET Markets, Mint, Zerodha Pulse, NDTV, TradingView as a manual reference), 8 paid, and 5 freemium or free websites with no data access (MarketMojo, Equitymaster, Investing.com, Chartink, Sensibull).

Priority rules (from the Co-Pilot spec):

- NSE/BSE are the primary source of raw data triggers.
- Briefing.com and Sensibull act as professional confirmation filters before a final sentiment score is set.
- Indicators (VWAP, RSI, EMA, ATR) are computed in-house from KiteConnect candles; no website supplies indicator values.

#### 5.1.2 Additional free sources

Free sources that are not among the 21 above. They fill two gaps in the catalogue: a free replacement for Sensibull's OI confirmation, and free official policy and global macro data. Access methods are listed as expected; each is confirmed when its collector is built. **All 16 are free**: no subscription is needed, though FRED, EIA and Finnhub require a free API key. Business Standard, Finnhub and yfinance were already used by the collectors in §5.1 and are listed here so the catalogue is complete.

Free sources in total: 8 in §5.1.1 plus 16 here = 24. Of those, 22 are collected automatically; TradingView is a manual reference only, and Zerodha Pulse has no feed of its own.

| # | Group | Source | URL | Data | Role in TradePilot | Access method |
|---|---|---|---|---|---|---|
| 22 | Exchange data | NSE archives | nsearchives.nseindia.com | Cash and F&O bhavcopy, participant-wise OI (FII, DII, Pro, Client), delivery %, bulk and block deals | Participant OI feeds the derivative veto (free replacement for Sensibull); bhavcopy reconciles daily candles | Free daily CSV/ZIP downloads |
| 23 | Exchange data | NSE F&O ban list and MWPL | nseindia.com | Stocks in the F&O ban period; market-wide position limit usage | F&O ban veto; warns when a stock nears the limit | Free daily file |
| 24 | Exchange data | NSE/BSE surveillance lists (ASM / GSM) | nseindia.com, bseindia.com | Stocks under additional or graded surveillance | Surveillance veto (higher margins, price-band risk) | Free daily publication |
| 25 | Exchange data | NSE event calendar | nseindia.com | Upcoming results dates and board meetings | Event-risk veto: block or flag stocks with results due the same day | Free |
| 26 | Flows | NSDL FPI data | fpi.nsdl.co.in | Daily foreign investor flows into equity and debt | Daily Market Bias input; more detail than NSE's provisional FII figures | Free web reports |
| 27 | Policy | RBI | rbi.org.in | Rate decisions, monetary policy, liquidity | Macro-tagged news; market-wide events | RSS |
| 28 | Policy | SEBI | sebi.gov.in | Circulars; orders against companies | Company-level negative events; regulatory changes | RSS |
| 29 | Policy | PIB | pib.gov.in | Government policy, PLI schemes, duties and tariffs | Sector-level news | RSS |
| 30 | Economic data (India) | MOSPI | mospi.gov.in | CPI, IIP and GDP releases and release dates | Daily Market Bias; event days | Free website |
| 31 | Global macro | US-listed ADRs (INFY, WIT, HDB, IBN, RDY) | via yfinance or Finnhub | Overnight US prices of Infosys, Wipro, HDFC Bank, ICICI Bank, Dr Reddy's | Pre-open signal for those stocks | Free (yfinance / Finnhub free tier) |
| 32 | Global macro | FRED (Federal Reserve Bank of St. Louis) | fred.stlouisfed.org | US 10Y yield, dollar index, Fed funds rate | Daily Market Bias | Free API key |
| 33 | Global macro | US EIA | eia.gov | Weekly crude oil inventories | Crude-sensitive sectors (OMCs, paints, airlines) | Free API key |
| 34 | Global events | GDELT | gdeltproject.org | Global news events with tone scores, updated every 15 min | Geopolitical risk-off detection for the macro veto | Free |
| 35 | News | Business Standard | business-standard.com | Market and company news | Market news | RSS |
| 36 | Global news & macro | Finnhub (free tier) | finnhub.io | General market news, economic calendar, global quotes; company news mostly US | Global news context; economic calendar for event risk; ADR prices | Free API key (about 60 calls/min) |
| 37 | Global macro | yfinance | Yahoo Finance via the `yfinance` Python library | S&P 500 and Nasdaq futures, crude, gold, DXY, USD/INR, ADR prices | Daily Market Bias inputs | Free, but unofficial wrapper (personal use; can break without notice). Finnhub is the fallback |

Which veto each new source feeds (§5.5):

| Veto | Source |
|---|---|
| V3 Macro / Risk-off | GDELT, FRED, NSDL FPI flows |
| V5 Event risk | NSE event calendar, MOSPI and RBI policy dates |
| V7 Circuit / F&O ban / surveillance | NSE F&O ban list and MWPL, ASM/GSM lists |
| V9 Derivative OI | NSE participant-wise OI (with the NSE option chain) |

Considered and not added: Alpha Vantage (free tier about 25 requests a day), Google News RSS (unclear terms for automated use; duplicates existing RSS), Reddit (paid, restricted API), Forex Factory (no API; Finnhub covers the calendar), Fuzz (askfuzz.ai: AI research assistant for Indian markets; no API, export or RSS; terms allow personal use only and forbid commercial use without consent and training ML models on its output; builds answers from filings and news TradePilot already collects. Useful to the trader as a manual research tool, for example in card reviews, but not as a source).

**Planned source (v2): earnings-call transcripts.** Listed companies upload earnings-call transcripts and audio recordings to the exchanges, so they arrive through the NSE/BSE filings collector at no extra cost. Management commentary (guidance, margin outlook, order book, capex) often moves a stock on the next session, and TradePilot does not use it yet.

| Item | Design |
|---|---|
| Source | NSE/BSE corporate announcements, filtered to transcript and call-recording filings (PDF) |
| Processing | PDF text extraction; the LLM extracts guidance changes, management tone and key numbers into a `management_commentary` event; numbers are checked against the transcript text (grounding check) |
| Timing | Transcripts usually appear hours to days after the call, so they feed next-session sentiment and the pre-market watchlist, not same-day cards |
| Sentiment | New event type `management_commentary` with its own materiality rule; credibility 1.0 (exchange filing) |
| Phase | v2, after paper trading starts; audio transcription is out of scope (transcripts only) |


#### 5.1.3 Market data source (required, paid)

The free sources in §5.1.1 and §5.1.2 cover news, filings, policy, macro and vetoes, but not live market data. Every card needs news and technicals to agree, and technicals need intraday candles, so this source is required: without it no card can be issued.

| # | Group | Source | URL | Data | Role in TradePilot | Access method | Cost |
|---|---|---|---|---|---|---|---|
| 38 | Market data | KiteConnect (Zerodha) | kite.trade | Live ticks (WebSocket); 1/5/15-min and daily candles; historical candles (2+ years); futures quotes with OI; instrument master | Prices, volume and OI for the Quant agent and indicators (VWAP, RSI, EMA, ATR); live LTP for card tracking; backtest candles | Official API with the `kiteconnect` SDK; daily login to refresh the access token | **Paid:** ₹500/month per API key, live and historical data included |

Notes:

- The free Kite Connect **Personal** plan places orders and reads positions but has **no market data**, so it cannot be used.
- From November 2026, paid users who generate at least ₹500 of brokerage in a calendar month receive ₹500 of developer credits, which renew the next month's subscription. A Kite forum reply quotes ₹2,000 for the same benefit; confirm the threshold with Zerodha.
- Kite data is for the trader's own use. Exchange data-vending rules forbid redistributing it, which matches the single-user scope (§12).
- Alternatives if Zerodha is not used: Angel One SmartAPI and Fyers reportedly offer free live and historical data to their account holders; Dhan charges about ₹499/month for live data. Each requires a trading account with that broker and a new adapter in `app/ingest/`.

**Backup feed: Fyers (decision 15, §16).** Kite Connect is the main market data source. Fyers API v3, free for Fyers account holders, is added as a backup feed and a bulk history source:

| Role | Source |
|---|---|
| Live ticks, candles, futures OI, instrument master, journal sync | **Kite Connect** (main) |
| Live ticks and futures OI when the Kite WebSocket is down | **Fyers** WebSocket (backup, §11) |
| Bulk historical minute candles for backfill and backtests (§5.1.5) | **Fyers** (free, more generous rate limits); Kite historical used as a cross-check |

- Both brokers sit behind one market-data adapter interface in `app/ingest/` (`kite_stream.py`, `fyers_stream.py`), so the pipeline never knows which feed is live.
- Each instrument stores its Fyers symbol (for example `NSE:RELIANCE-EQ`) next to its Kite token; the mapping is built daily from both instrument masters.
- Every candle records its `source`; reports and backtests can tell Kite-built and Fyers-built candles apart.
- Fyers needs a free Fyers account and its own daily login. The login is optional: on days without a valid Fyers session, there is no backup and the Kite rules in §11 apply alone.
- Fyers is chosen as the backup, not the main feed, because Kite Connect has the stronger record for live-data reliability, while Fyers is best known for free historical data; community reports mention WebSocket subscription and authentication issues on Fyers, so its adapter needs robust reconnect handling.
- Build order: Kite first; the Fyers adapter is added once the pipeline works.

Source count: 24 free (22 collected automatically) plus 1 paid required source, KiteConnect. Estimated data cost for v1: ₹500/month, possibly offset by developer credits.

#### 5.1.4 Collector rules

Responsibilities common to all collectors:

- Normalize to a common schema; store `published_at`, `fetched_at`, `available_at` and `ts_quality` (UTC; §5.1.6).
- **Exchange filing category.** NSE and BSE announcements carry a category or subject (e.g. "Financial Results", "Board Meeting", "Award of Order"). The collector stores it as `source_category`; `config/filing_categories.yaml` maps it to an event type, so the event type of a filing is set by rule, not by the LLM (§5.3.1).
- Entity linking: alias table (company names → NSE symbol), LLM fallback for ambiguous items. Items with no universe ticker and no macro tag are dropped. The alias table is a versioned file, `config/aliases.yaml`, built from the Kite instrument master and NSE company names (legal name, short name, common abbreviations such as "RIL"), with aliases suggested by the LLM and approved by hand. New aliases found by the LLM fallback are queued for review, never added automatically.
- Publish new item IDs to the Redis stream `news.raw`.
- Health: three consecutive failures mark the source **stale** and raise an alert. Exchange sources are not health-checked on holidays or outside their publishing hours.

**Exchange website JSON with RSS fallback (decision 11, §16).** NSE and BSE filings are polled from the exchanges' website JSON because it is the fastest route (15 s in session). This JSON is not an official, documented API; using it is an accepted risk and an exception to the licensing rule in §12, limited to NSE and BSE.

- The official RSS feed for the same announcements is polled in parallel every 60 s. The gatekeeper's exact-match step removes the duplicates.
- If the JSON fails 3 times in a row, or returns 401, 403 or 429, the collector stops polling it, relies on RSS, raises an alert and retries the JSON after a 15-minute cool-off.
- The NSE option chain uses the same JSON rule. It has no RSS equivalent: while it is unavailable, the derivative OI veto uses KiteConnect futures OI only.

**Polite polling.** Every collector follows the same rules, set per source in `tradepilot.yaml`:

- Never poll faster than the source's configured interval; at most one request at a time per host.
- Exponential backoff with jitter on errors; honour `Retry-After` and HTTP 429.
- Use conditional requests (`ETag`, `If-Modified-Since`) for RSS feeds.
- Identify with a generic, honest user agent; respect robots.txt and each site's terms; never fetch paywalled pages.
- NSE needs a browser-style session cookie: obtain it from the home page and refresh it on expiry, not on every request.
- Each source has a daily request budget; exceeding it raises an alert.

**Polling tiers.** News only produces cards during the session, so collectors poll fast only when it matters. The scheduler sets the tier from the IST clock and `trading_calendar`; each collector's interval per tier is set in `tradepilot.yaml`.

| Tier | When (IST) | Filings JSON | Filings RSS | Media news RSS, Finnhub |
|---|---|---|---|---|
| Session | 08:00–16:00 on trading days | 15 s | 60 s | 60 s |
| Off-hours | Outside 08:00–16:00 on trading days | 5 min | 5 min | 5 min |
| Weekend / holiday | Saturdays, Sundays and NSE holidays | 5 min | 5 min | 15 min |

- Filings stay at 5 min on weekends and holidays because companies sometimes announce results and board decisions on non-trading days.
- Slower tiers lose no items: RSS feeds keep their recent entries, and conditional requests make unchanged feeds cheap. The tiers reduce request load and the risk of being rate-limited, not coverage.
- Policy, research, social and macro collectors keep their fixed intervals in §5.1.

**Trading calendar.** The scheduler reads `trading_calendar` before every job. On a holiday it runs overnight news ingest only: no market data, pipeline runs or cards. Special sessions (e.g. Muhurat trading) are marked in the calendar; cards are off in them by default.

**Corporate action adjustment.** On a split or bonus ex-date, stored candles before that date are back-adjusted (prices ÷ ratio, volume × ratio) so ATR, gap %, previous close and 30-day ADV stay continuous; the adjustment factor is stored and raw candles are kept for audit. Dividends do not adjust prices, but the ex-date is flagged so gap % excludes the dividend. A stock that opens more than 15% from the previous close with no recorded corporate action is excluded for the day and an alert is raised.

#### 5.1.5 Data recording and history backfill

The free news sources have no history: RSS only shows recent items. The full-pipeline backtest (Spec v2 §14.1) replays recorded days, and walk-forward fitting needs at least 5 months of data (fit on 4, test on 1). Without history, the 0.6 / 0.4 weights cannot be fitted or tested.

- **Record from week 1.** The ingestor, the news and filings collectors, and the candle store are deployed first, before the pipeline is built, and run continuously, with the point-in-time model (§5.1.6) in place from the first day. Every day not recorded is a day that can never be backtested.
- **Backfill from free sources:**

| Data | Source | History available |
|---|---|---|
| Filings | NSE and BSE announcement archives | Several years |
| Global and Indian news events | GDELT | Since 2015 (headline, URL, tone; no article body) |
| Candles | Fyers historical API (bulk), KiteConnect historical API (cross-check) (§5.1.3) | 2+ years of minute candles |
| Daily prices, delivery, participant OI | NSE archives (bhavcopy, participant-wise OI) | Several years |
| Macro | FRED, yfinance | Decades |

- Backfilled items are stored with `source_type = backfill` and the archive's original timestamp as `published_at`. The best available time is used: the exchange dissemination time for filings (`ts_quality = exchange_exact`), GDELT's `DATEADDED` for GDELT events (15-minute resolution, `ts_quality = feed`). Where no such time exists, `fetched_at` is set to `published_at` plus a configured delay (default 5 min) and `ts_quality = backfill_assumed`. Reports show results that rely on `backfill_assumed` items separately (§5.1.6).
- **Fitting schedule:** with backfill, a first technical-plus-filings fit is possible at the end of the build. A fit that includes media news needs about 5 months of recorded RSS data, so the first media-news weights are fitted during paper trading, not before it.

#### 5.1.6 Point-in-time data model

Historical market data and historical news are not equivalent: a backtest must use only what TradePilot could have known at each decision time. A company that announces results at 11:30 must not influence a 10:30 decision, and an article must count from when the collector could have seen it, not from its publication time. This model is in place **before recording starts** (§5.1.5), because history recorded without it cannot be repaired later.

**Four timestamps per item.** Every `news_item` stores:

| Field | Meaning |
|---|---|
| `published_at` | Time the source says it published the item |
| `fetched_at` | First time TradePilot stored the item (first seen) |
| `processed_at` | Time the item finished dedup, entity linking and FinBERT, and reached a cluster |
| `available_at` | Time the item may first be used by a decision: `processed_at` live; for backfill, `fetched_at` (the assumed first-seen time) plus the measured p50 processing time |
| `ts_quality` | How reliable `published_at` is: `exchange_exact`, `feed` (source feed timestamp), `inferred` (parsed from page text or missing time zone), `backfill_assumed` |

Market data follows the same rule: a candle is available at its close time plus the measured ingest delay, never at its open time; daily data (bhavcopy, participant OI, delivery) is available at its publication time, not at the date it describes.

**Append-only cluster versions.** `merge_facts` and new sources change a cluster over time. Instead of updating `event_cluster` in place, each change writes a row to `event_cluster_version` (facts, event type, direction, materiality, novelty, evidence grade, `available_at`). `event_cluster` keeps only the identity and a pointer to the latest version. A replay at 10:30 sees the 10:30 version, not the facts added at 11:45.

**One point-in-time read layer.** `app/core/pit.py` provides `as_of(t)`: every read of news, cluster versions, candles, reactions and daily data in the pipeline filters `available_at ≤ t`. Live runs use the current clock; replays use the simulated clock. Strategy, veto and agent code reads only through the module read services, which call `as_of`; an `import-linter` rule and a CI test (a replay with a planted future item must not change any score) enforce it.

**Other point-in-time inputs.** Universe membership, F&O ban list, surveillance stages, aliases (`config/aliases.yaml` is versioned) and config are all read as of the decision date. Corporate-action adjustment (§5.1.4) uses only actions announced before the decision date.

**LLM knowledge leakage.** An LLM may already know how a past event turned out (e.g. "shares fell 12% after the results"), which leaks the outcome into a replay of backfilled news. For items published before the training cutoff of the model in use, `extract_event` results are flagged `pre_cutoff`; backtests on that period are reported twice, with LLM extraction and FinBERT-only, and the go-live gates (§10.2) use the FinBERT-only result or recorded live data. The training cutoff of each pinned model is stored in `config`.

### 5.2 Gatekeeper (deduplication)

```mermaid
flowchart LR
    IN[news.raw] --> X{Exact hash<br/>URL / headline<br/>seen in 24 h?}
    X -- yes --> DROP[Drop]
    X -- no --> N{SimHash / MinHash<br/>Jaccard ≥ 0.80?}
    N -- yes --> ATT1[Attach as duplicate source]
    N -- no --> S{Embedding cosine ≥ 0.88<br/>same ticker, 6 h?}
    S -- yes --> ATT2[Attach as new source]
    S -- no --> NEW[Create new cluster]
    ATT2 --> FM[Fact Merge<br/>LLM]
    NEW --> FM
    ATT1 --> OUT
    FM --> OUT[clusters.updated]
```

- Exact keys live in Redis with a 24 h TTL; embeddings live in pgvector (HNSW index).
- Fact Merge runs only when a joining source adds new facts; output is the canonical event (headline, event type, facts with source attribution). Every change to a cluster is written as a new `event_cluster_version` (§5.1.6), and every fact passes the fact check in §5.3.1 before it is stored.
- Syndicated copies count as one source. Clusters started by social media are held until a news or exchange source confirms them.

### 5.3 Intelligence layer (agents)

| Agent | Trigger | Inputs | Output | Implementation |
|---|---|---|---|---|
| Global Analyst | 08:45, 11:00, 13:00, and on a macro-tagged cluster | `macro_snapshot`, macro clusters | `market_bias` (Bullish / Neutral / Bearish / Risk-off) | Weighted rules (Spec §7.6) + LLM flag for geopolitical risk-off |
| Researcher | `clusters.updated` | Canonical event | Event JSON (type, direction, materiality, novelty, facts); evidence grade (§5.3.1); updated S per ticker | Event type of filings by rule (§5.1.4); FinBERT first pass + LLM structured extraction; fact check and evidence grade in code; S formula in code (Spec §7.4) |
| Quant | 5-min candle close; on demand for a ticker | Candles, ticks, OI | Indicators and T per ticker | Vectorized pandas/numpy (Spec §8) |
| Reaction | `clusters.updated`; each 1-min and 5-min candle close while an event is less than 3 h old | Cluster, candles, sector index, Nifty | Reaction features and reaction state per (cluster, ticker) (§5.3.2) | Vectorized pandas/numpy; no LLM |
| Regime | Each pipeline run | Nifty, India VIX, breadth, active events | Regime label (§5.3.3) | Rules in code |

S decays continuously (half-life 120 min), so the Researcher stores cluster components and S is recomputed at read time.

#### 5.3.1 Evidence model

LLMs link entities, extract events, merge facts and flag geopolitical risk. Schema validation and deterministic replay make those outputs consistent and auditable, but not correct. The evidence model limits how far an LLM error can travel into a card.

**Less work for the LLM**

- **Event type of exchange filings by rule.** The exchange category (§5.1.4) sets the event type; the LLM only reads direction, materiality and facts. The LLM sets the event type only for media news and for filings whose category maps to `other`.
- **Structured results where available.** Where a results filing includes the exchange's structured financial data (XBRL), revenue, profit and margins are parsed from it, not extracted by the LLM.
- **Fact check.** Every number in `extract_event` and `merge_facts` output must appear in the source text of a news item in the cluster (same grounding rule as §5.6). A fact that fails is dropped and counted; a cluster whose material fact fails cannot reach grade A.
- **Pinned models.** Each LLM task uses an exact model version, stored in `config_version`. A provider model change is a challenger like any other change (§10.3) and must pass the evaluation in §10.2 before use.

**Evidence attributes per cluster version.** These are computed in code, never taken from the LLM's own confidence:

| Attribute | Source |
|---|---|
| Source tier | Best source in the cluster: exchange filing / regulator, wire, media, research, social |
| Independent sources | Count of distinct publishers; syndicated copies count once (§5.2) |
| Entity confidence | Alias-table match (exact, alias) or LLM fallback |
| Event-type origin | Rule (filing category) or LLM |
| Model agreement | FinBERT and the LLM agree on direction (yes / no) |
| Fact check | Passed / some facts dropped / material fact failed |
| Reaction state | From §5.3.2: confirming, contradicting, priced-in, unreacted |
| Calibrated confidence | Looked up in `evidence_calibration` (below) |
| **Evidence grade** | **A, B or C** (rules below) |

**Calibration, not self-reported confidence.** `evidence_calibration` holds, for each combination of source tier × event-type origin × model agreement, the measured direction accuracy, event-type accuracy and entity accuracy on the labelled set (§10.2), with the number of items behind each figure. That accuracy is the confidence. Cells with fewer than 30 items fall back to the next coarser cell. When the labelled set passes about 1,000 items, the table is replaced by isotonic calibration fitted on it. The table is rebuilt with every evaluation run and is part of `config_version`.

**Evidence grade (defaults in `tradepilot.yaml`)**

| Grade | Rule | Effect |
|---|---|---|
| A | Exchange filing or regulator source, entity matched by alias, fact check passed, calibrated direction accuracy ≥ 85% | Normal |
| B | Not A, calibrated direction accuracy ≥ 70%, no material fact failed | Conviction capped at Medium |
| C | Anything else, including LLM-linked entities not yet confirmed and direction disagreement between FinBERT and the LLM on a media-only cluster | Contributes to S for reporting but cannot produce a card |

The grade is applied by the Selector (§5.4) and shown on the card. Grade thresholds are fitted during paper trading from candidate outcomes by grade.

#### 5.3.2 Market reaction

Positive news does not always mean a buying opportunity: the stock may already have rallied in anticipation, or the market may ignore or reject the news. The Reaction component measures how the price has responded to each event, so the system can tell the difference.

**Features per (cluster, ticker)**, computed point-in-time (§5.1.6) from the cluster's first `available_at`:

| Feature | Definition |
|---|---|
| Pre-event drift | Return over the 5 trading days and the 60 min before `published_at`, in ATR units, net of Nifty |
| Post-event abnormal return | Return since `published_at`, relative to Nifty and to the stock's `sector_index`, in ATR units |
| Relative volume | Volume since `published_at` ÷ the 20-day average volume for the same time of day |
| Gap % | Open vs previous close, for events published outside the session (§5.1.4 rules on dividends apply) |
| Relative strength | Stock return vs sector index over the session so far |
| VWAP position | Price vs session VWAP, in ATR units |

**Reaction state** (thresholds in `tradepilot.yaml`, tuned in paper trading):

| State | Rule (for a positive event; mirrored for negative) |
|---|---|
| `priced_in` | Pre-event drift or gap already exceeds the priced-in limit (Spec v2) in the direction of the news |
| `confirming` | Abnormal return in the direction of the news and relative volume ≥ 1.5 |
| `contradicting` | Abnormal return against the news beyond a threshold, with relative volume ≥ 1.5 |
| `unreacted` | None of the above yet |

**Use in v1.** The features and the state are stored on every candidate. The state feeds the existing priced-in limit and the evidence grade; it does **not** enter the score. Alternative scorers that use it are benchmarked first (§10.2) and can reach the live score only as a challenger (§10.3). In v3 the reaction features are inputs to the success-probability model, which ranks by expected value (§10.3).

#### 5.3.3 Market regime

The best weighting of news and chart may differ between a trending market, a sideways one, a high-volatility one and an event-driven one. Before any regime-specific parameters exist, TradePilot records the regime so the question can be answered from data.

| Regime | Rule (defaults in `tradepilot.yaml`) |
|---|---|
| `risk_off` | Market bias is Risk-off, or India VIX up ≥ 15% on the day |
| `high_vol` | India VIX above its 1-year 80th percentile |
| `trending` | Nifty ADX(14, 15-min) ≥ 25 and price on the trend side of the 20 EMA |
| `range` | Otherwise |

A boolean `event_day` is stored next to the label when a high-materiality market-wide event (RBI policy, budget, major global shock) is active.

**Use in v1.** The label is stored on every `pipeline_run` and candidate, and every backtest and weekly report is broken down by regime (§10.2). It does not change the score. The existing market bias and "Directionless market" veto already cover the extreme cases. Regime-specific parameters are limited to 2–3 regimes and introduced only through the conditions in §10.3.

### 5.4 Strategy layer

| Component | Responsibility |
|---|---|
| Ranker | Score = 0.6·S + 0.4·T for every ticker with a non-zero S. Unchanged in v1: it is the starting hypothesis, benchmarked against alternatives (§10.2) |
| Selector | Applies minimums (S ≥ 0.30 and T ≥ 0.20 for Long; mirror for Short); drops grade C evidence and caps grade B at Medium conviction (§5.3.1); picks top N Long and bottom N Short; skips stocks stopped out today |
| Battle planner | Setup (pullback or breakout), entry zone, SL, TP1, TP2, validity (Spec §9.3) |
| Sizer | Quantity from capital × risk% ÷ R, capped by margin and liquidity (Spec §9.4) |
| Conviction | High / Medium / Low (Spec §9.2), then capped by the evidence grade |

Every candidate stores its reaction features and state (§5.3.2), regime (§5.3.3) and evidence grade (§5.3.1), whether it is selected or not. The scores of the alternative scorers (§10.2) are computed in replay from these stored values, so no alternative needs to run live to be tested.

### 5.5 Veto layer (Risk Officer)

Ordered, short-circuit chain of pure functions. Each returns `pass | reject | modify(size, conviction)` with the values that caused it.

```mermaid
flowchart LR
    C[Candidate] --> V1[Time-out] --> V2[Daily loss limit] --> V3[Macro / Risk-off] --> V4[Directionless market] --> V5[Event risk] --> V6[Liquidity] --> V7[Circuit / F&O ban / surveillance] --> V8[Divergence] --> V9[Derivative OI] --> V10[Bias conflict] --> V11[Plan quality] --> OK[Approved]
    V1 & V2 & V3 & V6 & V7 & V8 & V9 & V11 -. reject .-> AUD[(Audit log)]
```

Every evaluated candidate, approved or not, is written to `candidate` with all veto results.

### 5.6 Delivery

| Component | Responsibility |
|---|---|
| Explainer | One-sentence "Why" from the cluster's facts and the score inputs. A grounding check rejects any number not present in the inputs; a template sentence is the fallback. |
| Trade Card service | Persists the card, publishes `cards.new`, tracks its lifecycle against live prices |
| Card tracker | Moves status New → Triggered → TP1 / TP2 / SL / Expired / Force-exited (15:15) |
| Notifier | Telegram message for new cards, status changes, No-Trade Day, source outages |
| Journal sync | Reads the trader's orders and trades from KiteConnect (read-only) every minute in session and matches them to cards by symbol, direction and time; fills `entry_fill`, `exit_fill`, `pnl` and the order and fill timestamps (`order_ts`, `entry_fill_ts`) automatically, for the latency measurement in §10.0. Unmatched trades are shown for the trader to link or mark as manual. TradePilot still never places, modifies or cancels orders. |
| Dashboard | React app. Today's bias, watchlist, live cards, rejected candidates with reasons, journal, metrics, baselines and veto performance (§10.2), kill-switch status, pending card reviews and challenger proposals (§10.3). Live cards and status changes arrive over `/ws/cards`; each card shows a candle chart with entry zone, SL, TP1 and TP2 marked, the evidence grade, the reaction state and the regime, and a **Seen** button that records `seen_at` (§10.0). |

---

## 6. Orchestration (LangGraph)

### 6.1 Graph

```mermaid
stateDiagram-v2
    [*] --> LoadContext
    LoadContext --> GlobalBias
    GlobalBias --> NoTradeDay: Risk-off
    GlobalBias --> ScoreSentiment: otherwise
    ScoreSentiment --> ComputeTechnicals
    ComputeTechnicals --> Rank
    Rank --> Select
    Select --> Done: no qualifying candidates
    Select --> BattlePlan
    BattlePlan --> Veto
    Veto --> Explain: approved
    Veto --> LogRejection: rejected
    LogRejection --> Done
    Explain --> PublishCard
    PublishCard --> Done
    NoTradeDay --> Done
    Done --> [*]
```

### 6.2 Graph state

```python
class PipelineState(TypedDict):
    run_id: str
    run_ts: datetime  # IST session time of this run
    trigger: Literal["candle_close", "new_cluster", "premarket", "manual", "replay"]
    config_version: str
    as_of: datetime  # point-in-time cut-off for every read (§5.1.6); = run_ts
    market_bias: MarketBias
    regime: Regime  # label + event_day (§5.3.3)
    sentiment: dict[str, float]  # ticker -> S
    evidence: dict[str, Evidence]  # ticker -> grade and attributes of its strongest cluster version (§5.3.1)
    reaction: dict[str, Reaction]  # ticker -> reaction features and state (§5.3.2)
    technicals: dict[str, TechSnapshot]
    candidates: list[Candidate]  # ranked, with battle plans
    veto_results: dict[str, list[VetoResult]]
    cards: list[TradeCard]
    errors: list[str]
```

- Checkpointing to Postgres, so a crashed run resumes or is marked failed.
- Only one live run at a time (Redis lock); a trigger arriving during a run is coalesced into the next one.
- The lock covers scoring, selection, battle plans and vetoes only. An approved card is written as `pending_explanation`, which counts against the daily card limit, and the lock is released. The `explain_card` LLM call and grounding check then run outside the lock, and the card is published. A slow LLM call therefore never delays the next run. If the explanation fails or times out (8 s), the template sentence is used.
- The same graph runs in **replay mode** with a simulated clock and stored data, which is how backtests and regression tests work. Every read in a run goes through `as_of(run_ts)` (§5.1.6), live and in replay alike.
- In replay mode, LLM calls are answered from the `llm_call` store (§9.2), never by calling the provider again, so a replay of a past day gives exactly the same result. A replay with a new model or prompt version is a separate, explicitly requested run, and its results are reported apart from the originals.

---

## 7. Key flows

### 7.1 Pre-market (06:00–09:05 IST)

```mermaid
sequenceDiagram
    participant S as Scheduler
    participant I as Ingestor
    participant W as Pipeline worker
    participant DB as Postgres
    participant N as Notifier
    S->>S: 06:00 check trading calendar (holiday: overnight news only)
    S->>I: 06:00 refresh instruments, universe, ADV, corporate actions
    I->>DB: instrument, universe
    loop overnight news
        I->>W: news.raw
        W->>DB: clusters, events
    end
    S->>N: 08:30 Kite login reminder (if no valid token); Fyers login reminder for the backup feed
    S->>W: 08:45 compute market bias
    W->>DB: market_bias
    S->>W: 09:05 build watchlist
    W->>DB: top-10 by |S|, No-Trade flag
    W->>N: watchlist + bias
```

**The watchlist is informational.** It shows the trader the 10 stocks with the strongest overnight sentiment (top 10 by |S|), which are the likeliest sources of early cards. It does not limit the intraday scan: every run scores the whole universe, and any stock whose S becomes non-zero during the session (for example, results announced at 11:30) can produce a card. Because S decays with a 120-minute half-life (§5.3), a watchlist stock without fresh news loses most of its sentiment weight by late morning.

### 7.2 Intraday card generation

```mermaid
sequenceDiagram
    participant K as KiteConnect
    participant I as Ingestor
    participant R as Redis
    participant W as Pipeline worker
    participant L as LLM
    participant DB as Postgres
    participant A as API / Dashboard
    participant T as Telegram
    K-->>I: ticks
    I->>R: LTP, building 5-min candle
    I->>DB: closed candle
    I->>R: event candle.closed
    R->>W: trigger run
    W->>DB: read as_of(run_ts): S components, cluster versions, reactions, candles, OI, bias
    W->>W: regime, T, Score, evidence grade, select, battle plan, vetoes
    alt approved
        W->>L: explain (facts only)
        L-->>W: "Why" sentence
        W->>W: grounding check
        W->>DB: trade_card
        W->>R: cards.new
        R->>A: WebSocket push
        R->>T: alert
    else rejected
        W->>DB: candidate + veto reasons
    end
```

**Two triggers.** Runs start in two ways:

| Trigger | When | Scope | Technical input |
|---|---|---|---|
| `candle_close` | Every 5-min candle close in session | Whole universe | T from the candle that just closed |
| `new_cluster` | Immediately on `clusters.updated` in session, when S changes for a universe ticker | The affected tickers only | T from the last closed 5-min candle; live LTP from Redis for the entry-zone and plan-quality checks |

- A `new_cluster` run does not wait for the next candle close. Waiting would add up to 5 minutes and break the latency target (§10).
- The LTP used by a `new_cluster` run is stored in the run state, so the run can be replayed exactly.
- Both triggers share the run lock (§6.2). A `new_cluster` trigger that arrives during a run is coalesced into the next run.

### 7.3 Card lifecycle

```mermaid
stateDiagram-v2
    [*] --> New
    New --> Triggered: price enters entry zone
    New --> Expired: 45 min without trigger
    Triggered --> TP1: hits TP1 (SL moves to entry)
    Triggered --> SL: hits stop-loss
    TP1 --> TP2: hits TP2
    TP1 --> BreakEven: returns to entry
    Triggered --> ForceExit: 15:15 IST
    TP1 --> ForceExit: 15:15 IST
    TP2 --> [*]
    SL --> [*]
    BreakEven --> [*]
    Expired --> [*]
    ForceExit --> [*]
```

The trader separately marks each card Taken or Skipped. The tracker records the theoretical outcome either way, so skipped cards still count in the evaluation.

---

## 8. Data design

### 8.1 Entity relationships

```mermaid
erDiagram
    INSTRUMENT ||--o{ CANDLE : has
    INSTRUMENT ||--o{ NEWS_ITEM : mentions
    EVENT_CLUSTER ||--|{ NEWS_ITEM : groups
    EVENT_CLUSTER ||--|{ EVENT_CLUSTER_VERSION : "changes as"
    EVENT_CLUSTER ||--o{ EVENT_REACTION : "priced by"
    INSTRUMENT ||--o{ EVENT_CLUSTER : about
    PIPELINE_RUN ||--o{ CANDIDATE : evaluates
    MARKET_BIAS ||--o{ PIPELINE_RUN : context
    CANDIDATE ||--o| TRADE_CARD : becomes
    TRADE_CARD ||--o| JOURNAL : records
    CONFIG_VERSION ||--o{ PIPELINE_RUN : uses
    INSTRUMENT ||--o{ CORPORATE_ACTION : adjusts
    INSTRUMENT ||--o{ CORPORATE_EVENT : schedules
    INSTRUMENT ||--o{ FUNDAMENTAL_SNAPSHOT : describes
    INSTRUMENT ||--o{ UNIVERSE : "listed in"
    TRADING_CALENDAR ||--o{ PIPELINE_RUN : "allows"
```

`participant_oi` and `macro_snapshot` are market-wide and not linked to an instrument.

### 8.2 Tables

| Table | Key columns | Store / retention |
|---|---|---|
| instrument | symbol, token (Kite), fyers_symbol, name, aliases, sector, sector_index, lot_size, fo_eligible | Postgres |
| universe | date, symbol, adv_cr, in_ban, mwpl_pct, asm_stage, gsm_stage | Postgres, 2 years |
| trading_calendar | date, segment, is_holiday, session_type (normal / special), open_time, close_time | Postgres, permanent |
| corporate_action | symbol, ex_date, action_type (split / bonus / dividend / rights), ratio, amount, adjustment_factor | Postgres, permanent |
| candle | symbol, interval, ts, o, h, l, c, volume, oi, source (kite / fyers) | TimescaleDB hypertable, compression after 7 days, 3 years |
| news_item | id, source, source_type, source_category, url, headline, body, published_at, fetched_at, processed_at, available_at, ts_quality, symbol, cluster_id, embedding | Postgres + pgvector, 2 years |
| event_cluster | id, symbol, first_seen, first_available_at, latest_version | Postgres, 2 years |
| event_cluster_version | cluster_id, version, available_at, event_type, event_type_origin (rule / llm), direction, materiality, novelty, credibility_max, source_count, facts (jsonb), facts_dropped, model_agreement, evidence (jsonb), evidence_grade, pre_cutoff | Postgres, append-only, 2 years |
| event_reaction | cluster_id, symbol, ts, available_at, pre_drift_atr, abnormal_ret_atr, rel_volume, gap_pct, rs_sector, vwap_dist_atr, state | TimescaleDB, 2 years |
| macro_snapshot | ts, instrument, value, change_pct | TimescaleDB, 3 years |
| fundamental_snapshot | date, symbol, source, consensus_eps, consensus_revenue, metrics (jsonb) | Postgres, 3 years |
| participant_oi | date, participant (FII / DII / Pro / Client), segment, long_contracts, short_contracts | Postgres, 3 years |
| corporate_event | id, symbol, event_type (results, board meeting), event_date, source | Postgres, 2 years |
| market_bias | ts, inputs (jsonb), score, label | Postgres |
| pipeline_run | id, ts, as_of, trigger, config_version, regime, event_day, status, duration_ms | Postgres |
| candidate | id, run_id, symbol, direction, S, T, score, cluster_id, cluster_version, evidence_grade, reaction (jsonb: features and state), regime, veto_results (jsonb), selected, theoretical_outcome (TP1 / TP2 / SL / Expired / ForceExit), theoretical_r | Postgres, 2 years |
| llm_call | id, task, model, prompt_version, input_hash, input (jsonb), output (jsonb), tokens, cost_usd, latency_ms, ts | Postgres, 2 years |
| baseline_result | date, strategy (full / technical_only / sentiment_only / random / alternative scorer id), regime, trades, expectancy_r, profit_factor, max_dd_r | Postgres, permanent |
| evidence_calibration | config_version, source_tier, event_type_origin, model_agreement, n_items, direction_acc, event_type_acc, entity_acc, built_at | Postgres, permanent |
| alpha_decay_result | run_date, event_type, source_tier, entry_delay_s (30 / 60 / 120 / 300 / 900), n_events, mean_abnormal_r, share_of_move_left | Postgres, permanent |
| strategy_state | ts, status (active / paused), reason, rolling_expectancy_r, rolling_dd_r, resumed_by | Postgres, permanent |
| card_review | card_id (or candidate_id), outcome, cause (taxonomy §10.3), llm_draft, trader_confirmed, notes, reviewed_at | Postgres, permanent |
| model_version | id, kind (finbert / prompt / config / meta_model), artifact_uri, trained_on (date range), eval_metrics (jsonb), status (challenger / champion / retired) | Postgres, permanent; artifacts in object storage |
| challenger_run | id, challenger_id, champion_id, from, to, expectancy_r, profit_factor, max_dd_r, eval_metrics (jsonb), decision (promote / reject / pending), decided_by, reason | Postgres, permanent |
| trade_card | id, candidate_id, setup, entry_low, entry_high, sl, tp1, tp2, qty, risk_amount, conviction, evidence_grade, why, status, valid_until, approved_at, sent_at, seen_at | Postgres, permanent |
| journal | card_id, taken, order_ts, entry_fill_ts, entry_fill, exit_fill, exit_reason, pnl, r_multiple, notes | Postgres, permanent |
| config_version | version, yaml, created_at | Postgres, permanent |

### 8.3 Redis keys and streams

| Key / stream | Purpose | TTL |
|---|---|---|
| `dedup:url:{hash}`, `dedup:hl:{hash}` | Exact-match dedup | 24 h |
| `ltp:{symbol}` | Last traded price | Session |
| `ind:{symbol}` | Latest indicator snapshot | Session |
| `news.raw`, `clusters.updated`, `candle.closed`, `cards.new` | Event streams between containers | Trimmed to 10k entries |
| `lock:pipeline` | Single active run | 120 s |
| `health:{source}` | Last successful poll | — |

---

## 9. Interfaces

### 9.1 REST API (FastAPI)

**Conventions**

| Aspect | Choice |
|---|---|
| Style | Resource-oriented REST, plural nouns |
| Base path / versioning | `/api/v1` |
| Filtering | Query parameters, e.g. `?date=2026-12-08&status=triggered` |
| Long-running actions | `202 Accepted` + `job_id`; poll `GET .../{job_id}` |
| Live updates | WebSocket, server to client only |
| Errors | RFC 9457 problem details (`type`, `title`, `status`, `detail`) |
| Auth | Single-user JWT or session cookie, HTTPS only |
| Docs | OpenAPI generated by FastAPI |

**Endpoints** (all under `/api/v1`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness and source freshness |
| GET | `/bias/today` | Current market bias and inputs |
| GET | `/watchlist/today` | Pre-market watchlist |
| GET | `/cards?date=&status=` | Trade Cards for a day |
| GET | `/cards/{id}` | Card with evidence and veto results |
| POST | `/cards/{id}/journal` | Mark taken/skipped, fills, notes |
| POST | `/cards/{id}/seen` | Record when the trader first saw the card (`seen_at`) |
| GET | `/candidates?date=&selected=false` | Rejected candidates and reasons |
| GET | `/metrics/performance?from=&to=` | Expectancy, win rate, profit factor, drawdown |
| GET | `/metrics/baselines?from=&to=` | Full system vs technical-only, sentiment-only and random baselines |
| GET | `/metrics/vetoes?from=&to=` | Per veto: rejections, theoretical R of rejected candidates, value added |
| GET | `/metrics/regimes?from=&to=` | Performance of the full system and baselines by regime |
| GET | `/metrics/latency?from=&to=` | Stage delays from publication to entry fill, per source (§10.0) |
| GET | `/metrics/alpha-decay` | Latest alpha-decay study by event type and source tier |
| GET | `/metrics/evidence` | Evidence calibration table and outcomes by evidence grade |
| GET | `/strategy/state` | Kill-switch status and rolling metrics |
| POST | `/strategy/resume` | Resume cards after a kill-switch pause (requires a review note) |
| GET | `/journal/unmatched` | Kite trades not yet linked to a card |
| GET | `/reviews?status=pending` | Card reviews waiting for the trader to confirm |
| PUT | `/reviews/{card_id}` | Confirm or correct the cause of a card's outcome |
| GET | `/proposals` | Challengers with shadow results, waiting for approval |
| POST | `/proposals/{id}/approve` | Promote a challenger (publishes a new `config_version`) |
| POST | `/proposals/{id}/reject` | Reject a challenger, with a reason |
| POST | `/config/rollback` | Restore an earlier `config_version` |
| GET | `/config` | Current config version |
| PUT | `/config` | Publish a new config version (takes effect next run) |
| POST | `/replays` | Queue a pipeline replay for a past date; returns `202` + `job_id` |
| GET | `/replays/{job_id}` | Replay status and results |
| WS | `/ws/cards` | Live push of new cards and status changes |

### 9.2 LLM interface

A single `LLMClient` abstraction with provider adapters (Anthropic, OpenAI) and one method per task. Every LLM call in TradePilot goes through one of these methods; no module calls a provider directly. Each method has a JSON schema (structured outputs), a timeout, one retry, a fallback, and a recorded trace. The model and effort per task are set in config (Spec v2 §12.1); the values below are the defaults.

| Method | Caller | Trigger | Default model | Effort | Timeout | Fallback |
|---|---|---|---|---|---|---|
| `link_entity` | Collectors (§5.1.4) | Item the alias table cannot match | Claude Haiku 5.5 | low | 8 s | Item queued for review; not scored until linked |
| `extract_event` | Researcher (§5.3) | New cluster (`clusters.updated`) | Claude Haiku 5.5 | low | 8 s | FinBERT-only sentiment; conviction capped at Medium (§11) |
| `merge_facts` | Gatekeeper (§5.2) | A joining source adds new facts | Claude Sonnet 5.5 | medium | 8 s | Source attached without merging; merge retried on the next update |
| `explain_card` | Explainer (§5.6) | Approved card | Claude Opus 5.5 | medium | 8 s | Template sentence |
| `flag_geo_risk` | Global Analyst (§5.3) | 08:45, 11:00, 13:00 and on a macro-tagged cluster | Claude Sonnet 5.5 | medium | 8 s | Bias from weighted rules alone; conviction capped at Medium until the flag recovers; alert |
| `draft_card_review` | Card review (§10.3) | Losing card closed | Claude Opus 5.5 | high | 60 s | Trader classifies the cause without a draft |
| `suggest_aliases` | Alias maintenance (§5.1.4) | Alias table build; new instruments; items queued by `link_entity` | Claude Haiku 5.5 | low | 60 s | None needed; aliases added by hand |
| `extract_commentary` (v2) | Transcript processing (§5.1.2) | New earnings-call transcript filing | Claude Sonnet 5.5 | medium | 60 s | Retried on the next filings cycle; no event until it succeeds |

- **Choosing the model per task.** The defaults are starting points. Each task runs on the cheapest model that meets the evaluation targets in §10.2 (direction ≥ 75%, event type ≥ 80%, entity linking ≥ 95%) on the labelled set; a cheaper model is tried first for `merge_facts` and `flag_geo_risk`, the two largest cost items after `extract_event` volume.
- **Prompt caching.** Each method's system prompt and schema are fixed per prompt version and cached, so only the item text is billed at the full input rate.
- **Live and offline calls.** The first five methods are on the live path and share the 8 s timeout of the latency budget (§10.0). The last three run off the live path and never delay a card.
- **Grounding.** `explain_card`, `draft_card_review` and `extract_commentary` outputs are checked against their inputs; any number not present in the inputs is rejected (§5.6). `extract_event` and `merge_facts` facts pass the same check, and a fact that fails is dropped (§5.3.1).
- **No self-reported confidence.** No schema asks the LLM for a confidence score. Confidence comes from the evidence model's calibration table (§5.3.1).
- **Narrower `extract_event` for filings.** For exchange filings whose category maps to an event type, the event type is passed in as a fixed input and the LLM extracts direction, materiality and facts only.
- **Pinned versions.** Each method's model is an exact, dated model version in config, with its training cutoff (§5.1.6); a version change goes through the evaluation in §10.2 and champion and challenger (§10.3).

Every call is stored in `llm_call` with its model, prompt version and an input hash. Prompts are versioned files under `app/llm/prompts/`, and the prompt version is part of `config_version`. A live call with the same task, model, prompt version and input hash reuses the stored output; replays always do (§6.2).

---

## 10. Non-functional design

| Requirement | Target | How it is met |
|---|---|---|
| Latency | News fetched → card sent p95 < 60 s; candle close → T < 5 s; publication → entry fill measured and reported (§10.0) | Async ingest, Redis streams, vectorized indicators, local FinBERT/embeddings, LLM only for clusters and approved cards, immediate `new_cluster` runs (§7.2), explanation outside the run lock (§6.2) |
| Availability | ≥ 99% in 08:30–15:30 IST (phase 2, VPS); measured, not guaranteed, in phase 1 (§13) | Docker restart policies, health checks, watchdog alert on missing candles; in phase 1, UPS, power station and mobile-data fallback (§13.1) |
| Correctness | Indicators within ±0.5% of TradingView | Unit tests on fixed candle fixtures; daily reconciliation job |
| Reproducibility | Any card rebuildable | Stored inputs + `config_version` + replay mode |
| Safety | No card on bad data | Fail-safe rules (section 11) |
| Cost | About ₹3,900–6,300 / month in phase 1, ₹6,900–9,900 in phase 2 (§10.1) | Free sources first; tiered models, FinBERT pre-filter, cluster-level calls |
| Observability | Every run traceable | Prometheus metrics, Grafana dashboards, Langfuse LLM traces, structured JSON logs with `run_id` |

Key metrics: poll success per source, ingest lag, clusters per hour, run duration, LLM latency/errors/cost, cards issued, veto rejection counts by type, Kite WebSocket reconnects, exchange JSON fallbacks to RSS.

### 10.0 Latency budget

**Start point.** The 60 s target is measured from `fetched_at` (when TradePilot first stored the item) to the moment the card is sent on Telegram and the dashboard. It does not start at `published_at`, because the delay before an item is fetched depends on the polling interval (§5.1.4) and on the source, not on TradePilot. That delay is measured and reported separately as **source lag** (`fetched_at − published_at`, per source).

**Universe size is not the bottleneck.** Scanning about 200 stocks costs tens of milliseconds: the Kite WebSocket carries about 420 instruments (one connection allows 3,000), indicators are vectorized, and vetoes run only on the few candidates that pass the minimums. Latency comes from polling and LLM calls.

| Stage | Budget (p95) | Fallback when exceeded |
|---|---|---|
| Dedup, entity linking, FinBERT (local) | 2 s | — |
| LLM `extract_event` (+ `merge_facts` when needed) | 10 s, timeout 8 s per call, one retry | FinBERT-only sentiment, conviction capped at Medium (§11) |
| Pipeline run: scoring, selection, battle plan, vetoes | 2 s | — |
| LLM `explain_card` + grounding check | 8 s timeout | Template sentence (§5.6) |
| Card persisted, Telegram and dashboard push | 2 s | Retry the push; the card stays on the dashboard |
| **Total, `fetched_at` → card sent** | **< 60 s** | |

- Expected end-to-end delay from publication: filings about 15–40 s (15 s polling); media news about 15–75 s (60 s polling). Filings are the fast path because results, orders and board decisions move stocks intraday. Media news mostly confirms and adds sources.
- Each stage boundary is timestamped (`published_at`, `fetched_at`, cluster updated, run started, card approved, card sent) and exported to Prometheus, so a breach of the p95 can be traced to its stage.

**Latency to the trade entry.** The 60 s target covers TradePilot's own processing. What decides whether a news trade works is the full delay until the trader is in the position, and the price move lost along the way. Every taken card records the whole chain:

| Segment | From → to | Measured by |
|---|---|---|
| Source lag | `published_at` → `fetched_at` | Collectors |
| Processing | `fetched_at` → card `sent_at` | Pipeline (target above) |
| Trader reaction | `sent_at` → `seen_at` | Seen button on the dashboard card (§5.6); Telegram read time is not available |
| Decision and order entry | `seen_at` → `order_ts` | Journal sync from Kite orders (§5.6) |
| Fill | `order_ts` → `entry_fill_ts` | Journal sync |
| **Total** | **`published_at` → `entry_fill_ts`** | `/metrics/latency`, p50 and p95 per source |

With each segment the system also stores the price move in ATR units, so the report shows how much of the expected move each segment costs.

**Alpha-decay study.** Monthly, from recorded events and 1-minute candles, the system measures for each event type and source tier the average abnormal return still available if a trade was entered at `published_at` + 30 s, 1, 2, 5 and 15 minutes (`alpha_decay_result`). If an event type has made most of its move before the measured p75 total delay, a manual trader cannot capture it: that event type is removed from card generation through a config change, and the result is reported in the weekly review. Filings that move stocks slowly over the session (orders, results with follow-through) are the expected target; very fast moves are not.

**Realistic backtest fills.** Backtests and replays treat a card as tradable only from its sent time plus the measured p75 trader delay (`sent_at` → `entry_fill_ts`; 120 s until enough paper trades exist). The entry fills at the first price inside the entry zone after that time, with the cost and slippage model of Spec v2 §14; a card whose entry zone is touched only before that time counts as missed, not as filled.

### 10.1 Monthly budget (v1)

| Item | Monthly cost | Notes |
|---|---|---|
| KiteConnect | ₹500 | May be covered by developer credits (§5.1.3) |
| LLM API | $35–60 (≈ ₹3,000–5,100); $15–25 if `merge_facts` passes on Haiku | Estimate by task below; replaces the Spec v2 estimate of $20–80 |
| VPS, Mumbai region, 4 vCPU / 8 GB | ≈ $40–50 (≈ ₹3,400–4,300) | **Phase 2 only** (§13); estimate, depends on provider |
| Electricity for the local workstation, 24/7 | ≈ ₹400–700 | **Phase 1 only**; estimate at 80–150 W average and the local tariff |
| Cloud news recorder (Oracle Cloud Always Free or similar) | ₹0 | Both phases (§13.1) |
| Data sources (24 free) | ₹0 | §5.1.1–5.1.2 |
| **Total, phase 1 (local)** | **≈ ₹3,900–6,300** | At ₹85 per USD; excludes optional paid sources in §5.1.1 |
| **Total, phase 2 (VPS)** | **≈ ₹6,900–9,900** | Same basis |

The VPS and electricity figures are estimates, not quotes; the VPS price is listed as an open item (§17).

**LLM cost by task (estimate).** Assumes about 600 clusters a day reach the LLM after FinBERT, entity linking and dedup, 30 days of news and 22 trading days a month, and these prices per 1M input / output tokens: Haiku 5.5 $0.10 / $0.50, Sonnet 5.5 $2 / $10, Opus 5.5 $4 / $20. Real figures come from `llm_call` and Langfuse after the first month of recording and replace these.

| Method (§9.2) | Calls a month | Cost a month |
|---|---|---|
| `link_entity` | about 3,000 | < $1 |
| `extract_event` | about 18,000 | $5–8 |
| `merge_facts` | about 1,500–3,000 | $15–35 |
| `explain_card` | about 40 | < $1 |
| `flag_geo_risk` | about 500 | $3–5 |
| `draft_card_review` | about 20 | about $1 |
| `suggest_aliases` | occasional | < $1 |
| Evaluation runs in CI (§10.2) | about 10 runs of 300–500 items | $3–5 |
| Challenger shadow (§10.3), while one runs | as `extract_event` | + $5–8 |
| `extract_commentary` (v2) | about 50–100 a quarter | a few dollars |
| **Total (v1)** | | **about $35–60** |

Replays and backtests make no LLM calls; they reuse stored outputs (§6.2). `merge_facts` is the largest item: if a cheaper model passes its evaluation, the total falls to about $15–25.

### 10.2 Edge validation

Spec v2 §14 defines the backtest, paper trading and go-live gates. This section adds the checks that show *why* TradePilot works, and stop it when it no longer does.

**Baselines.** Every backtest, and every week of paper and live trading, is also run for three baselines with the same universe, session rules, SL/TP logic, costs and slippage:

| Baseline | What it tests |
|---|---|
| Technical only (S ignored, T alone ranks) | Whether news adds value over the chart |
| Sentiment only (T ignored, S alone ranks) | Whether the chart adds value over news |
| Random (random direction and stock from the universe, same timing) | Whether the system beats chance after costs |

Added go-live gate: the full system's out-of-sample expectancy must beat **technical only** by at least 0.05 R. If it does not, news is not paying for its cost and complexity, and the weights or design are revisited before going live.

**Alternative scorers.** The 0.6 / 0.4 formula is a hypothesis. Alongside the baselines, every backtest and weekly report also scores the same stored candidates (§5.4) with alternative scorers that use the market reaction (§5.3.2) and evidence grade (§5.3.1):

| Scorer | Rule |
|---|---|
| A (champion) | 0.6·S + 0.4·T |
| B: reaction-gated | A, but only for candidates whose reaction state is `confirming` or `unreacted` |
| C: reaction-weighted | Weighted sum of S, T and a reaction score R built from abnormal return and relative volume, weights fitted walk-forward |
| D: fade | Opposite direction for `contradicting` candidates with high relative volume (reported only; tests whether the market's verdict beats the news) |

An alternative that beats the champion out-of-sample under the champion and challenger rules (§10.3) can be proposed; none replaces the champion automatically.

**Breakdown by regime and evidence grade.** Every backtest, baseline and weekly report is broken down by regime (§5.3.3), by evidence grade (§5.3.1) and by reaction state, with the number of trades in each cell. Cells with fewer than 30 trades are shown but not used for decisions.

**Point-in-time checks.** Every backtest report states the share of trades that rely on `backfill_assumed` timestamps or `pre_cutoff` LLM extraction (§5.1.6) and shows results with and without them. The go-live gates use the results without them.

**Veto counterfactuals.** The card tracker also follows every rejected candidate as if it had been issued, and stores `theoretical_outcome` and `theoretical_r` in `candidate`. Each veto is reported weekly with its rejection count and the average theoretical R of what it rejected. A veto whose rejected candidates average above +0.1 R over 50 or more rejections is blocking winners and is reviewed.

**Sentiment accuracy.** A labelled set of 300–500 Indian headlines and filings (direction: positive / negative / neutral; event type; materiality) lives in `eval/datasets/`, labelled by hand with a second pass on disagreements.

| Metric | Target |
|---|---|
| Direction accuracy (positive vs negative, neutral excluded) | ≥ 75% |
| Event-type accuracy | ≥ 80% |
| Entity-linking accuracy (correct NSE symbol) | ≥ 95% |

The evaluation runs in CI on every change to a model, prompt, alias file or filing-category map; a change that drops any metric below target is not deployed. Each run also rebuilds the evidence calibration table (§5.3.1) and reports the fact-check failure rate of `extract_event` and `merge_facts`. The set grows by 50 labelled items a month from live clusters.

**Kill switch.** After each closed card, the system computes rolling metrics over the last 20 cards (taken and skipped, using theoretical outcomes):

| Trigger | Action |
|---|---|
| Rolling expectancy < 0 R | Pause new cards |
| Drawdown from equity peak > 8 R (the go-live limit) | Pause new cards |
| 5 consecutive SL hits across days | Pause new cards |

A pause is stored in `strategy_state`, shown on the dashboard and sent to Telegram. Cards resume only when the trader resumes them through `POST /strategy/resume` with a review note. Ingestion, recording and theoretical tracking continue while paused, so the system's performance can still be watched.

### 10.3 Learning loop

TradePilot improves from its results, but never by changing itself automatically. Two facts shape the design:

1. **A losing card is not necessarily a wrong decision.** A system with positive expectancy still loses 40–50% of its trades. Changing the system after each loss chases noise.
2. **Cards are too few to learn from alone** (about 40 a month). Learning uses the larger pools: every candidate, including rejected ones with their theoretical outcomes (§10.2), and every news item.

Rule: **learn from all outcomes (wins and losses), on a schedule, out-of-sample, and only with the trader's approval.**

**What learns, from what**

| Component | Learns from | Cadence | Minimum data before a change |
|---|---|---|---|
| Card review | Every losing card is classified by root cause (taxonomy below). The LLM drafts the cause from stored inputs; the trader confirms or corrects it. | After each losing card | — |
| Sentiment model (FinBERT) | Fine-tuned on Indian news. Labels: the hand-labelled set (§10.2) plus weak labels from the stock's abnormal return 30 and 60 min after each event (relative to Nifty). | Monthly | 3 months of recorded news |
| LLM prompts | Events misread in card reviews and the evaluation set become few-shot examples in the next prompt version | Monthly | 20 confirmed misreads |
| Weights and thresholds (0.6 / 0.4, S and T minimums, ATR multiplier, priced-in limit) | Walk-forward re-fit on **all candidates**, not only cards | Quarterly | 100 paper cards |
| Vetoes | Veto counterfactual report (§10.2) | Quarterly review | 50 rejections per veto |
| Alternative scorers (§10.2) | Stored candidates with reaction features, evidence grade and theoretical outcomes | Quarterly, with the weights re-fit | 100 paper cards and 500 candidates |
| Evidence calibration and grade thresholds (§5.3.1) | Labelled set; candidate outcomes by grade | With each evaluation run (calibration); quarterly (grade thresholds) | 30 labelled items per calibration cell |
| Regime parameters (§5.3.3) | Candidates by regime | Quarterly review | 100 out-of-sample candidates in each regime; at most 2–3 regimes with their own parameters |
| Event types allowed for cards | Alpha-decay study (§10.0) | Monthly | 30 events of the type |
| Success-probability model (v3, "meta-labelling") | Classifier predicting whether a candidate reaches TP1, from candidate features, including reaction features, regime and evidence attributes. Calibrated probability p. Adjusts conviction only until it passes as a challenger; then it ranks by expected value (below). Never sets levels. | Quarterly | 500 candidate outcomes |
| Distilled event extractor (v3) | A small language model (1–8B, LoRA fine-tune) trained on stored `llm_call` inputs and outputs for `extract_event` only. `link_entity` fallback, `merge_facts` and `explain_card` stay on the LLM API. | Once, then retrained with the FinBERT cadence | 5,000 stored `extract_event` calls, and confirmed provider terms allow training on outputs |

The large LLM itself is not fine-tuned: better prompts and a fine-tuned FinBERT give most of the benefit at a fraction of the cost.

**Target ranking: expected value (v3).** The long-term goal is to rank candidates by the expected value of the trade setup, not by sentiment strength:

EV = p · R̄_win − (1 − p) · 1 R − costs in R

where p is the success-probability model's calibrated probability of reaching TP1, R̄_win the average R of winning candidates with similar features, and costs come from the cost model (Spec v2 §14). The EV ranker is a challenger to the champion score; it replaces it only through the rules below, and only after the success-probability model is shown to be calibrated (predicted vs observed hit rate within 5 points per decile) on out-of-sample candidates.

**Regime-specific parameters.** If the regime breakdown (§10.2) shows the champion's edge differs materially between regimes, a challenger may use separate weights or thresholds for at most 2–3 regimes. Until each regime has enough data (table above), regime is used only as a gate or size modifier, never with its own fitted weights, because about 40 cards a month cannot support several sets of fitted parameters without overfitting.

**Small language models (decision 13, §16).** v1 does not self-host a small language model (SLM) for the LLM tasks in §9.2. The distilled event extractor above is the only planned SLM. It runs as a challenger and replaces the API for `extract_event` only if, out-of-sample, it:

- meets the sentiment accuracy targets in §10.2 (direction ≥ 75%, event type ≥ 80%) and is within 2 points of the API model on both,
- produces valid JSON on ≥ 99.5% of calls, and
- keeps the news-to-card p95 under 60 s on the production server (a GPU is not assumed).

An SLM is reconsidered earlier only if LLM API cost rises well above $80 a month or the API becomes unreliable.

**Card review taxonomy**

| Cause | Meaning | Feeds |
|---|---|---|
| Sentiment wrong | The news was read in the wrong direction or materiality | Sentiment fine-tune, prompts |
| Priced in | The move had already happened before the card | Priced-in limit, reaction-state thresholds (§5.3.2) |
| Too slow | The move happened between publication and the trader's entry | Alpha-decay study, allowed event types (§10.0) |
| Technical failure | News was right; the setup or levels failed | Weights, ATR multiplier |
| Macro shock | Market-wide move after the card was issued | Macro veto review |
| Execution | Late entry, slippage, or not following the plan | Trader process; not used to change the model |
| Normal variance | Correct decision, unlucky outcome; within expected losses | Nothing changes |

Winning cards get a lighter review (was the win for the stated reason?), so the system does not learn only from failures.

**Champion and challenger.** Every proposed change (new FinBERT version, prompt version or config) is a *challenger*. It runs in shadow mode next to the current *champion* for 2–4 weeks on live data: it scores the same events and candidates but issues no cards. It is proposed for promotion only if, out-of-sample:

- its expectancy beats the champion's by at least 0.05 R, and
- it does not break any sentiment accuracy target (§10.2), and
- its maximum drawdown is no worse than the champion's.

**Approval and rollback.** The dashboard shows each proposal with its shadow results. The trader approves or rejects it; approval publishes a new `config_version` (model and prompt versions included) with the reason, and it takes effect at the next run. Any earlier version can be restored with one action.

**Never learned automatically:** risk per trade, daily loss limit, kill-switch thresholds, position sizing rules, session times. These change only by a deliberate manual config edit.

**Schedule**

| Phase | Learning activity |
|---|---|
| Build (weeks 1–8) | Data recording only, with the point-in-time model (§5.1.6) from day one; start the labelled evaluation set and the filing-category map |
| Paper trading | Card reviews from the first card; reaction, regime and evidence logged on every candidate; first evidence calibration table; monthly alpha-decay study; first FinBERT fine-tune after about 3 months of recorded news |
| After 100 paper cards | First weights and thresholds re-fit and first comparison of alternative scorers, through champion and challenger |
| v3 | Success-probability model and EV ranking as a challenger; regime parameters if the data supports them; distilled event extractor as a challenger |

---

## 11. Failure handling

| Failure | Detection | Behaviour |
|---|---|---|
| Kite not logged in | No valid access token at 08:30 / 09:00 | 08:30 Telegram reminder with the login link; at 09:00 alert "No Kite session: no cards"; pipeline stays paused until login |
| KiteConnect token expired / WebSocket down | No ticks for 30 s in session | Pause card generation; alert; auto-reconnect with backoff. If Kite is not back within 60 s and a Fyers session is valid, switch the live feed to Fyers and resume cards; candles built from Fyers ticks are marked `source = fyers`. Switch back once Kite has streamed for 5 minutes without a gap, at a candle boundary |
| Fyers backup also down | No ticks from either feed | Cards stay paused until a feed returns; alert |
| Exchange website JSON blocked | 3 failures or HTTP 401/403/429 | Switch filings to RSS; alert; retry JSON after 15 min (§5.1.4) |
| Option chain unavailable | 3 failed polls | Derivative OI veto uses Kite futures OI only |
| Unexplained price gap | Open > 15% from previous close with no corporate action | Exclude the stock for the day; alert |
| Trading calendar missing for the year | Calendar check at 06:00 | Alert; treat weekdays as trading days until updated |
| News source down | 3 failed polls | Mark stale on dashboard; continue with other sources |
| All news sources stale > 10 min | Health check | Pause new cards (technicals alone cannot trigger a card) |
| LLM API down | Errors / timeouts | FinBERT-only sentiment, template explanations; conviction capped at Medium |
| LLM output quality drops | Fact-check failure rate or FinBERT–LLM direction disagreement over the last 100 clusters is twice its 30-day average | Alert; affected clusters fall to grade B or C under the normal evidence rules (§5.3.1); check for an unannounced provider change |
| Item without a usable timestamp | `published_at` missing or in the future | Store with `ts_quality = inferred` and `published_at = fetched_at`; count per source; alert if a source exceeds 5% a day |
| Market bias unavailable | Missing `market_bias` for today | No cards (fail safe) |
| Pipeline run crash | Checkpoint status | Mark run failed; next trigger starts fresh; alert after 2 failures |
| Database unavailable | Connection errors | Stop issuing cards; alert |
| Clock drift | NTP check | Alert if drift > 1 s |
| Strategy decay | Kill-switch triggers (§10.2) | Pause new cards; alert; resume only after manual review |
| Journal sync fails | Kite orders API errors | Alert; journal falls back to manual entry for the day |
| Mains power loss (phase 1) | UPS on battery (UPS software / NUT) | Keep running on the UPS and power station; heavy jobs (backtests, training) are paused; clean shutdown of the containers before the battery runs out; alert |
| Home internet down (phase 1) | No ticks and all sources failing | Switch to the mobile-data fallback; if none, pause cards as for a Kite outage; the cloud recorder keeps recording news |
| Workstation reboot (phase 1) | Containers restart; checkpoint status | Docker starts on boot; runs resume from checkpoints; missed candles are back-filled from Kite historical; the outage is logged for the cloud move criteria (§13.2) |

---

## 12. Security and compliance

- **Secrets:** Kite API key/secret, access token, LLM keys and Telegram token in environment secrets (Docker secrets or a `.env` excluded from git); never logged.
- **Kite permissions:** TradePilot calls only Kite's market-data and read-only endpoints (orders, trades, positions for journal sync). The client wrapper has no methods to place, modify or cancel orders, and a unit test checks that none exist.
- **Kite session:** the trader logs in once each morning; the access token is stored encrypted at rest and its expiry monitored. Login stays manual: Zerodha password and TOTP are never stored or automated. Telegram reminder at 08:30; "no session" alert at 09:00 (§11).
- **Access:** dashboard and API behind authentication (single user), HTTPS via reverse proxy (Caddy or Nginx); Postgres and Redis not exposed publicly.
- **Prompt injection:** article text is passed as data with instructions to ignore embedded directives; LLM output is schema-validated and never executed.
- **Data licensing:** official APIs, RSS, exports and exchange disclosures only; no scraping of paywalled sites. Sources in §5.1.1 marked "access to confirm" stay disabled until a permitted access method is confirmed. **One accepted exception:** NSE and BSE website JSON for filings and the option chain, with official RSS as the fallback and the polite-polling rules in §5.1.4.
- **Regulatory:** personal use with manual execution. Sharing cards with others needs SEBI Research Analyst registration; automated ordering falls under SEBI's retail algo framework. Both are out of scope.

---

## 13. Deployment

TradePilot is deployed in two phases (decision 14, §16). Both use the same Docker Compose file and images, so moving between them changes the host, not the code.

| Phase | Host | When |
|---|---|---|
| 1 | The trader's workstation (§13.1) | Development, recording, backtests and paper trading |
| 2 | VPS, Mumbai region, 4 vCPU / 8 GB | Only if paper trading meets the cloud move criteria (§13.2) |

```mermaid
flowchart LR
    GH[Git repository] -- CI: tests, lint, image build --> REG[Container registry]
    REG -- docker compose pull/up --> WS[Phase 1: workstation<br/>full stack + GPU]
    REG -. phase 2 .-> VPS[Phase 2: VPS Mumbai]
    REC[Cloud news recorder<br/>collectors only] -- nightly sync --> WS
    WS --> BK[(Daily Postgres backup<br/>object storage, 30 days)]
    VPS -.-> BK
```

| Environment | Phase 1 | Phase 2 |
|---|---|---|
| recording | Workstation from week 1, plus the cloud news recorder (§13.1) | VPS, plus the cloud news recorder |
| local | Workstation: replay mode, backtests, FinBERT fine-tuning, model tests | Same |
| paper | Workstation: live data, cards to dashboard + Telegram; journal tracking and baselines | — |
| live | Workstation, if go-live gates (Spec v2 §14.3) are met before the move | VPS |

Deployments happen outside market hours (before 08:00 or after 16:00 IST). Config changes create a new `config_version` and take effect at the next run.

### 13.1 Phase 1: local workstation

**Hardware.** AMD Ryzen 7 7700X (8 cores / 16 threads), 64 GB DDR5, NVIDIA RTX 5060 Ti 16 GB, about 590 GB free SSD, Windows 11 Pro. This is well above the VPS sizing:

- The full stack (Postgres + TimescaleDB, Redis, all process roles) uses a small share of the CPU and memory.
- FinBERT and the embedding model run on the GPU at all times, market hours included, so news scoring takes a few milliseconds per item. They hold about 1–2 GB of VRAM, loaded once at startup and kept resident.
- If the GPU is unavailable or a CUDA call fails (out of memory, driver reset), `nlp-service` switches to CPU (about 50–100 ms per item on this CPU, well inside the latency budget in §10.0), raises an alert, and retries the GPU after 5 minutes.
- FinBERT fine-tuning and the v3 distilled extractor (QLoRA on a 7–8B model) fit in 16 GB VRAM, so the learning loop (§10.3) needs no rented GPU.
- 3 years of 1-minute candles for about 420 instruments plus news history take tens of GB.

**Runtime.** Docker Desktop on WSL2, which passes the GPU to containers (`--gpus all` / Compose `deploy.resources.reservations.devices`) with no separate NVIDIA Container Toolkit install; only the Windows NVIDIA driver is needed. The RTX 50 series needs a current NVIDIA driver and CUDA 12.8 or later builds of PyTorch and any local LLM runtime. Docker Desktop starts on login, and every container has `restart: unless-stopped`.

**Power.**

| Device | Connected | Role |
|---|---|---|
| UPS | Workstation | Instant switchover on mains failure, so the PC never reboots |
| Power station (Sarrvad X300: 288 Wh LiFePO4, 300 W continuous) | Router and fibre terminal (ONT); UPS input during a long outage | Keeps the internet up; extends the workstation's runtime |

- Expected draw in normal running is 100–150 W including the router; about 245 Wh usable gives roughly 1.5–2.5 h. Measure it with a plug-in power meter.
- To extend runtime and stay under 300 W: CPU Eco mode (65 W) in the BIOS, and a GPU power limit set with `nvidia-smi -pl`. Backtests and model training are not run on battery.
- Before relying on the setup, test it: cut mains while TradePilot runs and confirm the PC does not reboot. Check that the power station's output is pure sine wave before feeding a UPS from it, and whether its pass-through switchover is fast enough for direct use.
- The UPS monitoring software (or NUT) stops the containers cleanly before the battery runs out.

**Network.** Wired Ethernet to the router. A 4G/5G phone hotspot or USB dongle is the fallback connection when home internet fails.

**Windows settings.** Sleep and hibernate off. Windows Update active hours set to 06:00–16:00, with restarts scheduled for weekends. No gaming or heavy workloads on the machine during market hours.

**Cloud news recorder.** A small free-tier VM (Oracle Cloud Always Free, Mumbai) runs only the news, filings and policy collectors, writing raw items with their `fetched_at`. Each night the workstation imports items it does not already have; the gatekeeper's exact-match step removes the duplicates. A power or internet outage longer than the batteries, or a night the workstation is off, then leaves no gap in the recorded history (§5.1.5).

**Backups.** Nightly Postgres backup to object storage, kept 30 days, as in phase 2.

**Shared workstation schedule.** The workstation also runs a separate GPU-heavy application (video generation with ComfyUI). GPU memory and power-station capacity are shared, so each has its own window:

| Time (IST) | Video generation | TradePilot |
|---|---|---|
| 02:00–06:00 | Off | Heavy jobs: FinBERT fine-tuning, scheduled re-fits, large replays and backtests, nightly backup |
| 06:00–16:00 | **Not allowed** | Pre-market, live session, EOD; FinBERT and embeddings on the GPU |
| 16:00–02:00 | Runs | News recording only |

- The video queue must finish by 02:00; a run that overflows is stopped, not left to reach 06:00.
- TradePilot's heavy jobs do not run 16:00–02:00, so the two applications never use the GPU heavily at the same time.
- During a power cut, video generation is stopped at once: under load it exceeds the power station's 300 W limit.
- Deployments of TradePilot happen before 08:00 (§13), because the GPU is busy in the evening.

### 13.2 Cloud move criteria

The move to phase 2 is decided on paper-trading results, using criteria fixed before paper trading starts:

| Criterion | Target |
|---|---|
| Sample size | At least 100 cards (about 2–3 months at 0–2 cards a day) |
| Expectancy | Positive average R per card, net of charges and slippage |
| Baselines (§10.2) | Beats technical-only by at least 0.05 R and beats random, after costs |
| Vetoes (§10.2) | No veto whose rejected candidates average above +0.1 R |
| Local reliability | Missed sessions and cards from power, internet or reboots, logged in phase 1 |

- If the first four criteria pass, TradePilot is worth paying for and moves to the VPS. The reliability log shows how much a VPS would gain over staying local.
- If the system does not pass, it stays local while the weights or design are revisited (§10.2), and no cloud cost is incurred.
- The move: restore the latest backup on the VPS, start the same Compose file, switch Telegram and the dashboard URL, and keep the workstation for development, backtests and training.

---

## 14. Technology stack

| Concern | Choice |
|---|---|
| Language | Python 3.11+ |
| Orchestration | LangGraph |
| API | FastAPI, Uvicorn, Pydantic |
| Scheduling | APScheduler (MVP); Arq or Celery later |
| Data | PostgreSQL 16, TimescaleDB, pgvector, Redis 7 |
| Indicators | pandas, numpy, pandas-ta / TA-Lib |
| NLP | FinBERT, sentence-transformers (bge-small / e5-small), LLM API |
| Market data | KiteConnect (`kiteconnect` SDK) |
| UI | React + TypeScript (Vite), MUI, TanStack Query, Zustand; TradingView Lightweight Charts for candles (Apache 2.0, attribution required); API types generated from FastAPI's OpenAPI schema |
| Alerts | Telegram Bot API |
| Observability | Prometheus, Grafana, Langfuse / LangSmith |
| Packaging | Docker, Docker Compose |
| Testing | pytest, replay-based regression tests |

---

## 15. Proposed repository layout

```
TradePilot/
├─ docs/                    # HLD, spec, ADRs
├─ config/
│  ├─ tradepilot.yaml       # weights, thresholds, session times
│  ├─ aliases.yaml          # company name aliases → NSE symbol (reviewed by hand)
│  └─ filing_categories.yaml # NSE/BSE announcement category → event type (§5.3.1)
├─ app/
│  ├─ ingest/               # filings.py, rss.py, finnhub.py, macro.py, kite_stream.py, fyers_stream.py, reference.py,
│  │                        # research.py, social.py, fundamentals.py, screeners.py, sensibull.py,
│  │                        # policy.py, nse_archives.py, surveillance.py, events.py, global_macro.py, gdelt.py,
│  │                        # calendar.py, corporate_actions.py, indices.py, http_policy.py (polite polling)
│  ├─ gatekeeper/           # exact.py, neardup.py, semantic.py, fact_merge.py, fact_check.py, versions.py
│  ├─ agents/               # global_analyst.py, researcher.py, quant.py, reaction.py, regime.py, evidence.py, explainer.py
│  ├─ indicators/           # vwap.py, ema.py, rsi.py, atr.py, pivots.py, rvol.py, oi.py, adx.py
│  ├─ strategy/             # ranker.py, selector.py, battle_plan.py, sizing.py, conviction.py
│  ├─ veto/                 # one module per veto + chain.py
│  ├─ cards/                # service.py, tracker.py (cards and rejected candidates), kill_switch.py
│  ├─ journal/              # service.py, kite_sync.py (read-only)
│  ├─ learning/             # reviews.py, finbert_finetune.py, prompt_tuning.py, refit.py, challenger.py, meta_model.py (v3),
│  │                        # distill_extractor.py (v3)
│  ├─ graph/                # state.py, pipeline.py (LangGraph)
│  ├─ llm/                  # client.py, providers/, schemas.py, prompts/
│  ├─ api/                  # FastAPI routers, websocket
│  ├─ notify/               # telegram.py
│  ├─ db/                   # models.py, migrations/ (Alembic)
│  └─ core/                 # clock.py, pit.py (as_of point-in-time reads), config.py, logging.py
├─ web/                     # React app (Vite): src/pages, src/components, src/api (generated OpenAPI client), nginx.conf
├─ backtest/                # replay engine, cost model, fills.py (delayed entry), baselines.py, scorers.py (alternatives),
│                           # veto_report.py, regime_report.py, alpha_decay.py, pit_leak_test.py, backfill/, reports
├─ eval/                    # datasets/ (labelled headlines and filings), eval runner, calibration.py, CI thresholds
├─ tests/
├─ docker-compose.yml
└─ pyproject.toml
```

---

## 16. Key design decisions

| # | Decision | Alternatives considered | Reason |
|---|---|---|---|
| 1 | LangGraph for orchestration | CrewAI, plain asyncio | Explicit state machine, conditional veto edges, checkpointing, replay |
| 2 | Deterministic strategy and vetoes | LLM decides trades | Auditability, reproducibility, no hallucinated numbers |
| 3 | Postgres + TimescaleDB + pgvector | Separate TSDB and vector DB | One database to operate for a single-user system |
| 4 | Redis streams between containers | Kafka, RabbitMQ | Sufficient volume, already needed for cache |
| 5 | F&O-only universe | All NSE stocks | Guarantees liquidity and OI data for the derivative veto |
| 6 | Local FinBERT + embeddings, LLM per cluster | LLM per article | Cost and latency |
| 7 | React dashboard from v1 | Streamlit first, React in v3 | The dashboard is the trader's daily tool from the first paper-trading day: live card push over WebSocket, candle charts with levels, and review and approval screens need a real UI; FastAPI already exposes REST and WebSocket; avoids a rewrite later; the trader already uses React, MUI and TanStack Query in another project. Cost: more build effort in v1 |
| 8 | Manual execution only | Broker API orders | Regulatory simplicity; human control |
| 9 | Modular monolith with process roles | Microservices | One developer, one user, shared data and transactions; boundaries kept so modules can be extracted later |
| 10 | Layered REST API (router → service → repository) | Logic in route handlers | Testable business logic; single cross-module entry point |
| 11 | NSE/BSE website JSON for filings, official RSS as fallback | RSS only (slower filings); paid exchange data feed | Filings are the primary trigger and JSON is the fastest free route; RSS keeps filings flowing if the JSON is blocked |
| 12 | Scheduled, human-approved learning with champion and challenger | Online self-learning after each trade; learning from failed cards only | Too few cards for online learning; losses include normal variance; human approval keeps risk control with the trader |
| 13 | LLM API for the LLM tasks (§9.2) in v1; local small models only for FinBERT now and a distilled `extract_event` model as a v3 challenger | Self-hosted small language model (SLM, 1–8B) for all LLM tasks | API cost is already low (about $35–60/month, §10.1); a 7–8B model on the 4-vCPU server would break the 60 s news-to-card target and a GPU server costs more than the API; SLMs are weaker on Indian filings, fact merging and strict JSON; no well-tested Indian-market SLM is known |
| 14 | Two-phase deployment: the trader's workstation through paper trading, a Mumbai VPS only if paper results meet the cloud move criteria (§13) | VPS from week 1 | No infrastructure cost before the edge is proven; the workstation is far more capable than the VPS and has a GPU; the same Compose file runs on both; outages are covered by UPS, power station, mobile-data fallback and a free cloud news recorder |
| 15 | Kite Connect as the main market data feed, Fyers as a free backup feed and bulk history source (§5.1.3) | Kite only; Fyers only (free); Angel One SmartAPI | Kite has the strongest live-reliability record and the trader's journal sync needs it; Fyers costs nothing, covers Kite WebSocket outages, and offers free bulk minute history for backtests; one adapter interface keeps the second feed cheap to add |
| 16 | Point-in-time data model: four timestamps and timestamp quality per item, append-only cluster versions, every pipeline read through `as_of()` (§5.1.6) | `published_at` / `fetched_at` only; clusters updated in place | Without it, backtests use facts that were not yet known (look-ahead bias) and overstate the edge; it costs little at build time and cannot be added to history recorded without it |
| 17 | Evidence grade from rules and a calibration table built on the labelled set; event type of filings by rule; fact check on every extracted number (§5.3.1) | Trust the LLM's extraction; ask the LLM for a confidence score | LLM self-reported confidence is not calibrated; filings already carry their category; dropping unsupported numbers stops hallucinated facts reaching a card |
| 18 | Market reaction and regime are logged on every candidate from v1 but do not change the score until an alternative beats 0.6·S + 0.4·T out-of-sample (§5.3.2, §5.3.3, §10.2); EV ranking is the v3 target | Add reaction and regime weights to the score now; keep sentiment-led ranking for good | Positive news can already be priced in, so reaction matters, but untested weights would only add parameters to overfit; logging now makes the comparison possible without a rebuild |

---

## 17. Open items

- Source of consensus estimates for earnings surprise (Trendlyne, broker data, or none in v1).
- Whether a paid StockTwits / X API is worth its cost at 0.3 weight.
- Starting capital and MIS margin assumption for sizing.
- N per side (1 + 1 default vs 2 + 2 on strong-bias days).
- Licensed Reuters / Bloomberg feed for v3.
- Permitted access method for Screener.in, Briefing.com, MarketMojo, Equitymaster, Investing.com, Chartink and Sensibull (§5.1.1); drop any source without one.
- Credibility weights for the new research and screener sources (Briefing.com, MarketMojo, Equitymaster, Chartink).
- Credibility weights for RBI, SEBI and PIB (suggested 1.0, same as exchange filings).
- Kite Connect developer-credit threshold (₹500 or ₹2,000 of monthly brokerage) that makes the ₹500/month subscription effectively free (§5.1.3).
- Confirm access and terms for the additional free sources (§5.1.2), especially automated downloads from NSE archives.
- Whether NSE participant-wise OI is enough to replace Sensibull in the derivative veto.
- Whether KiteConnect historical candles are already adjusted for splits and bonuses; if so, §5.1.4 adjustment applies only to candles from other sources.
- VPS provider and actual monthly price for phase 2 (budget assumes $40–50, §10.1).
- Fyers API limits and terms: WebSocket symbol limit per connection, depth of free minute history, rate limits, and whether its data terms allow this use (§5.1.3).
- Phase 1 power test results: measured draw, runtime on battery, and whether the power station can feed the UPS or the PC directly (§13.1).
- Cloud news recorder host and the nightly sync method (§13.1).
- Whether to allow cards in special sessions such as Muhurat trading (off by default).
- Kill-switch thresholds (§10.2): 20-card window, 0 R expectancy, 8 R drawdown, 5 consecutive SL hits; tune after paper trading.
- Sentiment accuracy targets (§10.2) and who labels the evaluation set.
- Delay to assume for backfilled news (`fetched_at` = `published_at` + 5 min by default, §5.1.5); replace with the measured source lag per source once recording has run for a month.
- Filing-category map (§5.1.4, §5.3.1): full list of NSE and BSE announcement categories and the event type for each; which categories map to `other`.
- Evidence grade thresholds (§5.3.1: 85% / 70% calibrated direction accuracy) and the source tiers of the research and screener sources.
- Reaction-state thresholds (§5.3.2): abnormal-return thresholds, the 1.5 relative-volume level, and how the priced-in limit of Spec v2 maps onto pre-event drift.
- Regime rules (§5.3.3): ADX and VIX-percentile thresholds; definition of a high-materiality market-wide event for `event_day`.
- Training cutoff of each pinned LLM version, needed to flag `pre_cutoff` backfill extraction (§5.1.6).
- Whether the trader will press Seen on every card; without it, trader reaction and order entry are measured as one segment (§10.0).
- Event types removed from card generation if the alpha-decay study shows the move happens before a manual entry (§10.0): decision rule (e.g. less than 50% of the 15-minute move left at the p75 delay).
- Whether Spec v2 §14.3 should adopt the baseline gate (full system beats technical-only by ≥ 0.05 R).
- Weak-label definition for sentiment fine-tuning: abnormal-return window (30 / 60 min) and threshold (§10.3).
- Shadow period length for challengers (2 or 4 weeks) given about 40 cards a month.
- Whether the chosen LLM provider's terms allow training a small model on its outputs (needed for the v3 distilled event extractor, §10.3).
- Earnings-call transcripts (v2, §5.1.2): confirm the exchange filing categories and how soon after the call transcripts are published; define materiality for `management_commentary`.

---

*TradePilot is a decision-support tool. All trading involves risk. The trader must verify levels and market conditions before every order.*

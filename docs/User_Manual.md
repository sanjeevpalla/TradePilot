# TradePilot User Manual

**TradePilot** is an NSE intraday trading co-pilot. It reads market news as it happens, checks the chart of every stock the news is about, and, when the news and the chart agree and every safety check passes, sends you a **trade card**: a complete plan with entry, stop-loss, targets and quantity. You decide whether to take it. TradePilot never places an order.

This manual explains the whole system, from the news sources at one end to your journal and the learning loop at the other, and then walks through every page of the dashboard. For every page and every feature it covers:

- **What** it is
- **Why** it exists
- **How** it works, and how you use it
- **Advantages** and **limitations**
- Tips, and what to do when something looks wrong

You do not need to read it front to back. Part 1 gives the big picture and the vocabulary; Part 2 covers the dashboard page by page; Part 3 is a reference for the rules, the alerts and daily routines.

---

## Contents

**Part 1: How TradePilot works**
1. [What TradePilot does, in one page](#1-what-tradepilot-does-in-one-page)
2. [The pipeline, end to end](#2-the-pipeline-end-to-end)
3. [A trading day, hour by hour](#3-a-trading-day-hour-by-hour)
4. [Key ideas you will meet everywhere](#4-key-ideas-you-will-meet-everywhere)

**Part 2: The dashboard, page by page**
5. [Signing in and the screen layout](#5-signing-in-and-the-screen-layout)
6. [Cards](#6-cards-page)
7. [Journal](#7-journal-page)
8. [Reviews](#8-reviews-page)
9. [Proposals](#9-proposals-page)
10. [Metrics](#10-metrics-page)
11. [Evaluation](#11-evaluation-page)
12. [Market](#12-market-page)
13. [Sentiment](#13-sentiment-page)
14. [News](#14-news-page)
15. [Events](#15-events-page)
16. [Entities](#16-entities-page)
17. [Settings](#17-settings-page)
18. [System](#18-system-page)

**Part 3: Reference**
19. [Telegram messages](#19-telegram-messages)
20. [Rules reference](#20-rules-reference)
21. [Routines: daily, weekly, monthly](#21-routines-daily-weekly-monthly)
22. [Troubleshooting](#22-troubleshooting)
23. [Glossary](#23-glossary)

---

# Part 1: How TradePilot works

## 1. What TradePilot does, in one page

**What.** TradePilot is a decision-support system for intraday (MIS) trades in NSE F&O stocks. It runs on your own PC as a set of Docker containers, records news and market data all the time, and in market hours turns that into trade cards.

**Why.** News moves stocks, but by the time a person has read a filing, checked the chart, worked out levels and sized the position, much of the move is gone, and in a hurry it is easy to skip a check. TradePilot does the reading, the checking and the arithmetic in seconds, the same way every time, and leaves the decision with you.

**How, in short.**

1. **Record.** News comes from NSE filings, financial media, regulators (RBI, SEBI, PIB) and data feeds; prices come from Zerodha Kite (live) with Fyers as a backup.
2. **Understand the news.** Copies of the same story are grouped into one **event**. Each event is read for direction (good or bad for the stock), materiality (how much it matters) and novelty (is it new), using FinBERT (a finance sentiment model) and an LLM (Claude). Exchange results come with the actual numbers from NSE's XBRL filing.
3. **Score.** Each stock gets a news score **S** (−1 to +1) that fades over time, and a chart score **T** (−1 to +1) from VWAP, moving averages, RSI, volume, futures open interest and strength against the Nifty.
4. **Decide.** When S and T agree in direction and are both strong enough, the stock becomes a candidate. It must then pass **11 vetoes** (time of day, daily loss limit, market risk-off, liquidity, circuit limits, overextension, derivatives, and so on).
5. **Plan.** A **battle plan** is built: entry zone, stop-loss, a ladder of targets, quantity and an expiry time.
6. **Deliver.** The card appears on the dashboard and on Telegram, with a one-paragraph "Why".
7. **Track.** TradePilot follows every card minute by minute: entry, each target, the trailing stop, the exit, and the result in R.
8. **Learn.** Closed cards are reviewed, results are measured against baselines and go-live gates, and changes to the strategy go through a replay test and your approval. Nothing changes by itself.

**What TradePilot does not do.**

- It never places, modifies or cancels orders. Kite access is read-only: it reads market data and, for the journal, your fills.
- It does not trade overnight positions. Every card is flat by 15:15.
- It does not promise profit. A losing card is not necessarily a wrong decision; the metrics show whether the system has an edge over enough trades.

**Paper trading first.** Version 1 runs on your PC in paper mode: every card is "taken" automatically into the journal at the tracker's fills, so results build up without real money. Moving to real money, and possibly to a cloud server, is meant to happen only once the go-live gates on the Metrics page pass.

---

## 2. The pipeline, end to end

```
 News sources ──► Ingestor ──► Gatekeeper ──► Researcher ──► S per stock ─┐
 (filings, media,  (polls,     (de-dup,       (FinBERT, LLM,              │
  regulators)       stores)     link stock,    facts, grade)              ▼
                                cluster)                           Strategy pipeline ──► Card ──► Telegram
 Kite / Fyers ────► Market feed ──► 1-min & 5-min candles ──► T ──►  (score, vetoes,        │       Dashboard
 (live prices,                                                       battle plan, size)     ▼
  futures OI)                                                                          Tracker (lifecycle)
 Macro data ──────► Global Analyst ──► Daily market bias ───────────────────┘                │
 (US futures, GIFT,  (08:45, 11:00, 13:00,                                                    ▼
  VIX, FX, oil, FII)  on macro news)                                          Journal ──► Reviews ──► Learning
```

Each box is a part of the system you can see on the dashboard:

| Stage | What it does | Where you see it |
|---|---|---|
| **Ingestor** | Polls every news source and dataset on a schedule; stores each item with the time it was published and the time it was fetched | System page (sources, datasets, uptime); News page |
| **Market feed** | Streams live ticks from Kite (or Fyers if Kite is down), builds 1-minute and 5-minute candles | Top bar "Feed" chip; Market page |
| **Gatekeeper** | Removes exact and near copies, links each item to a stock (or marks it macro), groups items about the same event into a **cluster** | Events page; System page tile |
| **Researcher** | Reads each event: direction, materiality, novelty, event type, facts, **evidence grade** | Events page; Sentiment page; System page tile |
| **Global Analyst** | Builds the **Daily Market Bias** (Bullish / Neutral / Bearish / Risk-off) from global markets and geopolitics | Bias panel on Cards and Sentiment; System tile |
| **Quant** | Computes indicators and **T** on 5-minute candles | Card numbers; candidates table |
| **Strategy pipeline** | Runs at every 5-minute candle close (and when important news arrives): scores, vetoes, plans, sizes, issues cards | Cards page (cards and candidates) |
| **Delivery** | Writes the "Why", sends Telegram, tracks each card's lifecycle, syncs your Kite fills to the journal | Cards, Journal; Telegram |
| **Learning** | Reviews of closed cards, champion vs challenger, quarterly re-fit | Reviews, Proposals |
| **Metrics** | Results after costs, gates, baselines, veto value, entry modes, latency, replays | Metrics page |

### Point in time: why replays are honest

Every item and every derived value is stored with **when it became available** to TradePilot (`fetched_at`, version `available_at`), not only when it was published. A **replay** of a past day lets the pipeline see only what it could have seen at each minute. This prevents "look-ahead" (using information from the future) and is why results from replays can be trusted to estimate live results.

Two related safeguards:

- **Pre-cutoff flag.** An LLM trained after a news story may "know" what happened next. Trades whose news predates the model's training cutoff are reported apart on the Metrics page (go-live gates).
- **Backfill-assumed timestamps.** Items recovered after downtime carry an assumed time; those trades are also reported apart.

---

## 3. A trading day, hour by hour

All times are IST. Times in brackets are config settings you can change.

| Time | What happens | What you do |
|---|---|---|
| **All night** | Ingestor records news, global markets, GDELT; backups run; the off-site copy goes to Google Drive | Nothing |
| **06:00** | Kite tokens expire (Zerodha's daily reset). Universe of F&O stocks rebuilt for the day | — |
| **06:00–07:30** | Zerodha's reset window: a Kite login made now may be cancelled by Zerodha | Prefer to log in after 07:30 |
| **08:00** | "Session" polling tier starts: sources are polled faster | — |
| **08:30** | Telegram reminder if Kite is not logged in (`guard.kite_reminder_at`) | Log in to Kite on the System page |
| **08:45** | First **market bias** run | Glance at the bias on the Cards page |
| **09:00** | Kite login check: alert if still not logged in | — |
| **09:05** | **Watchlist** stored and sent to Telegram: the stocks with the strongest overnight news | Read it; no action needed |
| **09:15** | Market opens. Pipeline runs at every 5-minute candle close from here | — |
| **09:15** onward | An early Kite login is proven once a check at or after 09:15 passes; the warning clears | — |
| **09:20** | **No-Trade Day** alert if the bias is risk-off | Stand aside |
| **09:30** | **Veto 1 window opens**: cards can be issued from now (`vetoes.start`) | Watch Telegram |
| **09:30–13:30** | Cards may arrive. Each is valid 45 minutes; entry opens at the close of the 5-minute candle in progress | Decide on each card; mark it Seen |
| **11:00, 13:00** | Market bias re-runs (also whenever important macro news arrives, at most every 10 min) | — |
| **13:30** | Veto 1 window closes: no new cards (`vetoes.end`) | Manage open trades |
| **15:15** | **Forced exit**: every open card is closed (`strategy.plan.force_exit`) | Be flat |
| **15:30** | Market closes. Vetoed candidates, baselines and entry modes are priced "as if taken" | — |
| **After close** | Queued replays and challenger tests run; card reviews are drafted | Confirm reviews when convenient |
| **16:00** | Option chain rebuilt from Kite candles if the live chain had gaps | — |

On weekends and NSE holidays the session steps do not run; recording continues at the off-hours pace.

---

## 4. Key ideas you will meet everywhere

### R (risk unit)

**R** is the money you lose per share if the stop-loss is hit, measured from the **worst fill** in the entry zone (the top of the zone for a Long, the bottom for a Short).

- A result of **+2R** means you made twice what you risked; **−1R** means the stop was hit.
- Results are in R so that trades of different sizes and prices compare fairly.
- Expectancy, drawdown and the gates are all in R.

Example: Long, entry zone 1268.7–1272.7, stop 1264.7. Worst fill 1272.7, so R = 1272.7 − 1264.7 = ₹8 per share. TP1 at 2R = 1272.7 + 16 = 1288.7.

### S: news sentiment score (−1 to +1)

For each event about a stock:

```
event value  = d × m × n × w
contribution = event value × c × 0.5^(age / 120 min)
S            = clip(sum of contributions, −1, +1)
```

| Symbol | Meaning | Values |
|---|---|---|
| d | direction | +1 good, −1 bad, 0 neutral |
| m | materiality | event type default (results 0.9, M&A 0.9, regulatory 0.8, order win 0.7, ... routine 0) |
| n | novelty | 1 for new; 0.5 if the same stock had the same type of event in the last 72 h |
| w | source credibility | filings and policy 1.0, Reuters/Bloomberg 0.9, media 0.75, aggregators 0.6, social 0.3 |
| c | corroboration | 0.5 + 0.15 × log2(1 + number of independent sources), at most 1 |
| age | minutes since the first report | overnight news is aged from 09:15, not from when it was published |

S fades with a **120-minute half-life**: news two hours old counts half as much. A card needs **|S| ≥ 0.30**.

### T: technical strength score (−1 to +1)

Computed on 5-minute candles, as a weighted sum of six parts, each between −1 and +1:

| Part | Weight | Formula (Long positive) |
|---|---|---|
| VWAP position | 0.25 | (price − VWAP) ÷ (0.3 × ATR) |
| EMA trend | 0.20 | (EMA9 − EMA21) ÷ ATR |
| RSI momentum | 0.15 | (RSI − 50) ÷ 25; 0 when RSI > 75 or < 25 (overextended) |
| Relative volume | 0.15 | sign of the day's move × (RVOL − 1) ÷ 2, capped at 1 |
| Futures OI buildup | 0.15 | long buildup +1, short covering +0.5, long unwinding −0.5, short buildup −1 |
| Relative strength vs Nifty | 0.10 | RS% since the open ÷ 1.5% |

A missing input (no futures, no volume history yet) scores 0. A card needs **T ≥ 0.20 in the trade's direction**.

### Score and conviction

```
Score = 0.6 × S + 0.4 × T        (S and T must have the same sign)
```

Conviction sets the risk per card:

| Conviction | Rule (before caps) | Risk per card |
|---|---|---|
| **High** | \|Score\| ≥ 0.65, no veto modified it, and the market bias agrees with the direction | 1.0% of capital |
| **Medium** | \|Score\| ≥ 0.45 | 0.75% |
| **Low** | otherwise | 0.5% |

Caps applied after that, in order:
- Bias neutral or missing: High becomes Medium.
- Against the day's bias (veto 10 modify): one step lower.
- Option writers or FIIs against the trade (veto 9 modify): one step lower.
- **Late** card (the stock moved more than 2 ATR with the news before the card): Low.
- Evidence grade not A: High becomes Medium.
- LLM down, or the market bias has no geo-risk reading: High becomes Medium.

### Evidence grade (A / B / C)

How much the reading of a news event can be trusted. It is computed by rules, never from the LLM's own confidence.

| Grade | When | Effect |
|---|---|---|
| **A** | Exchange filing, stock matched from the source or the alias table, an LLM reading, no fact dropped, measured accuracy ≥ 85% | Normal conviction |
| **B** | Accuracy ≥ 70% and no material fact failed the check (media source, FinBERT-only reading, or a fact dropped) | Conviction at most Medium |
| **C** | FinBERT and the LLM disagree on a media-only story; stock linked only by the LLM and not yet confirmed; or accuracy below 70% | Counts in S for reporting but **cannot produce a card** |

Accuracy comes from your labels on the Evaluation page once enough exist; until then provisional values per source tier are used.

### Market bias

A daily view of the whole market, from six inputs: US futures, GIFT Nifty premium, India VIX, USD/INR, Brent, previous-day FII flow. Each scores +1 / 0 / −1 and is weighted into **B**.

- B ≥ +0.3: **Bullish**. B ≤ −0.3: **Bearish**. Otherwise **Neutral**.
- **Risk-off** overrides all of them when India VIX is up more than 10% or S&P futures are down more than 1.5%. A risk-off market is a **No-Trade Day**: veto 3 rejects every card.
- A **major geopolitical event** flagged by the LLM (confirmed by two runs in a row) is a **warning only**: it is shown on the bias panel and marks the day as an event day in the regime, but it does not make the day risk-off. Until 19 Dec 2026 it did; it was changed because it fired while markets were calm (it blocked BSE on 18 Dec, which rose 9%), and a year of India VIX spikes showed market-stress days were no worse for setups than other days.

### Reaction state

How the price has reacted since the news, per stock:

- **confirming**: moved with the news on heavy volume.
- **contradicting**: moved against the news on heavy volume.
- **priced in**: had already moved before the news broke.
- **unreacted**: no clear reaction yet.

A stock that moved more than 2 ATR with the news is **late**: S is halved and conviction goes to Low, unless T confirms the move. Reaction is stored for analysis; apart from "late" it does not change the score.

### Regime

The market's character today: **Risk-off**, **High volatility**, **Trending** (up/down), **Range**, plus an **Event day** flag (RBI policy, Budget, Fed decisions, election results). In version 1 regime is logged for analysis only; it does not change the score. The Metrics page breaks results down by regime.

### Paper vs real

- **Paper trading** (default, `delivery.paper_auto_take` on): every card is journalled as Taken at the tracker's own fills. You can still follow the cards by hand.
- **Real money**: turn paper auto-take off on the Settings page. Then the journal records only your Kite fills, matched to cards automatically.

### Theoretical result

Every card is also priced "as if taken" by the tracker: entry at the worst fill in the zone, an equal part booked at each target, the stop trailing one target behind, and, when the stop and a target fall in the same minute, the stop assumed to come first (conservative). This is the **theoretical R**, shown on every card and used by the metrics, the kill switch and the gates.

---

# Part 2: The dashboard, page by page

## 5. Signing in and the screen layout

### 5.1 Sign-in page

**What.** A single password box. The dashboard runs on your PC at <http://127.0.0.1:8080> and is reachable only from that PC (every port binds to 127.0.0.1).

**Why.** Even on your own machine, the dashboard shows your trades and your broker login; the password keeps anyone else using the PC out.

**How.**
1. Open <http://127.0.0.1:8080>.
2. Enter the password (`TP_DASHBOARD_PASSWORD` in `.env`) and click **Sign in**.
3. You land on the **Cards** page. The session is kept in a signed cookie, so you stay signed in across browser restarts.

| Message | Meaning |
|---|---|
| "Invalid password" (or similar) | Wrong password |
| "API unreachable" | The `api` container is not running: start Docker Desktop, then `docker compose up -d` |

**Limitations.** One shared password, no user accounts. Changing `TP_API_SECRET` in `.env` signs everyone out.

### 5.2 Screen layout

**Sidebar (left).** Pages are grouped in three:

| Group | Pages | Use it for |
|---|---|---|
| **Trading** | Cards, History, Journal, Reviews, Proposals | Day-to-day trading decisions and their follow-up |
| **Analysis** | Metrics, Evaluation, Market, Sentiment, News, Events, Entities | Understanding results, the news and the data |
| **System** | Settings, System | Configuring limits and checking the machinery |

Hover over a page name for a one-line description. On a narrow window the sidebar folds into the ☰ menu button.

**Top bar (right).** Always visible:

| Item | Meaning | What to do |
|---|---|---|
| **System ok / degraded / down** | Overall health: services, sources, backup | If not "ok", open the System page |
| **Feed up / stale / down** | Live market data from Kite. "· Fyers backup" means Kite's stream is down and Fyers is supplying prices. "Market closed" on holidays and weekends | If down on a trading day, check the Kite login on the System page |
| **Live / Offline** | The live connection that pushes card updates to the page. Offline means it is reconnecting; cards still refresh every minute | Usually fixes itself; refresh the page if it stays Offline |
| **API unreachable** | The dashboard cannot reach its server | Check Docker |
| **Clock (IST)** | Current Indian time, to the second | Card times are all IST |
| **☀ / ☾** | Light or dark theme | Your preference is remembered |
| **⇥ Sign out** | Ends the session | — |

---

## 6. Cards page

**What.** The main trading screen. From top to bottom: any pause warnings, the **Daily market bias**, the **Watchlist**, today's **Trade Cards**, and the table of **Candidates today**.

**Why.** Everything you need to decide on a trade is in one place: the market context, the plan, the reasons, and also what the system looked at and turned down, so you can see why there was no card.

**How it updates.** Cards update live over the WebSocket (with a 1-minute refresh as a fallback); the candidates table refreshes every 30 seconds, the bias and watchlist every minute.

### 6.1 Pause warnings

Up to three banners can appear at the top:

| Banner | Cause | What happens | What to do |
|---|---|---|---|
| **Red: "New cards are paused by the kill switch: …"** | The last 20 closed cards have a negative expectancy, the drawdown passed 8R, or 5 stop-losses in a row (§20.8) | No new cards until you resume. Candidates are still evaluated and priced | Review recent cards, then resume with a note on the Metrics page |
| **Orange: "New cards are paused: …"** | The system guard: Kite not logged in, live feed down or no candle for 3 minutes, no news source has polled for 10 minutes, or no market bias today | Cards resume by themselves once the cause is fixed | Fix the cause (usually the Kite login) |
| **Blue: "Before the session: …"** | The same guard conditions, shown before 09:15 as a heads-up | Nothing paused yet | Fix it before the open |

**Why the pauses exist.** A card built on stale prices, missing news or an unknown market is not trustworthy. Pausing is safer than guessing, and candidates are still recorded so nothing is lost for analysis.

### 6.2 Daily market bias panel

**What.** The latest market bias run today, plus the regime.

| Element | Meaning |
|---|---|
| **Label chip** (Bullish / Neutral / Bearish / Risk-off) | Today's bias (§4) |
| **B = +0.30** | The weighted score behind the label |
| **Trigger · time** | "scheduled 08:45", "macro" (re-run on macro news) or "manual", and when |
| **Risk-off: …** (orange box) | The reasons, e.g. "India VIX up 11.2%", "S&P 500 futures down 1.8%" |
| **Input chips** | One per input: US futures, GIFT premium, India VIX, USD/INR, Brent, FII flow. Green: bullish (+1), red: bearish (−1), grey: neutral, faded "n/a": missing or stale. Hover for score × weight, source and time |
| **Geopolitics line** | The LLM's latest grade (none / elevated / major) and the event. "· warning only, not risk-off" when the flag is on; "· not flagged until the next run agrees" or "· flag stays on until the next run agrees" when a single run's grade differs from the flag in force. "Geopolitics not checked (no LLM)" means the LLM was unavailable: conviction is capped at Medium |
| **Regime chip** | Risk-off / High volatility / Trending (up/down) / Range / unknown. Hover for the reasons |
| **Event day chip** | RBI policy, Budget, Fed decision or election results today |

**Why.** The same news trade works differently on a calm day, a risk-off day and an event day. The bias feeds veto 3 (risk-off: no cards), veto 10 (trading against the bias needs a High score) and conviction (High needs the bias to agree).

**Advantages.** Transparent: every input, its value, its age and its weight is visible. Missing inputs score 0 rather than block.

**Limitations.** Inputs like US futures and FII flow describe the overnight and previous day; the bias can lag a sudden intraday change between runs. The geopolitical grade comes from an LLM and can swing; two runs in a row must agree before the flag changes, and the flag is a warning only (it never blocks trades).

### 6.3 Watchlist panel

**What.** Up to 10 stocks with the strongest overnight news (largest |S| of at least 0.05), built at **09:05** and sent to Telegram.

| Column | Meaning |
|---|---|
| **Stock** with ↑/↓ | Symbol and the side the news points to |
| **"results today"** | The company reports today; veto 5 blocks cards on it |
| **S** | News score at the time shown in the chip |
| **Grade** | Evidence grade of the strongest news |
| **Strongest news** | Its headline, event type and how many news events the stock has |

The chip shows "preview · S as of HH:MM" before 09:05 (the list is not stored yet) and "S as of 09:05" after.

**Why.** It tells you before the open which stocks may produce cards, so you can look at their charts.

**Limitations.** Informational only: every stock is still scanned all day, and a stock not on the list can get a card from news that arrives later. A stock on the list may never get a card (the chart may disagree, or a veto may reject it). A risk-off warning appears here too: "Market bias was risk-off at …: a No-Trade Day if it holds".

### 6.4 Trade cards

**What.** One panel per card issued today, newest first. The coloured edge on the left is green for Long, red for Short.

**Header row**

| Element | Meaning |
|---|---|
| **Symbol** | The stock |
| **Long / Short** | Direction |
| **Setup** | "Pullback to EMA9 / VWAP" or "Breakout" (§20.3) |
| **Conviction** | High / Medium / Low (sets the risk) |
| **Grade** | Evidence grade A/B |
| **late** | The stock had already moved more than 2 ATR with the news |
| **Status chip** | Where the card is in its life (table below) |
| **+1.50R** | Theoretical result so far or at the close |
| **Seen** button / "seen HH:MM" | Click when you have read the card. This records your reaction time, used in the latency report |

**The "Why"** below the header is a short explanation written by the LLM from the card's facts, or from a template ("template" shown in small text) when the LLM was slow, off, or its sentence used a fact it could not ground.

**Level tiles**

| Tile | Meaning |
|---|---|
| **Entry zone** | Buy (Long) or sell (Short) anywhere in this range. Below it: the entry window, e.g. "entry 10:00 – 10:42" (entry opens when the 5-minute candle in progress at the card closes, and the card expires after 45 min) |
| **Stop-loss** | Exit price if wrong; "R = ₹8 / share" is the risk per share from the worst fill |
| **TP1 · 2.0R … TP6 · 4.5R** | The target ladder. Each shows the price, how many shares to book there ("Sell 60 shares"), and where the stop moves after it ("then SL to entry", "then SL to TP1"). A tick ✓ marks targets already hit |
| **Quantity · buy/sell** | Shares to trade and the money at risk, e.g. "risk ₹3,750 (0.75%)". The dotted note says which limit set the quantity: **set by risk** (normal), **set by MIS margin**, **set by liquidity**, **set by pool share** (the card's half of the pool with 2 trades a day), or **set by capital pool** (what open trades leave). Hover for the explanation |
| **Value** | Position value at the worst fill, and how much of the capital pool is free |

**Meta lines**
- "ladder ends at R2 at 3.2R" (or "max 6"): what stopped the target ladder; "the stop moves up after each target"; "flat by 15:15".
- S, T, Score, bias, regime, reaction state, and the time the card was issued.

**"Chart & journal"** expands:
- A **1-minute chart** of the day with the entry zone, stop and targets drawn as lines.
- The **lifecycle**: issued, triggered, each target, exit, with times and prices, and the result.
- Your **journal** for this card: **Taken / Skipped**, your Kite fills ("fills from Kite"), P&L, and a **Notes** box (click **Save notes**).

**Card statuses**

| Status | Meaning |
|---|---|
| waiting for entry | Issued; the price has not reached the zone yet |
| in the entry zone | Entry filled (triggered) |
| TP1 hit · SL at entry | First target booked; the stop is now at entry (no loss possible on the rest) |
| TPk hit · SL at TPk−1 | Target k booked; the stop trails one target behind |
| all targets hit | The last target was reached |
| stopped out | Stop hit before TP1 (−1R) |
| break-even after TP1 | Back to entry after TP1 |
| trailing stop after TP2+ | Back to the previous target after TP2 or later |
| expired (no entry) | The zone was not reached within the 45 minutes |
| missed | The zone was touched only before you could have acted (within your measured reaction delay after the card was sent) |
| cancelled | No trade. The chip says why: **trend broke before the entry** (trend guard). Cards before 2026-12-22 may also say **the day's trades were taken** or **no capital left in the pool**: since then those cards are kept as record only (below). Telegram gives the same reason |
| **record only** (extra chip) | The card came past the day's limits: the day's trades were already taken, or no capital was free in the pool. It is **not a trade**: do not take it. It is tracked to its natural end like any card (its status and R show what the plan did), is not sent to Telegram, takes no paper fill and holds no capital, and is left out of every trade count, the daily loss limit, the kill switch, Metrics, Reviews and the Journal. It is there for the History page and analysis. A card that was waiting when the limit filled turns record only, and Telegram says once "do not enter" |
| 15:15 exit | Still open at the forced exit, closed at 15:15 |

**Entry modes: what you may see while waiting.** With the live entry mode **follow + guard + confirm** (§20.4):
- A **pullback** card's zone moves with the EMA9 / VWAP at each 5-minute close until it fills. The stop and targets move with it (R stays the same). Telegram sends "entry zone moved" with the new numbers.
- If a 5-minute candle closes below VWAP or EMA21 (above, for a Short) while waiting, the card is cancelled ("trend broke").
- A touch of the zone fills only when the 1-minute candle closes back at or above the zone top (below the bottom for a Short).

**How to use a card.**
1. Read the Why, the conviction and the grade. Click **Seen**.
2. Wait for the entry window to open (the time under the entry zone). Do not buy before it.
3. Place a limit order in the zone, then a stop-loss order at the SL price.
4. At each target, book the shares shown and move the stop as shown.
5. Be flat by 15:15.
6. On the paper account nothing more is needed. With real money your Kite fills appear in the journal automatically.

**Advantages.**
- The whole plan is computed for you, including sizing to your risk and four separate position caps.
- R is measured from the worst fill, so the risk shown is the most you can lose at the stop wherever you fill in the zone.
- Every number is reproducible and stored with the card.

**Limitations.**
- The plan assumes you can fill in the zone; fast stocks may gap through it.
- The theoretical result assumes the stop comes first when a stop and a target fall in the same minute (conservative), and does not include your actual slippage.
- At most 2 trades taken a day and 2 cards per stock (Settings), so a third good setup is not shown.

### 6.5 Candidates today

**What.** Every stock the pipeline evaluated today, and what happened to it. Toggle **Latest per stock** (one row per stock, its latest run) or **Every run** (every 5-minute evaluation).

| Column | Meaning |
|---|---|
| **Run** | When the pipeline evaluated it |
| **Stock / Side** | Symbol, Long or Short |
| **S / T / Score** | The scores at that run |
| **Grade** | Evidence grade |
| **Result** | **card** (issued), **vetoed**, **not selected** (passed but another candidate ranked higher, or a limit was reached), **no technicals** (no candles), **excluded** (unexplained gap, excluded event type, …) |
| **Why it stopped** | The reason in words, e.g. "S below 0.30", "veto 8: RSI 82 > 75", "2 cards on this stock today (max)" |
| **If taken** | After the close: what the plan would have done as if issued (veto counterfactual), e.g. "sl −1.00R", "target +3.50R" |

Click a row to see the **veto chips**: one per veto checked, in order. Green outline: pass. Orange: modify (e.g. lower conviction). Red: reject (the chain stops there). Grey: switched off. Hover a chip for the reason.

**Why.** "No card" is a valid result, and you should be able to see why. The table also shows near-misses: a stock rejected by one veto, which you may still want to watch.

**Advantages.** Full transparency; the "If taken" column shows whether each veto is protecting you or blocking winners (summed up on the Metrics page).

**Limitations.** "If taken" is filled only after 15:15. A candidate exists only for stocks with news sentiment; stocks moving on chart alone never appear.

### 6.6 Card history (History page)

**What.** Every live card ever issued, record-only ones included, grouped by trading day, newest day first (the last 90 days by default). Each day shows its number of cards, how many won and lost, how many were record only, and the day's theoretical result (trades only). Click a card to open the full card as it looked on the Cards page, with its chart, lifecycle and journal.

| Control | Use |
|---|---|
| **Stock** | Only cards for stocks whose symbol contains this text |
| **All / Long / Short** | One side only |
| **Result** | Won, Lost, No entry (expired, missed or cancelled) or Open (not closed yet) |
| **Cards** | All, Trades, or Record only (cards past the day's limits, see §6.4) |
| **From / To** | The date range, at most a year |

The summary strip adds up the cards shown: days with cards, entered-and-closed cards with wins and losses, win rate, and the theoretical result before charges. These count trades only; record-only cards get their own tile with their combined R, so you can see what the signals past the limit would have added.

**Explanation of the day.** After the market closes on a card's day (15:30 IST), and once the card has finished, opening it shows a detailed explanation above the card:

| Section | What it says |
|---|---|
| **Why it was issued** | The setup, the news (S) and chart (T) scores, the grade and conviction, the reason written on the card, the market context (bias, regime, relative volume), and any warning signs (late, priced in, Low conviction) |
| **The plan** | The zone, stop, targets and 1R, the size and what limited it (risk, capital, the pool share), and the entry and expiry times |
| **What happened** | Each step with its time: entry, targets, stop, expiry or cancellation. A cancelled card names the reason; for the trend guard, the 5-minute candle and the line (VWAP or EMA21) it closed beyond. A card that expired says how close the price came to the zone. Your own fills and rupee P&L, if you journalled them |
| **The rest of the day** | The day's high, low and close after the card was issued, the best move in R from the worst fill, the worst move against it, and when TP1 would have been reached |
| **Other entry modes** | The same plan priced with every entry mode (gross R), with the live mode marked |
| **Review** | The review's cause and notes, if the card was reviewed |

A short **Takeaways** box ends it: for example "the idea was right: the price moved 4.4R in the card's direction, but there was no entry", "stopped out 9 min after the entry", or "entry mode market would have made +2.12R, against no trade for the live mode". Before the close, the panel says when the explanation will be ready.

**Why.** The Cards page shows only today. History lets you look back at any day's cards exactly as they were issued, and see how they played out.

**Limitations.** Days without a card are not listed. Replay cards are not shown. A past card has no **Seen** button: marking it seen later would record a false reaction time.

---

## 7. Journal page

**What.** The record of every card in a date range (the last 30 days by default) and what you did with it.

**Why.** The theoretical result says how the system did; the journal says how *you* did, using your real Kite fills. The gap between the two shows your execution: late entries, early exits, skipped winners.

### 7.1 Summary strip

| Stat | Meaning |
|---|---|
| **Cards** | Cards issued in the range |
| **Closed (theoretical) · won** | Cards that finished, and how many ended positive |
| **Theoretical result** | Sum of theoretical R over closed cards |
| **Taken** | Cards marked Taken (paper or real) out of all cards |
| **Actual result** | Sum of your R on taken cards |
| **Actual P&L** | Rupees on taken cards, before charges |

The caption under the strip recalls how the theoretical result is counted: an equal part booked at each target, the stop trailing one target behind, and the stop assumed first when it and a target fall in the same minute.

### 7.2 Kite fills today that match no card

**What.** Appears only when a Kite fill today could not be matched to a card (a fill matches a card of the same stock from its issue to 90 minutes after).

**How.** For each fill, choose the card it belongs to, or **manual trade (no card)** for trades you made on your own. Linking puts the fill into that card's journal.

### 7.3 Card table

| Column | Meaning |
|---|---|
| Date, Issued, Stock, Side, Conviction | The card |
| **Status** | Final or current status |
| **Theoretical** | Theoretical R |
| **You** | Taken / Skipped / –; a **paper** chip when taken automatically by paper trading |
| **Actual R / P&L** | Your result from the fills |

Click a row for the card's Why, levels, chart, lifecycle and journal box (the same as on the Cards page), where you can set Taken / Skipped and write notes.

**Advantages.** Matches Kite fills to cards automatically; works for paper and real trading; notes keep your reasoning next to the numbers.

**Limitations.** Kite access is read-only and synced every minute in session, so fills appear up to a minute late. P&L here is before charges (the Metrics page uses costs). Fills older than the 90-minute match window must be linked by hand.

---

## 8. Reviews page

**What.** A short review of every card that was entered and has closed. Toggle **Waiting** or **Reviewed**.

**Why.** Losing trades are only useful if you know *why* they lost. A loss because the news was misread needs a different fix from a loss because the market fell, and a correct decision that lost is not a mistake at all. Confirmed causes feed the learning loop.

### 8.1 Summary

"Confirmed causes, {from} to {to} · N waiting": counts per cause for losses and wins. Hover a chip to see what that cause feeds.

### 8.2 One review

| Element | Meaning |
|---|---|
| Header | Symbol, side, status, theoretical R, "losing card: root cause" or "winning card: light review", close time |
| **LLM draft: …** | The cause the LLM proposes from the card's facts, with its reason. "(rules said …)" when the rule-based guess differs |
| **Cause buttons** | Pick the cause you agree with (hover for the meaning) |
| **Notes** | Optional |
| **Confirm / Update** | Saves your decision |
| **Show facts** | The facts the review is based on: times, prices, moves, Nifty during the trade, reaction, etc. |

The draft labels: "LLM draft", "LLM draft · reason not checked" (it used a number not in the facts), "win: rule-based guess only" (wins skip the LLM), "LLM off / failed: rule-based guess only".

**Loss causes**

| Cause | Meaning | Feeds |
|---|---|---|
| sentiment wrong | The news was read in the wrong direction or materiality | Sentiment model, prompts |
| priced in | The move had already happened before the card | Priced-in limit, reaction thresholds |
| too slow | The move happened between publication and the entry | Alpha-decay study, allowed event types |
| technical failure | News was right; the setup or levels failed | Weights, ATR multiplier |
| macro shock | Market-wide move after the card was issued | Macro veto review |
| execution | Late entry, slippage, or not following the plan | Your process only; never changes the model |
| normal variance | Correct decision, unlucky outcome | Nothing |

**Win causes**: **as stated** (the news and chart played out), **market drift** (mostly the whole market), **other reason** (won, but not for the stated reason).

**How to use it.** Once a day or a week, go through Waiting, read the facts, pick a cause, confirm. It takes a minute per card.

**Advantages.** Structured causes turn reviews into data; the LLM draft saves time; "normal variance" protects you from over-fitting to bad luck.

**Limitations.** Nothing changes automatically from reviews; they inform the re-fits and proposals you approve. Only entered cards get a review (expired or missed ones do not).

---

## 9. Proposals page

**What.** The **champion and challenger** process: how the strategy's learnable settings change, safely.

- The **champion** is the configuration running now: the config file plus any approved changes.
- A **challenger** is a proposed change. It is replayed next to the champion on the same recorded days, and you approve it only if it is clearly better.

**Why.** Tuning a strategy by gut feeling after a few trades is the fastest way to over-fit. Every change must be tested on the same days as the current setup, beat it by a margin after costs, and get your approval with a written reason. Every version is kept, so you can roll back.

**What is learnable.** Score weights and minimums, conviction cut-offs, stop distance, swing buffer, breakout volume and zone, zone depth, card validity, priced-in and reaction thresholds, RSI limits for veto 8, and the directionless-market thresholds for veto 4.

**What is never learnable.** Risk per trade, daily loss limits, the kill switch, sizing, session times and the target ladder. Those are yours, on the Settings page.

### 9.1 Running now

"Running now: config {version} (champion #N)" or "(the config file as is)", with chips for every learned value that differs from the file ("s_min 0.30 → 0.35").

### 9.2 Waiting for a decision

One panel per challenger:
- Its source (**quarterly re-fit** or **manual**), reason, and the changes.
- The paired replay: "Replaying {days} after the close…" while running; then a table comparing champion and challenger on **entered cards, expectancy after costs, profit factor, win rate, max drawdown, total R**.
- **Eligible for promotion** (green) or **Not eligible** with the reasons. To be eligible, the challenger must beat the champion's expectancy by **0.05R after costs**, on at least **30 entered cards**, with no deeper drawdown.
- A **decision note** (required), then **Approve** (only when eligible) or **Reject**.

### 9.3 New proposal

1. Choose a **Setting**; the box shows its current value and allowed range, and a description below.
2. Enter a value and click **Add**. Repeat for several settings.
3. Write **Why** (for example "reviews show priced-in losses") and click **Propose**.
4. The replay runs after the close over the last 20 trading days. Come back the next day to decide.

### 9.4 Walk-forward re-fit (quarterly)

**What.** An automatic search over S weight, S minimum and T minimum: it fits on 4 months of priced candidates, tests on the next month, and rolls forward. A set that is better **out of sample** becomes a challenger, which still needs its replay and your approval.

**How.** It runs by itself once there are at least 100 closed cards. **Run now** starts it; tick "ignore the 100-card minimum" to force it early (results on few cards are unreliable).

### 9.5 Versions

Every decided version: champion, retired, rejected, with its changes, date and note. With a **rollback note**, you can **Restore** a retired version or click **Run the config file as is** to drop all learned changes.

**Advantages.** Changes are tested, reversible and documented; learning cannot touch your risk settings.

**Limitations.** Replays need recorded data, so a challenger can only be judged on days TradePilot was recording. With few trades, most challengers are "not eligible", which is intended.

---

## 10. Metrics page

**What.** The results of the system, measured honestly: after slippage and charges, against baselines, by category, per veto, per entry mode, plus latency, replays and the kill switch.

**Why.** Before risking real money you need evidence that the system has an edge, that the edge comes from the news (not just market drift), and that each rule earns its place.

**Date range.** **From / To** at the top (last 90 days by default) applies to every section. The title says "live (paper: every card, taken or skipped)" or "replay #N" when you are viewing a replay (**Back to live** returns).

All results are in R **after costs**: 0.05% slippage per side and Zerodha intraday charges (brokerage 0.03% capped at ₹20 per order, STT 0.025% on sells, exchange 0.00297%, SEBI ₹10/crore, stamp duty 0.003% on buys, GST 18%), at a standard Medium-conviction size.

### 10.1 Kill switch line

"Kill switch armed · last 20 closed: +0.21R · drawdown 1.50 R · 0 SL in a row". When it has triggered, a red panel shows the reason, the time, and a **review note** box (at least 10 characters) with **Resume cards**. Write what you checked and why you are resuming.

### 10.2 Summary and equity curve

| Stat | Meaning |
|---|---|
| **Cards** | Cards issued (hover: expired, missed, cancelled, open) |
| **Trades** | Cards that entered |
| **Expectancy (after costs)** | Average R per trade. Hover for before costs |
| **Win rate** | Share of trades with R > 0 |
| **Profit factor** | Gross wins ÷ gross losses |
| **Max drawdown** | Largest fall from a peak, in R |
| **Total** | Sum of R |
| **You (journal)** | Your taken cards and average R; hover for skipped and P&L |

The **equity curve** plots cumulative R by day (it appears after two closed trades).

### 10.3 Go-live gates

The conditions to meet before trading real money. Each row shows a tick or a cross, the target and the current value.

| Gate | Target |
|---|---|
| Sample size | ≥ 100 trades |
| Expectancy after costs | > +0.15R |
| Profit factor | > 1.3 |
| Max drawdown | < 8R |
| Stability | positive in ≥ 2 of the last 3 months |
| Beats technical-only | by ≥ 0.05R |

The note below says how many trades were left out because their news predates the LLM's training cutoff or has an assumed timestamp, and the expectancy without them.

### 10.4 By month

The same statistics per month, to see whether results are stable or come from one lucky month.

### 10.5 System vs baselines and alternative scorers

Every scorer picks from the **same stored candidates** with the same plan, exits and costs, one pick per side a day:

| Scorer | Picks by |
|---|---|
| **System (cards)** | The real cards |
| **A, no vetoes** | The champion score without vetoes (compare baselines with this) |
| **B: reaction-gated** | The champion only when the reaction is confirming or unreacted |
| **D: fade (report only)** | Trades *against* news the price contradicted on heavy volume |
| **Sentiment only** | S alone |
| **Technical only** | T alone, on the news universe |
| **Random** | Random picks (fixed seed) |

**Why.** If "Technical only" or "Random" does as well as the system, the news adds nothing. The gate "Beats technical-only" comes from this table.

**Limitation.** Candidates exist only for stocks with news, so "Technical only" ranks the news universe by T, not the whole market.

### 10.6 Cards by …

Results split by **Regime, Evidence grade, Reaction, Conviction, Setup, Market bias, Point in time**. Rows with fewer than 30 trades are faded with a * : shown, but not to be used for decisions.

### 10.7 Veto value (counterfactuals)

For each veto: how many setups it rejected (once per setup per day), how many would have entered, and their average and total R as if issued. A veto whose rejections average above **+0.1R over 50 or more** is blocking winners and is flagged **review**.

### 10.8 Entry modes

The same plans priced under each way of filling the entry (§20.4): **fixed, fixed+guard, fixed+confirm, tolerance, tolerance+guard, follow, follow+guard, follow+guard+confirm, market**. Toggle **Cards issued** or **Every setup** (every distinct plan, including vetoed ones).

| Column | Meaning |
|---|---|
| Plans | Plans priced |
| Fills | Plans that entered (and %) |
| Runs caught | Of the plans whose price ran 2R beyond the worst fill, how many this mode entered |
| False entries | Fills stopped before TP1 (and % of fills) |
| Win rate, R / fill | Per entered trade |
| **R / plan** | Per plan, a missed entry counting 0: the fairest comparison (the best is bold) |
| Total R | Sum |

The **live** row is highlighted. Change the live mode on the Settings page only when another mode wins here over enough plans.

### 10.9 Latency

**What.** How fast a card gets to you, and how fast you act.

- **TradePilot's own time**, per stage (fetched → clustered → researched → run → sent), p50 and p95 against a budget; the total target is **under 60 s at p95**. Rows over budget are marked.
- **Your chain to the entry**: source lag (published → fetched), TradePilot (fetched → sent), you see it (sent → Seen), you decide (Seen → order), fill (order → fill), with the average **price move in ATR** during each segment (what waiting cost).
- **By source**: TradePilot's time and each source's own publication lag. "catch-up" items (recovered after downtime) are left out.
- **Trader delay**: backtests count a card as tradable only after your p75 delay (assumed 120 s until 20 journal fills give a measured value). A zone touched only before that counts as **missed**.

### 10.10 Replays

**What.** Re-run recorded days through the pipeline, point in time, with the current config.

**How.** Pick **From / To**, add a **Note**, click **Queue replay**. Replays run after the market closes (they never compete with live trading). The table shows status, progress, cards and expectancy; **View** switches the whole page to that replay's results; **Cancel** stops a queued or running one.

**Use it to:** check a rule change on past days, compare periods, or investigate a missed move.

**Advantages of the page as a whole.** Honest (after costs, point in time, baselines, small-sample warnings) and actionable (gates, veto review flags, entry-mode comparison).

**Limitations.** Paper results assume fills at the plan's prices plus fixed slippage; real fills can be worse on fast stocks. Small samples move a lot: wait for the gates' 100 trades.

---

## 11. Evaluation page

**What.** Your labels of what news actually means, used to measure the system's reading accuracy, calibrate the evidence grades, and study how fast the news edge decays.

**Why.** The system's sentiment, event types and stock links are only as good as their measured accuracy. Your labels are the ground truth. The monthly goal is shown at the top ("12 of 50 labels this month").

### 11.1 Labeller

**How.**
1. A news event is shown: source tier, time, linked stocks, headline and the items' text, with links to the originals.
2. Label it **before** you see the system's reading:
   - **Direction for {stock}**: Positive / Neutral / Negative.
   - **Materiality**: Low / Medium / High.
   - **Event type**: from the list.
   - **Listed company the news is about**: the NSE symbol, or empty if none.
3. **Save label**. The system's reading is then shown (overall direction, LLM, FinBERT, agreement, event type, grade, entity confidence). If yours differs, it is queued for a **second pass**.
4. **Next** for the next item, or **Skip**.

### 11.2 Second pass

Items where you and the system disagreed. Look again with the system's reading visible, then **Confirm** to keep or correct your label. This catches your own mistakes.

### 11.3 Accuracy report

Accuracy on your labels for **direction** (positive vs negative; neutral excluded), **event type** and **entity** against targets (75%, 80%, 95%), plus the LLM and FinBERT separately. Below about 100 labels these figures move a lot.

**Evidence calibration.** Direction and event-type accuracy per cell of (source tier, event-type origin, model agreement). Cells with fewer than 30 directional labels are faded and fall back to a coarser cell. **Rebuild now** recomputes the table; the Researcher reloads it every 10 minutes. These accuracies decide grade A (≥ 85%) and B (≥ 70%).

### 11.4 Alpha decay

**What.** For each event type, the share of the move (to 60 minutes after publication, net of the Nifty) still left if you enter after 30 s, 1, 2, 5 and 15 minutes. Your p75 delay from news to fill is shown.

**Why.** Some news moves the price within seconds; trading it by hand only buys the end of the move. Event types with less than half the move left at your delay are listed as **too fast to enter by hand**; add them to `strategy.excluded_event_types` in the config file to stop carding them.

**How.** It runs by itself after each month. Enter a month (YYYY-MM) and click **Study month** to run it on demand. Faded rows have fewer than 30 events.

**Advantages.** Grounds the evidence grades in measured accuracy instead of assumptions; tells you which news you are too slow for.

**Limitations.** Needs your time: about 50 labels a month. Until there are enough labels, grades use provisional values.

---

## 12. Market page

**What.** A simple market screen: the universe (F&O stocks and 12 indices) with the last price and change, and a candlestick chart of the selected symbol.

**How.**
- **Filter** by symbol or company name. Indices are in bold.
- Click a row to chart it. The header shows the company name, its future and lot size.
- Choose the candle interval: **1m, 5m, 15m, 1d**.
- During a session with the feed up, prices and the forming candle refresh every 5 seconds ("live"); otherwise "market closed: last stored prices".
- Under the chart: number of candles, their source (kite, fyers, live) and the time zone.

**Why.** To look at a stock's chart without leaving TradePilot, using exactly the candles the system uses.

**Limitations.** Not a charting platform: no indicators or drawing tools. The universe is built at 06:00 on trading days (or by the first backfill); an empty list before then is normal on a fresh install.

---

## 13. Sentiment page

**What.** The current news score **S** of every stock above a threshold, with the market bias panel on top.

**Controls.** A **Symbol** filter and a **Minimum |S|** slider (0 to 0.6; default 0.10). The text on the right recalls that S fades with a 120-minute half-life and a card needs |S| ≥ 0.30.

| Column | Meaning |
|---|---|
| **Stock** | Symbol |
| **S** | A bar (green right for positive, red left for negative) and the value |
| **Grade** | Grade of the strongest contribution |
| **Events** | Number of news events contributing |
| **Strongest event** | Its headline |

Click a row to see every **contribution**: its value, direction, grade, event type, d·m·n·w, corroboration c, decay (and age), and headline (formulas in §4).

**Why.** To see which stocks the news currently favours, and exactly why S has its value. Useful when a card did or did not appear, or to anticipate cards.

**Limitations.** S is only half of a card; a high S with a chart going the other way produces no card. S decays continuously, so the page refreshes every 30 seconds.

---

## 14. News page

**What.** Every item every source has recorded, newest first, refreshed every 15 seconds.

**Filters.** **Type** (filing, news, policy), **Source**, **Symbol**, **Search headlines**, and **Linked only** (hide items not linked to a universe stock or to market-wide news).

| Column | Meaning |
|---|---|
| **Published** | Publication time (IST) |
| **Source** | Publisher and source type |
| **Symbol** | Linked stocks (click a chip to filter by it). "not linked" or the de-duplication outcome below |
| **Headline** | Opens the original; a chip shows the filing category when there is one |
| **Timestamp** | How the time was obtained and the source's lag (published → fetched). Green **exchange exact**: the exchange's own time. Blue **feed**: a feed time with time zone. Orange **inferred**: no zone, date only, missing or future. Grey **backfill assumed**: recovered later, first-seen time assumed |

Click **Load more** at the bottom for older items.

**Why.** It is the raw input: check that a source is working, find the original of a story, or see how quickly a publisher reports.

**Limitations.** This is the unprocessed feed: it includes copies, routine filings and unlinked items. The Events page is the cleaned view.

---

## 15. Events page

**What.** News grouped into **events**: one row per real-world event, however many outlets reported it. Click a row to open the event drawer.

**Filters.** **Scope** (stock, macro), **Event type**, **Symbol**, and **Hide routine filings** (on by default).

| Column | Meaning |
|---|---|
| **First seen** | When the first report arrived |
| **Stock** | Linked stocks, or "macro" for market-wide news |
| **Type** | Event type. Filled chip: set by rule from the exchange's filing category. Outlined: set by the LLM. Faded: zero materiality |
| **Headline** | Latest headline; "v3" when the event has been updated |
| **Sources** | Best source tier and number of independent sources (hover: items, credibility) |
| **Direction** | positive / negative / neutral, or "pending" while being read. Hover: FinBERT margin, LLM status, novelty |
| **Grade** | Evidence grade |

### 15.1 Event drawer

- The headline, stocks, type, sources, direction, grade; "held: social only" when only social sources reported it.
- **First published** and **first usable** (when TradePilot could first act on it).
- **Versions**: the event's history. Each time a new source joins or the reading changes, a new version is added with its availability time. A replay at time t sees only the version available then. "carried" means the direction was carried over from the previous reading.
- **Facts**: for results, figures straight from the exchange's XBRL filing ("exchange XBRL"); every other number is checked against the source text. "sources disagree" marks a conflict; dropped facts are counted ("a number was not in any source").
- **Market reaction** (stock events): per stock, the **state**, **Move** since the first report (in 5-minute ATR; above 2 is late), **Abnormal** return net of the sector or Nifty, **RVOL** against the 20-day average for the time of day, and **Pre-drift** in the last hour and 5 days.
- **Items**: each report with publisher, time and its de-duplication role: **new** (started the event), **semantic** (a new source with similar meaning), **near** (a syndicated copy, counted with its original), **exact** (identical copy, ignored).

**Why.** It shows the system's understanding of the news, so you can judge it, and explains a card's S.

**Advantages.** Copies don't inflate the signal; versions keep the history honest; facts are verified.

**Limitations.** Clustering by meaning is not perfect: two different stories about the same stock can occasionally merge, or one story split. Report persistent cases; aliases and thresholds can be tuned.

---

## 16. Entities page

**What.** A review queue for links between news and stocks that the alias table could not make by itself. Toggle **Waiting (N)** or **Decided**.

**Why.** Linking a story to the wrong stock is worse than missing it. When a headline names a distinctive word of a universe company ("Kotak", "Hyundai") but the alias table did not match it, the LLM picks the company. That link counts only as **grade C** (it can move S, never make a card) until you confirm it.

| Kind | What you do |
|---|---|
| **LLM link: grade C until you confirm it** | Check the headline; **Confirm link** or **Reject**. Rejecting removes the item from its event |
| **No LLM answer: not scored until you link it** | Choose the stock under "About:" then confirm, or reject |
| **Alias suggested by the LLM** | A new company name for a stock; **Approve alias** or **Reject** |

When confirming a link you can tick **also add an alias** and type it, so the alias table matches that name by itself from then on.

**Advantages.** You stay in control of the alias table, which improves over time; mistakes are contained by grade C.

**Limitations.** Aliases apply to news from the approval on (past items are not re-linked). Unreviewed links never produce cards, so a backlog here can cost cards.

---

## 17. Settings page

**What.** Your trading limits and preferences, editable without touching files: sizing, daily limits, the target ladder, the entry window and filters, execution, and the safety pause.

**Why.** These are your decisions, not the system's to learn: how much capital, how much risk per trade, how many trades a day, when to be flat. They never change through Proposals.

**How it works.**
- The config file (`config/tradepilot.yaml`) is the base. A value you save here is stored in the database **over** the file and used from the **next pipeline run** (within a minute in session).
- Cards already sent keep their numbers.
- Each change is recorded in the **Change history** with its time, old and new value, and your note.

**How to use it.**
1. Edit a value. The row is highlighted; the sticky bar at the top shows "Save N changes".
2. Out-of-range values are flagged in red with the allowed range ("Fix the highlighted values to save").
3. Optionally type a **Note**, then **Save**. **Discard** drops unsaved edits.
4. A changed row shows "file: {value}" and an ↶ button to put it back to the file value on the next save. **Reset all** puts every setting back to the file (asks to confirm).
5. The chip "N changed from the file" and the config version show what is running.

### 17.1 Cards and daily limits

| Setting | Default | Range | Meaning |
|---|---|---|---|
| Daily card limit | taken | taken / per_side | **taken**: cards in any direction until the max trades are taken; **per_side**: N Long and N Short cards a day |
| Trades taken a day | 2 | 1–10 | With "taken": once this many entries fill, waiting cards and every new card are **record only**: tracked for History and analysis, never traded |
| Long and Short cards a day | 1 | 1–5 | With "per_side"; cards past it are record only |
| New card after one with no entry | on | — | A card that expired or was missed lets the stock get a new card |
| Cards on one stock a day | 2 | 1–5 | Upper limit per stock |
| Daily loss limit: stop-losses | 2 | 1–10 | Veto 2 stops new cards after this many stops today |
| Daily loss limit: loss | 2R | 0.5–10 | ... or after this much loss today |

### 17.2 Capital and sizing

| Setting | Default | Meaning |
|---|---|---|
| Trading capital | ₹5,00,000 | Used for all sizing: **set it to your capital** |
| One capital pool | on | A card's position value is capped at capital × pool leverage, less what open trades hold (freed on exit) |
| Pool size | 1× | Pool as a multiple of capital |
| Split the pool | on | Each card's position value is capped at the pool ÷ the day's trades (max trades taken): with 2 trades a day and ₹5 lakh, ₹2.5 lakh each, so the first card cannot use the room the second needs |
| Risk per card, High / Medium / Low | 1.0% / 0.75% / 0.5% | Money at risk at the stop, as % of capital. Halved on a directionless day (veto 4) |
| Position value cap (MIS margin) | 5× | Position value at most capital × this |
| Liquidity cap | 1% | Position value at most 1% of the stock's average 5-minute traded value |

Quantity = capital × risk % ÷ R, then reduced by any of the caps; the card says which limit decided it (§6.4).

### 17.3 Stop, targets and exit

| Setting | Default | Meaning |
|---|---|---|
| Veto 11: stop farther than | 1.2% | Plans with a wider stop are rejected |
| First target | 2R | TP1 |
| Each next target | 0.5R | TP2 = 2.5R, TP3 = 3R, … |
| Most targets | 6 | Ladder length (equal parts booked at each) |
| Flat by | 15:15 | Forced exit |

### 17.4 Entry window and filters

| Setting | Default | Meaning |
|---|---|---|
| Veto 1: no new cards before / after | 09:30 / 13:30 | The card window |
| Entry mode | follow | **fixed**: the zone as made; **tolerance**: the zone top raised; **follow**: a pullback zone follows EMA9 / VWAP until it fills. Compare modes on the Metrics page first |
| Tolerance | 0.1 ATR | For "tolerance" |
| Trend guard | on | A 5-minute close below VWAP or EMA21 (above, for a Short) cancels a waiting card |
| Confirmed fill | on | The touching 1-minute candle must close back at or above the zone top (below the bottom for a Short) |
| Entry opens after the candle | 5 min | No fill until the 5-minute candle in progress at the card closes (a card at 09:35 fills from 09:40). 0: at once |
| Vetoes switched off | none | Only 4 (directionless), 9 (derivative OI) and 10 (bias conflict) can be switched off. |
| Veto 5: minutes around events | 30 | No cards this long before and after RBI policy, Budget, etc. |
| Veto 6: minimum traded value | ₹100 cr | Average daily |
| Veto 6: widest spread | 0.05% | Bid-ask |
| Veto 7: band distance | 1% | No card within this % of the price band (circuit) |

### 17.5 Execution

| Setting | Default | Meaning |
|---|---|---|
| Paper trading auto-take | on | Every card goes into the journal as Taken at the tracker's fills. **Turn off for real money**: then you take cards yourself and the journal uses your Kite fills |

### 17.6 Safety pause

| Setting | Default | Meaning |
|---|---|---|
| Pause when the market bias is missing | on | No cards without today's bias |
| Exclude a stock gapping | 15% | With no corporate action today: likely a data error or an unexplained event |
| Pause when no candle for | 180 s | Feed stalled |
| Pause when no news source has polled for | 10 min | The news side is blind |

**Advantages.** Immediate, validated, reversible, audited. No restart needed.

**Limitations.** Learned values (score cut-offs, stop distance, RSI limits) are not here; they change only through Proposals. Other config (sources, weights, costs, gates) is edited in the config file, followed by a restart of the services.

---

## 18. System page

**What.** The health of every part of TradePilot: session, market feed, broker logins, news recording, the processing workers, backups, sources, datasets, uptime and history coverage.

**Why.** A trading system that silently stops recording is worse than none. This page shows at a glance whether everything is working, and Telegram alerts you when something breaks (§19).

### 18.1 Banners

- **Login result** after returning from a broker login: "Kite login stored for {user}. It is valid until 06:00 IST tomorrow", or the error. An extra warning appears if you logged in before 07:30.
- **"Kite is not logged in today, so there is no live market data"** on a trading day without a valid Kite session.

### 18.2 Tiles

| Tile | Shows | Watch for |
|---|---|---|
| **Session** | Trading day or holiday/weekend; polling tier (session / off_hours / holiday); config version | — |
| **Kite market feed** (or "Fyers backup") | up / stale / down, since when | Down on a trading day |
| **Kite login** | valid / expired / missing / rejected; user ID; "valid until"; when the token was last checked | See below |
| **Fyers login** | Same; only needed on days you run a history backfill | — |
| **Recorded today** | News items today; "N source(s) stale" | Stale sources |
| **Gatekeeper (news → events)** | running; queue; 24 h counts of new events, joined, exact copies, not linked; filing categories not mapped in `filing_categories.yaml` | A growing queue; unmapped categories (add them to the file) |
| **Researcher (events → sentiment)** | running; queue; 24 h directions and grades; LLM mode: on / off (FinBERT only, grade at most B) / key rejected | LLM not "on" |
| **Global Analyst (market bias)** | today's label, runs today, last and next run | No run today by 09:00 |
| **Strategy pipeline (cards)** | cards today, runs today, last run status | Failed runs |
| **Delivery** | running; Telegram on/off; open cards; Kite fills today; unmatched fills; open alerts | Telegram off; open alerts |
| **Database backup** | last good local backup, size; **Off-site**: the latest encrypted copy on Google Drive and how many are kept | Status not ok; "not set up" |

### 18.3 Kite login: the daily step

**What.** Zerodha issues an access token valid until 06:00 IST the next day. Without it there are no live prices and therefore no cards.

**How.**
1. Click **Log in to Kite**. You go to Zerodha's own page; your password and TOTP go only to Zerodha.
2. After signing in you come back to the System page with a success banner. The feed starts within a minute.
3. **Check now** asks Kite whether the token still works ("Token works.", "The broker refused the token: log in again.", "No answer from the broker; try again in a minute."). The worker also checks every 10 minutes from 06:00 to the close.

**The early-login warning.** Zerodha resets tokens at 06:00 and sometimes cancels tokens made between 06:00 and 07:30. A login in that window shows an orange warning. It **clears once a check at or after 09:15 finds the token still working** (either the 10-minute check or **Check now** after 09:15). If Zerodha cancels the token, the tile turns "rejected" and Telegram alerts you: log in again. To avoid the warning altogether, log in after 07:30.

**Prerequisites (once).** API key and secret in `.env`; the Kite app's redirect URL set to `http://127.0.0.1:8080/api/v1/broker/kite/callback`. A greyed button with "Add the Kite API keys to .env first" means this is not done.

### 18.4 Sources table

One row per news source: name and publisher, type, **status** (ok / failing / stale / disabled / needs key), failures, last OK, items today, total, last error. Disabled sources are faded.

Sources: NSE filings (JSON and RSS), NSE deals, Economic Times (markets, stocks), Mint (markets, companies), Business Standard (markets, companies), NDTV Profit, Finnhub, RBI (press releases, notifications), SEBI, PIB, MoSPI calendar.

### 18.5 Datasets table

Same layout for exchange, derivatives and macro datasets: F&O ban list, MWPL, surveillance (ASM/GSM), event calendar, corporate actions, symbol changes, index constituents, bhavcopy, F&O bhavcopy, participant OI, option chain, FII/DII, GIFT Nifty, NSDL FPI, Yahoo quotes (global futures, FX, Brent), FRED, EIA, GDELT. "needs key" (blue) means an optional free API key is not set in `.env`.

### 18.6 Recorder uptime

"Running since … · last heartbeat …", and a table of every period the recorder was down: from, to, duration, and cause (**stopped** for a restart or shutdown; **power cut, crash or PC off** otherwise). Each source fills its own gap on its next run, as far back as it can (README, "If the PC loses power or network").

### 18.7 Recorded datasets (expand)

Row counts and the latest date of every exchange, derivatives and macro table.

### 18.8 Candle history (expand)

Per symbol: number of 1-minute bars and their date range, and daily bars. Use it to check that the history backfill covered every stock.

**Advantages.** Everything in one place, with the errors in plain words; recovery after downtime is automatic and visible.

**Limitations.** A single PC cannot recover everything after a long outage (GIFT Nifty snapshots, expired option chains, some feeds' depth); see the README.

---

# Part 3: Reference

## 19. Telegram messages

TradePilot sends to your Telegram chat when `TP_TELEGRAM_BOT_TOKEN` and `TP_TELEGRAM_CHAT_ID` are set in `.env` (the Delivery tile shows "Telegram on").

| Message | When | What to do |
|---|---|---|
| **New card** | A card is issued: stock, side, setup, conviction, entry zone, entry window, stop, targets with shares per target, quantity, risk, Why | Decide |
| **Card status** | Triggered, each target hit (with the new stop), stop, break-even, trailing stop, expired, missed, cancelled, 15:15 exit | Follow the plan |
| **Entry zone moved** | A waiting pullback card's zone followed EMA9 / VWAP (entry mode follow); new zone, stop and targets; a note if the trend broke | Move your limit order |
| **Watchlist** | 09:05 | Read |
| **No-Trade Day** | 09:20 if the bias is risk-off | Stand aside |
| **Kite login reminder** | 08:30 if Kite is not logged in; an alert at 09:00 if still missing | Log in |
| **Broker token refused** | A check finds the Kite (or Fyers) token cancelled | Log in again |
| **Feed down / on backup** | The Kite stream is down, or prices come from Fyers | Check the System page |
| **Cards paused** | The system guard pauses cards (reason given), and again when they resume | Fix the cause |
| **Kill switch** | New cards paused by the kill switch | Review; resume on Metrics |
| **Pipeline failing** | 2 pipeline runs in a row failed | Check logs |
| **Unexplained gap** | A stock gapped more than 15% with no corporate action: excluded today | — |
| **Source timestamps** | A source suddenly dates many items by inference | Usually a source format change |
| **LLM quality** | Fact-check failures, or FinBERT and the LLM disagreeing at twice the usual rate | Watch the readings |
| **Event calendar** | No RBI / Budget window configured for the next 75 days | Add the dates to `vetoes.event_windows` |
| **Clock drift** | The PC clock is more than 1 s off | Sync Windows time |
| **Backup / off-site backup** | A backup failed or is stale | See the Database backup tile |
| **Worker down** | The ingestor or the delivery worker stopped | `docker compose up -d` |
| **Service error** | An error flagged by any service (at most hourly per error) | Check logs |

Each problem alert is sent once when it starts and once when it is resolved, not repeatedly.

---

## 20. Rules reference

### 20.1 From candidate to card

A stock becomes a **candidate** at a pipeline run when it has news sentiment. It becomes a **card** only if, in order:

1. **|S| ≥ 0.30** and **T ≥ 0.20** in the same direction as S (a late stock's S is halved unless T confirms).
2. Evidence grade **A or B** (grade C never makes a card).
3. Not **excluded** (unexplained gap, excluded event type, no technicals, stale candles over 10 minutes old).
4. It passes all **11 vetoes** (§20.2).
5. It is **selected**: the best candidates first, within the daily limits (trades taken, cards per stock, recard rules).

### 20.2 The 11 vetoes

Checked in order; the first **reject** stops the chain. A **modify** keeps the card but changes it.

| # | Name | Rejects when | Modifies when |
|---|---|---|---|
| 1 | Time | Outside 09:30–13:30 | — |
| 2 | Daily loss limit | 2 stops or a 2R loss today | — |
| 3 | Macro | Market bias risk-off (No-Trade Day) | — |
| 4 | Directionless | — | Nifty ADX < 18 and first-hour range < 0.35%: half size, High conviction only |
| 5 | Event risk | Within 30 min of RBI policy / Budget etc., or the company reports results today | — |
| 6 | Liquidity | Average traded value < ₹100 cr, or spread > 0.05% | — |
| 7 | Circuit / ban | In the F&O ban list, under surveillance, or within 1% of the price band | — |
| 8 | Divergence | Long: price below VWAP, EMA9 below EMA21, or RSI > 75 (Short: the mirror, RSI < 25) | — |
| 9 | Derivative OI | Futures against the trade (short buildup for a Long); or option writers lean ≥ 80% against with ≥ 5% of near-strike OI moved and the futures do not confirm | Option writers against but futures confirm; or FIIs at an extreme of their own 60-day positioning: conviction one step lower |
| 10 | Bias conflict | Against the day's bias with \|Score\| < 0.65 | Against the bias with a High score: conviction one step lower |
| 11 | Plan quality | No plan, stop farther than 1.2%, or a chart level (PDH, R1, R2, CPR) before TP1 | — |

Vetoes 4, 9 and 10 can be switched off on the Settings page. Each veto's value is measured on the Metrics page.

### 20.3 The battle plan (Long; Short is the mirror)

| Part | Rule |
|---|---|
| **Setup** | **Breakout** when the price is above the opening-range high (09:15–09:30) and RVOL ≥ 1.5; otherwise **pullback** |
| **Entry zone** | Breakout: OR high to OR high + 0.2 ATR. Pullback: between EMA9 and VWAP |
| **Stop-loss** | 1.5 ATR below the worst fill (the zone top), or 0.1 ATR below the last swing low when that low is under the zone and gives the tighter stop |
| **Zone depth** | At most 0.5R deep from the worst fill, so the stop is always below every fill |
| **R** | Worst fill − stop, per share |
| **Targets** | TP1 at 2R, then every 0.5R, up to 6 (4.5R); the ladder ends at the last step below the next chart level (PDH, R1, R2, CPR) |
| **Exits** | An equal part at each target; the stop moves to entry after TP1, then to the previous target after each next one |
| **Validity** | 45 minutes from issue |
| **Entry opens** | At the close of the 5-minute candle in progress at the card |
| **Tradable from** | Sent time + your reaction delay (p75 of your fills, assumed 120 s until 20 fills): a touch before that is "missed" |
| **Forced exit** | 15:15 |
| **Quantity** | capital × risk% ÷ R, capped by MIS margin (5× capital), liquidity (1% of 5-min traded value), the card's share of the pool (pool ÷ trades a day) and what open trades leave of the pool |

### 20.4 Entry modes

| Mode | Rule |
|---|---|
| **fixed** | The zone as made |
| **tolerance** | The zone top raised by 0.1 ATR (R from the higher fill; targets keep their R multiples) |
| **follow** | A pullback zone moves with max(EMA9, VWAP) at each 5-minute close until it fills; stop and targets move with it (R unchanged). Breakouts do not follow |
| **+guard** | A 5-minute close below VWAP or EMA21 while waiting cancels the card |
| **+confirm** | The 1-minute candle touching the zone must close back at or above the zone top |
| **market** | Priced in the background only, never live: filled at the open of the first candle you could act on, without waiting for the zone; stop and targets move with the fill (R unchanged). Added 2026-12-19 to learn whether news-driven runners pay when entered at once: on technical setups alone (one-year study, 82,294 setups) a market entry for runners lost more than waiting (34.5% winners, −0.31R per fill), but that study had no news |

**Live: follow + guard + confirm** (since 2026-12-17), chosen by a one-year study on 218 stocks and 69,446 setups. Against fixed, it caught 35% more big moves (runs of 2R or more), had fewer false entries (56% vs 63% of fills stopped before TP1) and earned +0.10R more per plan after costs, consistently across setups, directions and both halves of the year. All eight modes are still priced on every plan, so the Metrics page keeps comparing them.

### 20.5 Card limits and re-cards

- **card_limit taken**: cards in any direction until **2 trades are taken** (a Kite or paper fill). Every qualifying card after that, and every card still waiting then, is **record only**: issued and tracked to its natural end, but never sent to Telegram, filled or counted. A card with no capital free in the pool (when issued, or at the fill) is record only too. Record-only cards still pass every veto; they exist so the History page and later analysis see every signal the rules found, not just the first two.
- A stock gets **one card at a time**. If its card **expired or was missed** with no entry, it may get a new card later, up to **2 cards per stock a day**. A card that was live, traded or cancelled still blocks the stock.

### 20.6 Lifecycle and theoretical R

The tracker runs over closed 1-minute candles. R uses the worst fill in the zone; within one candle the stop is assumed to come before a target. Final states and their R:

| State | R |
|---|---|
| sl | −1R |
| break_even | profit from the targets booked before, the rest at 0 |
| trail_stop | targets booked, the rest at the previous target |
| target | every part at its target |
| force_exit | parts booked, the rest at the 15:15 price |
| expired, missed, cancelled | no trade (0, not counted as a trade) |

A record-only card gets the same states and R, but it is never counted as a trade: History shows its R apart from the trades'.

### 20.7 Daily market bias

| Input | Weight | Bullish at | Bearish at | Ignored when older than |
|---|---|---|---|---|
| US futures (S&P 500 + Nasdaq, mean change) | 0.25 | +0.5% | −0.5% | 14 h |
| GIFT Nifty premium over the Nifty close | 0.25 | +0.4% | −0.4% | 14 h |
| India VIX change | 0.15 | −5% | +8% | 30 h |
| USD/INR change | 0.10 | −0.2% | +0.3% | 30 h |
| Brent change | 0.10 | −1.5% | +2% | 30 h |
| FII net flow, previous day | 0.15 | +₹1,000 cr | −₹1,500 cr | 100 h |

B ≥ 0.3 Bullish; B ≤ −0.3 Bearish; otherwise Neutral. **Risk-off** if India VIX is up > 10% or S&P futures are down > 1.5%. The geo flag (LLM over the last 18 h of macro news) turns on, or off, only when **two runs in a row** agree; it is a warning and an event-day mark for the regime, never risk-off. Runs: 08:45, 11:00, 13:00 and on macro news (at most every 10 min).

### 20.8 Safety: guard and kill switch

**System guard** (automatic, resumes by itself): Kite not logged in; feed down or no candle for 180 s; no news source polled for 10 min; no market bias today.

**Kill switch** (needs your review to resume), over closed cards by theoretical R after costs:
- the last 20 closed cards have a negative expectancy (once there are 20), or
- drawdown from the peak exceeds 8R, or
- the last 5 cards were all stopped out.

In both cases candidates are still scored and priced, so the analysis continues.

### 20.9 Costs used in all results

Slippage 0.05% per side; brokerage 0.03% per order capped at ₹20; STT 0.025% on sells; exchange 0.00297%; SEBI ₹10 per crore; stamp duty 0.003% on buys; GST 18% on brokerage and fees. Check these against your broker's current charge sheet.

---

## 21. Routines: daily, weekly, monthly

### Every trading day

**Before 09:00**
- [ ] After 07:30, open the **System** page and **Log in to Kite**.
- [ ] Glance at the System tiles: feed up, sources ok, backup ok, no open alerts.
- [ ] Look at the **Cards** page: market bias, regime, any pause banner.

**09:05–09:30**
- [ ] Read the **Watchlist** (Telegram or Cards page); look at those charts.

**09:30–13:30 (card window)**
- [ ] When a card arrives: read it, click **Seen**, decide.
- [ ] Taking it: limit order in the zone after the entry opens, stop-loss order at once.
- [ ] Follow Telegram for targets, stop moves and zone moves.

**By 15:15**
- [ ] Be flat.

**After the close (5–10 minutes)**
- [ ] **Journal**: link any unmatched Kite fill; write notes on cards you took or skipped.
- [ ] **Reviews**: confirm the causes of closed cards.

### Every week
- [ ] **Entities**: clear the waiting queue (unconfirmed links cannot make cards).
- [ ] **Evaluation**: label 10–15 news items.
- [ ] **Metrics**: expectancy, drawdown, veto value flags, entry modes.
- [ ] **System**: recorder uptime, off-site backup.

### Every month
- [ ] **Evaluation**: reach about 50 labels; read the alpha-decay study; exclude event types that are too fast for you.
- [ ] **Metrics**: by-month table and the go-live gates.
- [ ] **Proposals**: decide on any challenger; consider a proposal if reviews show a pattern.
- [ ] Add newly published RBI policy and Budget dates to the config (veto 5) when the event-calendar alert asks.

### Every quarter
- [ ] The walk-forward **re-fit** runs; decide on its challenger.

---

## 22. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| No cards today | Normal on many days; or risk-off bias; or a pause | Cards page: pause banners, bias panel, candidates table "Why it stopped" |
| "New cards are paused: Kite not logged in" | No Kite token today | System page → Log in to Kite |
| Top bar "Feed down" on a trading day | Kite login missing or rejected, or Kite outage | System page: Kite login tile; Fyers backup takes over when available |
| Early-login warning on the Kite tile | Logged in between 06:00 and 07:30 | Clears after a check at or after 09:15 passes; or log in after 07:30 |
| Market bias "Risk-off" | India VIX up more than 10%, or S&P futures down more than 1.5% | The reason is on the bias panel; it clears at the next run after the move fades. A geopolitical flag alone shows "· warning only, not risk-off" |
| "Geopolitics not checked (no LLM)" | LLM unavailable | Conviction is capped at Medium; check the Researcher tile for the LLM mode |
| Card shows "template" next to the Why | The LLM was slow or its sentence used an unchecked fact | Nothing: the numbers are the same |
| Card cancelled before entry | The card's status names the cause: trend guard, trade limit or capital pool | See the lifecycle in "Chart & journal" |
| Card "missed" | The zone was touched before you could have acted | Normal; your reaction time is on the Metrics latency table |
| A stock's news isn't linked | Name not in the alias table | Entities page; add an alias when confirming |
| Kite fill not in the journal | Outside the 90-min match window or a different stock | Journal → link the fill |
| Source "stale" | The site changed or blocked polling | System page: last error. Exchange sites cool off after 3 failures and retry |
| "needs key" on a dataset | Optional free API key not set | Add it to `.env`, restart the ingestor and API |
| Backup not ok | Backup container stopped or Drive token expired | `docker compose up -d backup`; re-run `scripts/offsite_setup.ps1` for Drive |
| Dashboard "API unreachable" | Docker not running | Start Docker Desktop; `docker compose up -d` |
| After a power cut | Containers restart by themselves | System page → Recorder uptime shows the gap; sources catch up |

---

## 23. Glossary

| Term | Meaning |
|---|---|
| **ADX** | Average Directional Index: trend strength (veto 4 uses the Nifty's) |
| **Alias** | A company name or short form mapped to an NSE symbol, used to link news to stocks |
| **ATR** | Average True Range (14 bars of 5 minutes): a stock's typical move, used for stops and zones |
| **Battle plan** | The card's entry zone, stop, targets, validity and size |
| **Bhavcopy** | NSE's end-of-day price file |
| **Champion / challenger** | The running configuration / a proposed change tested against it |
| **Cluster / event** | Reports of the same real-world event grouped together |
| **Conviction** | High / Medium / Low: sets risk per card |
| **CPR, PDH, R1, R2** | Central pivot range, previous day high, pivot resistances: chart levels that end the target ladder |
| **EMA9 / EMA21** | Exponential moving averages of 9 and 21 five-minute closes |
| **Evidence grade** | A / B / C trust level of a news reading |
| **Expectancy** | Average R per trade after costs |
| **FinBERT** | A finance-tuned language model used for a fast sentiment reading |
| **Force exit** | Closing every open card at 15:15 |
| **GIFT Nifty** | Nifty futures traded at GIFT City, a pre-open indicator |
| **Kill switch** | Automatic pause of new cards after poor recent results |
| **LLM** | Large language model (Claude): reads news, writes the Why and review drafts |
| **Materiality** | How much an event type usually matters (0 to 0.9) |
| **MIS** | Margin intraday square-off: Zerodha's intraday product |
| **Novelty** | 1 for new news, 0.5 for a repeat of the same type within 72 h |
| **OI buildup** | Long buildup (price up, OI up), short covering (up, down), long unwinding (down, down), short buildup (down, up) |
| **Opening range (OR)** | High and low of 09:15–09:30 |
| **Paper trading** | Every card journalled automatically at the tracker's fills, no real money |
| **Point in time** | Using only data available at that moment; what makes replays honest |
| **Profit factor** | Gross wins ÷ gross losses |
| **R** | Risk per share from the worst fill to the stop; results are in multiples of R |
| **Regime** | The market's character: risk-off, high volatility, trending, range |
| **Replay** | Re-running recorded days through the pipeline |
| **RS** | Relative strength: the stock's move since the open minus the Nifty's |
| **RSI** | Relative Strength Index (14): momentum, overextended above 75 / below 25 |
| **RVOL** | Relative volume: volume so far vs the 20-day average for the same time of day |
| **S** | News sentiment score per stock, −1 to +1 |
| **T** | Technical strength score per stock, −1 to +1 |
| **Theoretical R** | A card's result as if taken exactly per plan |
| **Universe** | The F&O stocks (and indices) TradePilot watches |
| **Veto** | A rule that can reject or modify a candidate |
| **VWAP** | Volume-weighted average price since the open |
| **XBRL** | The machine-readable format of exchange financial filings |

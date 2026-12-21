"""Response models. They define the OpenAPI schema that the React client's types are generated from."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    password: str


class Me(BaseModel):
    authenticated: bool


class SourceHealth(BaseModel):
    name: str
    kind: str
    source_type: str  # news sources: filing / news / policy; datasets: exchange / derivatives / macro
    publisher: str | None
    enabled: bool
    status: str  # ok / failing / stale / unknown / disabled / needs key
    failures: int
    last_ok: datetime | None
    last_error: str | None
    last_new: int | None
    total_items: int
    items_today: int
    last_fetched_at: datetime | None


class FeedStatus(BaseModel):
    status: str  # up / down / unknown
    detail: str | None
    source: str = "kite"  # the live feed: kite, or fyers while the backup is in use (HLD §11)
    at: datetime | None


class BrokerSessionStatus(BaseModel):
    broker: str
    configured: bool  # API keys and TP_TOKEN_KEY are set, so the dashboard can start a login
    valid: bool
    user_id: str | None
    obtained_at: datetime | None
    expires_at: datetime | None
    checked_at: datetime | None = None  # last token check that got an answer from the broker
    rejected_at: datetime | None = None  # the broker refused the token: log in again (valid is False)
    check_detail: str | None = None
    early: bool = False  # Kite login during Zerodha's 06:00 reset window: it may be cancelled


class BrokerCheckOut(BaseModel):
    broker: str
    status: Literal["ok", "rejected", "error", "none"]  # none: no stored token; error: no answer
    detail: str | None


class BrokerLoginStart(BaseModel):
    url: str  # the broker's own login page; the browser goes there and comes back to the callback


class OffsiteStatus(BaseModel):
    """The encrypted off-site copy of the nightly dump (Google Drive via rclone)."""

    status: Literal["ok", "stale", "failed", "off", "unknown"]  # off: not set up (no rclone.conf)
    last_ok_at: datetime | None  # when the newest dump copied off-site was taken
    file: str | None
    error: str | None
    kept: int | None  # dumps off-site
    failures: int = 0  # failed attempts in a row


class BackupStatus(BaseModel):
    status: Literal["ok", "stale", "failed", "unknown"]  # unknown: no backup container / no status yet
    last_ok_at: datetime | None
    file: str | None
    size_bytes: int | None
    error: str | None
    offsite: OffsiteStatus


class GatekeeperStatus(BaseModel):
    status: Literal["ok", "down", "unknown"]  # from the worker heartbeat
    heartbeat_at: datetime | None
    backlog: int  # items recorded but not yet processed
    last_processed_at: datetime | None
    by_kind_24h: dict[str, int]  # new / semantic / near / exact / dropped
    by_link_24h: dict[str, int]  # source / alias / macro_source / macro_keyword / roundup / none ...
    unmapped_categories: dict[str, int]  # filing categories missing from filing_categories.yaml


class ResearcherStatus(BaseModel):
    status: Literal["ok", "down", "unknown"]  # from the worker heartbeat
    heartbeat_at: datetime | None
    pending: int  # clusters waiting for assessment
    last_assessed_at: datetime | None
    by_grade_24h: dict[str, int]  # A / B / C
    by_direction_24h: dict[str, int]  # positive / negative / neutral
    llm_mode: str  # live / replay_only / off (no API key) / unknown


class GlobalAnalystStatus(BaseModel):
    status: Literal["ok", "down", "unknown"]  # from the worker heartbeat
    heartbeat_at: datetime | None
    last_run_at: datetime | None
    label: str | None  # bullish / neutral / bearish / risk_off, latest run today
    runs_today: int
    next_run_at: datetime | None


class StrategyStatus(BaseModel):
    status: Literal["ok", "down", "unknown"]  # from the worker heartbeat
    heartbeat_at: datetime | None
    last_run_at: datetime | None
    last_run_status: str | None
    runs_today: int
    cards_today: int


class DeliveryStatus(BaseModel):
    status: Literal["ok", "down", "unknown"]  # from the worker heartbeat
    heartbeat_at: datetime | None
    telegram: Literal["on", "off"]
    open_cards: int
    fills_today: int
    unmatched_fills: int
    alerts_open: list[str]  # problems announced on Telegram and not recovered yet


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    now: datetime
    config_version: str
    trading_day: bool
    market_open: bool = False  # in market hours now (normal or special session): the feed must be up
    tier: str
    feed: FeedStatus
    brokers: list[BrokerSessionStatus]
    sources: list[SourceHealth]
    backup: BackupStatus
    gatekeeper: GatekeeperStatus
    researcher: ResearcherStatus
    global_analyst: GlobalAnalystStatus
    strategy: StrategyStatus
    delivery: DeliveryStatus


class NewsOut(BaseModel):
    id: int
    source: str
    source_type: str
    publisher: str | None
    source_category: str | None
    headline: str
    body: str | None
    url: str | None
    symbol: str | None
    published_at: datetime
    fetched_at: datetime
    available_at: datetime | None
    ts_quality: str
    source_lag_s: float
    cluster_id: int | None
    dedup_kind: str | None  # new / semantic / near / exact / dropped; None until processed
    linked_symbols: list[str]


class NewsPage(BaseModel):
    items: list[NewsOut]
    next_before_id: int | None


class InstrumentOut(BaseModel):
    symbol: str
    name: str | None
    kind: str  # EQ / INDEX
    future_symbol: str | None
    lot_size: int | None
    fyers_symbol: str | None
    ltp: float | None
    prev_close: float | None
    change_pct: float | None


class CandleOut(BaseModel):
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    volume: int
    oi: int | None
    source: str


class CoverageRow(BaseModel):
    symbol: str
    bars_1m: int
    first_1m: datetime | None
    last_1m: datetime | None
    bars_1d: int
    first_1d: datetime | None
    last_1d: datetime | None


class Coverage(BaseModel):
    computed_at: datetime
    symbols: list[CoverageRow]


class DatasetTable(BaseModel):
    table: str
    rows: int
    latest: date | datetime | None  # latest date described, or latest fetch time


class DowntimeGap(BaseModel):
    start: datetime  # last heartbeat before the gap
    end: datetime  # ingestor back
    seconds: int
    clean_stop: bool  # stopped on purpose (restart / shutdown), not a power cut or crash


class Downtime(BaseModel):
    running_since: datetime | None
    last_seen_at: datetime | None  # last heartbeat (every 30 s)
    downtimes: list[DowntimeGap]


class Datasets(BaseModel):
    computed_at: datetime
    tables: list[DatasetTable]


class EventFact(BaseModel):
    statement: str
    material: bool
    source: str | None = None  # "xbrl": parsed from the exchange's results XBRL, not read by the LLM
    sources: list[str] | None = None  # Fact Merge: the publishers that state it
    conflict: bool = False  # Fact Merge: the reports give different figures for it


class EventVersionOut(BaseModel):
    version: int
    available_at: datetime
    headline: str
    event_type: str
    event_type_origin: str  # rule / llm / none
    direction: int | None
    materiality: float
    novelty: float | None
    credibility_max: float
    source_tier: str
    source_count: int
    item_count: int
    evidence_grade: str | None
    evidence: dict
    stage: Literal["gatekeeper", "research"]  # research = assessed by the Researcher
    facts: list[EventFact] | None
    facts_dropped: int
    model_agreement: bool | None


class EventOut(BaseModel):
    id: int
    scope: Literal["stock", "macro"]
    symbols: list[str]
    first_seen: datetime
    first_available_at: datetime
    last_item_at: datetime
    has_primary: bool
    held: bool
    latest: EventVersionOut


class EventPage(BaseModel):
    items: list[EventOut]
    next_before_id: int | None


class EventDetail(EventOut):
    versions: list[EventVersionOut]
    items: list[NewsOut]


class SentimentContribution(BaseModel):
    cluster_id: int
    version: int
    headline: str
    event_type: str
    direction: int
    value: float  # d·m·n·w_max
    corroboration: float  # c from the number of independent sources
    decay: float  # 0.5^(t/h)
    contribution: float
    evidence_grade: str | None
    age_min: float


class TickerSentimentOut(BaseModel):
    symbol: str
    s: float  # Spec v2 §7.4, -1..+1
    evidence_grade: str | None  # grade of the strongest contribution (HLD §5.3.1)
    contributions: list[SentimentContribution]


class SentimentPage(BaseModel):
    as_of: datetime
    items: list[TickerSentimentOut]


class TechnicalsOut(BaseModel):
    """Quant agent output for one stock (Spec v2 §8): indicators and T, point in time."""

    symbol: str
    as_of: datetime
    bar_ts: datetime  # open time of the last closed 5-minute candle used
    price: float
    session_open: float
    vwap: float
    ema9: float
    ema21: float
    rsi: float
    atr: float
    rvol: float | None
    rs_pct: float | None
    gap_pct: float | None
    opening_range: tuple[float, float] | None
    oi_state: str | None
    levels: dict[str, float] | None  # pdh, pdl, pdc, pivot, bc, tc, r1, r2, s1, s2
    swing_high: float | None
    swing_low: float | None
    t: float  # technical strength, -1..+1
    components: dict[str, float]  # vwap, ema, rsi, rvol, oi, rs, each -1..+1
    missing: list[str]  # components scored 0 for lack of data
    notes: list[str]


class MarketBiasOut(BaseModel):
    """One Daily Market Bias run (Spec v2 §7.6). ``inputs`` holds each rule's value, score and weight."""

    id: int
    ts: datetime
    trading_day: date
    trigger: str
    score: float
    label: Literal["bullish", "neutral", "bearish", "risk_off"]
    risk_off: bool
    risk_off_reasons: list[str]
    inputs: dict[str, dict]
    missing: list[str]
    geo: dict | None
    geo_available: bool
    config_version: str


class BiasToday(BaseModel):
    trading_day: date
    as_of: datetime
    latest: MarketBiasOut | None  # the run in force at as_of
    runs: list[MarketBiasOut]  # every run of the day made by as_of


class WatchItemOut(BaseModel):
    symbol: str
    s: float
    side: str  # long / short: the direction the news points
    headline: str | None
    event_type: str | None
    evidence_grade: str | None
    cluster_id: int | None
    news_count: int
    results_today: bool


class WatchlistOut(BaseModel):
    """Pre-market watchlist (HLD §7.1): informational, every stock is still scanned all day."""

    trading_day: date
    as_of: datetime  # sentiment and bias as of this time (09:05, or now before then)
    built: bool  # stored at 09:05 (and sent to Telegram); false: a preview computed on read
    built_at: datetime | None
    bias_label: str | None
    no_trade: bool
    items: list[WatchItemOut]


class EntityItemOut(BaseModel):
    id: int
    headline: str
    source: str
    publisher: str | None
    url: str | None
    published_at: datetime
    cluster_id: int | None
    dedup_kind: str | None


class EntityReviewOut(BaseModel):
    """One row of the entity review queue (HLD §5.1.4). ``link``/``llm``: the LLM linked the item to
    ``symbol`` (grade C until approved); ``link``/``llm_failed``: no LLM answer, the item waits for a symbol
    from ``candidates``; ``alias``/``suggest``: an alias suggested by suggest_aliases."""

    id: int
    kind: Literal["link", "alias"]
    method: str
    status: Literal["pending", "approved", "rejected"]
    symbol: str | None
    candidates: list[str]
    alias: str | None
    add_alias: bool
    created_at: datetime
    decided_at: datetime | None
    applied_at: datetime | None
    item: EntityItemOut | None
    names: dict[str, str]  # symbol -> company name, for the symbol and the candidates


class EntityReviewsOut(BaseModel):
    pending: dict[str, int]  # kind -> rows waiting for a decision
    reviews: list[EntityReviewOut]


class EntityDecision(BaseModel):
    decision: Literal["approve", "reject"]
    symbol: str | None = None  # an item the LLM could not link: one of the candidates
    add_alias: bool = False  # a link: also add its alias to the table (from now on)
    alias: str | None = Field(None, max_length=80)  # the alias as approved (edited), default the proposed one


class ApprovedAliasOut(BaseModel):
    symbol: str
    alias: str
    approved_at: datetime


class ReactionOut(BaseModel):
    """Market reaction to an event for one ticker (HLD §5.3.2). ATR units: 5-minute unless named daily."""

    symbol: str
    direction: int
    published_at: datetime
    as_of: datetime
    state: Literal["priced_in", "confirming", "contradicting", "unreacted"]
    late: bool  # moved more than the priced-in limit with the news since the first report (Spec v2 §7.5)
    active: bool
    base_price: float | None
    price: float | None
    atr5: float | None
    atr_daily: float | None
    move_atr: float | None
    pre_drift_5d_atr: float | None
    pre_drift_60m_atr: float | None
    abnormal_nifty_atr: float | None
    abnormal_sector_atr: float | None
    rvol: float | None
    gap_pct: float | None
    gap_atr_daily: float | None
    rs_sector_pct: float | None
    vwap_atr: float | None
    reasons: list[str]
    notes: list[str]


class EventReaction(BaseModel):
    cluster_id: int
    as_of: datetime
    items: list[ReactionOut]


class RegimeOut(BaseModel):
    """Market regime (HLD §5.3.3); logged for the regime breakdown, it does not change the score."""

    as_of: datetime
    label: Literal["risk_off", "high_vol", "trending", "range", "unknown"]
    event_day: bool
    trend: str | None
    vix: float | None
    vix_change_pct: float | None
    vix_percentile: float | None
    adx: float | None
    ema: float | None
    nifty: float | None
    bias_label: str | None
    reasons: list[str]
    event_reasons: list[str]
    notes: list[str]


class TradeCardOut(BaseModel):
    """A Trade Card (Spec v2 §11). R is measured from the worst fill in the entry zone."""

    id: int
    candidate_id: int
    trading_day: date
    symbol: str
    direction: int
    setup: str
    entry_low: float
    entry_high: float
    sl: float
    targets: list[float]
    targets_basis: str
    targets_hit: int
    r: float
    qty: int
    risk_amount: float
    risk_pct: float
    capital_free: float | None = None
    qty_capped_by: Literal["risk", "margin", "liquidity", "pool_share", "capital"] | None = None
    conviction: Literal["High", "Medium", "Low"]
    evidence_grade: str | None
    s: float
    t: float
    score: float
    late: bool
    bias_label: str | None
    regime: str | None
    reaction_state: str | None
    why: str
    why_source: str
    cluster_id: int | None
    status: str
    approved_at: datetime
    valid_until: datetime
    entry_from: datetime | None = None
    force_exit_at: datetime
    sent_at: datetime | None
    seen_at: datetime | None
    status_at: datetime | None
    triggered_at: datetime | None = None
    closed_at: datetime | None = None
    exit_price: float | None = None
    theoretical_r: float | None = None
    cancel_reason: Literal["trend_guard", "trade_limit", "capital"] | None = None
    record_only: Literal["trade_limit", "card_limit", "capital"] | None = None


class CandidateOut(BaseModel):
    id: int
    run_id: int
    ts: datetime
    symbol: str
    direction: int
    s: float
    s_raw: float
    t: float | None
    score: float | None
    late: bool
    cluster_id: int | None
    evidence_grade: str | None
    reaction: dict | None
    regime: str | None
    plan: dict | None
    veto_results: list[dict]
    status: Literal["card", "vetoed", "not_selected", "no_technicals", "excluded"]
    reason: str
    rank: int | None
    conviction: str | None
    price: float | None
    selected: bool
    theoretical_outcome: str | None = None
    theoretical_r: float | None = None


class PipelineRunOut(BaseModel):
    id: int
    ts: datetime
    trigger: str
    scope: list[str] | None
    bias_label: str | None
    regime: str | None
    event_day: bool
    status: str
    candidates: int
    cards: int
    error: str | None
    duration_ms: int | None


class DebriefSection(BaseModel):
    title: str
    items: list[str]


class CardDebrief(BaseModel):
    """End-of-day explanation of a card (History page); ``available`` False before the close."""

    available: bool
    note: str = ""
    headline: str = ""
    sections: list[DebriefSection] = []
    takeaways: list[str] = []


class CardsToday(BaseModel):
    trading_day: date
    cards: list[TradeCardOut]


# -- Milestone 7: delivery and journal -------------------------------------------------------------------


class CardEventOut(BaseModel):
    ts: datetime
    status: str
    price: float | None


class BrokerTradeOut(BaseModel):
    """A fill read from Kite (read-only); ``match``: none / auto / manual / ignored."""

    broker: str
    trade_id: str
    order_id: str
    trading_day: date
    symbol: str
    side: str
    qty: int
    price: float
    product: str | None
    fill_ts: datetime
    card_id: int | None
    match: str


class JournalOut(BaseModel):
    taken: bool | None
    entry_fill_ts: datetime | None
    entry_fill: float | None
    entry_qty: int | None
    exit_fill_ts: datetime | None
    exit_fill: float | None
    exit_qty: int | None
    exit_reason: str | None
    pnl: float | None
    r_multiple: float | None
    notes: str | None
    source: str
    updated_at: datetime


class JournalEntry(BaseModel):
    """A card with its lifecycle, what the trader did, and the matched fills."""

    card: TradeCardOut
    events: list[CardEventOut]
    journal: JournalOut | None
    fills: list[BrokerTradeOut]


class JournalUpdate(BaseModel):
    taken: bool | None = None
    notes: str | None = Field(None, max_length=4000)


class TradeLink(BaseModel):
    """Link a fill to a card, or ``card_id`` null to mark it a manual trade outside TradePilot."""

    card_id: int | None


# -- Milestone 8: metrics, kill switch, replays ----------------------------------------------------------


class PerfOut(BaseModel):
    """Results in R after costs (Spec v2 §14.1); a trade is a card whose entry came."""

    trades: int
    wins: int
    losses: int
    win_rate: float | None
    avg_win: float | None
    avg_loss: float | None
    expectancy: float | None
    gross_expectancy: float | None  # before costs and slippage
    profit_factor: float | None
    total_r: float
    max_drawdown: float
    max_consecutive_losses: int
    equity: list[tuple[str, float]] = []  # (day, cumulative R) after each trade


class PerfCell(PerfOut):
    enough: bool  # at least metrics.min_cell_trades trades: usable for decisions


class GateOut(BaseModel):
    name: str
    target: str
    value: str
    passed: bool


class ActualOut(BaseModel):
    taken: int = 0
    skipped: int = 0
    closed: int = 0
    avg_r: float | None = None
    pnl: float = 0.0


class PointInTimeOut(BaseModel):
    """Trades whose news relies on a pre-cutoff LLM reading or an assumed timestamp (HLD §5.1.6, §10.2).
    The go-live gates use the results without them."""

    trades: int
    flagged: int
    pre_cutoff: int
    backfill_assumed: int
    without: PerfOut


class PerformanceReport(BaseModel):
    start: date
    end: date
    replay_id: int | None
    cards: int
    entered: int
    expired: int
    missed: int = 0
    cancelled: int = 0
    open: int
    performance: PerfOut
    months: dict[str, PerfOut]
    gates: list[GateOut]  # on the trades without point-in-time flags
    point_in_time: PointInTimeOut
    actual: ActualOut | None


class BaselinesReport(BaseModel):
    """Full system vs baselines and alternative scorers on the same candidates (HLD §10.2)."""

    start: date
    end: date
    replay_id: int | None
    candidates_priced: int
    scorers: dict[str, PerfOut]
    by_regime: dict[str, dict[str, PerfCell]]


class BreakdownsReport(BaseModel):
    start: date
    end: date
    replay_id: int | None
    groups: dict[str, dict[str, PerfCell]]  # regime / evidence_grade / reaction_state / conviction / ...


class VetoValueOut(BaseModel):
    n: int
    name: str
    rejections: int
    entered: int
    total_r: float
    avg_r: float | None
    review: bool  # rejected setups average above the threshold: the veto may be blocking winners


class EntryVariantOut(BaseModel):
    name: str  # mode[+guard][+confirm]
    live: bool  # the variant live cards use (strategy.entry)
    plans: int
    fills: int
    fill_rate: float | None
    runs: int  # plans whose price ran >= 2R beyond the planned worst fill
    caught: int  # of those, filled
    capture: float | None
    false_entries: int  # fills stopped before TP1
    false_rate: float | None
    win_rate: float | None
    avg_r: float | None  # per fill, after costs
    r_per_plan: float | None  # per plan, after costs (no fill counts 0)
    total_r: float


class EntryModesReport(BaseModel):
    """The same plans priced under each entry variant (strategy.entry.shadow)."""

    start: date
    end: date
    replay_id: int | None
    live: str
    cards: list[EntryVariantOut]  # the cards issued
    setups: list[EntryVariantOut]  # every distinct setup (day, stock, side) as if issued


class StrategyStateOut(BaseModel):
    paused: bool
    reason: str | None
    since: datetime | None
    note: str | None
    rolling: dict
    enabled: bool


class GuardOut(BaseModel):
    """System guard (HLD §11): while ``paused``, no new card is issued; ``reasons`` say why."""

    in_session: bool
    paused: bool
    reasons: list[str]
    checked_at: datetime | None


class ResumeIn(BaseModel):
    note: str = Field(
        ..., min_length=10, max_length=4000, description="What was reviewed and why cards resume"
    )


class ReplayIn(BaseModel):
    start: date
    end: date | None = None
    note: str | None = Field(None, max_length=500)


class ReplayOut(BaseModel):
    id: int
    created_at: datetime
    start_day: date
    end_day: date
    config_version: str
    note: str | None
    status: Literal["queued", "running", "done", "failed", "cancelled"]
    started_at: datetime | None
    finished_at: datetime | None
    days_done: int
    days_total: int
    runs: int
    cards: int
    summary: dict | None
    error: str | None


# -- Milestone 9: learning loop (HLD §10.3) ------------------------------------------------------------------


class CauseOut(BaseModel):
    key: str
    meaning: str
    feeds: str


class ReviewOut(BaseModel):
    card: TradeCardOut
    kind: Literal["loss", "win"]
    outcome: str
    theoretical_r: float
    facts: dict
    suggested: str
    llm_cause: str | None
    llm_reason: str | None
    llm_status: str
    cause: str | None
    notes: str | None
    created_at: datetime
    reviewed_at: datetime | None
    causes: list[CauseOut]  # the choices for this kind


class ReviewUpdate(BaseModel):
    cause: str
    notes: str | None = Field(None, max_length=2000)


class ReviewSummary(BaseModel):
    start: date
    end: date
    pending: int
    loss: dict[str, int]  # confirmed cause -> cards
    win: dict[str, int]
    causes: dict[str, list[CauseOut]]  # kind -> taxonomy


class LearnableOut(BaseModel):
    key: str
    min: float
    max: float
    meaning: str
    base: float  # in the config file
    value: float  # what runs now (file + champion)


class ModelVersionOut(BaseModel):
    id: int
    kind: str
    overrides: dict
    base_version: str
    status: Literal["challenger", "champion", "retired", "rejected"]
    source: str
    reason: str
    trained_from: date | None
    trained_to: date | None
    eval_metrics: dict | None
    created_at: datetime
    decided_at: datetime | None
    decided_note: str | None


class ChallengerRunOut(BaseModel):
    id: int
    challenger_id: int
    champion_id: int | None
    start_day: date
    end_day: date
    champion_replay_id: int | None
    challenger_replay_id: int | None
    status: str
    champion_metrics: dict | None
    challenger_metrics: dict | None
    delta_r: float | None
    eligible: bool | None
    reasons: list[str] | None
    created_at: datetime
    finished_at: datetime | None


class ProposalOut(BaseModel):
    model: ModelVersionOut
    run: ChallengerRunOut | None  # the latest paired replay


class LearnedConfigOut(BaseModel):
    base_version: str
    effective_version: str
    champion: ModelVersionOut | None
    learnable: list[LearnableOut]


class ProposalIn(BaseModel):
    changes: dict[str, float] = Field(description="Dotted learnable key -> new value")
    reason: str = Field(min_length=3, max_length=2000)
    start: date | None = None
    end: date | None = None


class DecisionIn(BaseModel):
    note: str = Field(min_length=3, max_length=2000)


class RestoreIn(BaseModel):
    model_version_id: int | None = Field(
        None, description="A former champion; null runs the config file as is"
    )
    note: str = Field(min_length=3, max_length=2000)


# -- Milestone 10: evaluation set, calibration, alpha decay -------------------------------------------------


class EvalExcerpt(BaseModel):
    publisher: str | None
    headline: str
    url: str | None
    text: str


class EvalQueueItem(BaseModel):
    cluster_id: int
    version: int
    symbol: str
    symbols: list[str]
    headline: str
    source_tier: str
    first_seen: datetime
    items: list[EvalExcerpt]


class EventTypeOut(BaseModel):
    key: str
    description: str


class LabelIn(BaseModel):
    cluster_id: int
    version: int
    symbol: str
    direction: Literal[-1, 0, 1]
    event_type: str
    materiality: Literal["low", "medium", "high"]
    true_symbol: str | None = Field(None, description="The listed company the news is about; null: none")
    notes: str | None = Field(None, max_length=2000)


class LabelFix(BaseModel):
    direction: Literal[-1, 0, 1]
    event_type: str
    materiality: Literal["low", "medium", "high"]
    true_symbol: str | None = None


class EvalLabelOut(BaseModel):
    id: int
    cluster_id: int
    version: int
    symbol: str
    headline: str
    source_tier: str
    direction: int
    event_type: str
    materiality: str
    true_symbol: str | None
    notes: str | None
    labelled_at: datetime
    needs_second_pass: bool
    second_pass_at: datetime | None
    changed_in_second_pass: bool


class SystemReading(BaseModel):
    direction: int | None
    llm_direction: int | None
    finbert_direction: int | None
    event_type: str
    event_type_origin: str
    model_agreement: str
    evidence_grade: str | None
    entity_confidence: str | None


class LabelResult(BaseModel):
    label: EvalLabelOut
    system: SystemReading


# -- Milestone 11: latency budget (HLD §10.0) ---------------------------------------------------------------


class LatencyStat(BaseModel):
    n: int
    p50: float | None
    p95: float | None
    budget_s: float | None = None
    over_budget: bool | None = None


class LatencyStage(LatencyStat):
    stage: str
    start: str  # timestamp the stage starts from
    end: str


class LatencySource(LatencyStat):
    source: str
    catch_up: int | None = None  # items left out: published before the ingest run that fetched them


class LatencySegment(LatencyStat):
    segment: str
    start: str
    end: str
    move_atr: float | None  # average price move in the card's direction over the segment, in ATR units
    move_n: int


class TraderDelayOut(BaseModel):
    seconds: float
    source: str  # measured / assumed
    fills: int
    min_fills: int


class LatencyReport(BaseModel):
    days: int
    cards: int
    news_cards: int  # cards from runs started by news: the processing stages count these
    taken: int
    stages: list[LatencyStage]
    by_source: list[LatencySource]  # fetched -> sent per news source
    source_lag: list[LatencySource]  # published -> fetched per source (all items)
    segments: list[LatencySegment]  # the chain to the entry fill, taken cards
    trader_delay: TraderDelayOut


# -- Settings (trader settings over the config file) ---------------------------------------------------------

SettingValue = bool | int | float | str | list[int] | None


class SettingOut(BaseModel):
    key: str
    group: str
    kind: Literal["number", "integer", "bool", "choice", "time", "multi"]
    meaning: str
    unit: str
    min: float | str | None
    max: float | str | None
    choices: list[str | int]
    file_value: SettingValue  # in the config file
    value: SettingValue  # what runs now
    overridden: bool  # set on the dashboard
    updated_at: datetime | None


class SettingChangeOut(BaseModel):
    id: int
    ts: datetime
    key: str
    old: SettingValue
    new: SettingValue
    note: str


class SettingsOut(BaseModel):
    base_version: str
    effective_version: str
    settings: list[SettingOut]
    history: list[SettingChangeOut]


class SettingsIn(BaseModel):
    changes: dict[str, SettingValue] = Field(
        description="Setting key -> new value; null: back to the config file"
    )
    note: str = Field("", max_length=500)


class SettingsResetIn(BaseModel):
    note: str = Field("", max_length=500)

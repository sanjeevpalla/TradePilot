"""Learned config overrides (HLD §10.3), pure: what the learning loop may change, and how it is applied.

The YAML file stays the base. An approved change is a set of overrides (dotted key -> value) stored with its
model version; the effective config is the base plus the champion's overrides, and its version is a hash of
both, so every pipeline run records exactly what it ran with.

Only the keys in ``LEARNABLE`` can be overridden, each within bounds. Never learned (HLD §10.3): risk per
trade, daily loss limits, the kill switch, sizing, session times, and the target ladder (the trader's RRR
decision).

Those are the trader's ``SETTINGS``, edited on the dashboard's Settings page: stored in the database as
overrides of their own (never part of a champion), applied with the champion's from the next pipeline run.
The two key sets are disjoint, so a setting and a learned value never compete.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import time
from typing import Any

import yaml

from app.core.config import AppConfig

# dotted key -> (min, max, meaning)
LEARNABLE: dict[str, tuple[float, float, str]] = {
    "strategy.s_weight": (0.2, 0.8, "Weight of sentiment S in the score (T gets 1 minus this)"),
    "strategy.s_min": (0.1, 0.6, "Minimum |S| for a candidate"),
    "strategy.t_min": (0.0, 0.5, "Minimum T in the trade direction"),
    "strategy.high_at": (0.5, 0.9, "|Score| for High conviction"),
    "strategy.medium_at": (0.3, 0.7, "|Score| for Medium conviction"),
    "strategy.plan.sl_atr": (0.8, 3.0, "Stop-loss distance in ATR"),
    "strategy.plan.swing_buffer_atr": (0.0, 0.5, "Buffer beyond the swing point for the stop, ATR"),
    "strategy.plan.breakout_rvol": (1.0, 3.0, "Relative volume for a breakout setup"),
    "strategy.plan.breakout_zone_atr": (0.05, 0.5, "Breakout entry zone width, ATR"),
    "strategy.plan.max_zone_r": (0.25, 1.0, "Deepest entry zone from the worst fill, R"),
    "strategy.plan.valid_min": (15, 90, "Minutes a card stays valid"),
    "reaction.priced_in_atr": (1.0, 4.0, "Move since the news, ATR, that makes a card late"),
    "reaction.late_s_multiplier": (0.0, 1.0, "S multiplier for a late card"),
    "reaction.confirm_atr": (0.2, 1.5, "Abnormal return with the news that confirms it, ATR"),
    "reaction.contradict_atr": (0.2, 1.5, "Abnormal return against the news that contradicts it, ATR"),
    "vetoes.rsi_long_max": (60, 90, "Veto 8: RSI above this blocks a Long"),
    "vetoes.rsi_short_min": (10, 40, "Veto 8: RSI below this blocks a Short"),
    "vetoes.directionless_adx": (10, 30, "Veto 4: Nifty ADX below this ..."),
    "vetoes.directionless_range_pct": (0.1, 0.8, "... and first-hour range below this %"),
}
INTEGER = {"strategy.plan.valid_min"}


@dataclass(frozen=True)
class Setting:
    group: str
    kind: str  # number / integer / bool / choice / time / multi
    meaning: str
    min: float | str | None = None  # times as "HH:MM"
    max: float | str | None = None
    choices: tuple = ()
    unit: str = ""


_CARDS, _SIZE, _EXIT = "Cards and daily limits", "Capital and sizing", "Stop, targets and exit"
_ENTRY, _SAFE, _EXEC = "Entry window and filters", "Safety pause", "Execution"
S = Setting
# dotted key -> setting; read by the strategy pipeline on every run (the effective config), and
# delivery.paper_auto_take by the delivery loop on every tick
SETTINGS: dict[str, Setting] = {
    # cards and daily limits
    "strategy.card_limit": S(
        _CARDS, "choice", "Daily card limit: 'taken' issues cards in any direction until the max trades are "
        "taken; 'per_side' issues N Long and N Short cards", choices=("taken", "per_side"),
    ),
    "strategy.max_taken": S(_CARDS, "integer", "Trades taken a day (card limit 'taken')", 1, 10),
    "strategy.cards_per_side": S(_CARDS, "integer", "Long and Short cards a day (limit 'per_side')", 1, 5),
    "strategy.recard_after_no_entry": S(
        _CARDS, "bool", "A card that expired or was missed with no entry lets the stock get a new card",
    ),
    "strategy.max_cards_per_stock": S(_CARDS, "integer", "Cards on one stock a day", 1, 5),
    "strategy.max_stops": S(_CARDS, "integer", "Daily loss limit: stop-losses in a day", 1, 10),
    "strategy.max_loss_r": S(_CARDS, "number", "Daily loss limit: loss in a day", 0.5, 10, unit="R"),
    # capital and sizing
    "strategy.capital": S(_SIZE, "number", "Trading capital used for sizing", 10_000, 100_000_000, unit="₹"),
    "strategy.capital_pool": S(
        _SIZE, "bool", "One capital pool: a card's position value is capped at capital × pool leverage less "
        "what open trades hold (freed on exit)",
    ),
    "strategy.pool_leverage": S(_SIZE, "number", "Pool size as a multiple of capital", 0.25, 5, unit="×"),
    "strategy.pool_split": S(
        _SIZE, "bool", "Split the pool: a card's position value is capped at the pool ÷ the day's trades "
        "(max trades taken), so one card cannot use the room of the next",
    ),
    "strategy.risk_pct.High": S(_SIZE, "number", "Risk per card, High conviction", 0.05, 3, unit="%"),
    "strategy.risk_pct.Medium": S(_SIZE, "number", "Risk per card, Medium conviction", 0.05, 3, unit="%"),
    "strategy.risk_pct.Low": S(_SIZE, "number", "Risk per card, Low conviction", 0.05, 3, unit="%"),
    "strategy.mis_leverage": S(
        _SIZE, "number", "Position value cap per card, multiple of capital (MIS margin)", 1, 5, unit="×"
    ),
    "strategy.liquidity_cap_pct": S(
        _SIZE, "number", "Position value cap: % of the average 5-minute traded value", 0.1, 10, unit="%"
    ),
    # stop, targets and exit
    "strategy.plan.max_sl_pct": S(_EXIT, "number", "Veto 11: stop farther than this % of the price", 0.3, 5,
                                  unit="%"),
    "strategy.plan.tp1_r": S(_EXIT, "number", "First target", 1, 5, unit="R"),
    "strategy.plan.tp_step_r": S(_EXIT, "number", "Each next target this much further", 0.25, 2, unit="R"),
    "strategy.plan.max_targets": S(_EXIT, "integer", "Most targets on the ladder (equal parts)", 1, 9),
    "strategy.plan.force_exit": S(_EXIT, "time", "Flat by (forced exit), IST", "09:30", "15:20"),
    # entry window and filters
    "vetoes.start": S(_ENTRY, "time", "Veto 1: no new cards before, IST", "09:15", "15:00"),
    "vetoes.end": S(_ENTRY, "time", "Veto 1: no new cards after, IST", "09:30", "15:15"),
    "strategy.entry.mode": S(
        _ENTRY, "choice", "Entry mode: 'fixed' zone as made; 'tolerance' top raised by the tolerance; "
        "'follow' a pullback zone moves with EMA9 / VWAP until it fills (compare them on the Metrics page "
        "first)",
        choices=("fixed", "tolerance", "follow"),
    ),
    "strategy.entry.tolerance_atr": S(_ENTRY, "number", "Entry mode tolerance: zone top raised by", 0, 1,
                                      unit="ATR"),
    "strategy.entry.trend_guard": S(
        _ENTRY, "bool", "Trend guard: a 5-minute close below VWAP or EMA21 (above, for a Short) cancels a "
        "waiting card",
    ),
    "strategy.entry.confirm_fill": S(
        _ENTRY, "bool", "Confirmed fill: the 1-minute candle touching the zone must close back at or above "
        "its top (below its bottom, for a Short)",
    ),
    "strategy.plan.entry_after_candle_min": S(
        _ENTRY, "integer", "Entry opens when the candle in progress at the card closes (a card at 09:35 "
        "fills from 09:40 with 5); 0: at once. Use 1, 3, 5 or 15 to line up with the candles", 0, 15,
        unit="min",
    ),
    "vetoes.disabled": S(
        _ENTRY, "multi", "Vetoes switched off (only 4 directionless day, 9 derivative OI and 10 bias "
        "conflict may be)", choices=(4, 9, 10),
    ),
    "vetoes.event_window_min": S(_ENTRY, "number", "Veto 5: minutes around RBI / Budget / CPI / FOMC", 0, 120,
                                 unit="min"),
    "vetoes.min_adv_cr": S(_ENTRY, "number", "Veto 6: minimum average daily traded value", 0, 10_000,
                           unit="₹ cr"),
    "vetoes.max_spread_pct": S(_ENTRY, "number", "Veto 6: widest bid-ask spread", 0.01, 1, unit="%"),
    "vetoes.circuit_pct": S(_ENTRY, "number", "Veto 7: within this % of the price band", 0, 5, unit="%"),
    # execution
    "delivery.paper_auto_take": S(
        _EXEC, "bool", "Paper trading: take every card automatically into the journal at the tracker's fill "
        "(entry when the zone is reached, exit with the card). Turn off for real money: you take cards "
        "yourself",
    ),
    # safety
    "guard.require_bias": S(_SAFE, "bool", "Pause cards when today's market bias is missing"),
    "guard.unexplained_gap_pct": S(
        _SAFE, "number", "Exclude a stock gapping this much with no corporate action", 2, 50, unit="%"
    ),
    "guard.feed_stale_s": S(
        _SAFE, "integer", "Pause when no candle has closed for this long in session", 30, 900, unit="s"
    ),
    "guard.news_silent_min": S(
        _SAFE, "integer", "Pause when no news source has polled for this long", 2, 120, unit="min"
    ),
}  # fmt: skip
del S
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _clean_setting(key: str, value: Any) -> Any:
    st = SETTINGS[key]
    if st.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be true or false")
        return value
    if st.kind == "choice":
        if value not in st.choices:
            raise ValueError(f"{key} must be one of {', '.join(map(str, st.choices))}")
        return value
    if st.kind == "multi":
        if not isinstance(value, list) or any(v not in st.choices for v in value):
            raise ValueError(f"{key} must be a list of {', '.join(map(str, st.choices))}")
        return sorted(set(value))
    if st.kind == "time":
        if isinstance(value, time):
            value = f"{value:%H:%M}"
        if not isinstance(value, str) or not _HHMM.match(value):
            raise ValueError(f"{key} must be a time HH:MM")
        if not str(st.min) <= value <= str(st.max):
            raise ValueError(f"{key} must be between {st.min} and {st.max}")
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{key} must be a number")
    if st.kind == "integer" and value != int(value):
        raise ValueError(f"{key} must be a whole number")
    if not float(st.min) <= value <= float(st.max):  # type: ignore[arg-type]
        raise ValueError(f"{key} must be between {st.min:g} and {st.max:g}")
    return int(value) if st.kind == "integer" else round(float(value), 4)


def validate_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Clean trader settings, or ValueError naming the first problem."""
    out = {}
    for key, value in settings.items():
        if key not in SETTINGS:
            raise ValueError(f"{key} is not a setting")
        out[key] = _clean_setting(key, value)
    return dict(sorted(out.items()))


def learnable_part(overrides: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in overrides.items() if k in LEARNABLE}


def _get(d: dict, key: str) -> Any:
    for part in key.split("."):
        d = d[part]
    return d


def _set(d: dict, key: str, value: Any) -> None:
    *path, last = key.split(".")
    for part in path:
        d = d[part]
    d[last] = value


def validate(overrides: dict[str, Any]) -> dict[str, Any]:
    """Clean overrides (learned values and trader settings), or ValueError naming the first problem."""
    out: dict[str, Any] = {}
    for key, value in overrides.items():
        if key in SETTINGS:
            out[key] = _clean_setting(key, value)
            continue
        if key not in LEARNABLE:
            raise ValueError(f"{key} is not learnable")
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{key} must be a number")
        lo, hi, _ = LEARNABLE[key]
        if not lo <= value <= hi:
            raise ValueError(f"{key} must be between {lo:g} and {hi:g}")
        out[key] = int(value) if key in INTEGER else round(float(value), 4)
    return dict(sorted(out.items()))


def apply(cfg: AppConfig, overrides: dict[str, Any]) -> AppConfig:
    """The base config with the overrides; S and T weights always sum to 1."""
    if not overrides:
        return cfg
    data = cfg.model_dump()
    for key, value in validate(overrides).items():
        _set(data, key, value)
    if "strategy.s_weight" in overrides:
        data["strategy"]["t_weight"] = round(1 - data["strategy"]["s_weight"], 4)
    new = AppConfig.model_validate(data)
    if new.strategy.medium_at >= new.strategy.high_at:
        raise ValueError("strategy.medium_at must be below strategy.high_at")
    st, vc = new.strategy, new.vetoes
    if not vc.start < vc.end < st.plan.force_exit:
        raise ValueError("the entry window must end after it starts, and before the flat-by time")
    rp = st.risk_pct
    if not rp["High"] >= rp["Medium"] >= rp["Low"]:
        raise ValueError("risk per card must be High >= Medium >= Low")
    return new


def current(cfg: AppConfig) -> dict[str, float]:
    data = cfg.model_dump()
    return {k: _get(data, k) for k in LEARNABLE}


def current_settings(cfg: AppConfig) -> dict[str, Any]:
    """Each setting's value in ``cfg``, JSON-friendly (times as "HH:MM")."""
    data = cfg.model_dump()
    out = {}
    for k in SETTINGS:
        v = _get(data, k)
        out[k] = f"{v:%H:%M}" if isinstance(v, time) else sorted(v) if isinstance(v, list) else v
    return out


def effective_version(base_version: str, overrides: dict[str, Any]) -> str:
    if not overrides:
        return base_version
    blob = base_version + json.dumps(validate(overrides), sort_keys=True)
    return "L" + hashlib.sha256(blob.encode()).hexdigest()[:11]


def effective_text(base_text: str, overrides: dict[str, Any]) -> str:
    """What is stored in config_version for an effective version: the file, then the overrides."""
    if not overrides:
        return base_text
    return (
        base_text
        + "\n# -- overrides (trader settings and approved champion) --\n"
        + yaml.safe_dump(validate(overrides))
    )


__all__ = [
    "LEARNABLE",
    "SETTINGS",
    "Setting",
    "apply",
    "current",
    "current_settings",
    "effective_text",
    "effective_version",
    "learnable_part",
    "validate",
    "validate_settings",
]

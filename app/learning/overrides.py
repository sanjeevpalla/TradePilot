"""Learned config overrides (HLD §10.3), pure: what the learning loop may change, and how it is applied.

The YAML file stays the base. An approved change is a set of overrides (dotted key -> value) stored with its
model version; the effective config is the base plus the champion's overrides, and its version is a hash of
both, so every pipeline run records exactly what it ran with.

Only the keys in ``LEARNABLE`` can be overridden, each within bounds. Never learned (HLD §10.3): risk per
trade, daily loss limits, the kill switch, sizing, session times, and the target ladder (the trader's RRR
decision).
"""

from __future__ import annotations

import hashlib
import json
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


def _get(d: dict, key: str) -> Any:
    for part in key.split("."):
        d = d[part]
    return d


def _set(d: dict, key: str, value: Any) -> None:
    *path, last = key.split(".")
    for part in path:
        d = d[part]
    d[last] = value


def validate(overrides: dict[str, Any]) -> dict[str, float]:
    """Clean overrides, or ValueError naming the first problem."""
    out: dict[str, float] = {}
    for key, value in overrides.items():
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
    return new


def current(cfg: AppConfig) -> dict[str, float]:
    data = cfg.model_dump()
    return {k: _get(data, k) for k in LEARNABLE}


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
        base_text + "\n# -- learned overrides (approved champion) --\n" + yaml.safe_dump(validate(overrides))
    )


__all__ = ["LEARNABLE", "apply", "current", "effective_text", "effective_version", "validate"]

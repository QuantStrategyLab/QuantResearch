from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence

import numpy as np
import pandas as pd

from .intraday_crash_circuit_breaker_research import (
    _daily_symbol_returns,
    _normalize_returns,
    _prepare_weights,
)
from .pipelines.soxl_soxx_trend_income_backtest import _build_close_matrix

THRESHOLD_EPSILON = 1e-12


@dataclass(frozen=True)
class HourlyOverlayRule:
    name: str
    mode: Literal["exit_rest_day", "same_day_reentry", "two_step"]
    threshold: float | None = None
    warning_threshold: float | None = None
    stop_threshold: float | None = None
    dynamic_k: float | None = None
    dynamic_floor: float = 0.05
    dynamic_cap: float = 0.09
    reentry_fraction: float = 0.5


HOURLY_RULES: tuple[HourlyOverlayRule, ...] = (
    HourlyOverlayRule(name="hourly_fixed_5_exit", mode="exit_rest_day", threshold=-0.05),
    HourlyOverlayRule(name="hourly_fixed_8_exit", mode="exit_rest_day", threshold=-0.08),
    HourlyOverlayRule(name="hourly_fixed_8_reentry_half", mode="same_day_reentry", threshold=-0.08),
    HourlyOverlayRule(
        name="hourly_two_step_5_8",
        mode="two_step",
        warning_threshold=-0.05,
        stop_threshold=-0.08,
    ),
    HourlyOverlayRule(
        name="hourly_dynamic_1_5_5_9_exit",
        mode="exit_rest_day",
        dynamic_k=1.5,
        dynamic_floor=0.05,
        dynamic_cap=0.09,
    ),
    HourlyOverlayRule(
        name="hourly_dynamic_1_5_5_9_reentry_half",
        mode="same_day_reentry",
        dynamic_k=1.5,
        dynamic_floor=0.05,
        dynamic_cap=0.09,
    ),
)


def _risk_return_path_for_day(
    intraday_close: pd.DataFrame | None,
    *,
    date: pd.Timestamp,
    previous_daily_close: pd.Series,
    risk_weights: pd.Series,
) -> pd.Series:
    if intraday_close is None or intraday_close.empty:
        return pd.Series(dtype=float)
    day = pd.Timestamp(date).normalize()
    intraday = intraday_close.loc[intraday_close.index.normalize() == day]
    if intraday.empty:
        return pd.Series(dtype=float)

    weighted_paths: list[pd.Series] = []
    for symbol, weight in risk_weights.items():
        numeric_weight = float(weight)
        if numeric_weight <= 0.0 or symbol not in intraday.columns:
            continue
        base = float(previous_daily_close.get(symbol, np.nan))
        if not np.isfinite(base) or base <= 0.0:
            continue
        path = pd.to_numeric(intraday[symbol], errors="coerce") / base - 1.0
        weighted_paths.append(numeric_weight * path)
    if not weighted_paths:
        return pd.Series(dtype=float)
    risk_path = sum(weighted_paths).dropna()
    risk_path.name = "risk_return"
    return risk_path


def _risk_sleeve_daily_returns(
    weights: pd.DataFrame,
    symbol_returns: pd.DataFrame,
    risk_columns: Sequence[str],
) -> pd.Series:
    risk_weights = weights.loc[:, [column for column in risk_columns if column in weights.columns]].fillna(0.0)
    risk_weight = risk_weights.sum(axis=1)
    returns = symbol_returns.reindex(weights.index).loc[:, risk_weights.columns].fillna(0.0)
    sleeve = (risk_weights * returns).sum(axis=1)
    sleeve = sleeve.where(risk_weight <= 1e-12, sleeve / risk_weight.replace(0.0, np.nan))
    return sleeve.dropna()


def _threshold_series_for_rule(
    rule: HourlyOverlayRule,
    *,
    weights: pd.DataFrame,
    symbol_returns: pd.DataFrame,
    risk_columns: Sequence[str],
) -> pd.Series:
    if rule.dynamic_k is None:
        threshold = rule.threshold
        if threshold is None:
            threshold = rule.warning_threshold
        if threshold is None:
            raise ValueError(f"rule {rule.name} does not define a threshold")
        return pd.Series(float(threshold), index=weights.index)

    sleeve_returns = _risk_sleeve_daily_returns(weights, symbol_returns, risk_columns)
    realized_vol = sleeve_returns.rolling(20, min_periods=10).std(ddof=0).shift(1)
    dynamic_threshold = -(float(rule.dynamic_k) * realized_vol).clip(
        lower=float(rule.dynamic_floor),
        upper=float(rule.dynamic_cap),
    )
    return dynamic_threshold.reindex(weights.index).fillna(-float(rule.dynamic_floor))


def apply_hourly_overlay(
    *,
    portfolio_returns: pd.Series,
    weights_history: pd.DataFrame,
    prices: pd.DataFrame,
    risk_symbols: Sequence[str],
    hourly_close: pd.DataFrame | None,
    rule: HourlyOverlayRule,
    circuit_cost_bps: float = 5.0,
) -> tuple[pd.Series, pd.DataFrame]:
    returns = _normalize_returns(portfolio_returns)
    weights = _prepare_weights(weights_history, pd.DatetimeIndex(returns.index))
    symbol_returns = _daily_symbol_returns(prices, pd.DatetimeIndex(returns.index)).fillna(0.0)
    close = _build_close_matrix(prices).ffill()
    close.index = pd.to_datetime(close.index).tz_localize(None).normalize()

    risk_columns = [symbol for symbol in risk_symbols if symbol in weights.columns]
    threshold_series = _threshold_series_for_rule(
        rule,
        weights=weights,
        symbol_returns=symbol_returns,
        risk_columns=risk_columns,
    )
    cost_rate = float(circuit_cost_bps) / 10_000.0

    adjusted = returns.copy()
    event_rows: list[dict[str, object]] = []
    for as_of, base_return in returns.items():
        risk_weights = weights.loc[as_of, risk_columns].fillna(0.0)
        risk_weight = float(risk_weights.sum())
        if risk_weight <= 1e-12:
            continue
        normalized_risk_weights = risk_weights / risk_weight
        daily_risk_returns = symbol_returns.loc[as_of, risk_columns]
        risk_return = float((normalized_risk_weights * daily_risk_returns.fillna(0.0)).sum())
        previous_closes = close.shift(1).reindex([as_of]).iloc[0] if as_of in close.index else pd.Series(dtype=float)
        risk_path = _risk_return_path_for_day(
            hourly_close,
            date=as_of,
            previous_daily_close=previous_closes,
            risk_weights=normalized_risk_weights,
        )
        if risk_path.empty:
            continue

        threshold = float(threshold_series.loc[as_of])
        replacement_risk_return: float | None = None
        event_type = ""
        trigger_time: pd.Timestamp | None = None
        reentry_time: pd.Timestamp | None = None
        cost_turnover = 0.0

        if rule.mode in {"exit_rest_day", "same_day_reentry"}:
            breaches = risk_path.loc[risk_path <= threshold + THRESHOLD_EPSILON]
            if breaches.empty:
                continue
            trigger_time = pd.Timestamp(breaches.index[0])
            trigger_return = float(breaches.iloc[0])
            replacement_risk_return = trigger_return
            cost_turnover = 1.0
            event_type = "exit_rest_day"

            if rule.mode == "same_day_reentry":
                reentry_threshold = threshold * float(rule.reentry_fraction)
                after_trigger = risk_path.loc[risk_path.index > trigger_time]
                reentries = after_trigger.loc[after_trigger >= reentry_threshold - THRESHOLD_EPSILON]
                if not reentries.empty:
                    reentry_time = pd.Timestamp(reentries.index[0])
                    reentry_return = float(reentries.iloc[0])
                    replacement_risk_return = (1.0 + trigger_return) * (
                        (1.0 + risk_return) / (1.0 + reentry_return)
                    ) - 1.0
                    cost_turnover = 2.0
                    event_type = "same_day_reentry"

        elif rule.mode == "two_step":
            warning_threshold = float(rule.warning_threshold if rule.warning_threshold is not None else threshold)
            stop_threshold = float(rule.stop_threshold if rule.stop_threshold is not None else threshold)
            warnings = risk_path.loc[risk_path <= warning_threshold + THRESHOLD_EPSILON]
            if warnings.empty:
                continue
            trigger_time = pd.Timestamp(warnings.index[0])
            warning_return = float(warnings.iloc[0])
            after_warning = risk_path.loc[risk_path.index >= trigger_time]
            stops = after_warning.loc[after_warning <= stop_threshold + THRESHOLD_EPSILON]
            cost_turnover = 0.5
            if stops.empty:
                replacement_risk_return = 0.5 * warning_return + 0.5 * risk_return
                event_type = "warning_half_out"
            else:
                stop_time = pd.Timestamp(stops.index[0])
                stop_return = float(stops.iloc[0])
                reentry_time = stop_time
                replacement_risk_return = 0.5 * warning_return + 0.5 * stop_return
                cost_turnover = 1.0
                event_type = "warning_then_full_exit"
        else:
            raise ValueError(f"unsupported hourly rule mode: {rule.mode}")

        if replacement_risk_return is None:
            continue
        adjusted_return = float(base_return) - (risk_weight * risk_return) + (risk_weight * replacement_risk_return)
        adjusted_return -= risk_weight * cost_rate * cost_turnover
        adjusted.at[as_of] = adjusted_return
        event_rows.append(
            {
                "as_of": str(pd.Timestamp(as_of).date()),
                "rule": rule.name,
                "event_type": event_type,
                "trigger_time": "" if trigger_time is None else str(trigger_time),
                "reentry_or_stop_time": "" if reentry_time is None else str(reentry_time),
                "threshold": threshold,
                "risk_weight": risk_weight,
                "daily_risk_return": risk_return,
                "replacement_risk_return": replacement_risk_return,
                "base_portfolio_return": float(base_return),
                "adjusted_portfolio_return": float(adjusted_return),
                "cost_turnover": cost_turnover,
            }
        )

    return adjusted, pd.DataFrame(event_rows)

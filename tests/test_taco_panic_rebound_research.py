from __future__ import annotations

import importlib.util

import pytest

if importlib.util.find_spec("quant_strategy_plugins") is None:
    pytest.skip("quant_strategy_plugins is retired", allow_module_level=True)

import pandas as pd  # noqa: E402

from us_equity_snapshot_pipelines.research.taco_panic_rebound_research import (  # noqa: E402
    DEFAULT_SYMBOLS,
    EVENT_KIND_SHOCK,
    EVENT_KIND_SOFTENING,
    GEOPOLITICAL_DEESCALATION_EVENTS_2026,
    TRADE_WAR_EVENTS_2018_TO_PRESENT,
    TACO_EVENTS_WITH_GEOPOLITICAL_DEESCALATION,
    TradeWarEvent,
    analyze_event_windows,
    build_parser,
    price_history_to_close_matrix,
    resolve_trade_war_event_set,
    summarize_symbol_windows,
    split_symbols,
)
from us_equity_snapshot_pipelines.research.taco_panic_rebound_backtest import run_backtest as run_portfolio_backtest  # noqa: E402


def _sample_prices() -> pd.DataFrame:
    dates = pd.bdate_range("2019-05-03", periods=80)
    rows = []
    qqq_path = [100, 95, 90, 92, 94, 98, 103, 106, 108, 110]
    tqqq_path = [100, 86, 74, 80, 88, 100, 115, 126, 135, 145]
    for idx, as_of in enumerate(dates):
        qqq_close = qqq_path[idx] if idx < len(qqq_path) else 110 + idx * 0.3
        tqqq_close = tqqq_path[idx] if idx < len(tqqq_path) else 145 + idx * 0.8
        rows.append({"symbol": "QQQ", "as_of": as_of, "close": qqq_close, "volume": 1_000_000})
        rows.append({"symbol": "TQQQ", "as_of": as_of, "close": tqqq_close, "volume": 1_000_000})
    return pd.DataFrame(rows)


def test_default_symbols_exclude_abandoned_china_etf_bucket() -> None:
    abandoned = {"YINN", "YANG", "FXI", "MCHI", "KWEB", "CQQQ"}

    assert abandoned.isdisjoint(DEFAULT_SYMBOLS)
    assert abandoned.isdisjoint(split_symbols(None))
    assert abandoned.isdisjoint(build_parser().get_default("symbols").split(","))


def test_price_history_to_close_matrix_pivots_long_history() -> None:
    close = price_history_to_close_matrix(_sample_prices())

    assert list(close.columns) == ["QQQ", "TQQQ"]
    assert close.loc[pd.Timestamp("2019-05-03"), "QQQ"] == 100


def test_analyze_event_windows_uses_next_trading_day_and_trough_rebound() -> None:
    close = price_history_to_close_matrix(_sample_prices())
    events = (
        TradeWarEvent(
            event_id="weekend-shock",
            event_date="2019-05-05",
            kind=EVENT_KIND_SHOCK,
            region="china",
            title="Weekend shock",
            source="test",
            source_url="https://example.test",
        ),
    )

    windows = analyze_event_windows(close, events=events, horizons=(5,), trough_window_days=4)
    tqqq = windows.loc[windows["symbol"].eq("TQQQ")].iloc[0]

    assert tqqq["signal_date"] == "2019-05-06"
    assert tqqq["trough_date"] == "2019-05-07"
    assert tqqq["trough_days_from_signal"] == 1
    assert round(float(tqqq["trough_return_from_signal"]), 4) == round(74 / 86 - 1, 4)
    assert round(float(tqqq["return_from_trough_5d"]), 4) == round(126 / 74 - 1, 4)


def test_summarize_symbol_windows_ranks_larger_rebound() -> None:
    close = price_history_to_close_matrix(_sample_prices())
    events = (
        TradeWarEvent(
            event_id="shock",
            event_date="2019-05-06",
            kind=EVENT_KIND_SHOCK,
            region="china",
            title="Shock",
            source="test",
            source_url="https://example.test",
        ),
    )
    windows = analyze_event_windows(close, events=events, horizons=(5,), trough_window_days=4)

    summary = summarize_symbol_windows(windows, kind=EVENT_KIND_SHOCK, ranking_horizon=5)

    assert summary["symbol"].iloc[0] == "TQQQ"
    assert summary.loc[summary["symbol"].eq("TQQQ"), "hit_rate_max_rebound_gt_20pct_5d"].iloc[0] == 1.0


def test_full_event_set_includes_presidential_period_events() -> None:
    full = resolve_trade_war_event_set("full")

    assert full == TRADE_WAR_EVENTS_2018_TO_PRESENT
    assert any(event.event_date.startswith("2018-") for event in full)
    assert any(event.event_date.startswith("2024-") for event in full)
    assert any(event.event_date.startswith("2025-") for event in full)
    assert not any(event.event_date.startswith("2026-") for event in full)


def test_geopolitical_deescalation_event_set_is_explicit_research_bucket() -> None:
    deescalation = resolve_trade_war_event_set("geopolitical-deescalation")
    combined = resolve_trade_war_event_set("full-plus-geopolitical-deescalation")

    assert deescalation == GEOPOLITICAL_DEESCALATION_EVENTS_2026
    assert combined == TACO_EVENTS_WITH_GEOPOLITICAL_DEESCALATION
    assert all(event.event_date.startswith("2026-") for event in deescalation)
    assert {event.kind for event in deescalation} == {EVENT_KIND_SOFTENING}
    assert any(event.region == "iran_middle_east" for event in deescalation)
    assert TRADE_WAR_EVENTS_2018_TO_PRESENT == combined[: len(TRADE_WAR_EVENTS_2018_TO_PRESENT)]


def test_portfolio_backtest_trades_shock_ladder_with_sleeve_overlay() -> None:
    prices = _sample_prices()
    events = (
        TradeWarEvent(
            event_id="weekend-shock",
            event_date="2019-05-05",
            kind=EVENT_KIND_SHOCK,
            region="china",
            title="Weekend shock",
            source="test",
            source_url="https://example.test",
        ),
    )

    result = run_portfolio_backtest(
        prices,
        events=events,
        basket_weights={"TQQQ": 1.0},
        start_date="2019-05-03",
        end_date="2019-08-15",
        turnover_cost_bps=0.0,
        account_sleeve_ratio=0.10,
    )

    trades = result["trades"]
    summary = result["summary"]
    period_summary = result["period_summary"]

    assert not trades.empty
    assert "shock_ladder_entry" in set(trades["reason"])
    assert trades["new_exposure"].max() > 0.0
    assert not result["weights_history"].empty
    assert not period_summary.empty
    assert "Period" in period_summary.columns
    assert set(period_summary["Period"]) == {"trump_1"}
    assert summary["Strategy"].iloc[0] == "taco_panic_rebound_steady"
    assert summary.loc[summary["Strategy"].str.contains("account_overlay"), "Final Equity"].iloc[0] > 1.0

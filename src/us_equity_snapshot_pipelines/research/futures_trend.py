"""Frozen monthly futures proxy rule. All weights are fractions of sleeve capital."""

from datetime import date
from itertools import groupby, pairwise
from math import prod, sqrt
from statistics import fmean, stdev
from typing import NamedTuple

EXPENSE = dict(
    **dict(SPY=0.0009, QQQ=0.002, IWM=0.0019, EFA=0.0032, EEM=0.007, EWJ=0.005, EWG=0.005, EWU=0.005, EWZ=0.0059),
    **dict(SHY=0.0015, IEI=0.0015, IEF=0.0015, TLT=0.0015),
    **dict(GLD=0.004, SLV=0.005, USO=0.007, UNG=0.0106, DBA=0.0085, DBB=0.0077),
    **dict(FXE=0.004, FXY=0.004, FXB=0.004, FXA=0.004, FXC=0.004, FXF=0.004),
)
# All markets need no choice. The first eight were chosen by hand and stay for comparison.
SETS = {"all_markets": tuple(EXPENSE), "first_eight": ("SPY", "EFA", "IEF", "TLT", "GLD", "USO", "FXE", "FXY")}
RECORD_START = date(2027, 1, 4)


class Session(NamedTuple):
    day: date
    net: float
    stress: float
    held: list[float]
    traded: float
    target: list[float] | None


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def _target(ends, changes):
    raw = []
    for j, series in enumerate(zip(*changes[-63:], strict=True)):
        moves = [ends[-1][j] / ends[-1 - m][j] - 1 for m in (1, 3, 12)]
        signal = sum((x > 0) - (x < 0) for x in moves) / 3
        vol = stdev(series) * sqrt(252)
        raw.append(signal / vol if vol else 0.0)
    # The sample variance of the projection is w' Cov(X) w.
    risk = stdev(_dot(raw, row) for row in changes[-126:]) * sqrt(252)
    gross = sum(map(abs, raw))
    scale = min(0.10 / risk, 3 / gross) if risk else 1
    return [x * scale for x in raw]


def replay(prices, next_session, markets):
    """Yield from the first execution day. The next session supplies only a calendar boundary."""
    days = sorted(prices["SPY"])
    changes, ends = [], []
    index = [1.0] * len(markets)
    held = [0.0] * len(markets)
    pending = None
    active = False
    for (prior, day), following in zip(pairwise(days), days[2:] + [next_session], strict=True):
        years = (day - prior).days / 365
        bill = prices["BIL"][day] / prices["BIL"][prior] - 1 + 0.0014 * years
        row = [prices[s][day] / prices[s][prior] - 1 + EXPENSE[s] * years - bill for s in markets]
        changes.append(row)
        index = [x * (1 + r) for x, r in zip(index, row, strict=True)]
        gross = _dot(held, row)
        drift = [w * (1 + r) / (1 + gross) for w, r in zip(held, row, strict=True)]
        traded = sum(abs(t - w) for t, w in zip(pending, drift, strict=True)) if pending else 0.0
        cost = 0.001 * sum(map(abs, held)) * years + 0.0003 * traded
        target = None
        if day.month != following.month:
            ends.append(index)
            if len(ends) >= 13:
                target = _target(ends, changes)
        active = active or pending is not None
        if active:
            yield Session(day, gross - cost, gross - 3 * cost, held, traded, target)
        held, pending = pending or drift, target


def _periods(rows, length):
    result = {}
    for key, group in groupby(rows, lambda r: r.day.isoformat()[:length]):
        values = list(group)
        result[key] = prod(1 + r.net for r in values) - 1 if len(values) > 1 else None
    return result


def _stats(rows):
    equity = peak = 1.0
    drawdown = 0.0
    for r in rows:
        equity *= 1 + r.net
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
    n = len(rows)
    sigma = stdev(r.net for r in rows) if n > 1 else None
    ratio = fmean(r.net for r in rows) / sigma if sigma else None
    return {
        "sessions": n,
        "return": equity - 1 if n else None,
        "cagr": equity ** (252 / n) - 1 if n > 1 else None,
        "stress_cagr": prod(1 + r.stress for r in rows) ** (252 / n) - 1 if n > 1 else None,
        "volatility": sigma * sqrt(252) if n > 1 else None,
        "sharpe": ratio * sqrt(252) if sigma else None,
        "t": ratio * sqrt(n) if sigma else None,
        "drawdown": drawdown if n > 1 else None,
        "years": _periods(rows, 4),
    }


def _report(prices, next_session, markets):
    history, record = [], []
    for row in replay(prices, next_session, markets):
        (history if row.day < RECORD_START else record).append(row)
    return {
        "history": _stats(history),
        "record": {
            **_stats(record),
            "monthly_returns": _periods(record, 7),
            "target_weights": {
                r.day.isoformat(): dict(zip(markets, r.target, strict=True)) for r in record if r.target
            },
            "traded_notional": sum(r.traded for r in record),
        },
    }


def summary(prices, next_session):
    return {
        "rule_version": "futures-trend-v3",
        "as_of": max(prices["SPY"]).isoformat(),
        **{name: _report(prices, next_session, markets) for name, markets in SETS.items()},
    }

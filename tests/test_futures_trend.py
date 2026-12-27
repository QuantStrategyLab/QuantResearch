"""Synthetic closes only. The reference fixture contains daily net returns and opening weights."""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from random import Random

import exchange_calendars as xcals
import pytest

from scripts import run_futures_trend_record as job
import futures_trend as trend

FIXTURE = Path(__file__).parent / "fixtures/futures-trend.csv"


def synthetic(days):
    rng = Random(142)
    prices = {}
    first = trend.SETS["first_eight"]
    for symbol in (*first, "BIL", *(s for s in trend.EXPENSE if s not in first)):
        value = 100
        series = prices[symbol] = {}
        for i, day in enumerate(days):
            width = 10 if symbol == "BIL" else (200 if i < 450 else 2000)
            value *= 1 + rng.randint(-width, width) / 100000
            series[day] = value
    return prices


def sample():
    start = date(2025, 1, 2)
    days = [start + timedelta(days=i) for i in range(980) if (start + timedelta(days=i)).weekday() < 5]
    prices = synthetic(days)
    # Flat one-month SPY proxy with opposite three- and twelve-month signs.
    prices["SPY"][date(2026, 4, 30)] = 100.75952625746226
    return prices


def replay(prices):
    return list(trend.replay(prices, max(prices["SPY"]) + timedelta(days=1), trend.SETS["first_eight"]))


def test_reference():
    prices = sample()
    assert len(prices["SPY"]) == 700
    rows = replay(prices)
    for row, line in zip(rows, FIXTURE.read_text().splitlines()[1:], strict=True):
        day, *values = line.split(",")
        assert row.day.isoformat() == day
        assert [row.net, *row.held] == pytest.approx(list(map(float, values)), abs=1e-10, rel=0)
    targets = {r.day: r.target for r in rows if r.target}
    assert targets[date(2026, 4, 30)][0] == 0
    assert max(sum(map(abs, t)) for t in targets.values()) == pytest.approx(3)
    assert min(sum(map(abs, t)) for t in targets.values()) < 3


def test_timing_and_no_lookahead():
    prices = sample()
    rows = replay(prices)
    i = next(i for i, r in enumerate(rows) if r.target)
    signal, trade, after = rows[i : i + 3]
    assert signal.traded == 0 and trade.traded > 0
    assert trade.held != signal.target == after.held
    for series in prices.values():
        series[trade.day] *= 1.2 if series is prices["SPY"] else 0.9
    changed = replay(prices)
    assert changed[: i + 1] == rows[: i + 1]
    assert changed[i + 1].net != trade.net


def test_record_boundary_and_summary():
    days = list(job.sessions(datetime(2027, 2, 1, 10)))[-740:]
    prices = synthetic(days[:-1])
    result = trend.summary(prices, days[-1])["first_eight"]
    rows = list(trend.replay(prices, days[-1], trend.SETS["first_eight"]))
    record = result["record"]
    i = next(i for i, r in enumerate(rows) if r.day == date(2027, 1, 4))
    assert result["history"]["sessions"] == i
    assert record["sessions"] == len(rows) - i
    assert rows[i].traded > 0 and rows[i + 1].held == rows[i - 1].target
    assert record["traded_notional"] == rows[i].traded
    assert record["target_weights"] == {
        "2027-01-29": dict(zip(trend.SETS["first_eight"], rows[-1].target, strict=True))
    }
    assert record["monthly_returns"]["2027-01"] == record["years"]["2027"]
    assert record["stress_cagr"] < record["cagr"]
    assert "monthly_returns" not in result["history"]
    assert "price" not in json.dumps(result)
    for count in (0, 1):
        subset = {s: {d: v for d, v in p.items() if d < rows[i + count].day} for s, p in prices.items()}
        short = trend.summary(subset, rows[i + count].day)["first_eight"]["record"]
        assert short["sessions"] == count
        assert short["sharpe"] is short["cagr"] is short["stress_cagr"] is None


def test_calendar():
    calendar = xcals.get_calendar("XNYS", start="2016", end="2036")
    days = list(job.sessions(datetime(2035, 12, 31, 10)))
    assert days == list(calendar.sessions.date)
    early = {d for d in days if d.strftime("%m%d") in job.CALENDAR[d.year][1].split()}
    assert early == set(calendar.early_closes.date)
    assert list(job.sessions(datetime(2027, 11, 26, 13)))[-2] == date(2027, 11, 26)


@pytest.mark.parametrize("missing", ["SPY", "BIL", "EFA", "all"])
def test_missing_session(monkeypatch, missing):
    now = datetime(2027, 2, 2, 10)
    *days, following = job.sessions(now)

    def closes(self, symbol, first, last):
        assert first == job.START and last == date(2027, 2, 1) < following
        data = dict.fromkeys(days, 1)
        if missing == symbol:
            del data[days[50]]
        if missing == "all":
            del data[last]
        return data

    monkeypatch.setattr(job.Alpaca, "daily_closes", closes)
    env = {"ALPACA_API_KEY_ID": "example", "ALPACA_API_SECRET_KEY": "example"}
    assert job.run(env, now) == {"error_code": "MISSING_SESSION"}


def test_daily_reader(monkeypatch):
    def pages(self, symbol, kind, start, end, **params):
        assert params == dict(timeframe="1Day", adjustment="split,dividend", sort="asc", limit=10000)
        assert start.date() == job.START and end.date() == date(2016, 3, 15)
        for t in ("2016-01-04T05:00:00Z", "2016-03-15T04:00:00Z"):
            yield dict(t=t, o=2, h=3, l=1, c=2, v=1, n=1, vw=2)

    monkeypatch.setattr(job.Alpaca, "_pages", pages)
    env = {"ALPACA_API_KEY_ID": "example", "ALPACA_API_SECRET_KEY": "example"}
    reader = job.Alpaca(json.loads(job.CONFIG.read_text()), env)
    last = date(2016, 3, 15)
    assert reader.daily_closes("SPY", job.START, last) == {job.START: 2, last: 2}


def test_cli(monkeypatch, tmp_path, capsys):
    for key, value in dict(GITHUB_ACTIONS="true", RUNNER_OS="Linux", GITHUB_REF="refs/heads/main").items():
        monkeypatch.setenv(key, value)
    path = tmp_path / "step.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    monkeypatch.setattr(job, "SUMMARY", tmp_path / job.SUMMARY.name)
    now = datetime(2027, 2, 2, 10)
    *days, _ = job.sessions(now)
    prices = synthetic(days)
    monkeypatch.setattr(job.Alpaca, "__init__", lambda *args, **kwargs: None)
    monkeypatch.setattr(job.Alpaca, "daily_closes", lambda self, s, first, last: prices[s])
    monkeypatch.setattr(job, "datetime", type("Clock", (), {"now": lambda tz: now}))
    assert job.main() == 0
    result = json.loads(job.SUMMARY.read_text())
    figures = {}
    for name in trend.SETS:
        stats = result[name]["record"]
        assert stats["return"] == pytest.approx(stats["years"]["2027"])
        figures[name] = {k: stats[k] for k in ("sessions", "return", "drawdown")}
    assert (
        capsys.readouterr().out == "::notice title=futures-trend::" + json.dumps(figures, separators=(",", ":")) + "\n"
    )
    assert result["as_of"] == "2027-02-01"
    assert set(result) == {"rule_version", "as_of", *trend.SETS}
    assert "all_markets|record|" in path.read_text()
    assert str(prices["SPY"][days[-1]]) not in job.SUMMARY.read_text() + path.read_text()

    def failure(*args):
        raise ValueError("private details")

    monkeypatch.setattr(job.Alpaca, "daily_closes", failure)
    assert job.main() == 1
    assert capsys.readouterr().out == '::notice title=futures-trend::{"error_code":"RECORD_ERROR"}\n'
    assert json.loads(job.SUMMARY.read_text()) == {"error_code": "RECORD_ERROR"}
    assert "private details" not in path.read_text()


def test_all_markets_line():
    days = list(job.sessions(datetime(2027, 2, 1, 10)))[-740:]
    result = trend.summary(synthetic(days[:-1]), days[-1])
    targets = result["all_markets"]["record"]["target_weights"]["2027-01-29"]
    assert tuple(targets) == tuple(trend.EXPENSE) and len(targets) == 25
    assert result["all_markets"]["history"]["cagr"] != result["first_eight"]["history"]["cagr"]

"""Synthetic monthly replay through the study's own NASDAQ path."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from statistics import stdev
from threading import Event

import pytest

from scripts import run_intraday_study as study
from test_intraday_noise_area import bar
from test_intraday_study import ENV, http, page, response  # noqa: F401

START = date(2027, 1, 4)
FIRST = date(2026, 12, 10)
WARM = [date(2026, 12, d) for d in (10, 11, 14, 15, 16, 17, 18, 21, 22, 23, 28, 29, 30, 31)]


def bars(direction=0):
    rows = dict.fromkeys(range(359), bar(834562))
    rows[29] = bar(834562 + direction * 100)
    rows[389] = bar(834562)
    return rows


class Reader:
    request_count = 0

    def __init__(self):
        self.stopped = Event()
        self.days = dict.fromkeys(WARM, bars())
        self.ranges = []
        self.quotes = []

    def bar_sessions(self, symbol, first, last, adjustment):
        self.ranges.append((symbol, first, last, adjustment))
        return ((day, rows) for day, rows in sorted(self.days.items()) if first <= day <= last)

    def last_quote(self, symbol, instant):
        self.quotes.append((symbol, instant))
        bid = 1234376 if instant.date() == START else 1224376
        return study.Quote(bid - instant.second, 1234623, 0)


@pytest.fixture
def reader(monkeypatch):
    reader = Reader()
    monkeypatch.setattr(study, "Alpaca", lambda config, env, study: reader)
    return reader


def test_record_matches_study_and_withholds_prices(reader, capsys):
    end = START + timedelta(days=2)
    reader.days.update({START: bars(1), START + timedelta(days=1): bars(-1), end: bars(-1)})
    reader.days[date(2026, 12, 24)] = {0: bar(834562)}
    reader.days[end].pop(389)
    record = study.record(ENV, end)
    assert reader.ranges == [("QQQ", FIRST, end, "split")]
    assert record["sessions_used"] == 2 and record["sessions_dropped"] == 1
    assert record["as_of"] == "2027-01-05"
    assert record["trades_by_etf"] == {"TQQQ": 1, "SQQQ": 1}
    assert len(reader.quotes) == 8 and all(t.date() >= START for _, t in reader.quotes)
    output = json.dumps(record) + "".join(capsys.readouterr())
    for private in (*ENV.values(), "834562", "1234376", "1234623", "1224376", "10:00:05"):
        assert private not in output

    sessions = {d: study.session(rows) for d, rows in reader.days.items()}
    calendar = {d: s.full for d, s in sessions.items()}
    with ThreadPoolExecutor(1) as pool:
        report, daily = study._run_pair(pool, Reader(), "NASDAQ", sessions, calendar, study._coverage(), end)
    for case, stats in record["statistics"].items():
        expected = report["statistics"][case]
        for key in ("sessions", "cagr", "sharpe", "t", "drawdown"):
            assert stats[key] == expected[key]
        assert stats["return"] == stats["monthly_returns"]["2027-01"] == expected["years"][2027]
    assert record["statistics"]["base"]["volatility"] == pytest.approx(stdev(daily.values()) * 252**0.5)
    assert record["review_flags"] == {"spread_above_5bp": True, "drawdown_above_35pct": False}
    for symbol, mean in record["mean_half_spread_bps"].items():
        assert mean == report["mean_half_spread_bps"][symbol][2027]


def test_backfill_uses_only_earlier_days_and_excludes_extra_history(reader):
    del reader.days[FIRST]
    reader.days[FIRST - timedelta(days=2)] = bars(1)
    reader.days[FIRST - timedelta(days=1)] = bars(-1)
    reader.days[START] = bars(1)
    record = study.record(ENV, START)
    assert reader.ranges[1][2] == FIRST - timedelta(days=1)
    assert record["sessions_used"] == 1 and record["sessions_dropped"] == 0
    assert record["trades_by_etf"]["TQQQ"] == 1
    assert all(t.date() == START for _, t in reader.quotes)
    for stats in record["statistics"].values():
        assert stats["monthly_returns"] == {"2027-01": None}
        assert all(stats[k] is None for k in ("return", "volatility", "sharpe", "t", "drawdown"))


def test_empty_and_before_start(reader):
    before = study.record({}, START - timedelta(days=1))
    assert not reader.ranges
    assert before == study.record(ENV, START)
    assert before["as_of"] is None and before["sessions_used"] == 0
    assert before["statistics"]["base"]["return"] is None
    assert not reader.quotes


def test_month_boundaries():
    stats = study._record_stats({START: 0.1, date(2027, 2, 1): -0.4})
    assert stats["monthly_returns"] == {"2027-01": None, "2027-02": None}
    assert stats["drawdown"] == pytest.approx(-0.4)


def test_missing_warmup_cannot_borrow_from_future(reader):
    del reader.days[FIRST]
    reader.days[START] = bars(1)
    reader.days[START + timedelta(days=1)] = bars(-1)
    record = study.record(ENV, START + timedelta(days=1))
    assert record["sessions_used"] == record["sessions_dropped"] == 1
    assert record["trades_by_etf"] == {"TQQQ": 0, "SQQQ": 1}
    assert all(t.date() > START for _, t in reader.quotes)


def test_record_cli_redacts_failure(monkeypatch, tmp_path, capsys, http):  # noqa: F811
    monkeypatch.chdir(tmp_path)
    for key, value in {**ENV, "GITHUB_ACTIONS": "true", "RUNNER_OS": "Linux", "GITHUB_REF": "refs/heads/main"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", ["run_intraday_study.py", "--mode", "record"])
    http.replies.append(response({"provider": ENV, "price": 834562}, 403))
    assert study.main() == 1
    assert json.loads((tmp_path / "intraday-record-summary.json").read_text()) == {"error_code": "HTTP_403"}
    assert not study.SUMMARY.exists()
    assert capsys.readouterr() == ('::notice title=intraday::{"error_code":"HTTP_403"}\n', "")
    http.replies.append(response(page()))
    assert study.main() == 0
    assert json.loads(study.RECORD_SUMMARY.read_text())["sessions_used"] == 0
    result = json.loads(study.RECORD_SUMMARY.read_text())
    notice = {k: result[k] for k in ("sessions_used", "trades_by_etf", "review_flags")}
    notice.update({k: result["statistics"]["base"][k] for k in ("return", "drawdown")})
    assert capsys.readouterr().out == "::notice title=intraday::" + json.dumps(notice, separators=(",", ":")) + "\n"

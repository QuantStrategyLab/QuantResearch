"""Complete synthetic study runs, including the CLI output checks."""
# ruff: noqa: F811

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
from threading import Event
from urllib.parse import urlsplit

import pytest

from scripts import run_intraday_study as study
from market_data import alpaca
from test_intraday_study import ENV, bar, http, page, params, quote, response  # noqa: F401


def _study_bars(signal):
    rows = []
    for day in range(9, 28 if signal == "QQQ" else 27):
        start = datetime(2018, 11, day, 14, 30, tzinfo=UTC)
        # Early close loses 10%, a 375-bar halt qualifies, a 359-bar crash loses 50%.
        price = 834562 * (1 if day < 23 else 0.9 if day < 25 else 0.45)
        for minute in range(210 if day == 27 else 390):
            if 100 <= minute < {24: 115, 25: 131}.get(day, 0):
                continue
            stamp = (start + timedelta(minutes=minute)).isoformat()
            spike = int(day >= 23 and minute == 29)
            rows.append(bar(stamp, o=price, c=price + spike, h=price + spike, l=price))
    return response(page(*rows, symbol=signal))


def _study_replies(http, workers, failure):
    http.replies.append(response(ENV, 429))
    http.replies.extend(_study_bars(symbol) for symbol in ("QQQ", "GLD", "TLT"))
    later_day = Event()
    first_request = Event()

    def reply(request):
        symbol = urlsplit(request.full_url).path.split("/")[-2]
        stamp = params(request)["end"]
        if symbol == "UGL" and workers > 1:
            if stamp.startswith("2018-11-26"):
                assert first_request.wait(timeout=3)
                if failure:
                    return response([ENV, bar(), quote()], 403)
                if "15:31:00" in stamp:
                    later_day.set()
            else:
                first_request.set()
                # Hold the earlier response until the later day finishes or fails.
                assert later_day.wait(timeout=3)
        if symbol == "TMF" and "15:01:00" in stamp:
            return response(page(kind="quotes", symbol=symbol))
        # Give the two sessions different returns.
        bid = 1234376.55 if stamp.startswith("2018-11-24") else 1234500
        return response(page(quote(stamp, bp=bid), kind="quotes", symbol=symbol))

    http.replies.extend([reply] * 22)
    return later_day


@pytest.mark.parametrize("failure", [False, True])
def test_study_cli_aggregate_only_and_no_partial_performance(monkeypatch, tmp_path, capsys, http, failure):
    monkeypatch.chdir(tmp_path)
    for key, value in {**ENV, "GITHUB_ACTIONS": "true", "RUNNER_OS": "Linux", "GITHUB_REF": "refs/heads/main"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", ["run_intraday_study.py", "--mode", "study"])
    later_day = _study_replies(http, study.WORKERS, failure)
    if failure:
        # Signal the blocked response only after the fatal error reaches the shared gate.
        stopped = alpaca.Event()
        original_set = stopped.set

        def stop():
            original_set()
            later_day.set()

        monkeypatch.setattr(stopped, "set", stop)
        monkeypatch.setattr(alpaca, "Event", lambda: stopped)
    assert study.main() == int(failure)
    output = Path("intraday-summary.json").read_text()
    out, err = capsys.readouterr()
    prices = "1234376 1234623 1234500 834562 751105.8 375552.9"
    sizes_and_times = "953287 918273 546372 2018-11-24 15:00:05 15:31:00"
    for private in (*ENV.values(), *prices.split(), *sizes_and_times.split()):
        assert private not in output + out + err
    assert err == ""
    result = json.loads(output)
    assert result["coverage"]["NASDAQ"]["used"] == 2
    assert result["coverage"]["NASDAQ"]["warmup"] == 14
    assert result["coverage"]["NASDAQ"]["incomplete_qqq"] == 2
    assert result["end"] == "2018-11-26"
    assert result["retry_count"] == 1 and result["request_count"] == len(http.requests)
    assert all(params(request)["adjustment"] == "split" for request in http.requests[:4])
    assert out.startswith("NASDAQ 2018 sessions=2 requests=12\n")
    if failure:
        assert result["error_code"] == "HTTP_403" and result["status"] == "error"
        assert result["request_count"] == 14 and result["coverage"]["GOLD"]["used"] == 0
        assert not {"results", "mixes", "correlations", "selected_pairs"} & result.keys()
        assert "cagr" not in output and "sharpe" not in output
    else:
        assert result["status"] == "ok" and result["request_count"] == 26
        assert result["coverage"]["BONDS"]["slow"]["skipped_entries"] == 2
        assert len(result["correlations"]) == 6
        results = result["results"]
        assert "verdict" not in results["NASDAQ"] and "criteria" not in results["NASDAQ"]
        for name in ("GOLD", "BONDS"):
            assert results[name]["verdict"] == "FAIL"
            assert len(results[name]["criteria"]) == 7
            assert "drawdown" not in results[name]["criteria"]
        assert results["GOLD"]["trades_by_etf"] == {"UGL": 2, "GLL": 0}
        assert results["BONDS"]["trades_by_etf"] == {"TMF": 2, "TMV": 0}
        base = results["NASDAQ"]["statistics"]["base"]
        assert base["sessions"] == 2 and base["drawdown"] < 0
        mixes = result["mixes"]
        assert all(mix["sessions"] == 17 for mix in mixes.values())
        assert mixes["qqq"]["years"]["2018"] == pytest.approx(-0.55)
        first, second = (bid * 0.99997 / 1234623.45 - 1 for bid in (1234376.55, 1234500))
        expected = 0.92 * (1 + first * 0.2) * 0.6 * (1 + second * 0.2) - 1
        assert mixes["qqq_80_nasdaq_20"]["years"]["2018"] == pytest.approx(expected)
        assert mixes["qqq_80_selected_20"] == mixes["qqq_80_nasdaq_20"]
        monkeypatch.setattr(study, "WORKERS", 1)
        _study_replies(http, 1, False)
        assert study.main() == 0
        assert Path("intraday-summary.json").read_text() == output


def test_study_preserves_completed_bar_coverage_when_page_fails(http, capsys):
    http.replies.extend(
        [
            response(page(bar(), bar("2016-03-16T13:30:00Z"), token="next")),
            response(b"bad" + json.dumps(ENV).encode()),
        ]
    )
    result = study.study(ENV)
    assert result["error_code"] == "INVALID_JSON"
    assert result["coverage"]["NASDAQ"]["sessions_read"] == 1
    assert "results" not in result and result["retry_count"] == 0
    assert capsys.readouterr() == ("", "")


def test_day_with_signal_but_no_qqq_close_stops_before_quotes(http):
    http.replies.extend([_study_bars("QQQ"), response(page(bar(), symbol="GLD"))])
    result = study.study(ENV)
    assert result["error_code"] == "MISSING_QQQ_CLOSE"
    assert result["request_count"] == 2 and "results" not in result

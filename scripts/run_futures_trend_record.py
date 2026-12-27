"""Recompute the frozen trend record from completed SIP sessions."""

import json
import os
import sys
from datetime import date, datetime, timedelta
from itertools import product
from math import prod
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "us_equity_snapshot_pipelines"
sys.path[:0] = [str(PACKAGE), str(PACKAGE / "research")]
from market_data.alpaca import NEW_YORK, Alpaca, ReadError
from futures_trend import EXPENSE, SETS, summary

START = date(2016, 1, 4)
CONFIG = ROOT / "config/market-data/intraday-us.json"
SUMMARY = Path("futures-trend-summary.json")
# XNYS weekday closures and 13:00 closes (MMDD), checked against exchange_calendars in tests.
CALENDAR = {
    2016: ("0101 0118 0215 0325 0530 0704 0905 1124 1226", "1125"),
    2017: ("0102 0116 0220 0414 0529 0704 0904 1123 1225", "0703 1124"),
    2018: ("0101 0115 0219 0330 0528 0704 0903 1122 1205 1225", "0703 1123 1224"),
    2019: ("0101 0121 0218 0419 0527 0704 0902 1128 1225", "0703 1129 1224"),
    2020: ("0101 0120 0217 0410 0525 0703 0907 1126 1225", "1127 1224"),
    2021: ("0101 0118 0215 0402 0531 0705 0906 1125 1224", "1126"),
    2022: ("0117 0221 0415 0530 0620 0704 0905 1124 1226", "1125"),
    2023: ("0102 0116 0220 0407 0529 0619 0704 0904 1123 1225", "0703 1124"),
    2024: ("0101 0115 0219 0329 0527 0619 0704 0902 1128 1225", "0703 1129 1224"),
    2025: ("0101 0109 0120 0217 0418 0526 0619 0704 0901 1127 1225", "0703 1128 1224"),
    2026: ("0101 0119 0216 0403 0525 0619 0703 0907 1126 1225", "1127 1224"),
    2027: ("0101 0118 0215 0326 0531 0618 0705 0906 1125 1224", "1126"),
    2028: ("0117 0221 0414 0529 0619 0704 0904 1123 1225", "0703 1124"),
    2029: ("0101 0115 0219 0330 0528 0619 0704 0903 1122 1225", "0703 1123 1224"),
    2030: ("0101 0121 0218 0419 0527 0619 0704 0902 1128 1225", "0703 1129 1224"),
    2031: ("0101 0120 0217 0411 0526 0619 0704 0901 1127 1225", "0703 1128 1224"),
    2032: ("0101 0119 0216 0326 0531 0618 0705 0906 1125 1224", "1126"),
    2033: ("0117 0221 0415 0530 0620 0704 0905 1124 1226", "1125"),
    2034: ("0102 0116 0220 0407 0529 0619 0704 0904 1123 1225", "0703 1124"),
    2035: ("0101 0115 0219 0323 0528 0619 0704 0903 1122 1225", "0703 1123 1224"),
}


def sessions(now):
    day = START
    while True:
        if day.year not in CALENDAR:
            raise ReadError("CALENDAR_RANGE")
        holidays, early = CALENDAR[day.year]
        key = day.strftime("%m%d")
        if day.weekday() < 5 and key not in holidays.split():
            yield day
            close = 13 if key in early.split() else 16
            if day > now.date() or (day == now.date() and now.hour < close):
                return
        day += timedelta(days=1)


def run(env, now):
    try:
        *days, following = sessions(now)
        reader = Alpaca(json.loads(CONFIG.read_text()), env, study=True)
        prices = {s: reader.daily_closes(s, START, days[-1]) for s in (*EXPENSE, "BIL")}
        expected = set(days)
        if any(p.keys() != expected for p in prices.values()):
            raise ReadError("MISSING_SESSION")
        result = summary(prices, following)
        json.dumps(result, allow_nan=False)
        return result
    except ReadError as exc:
        return {"error_code": str(exc)}
    except Exception:
        return {"error_code": "RECORD_ERROR"}


def main():
    if (os.getenv("GITHUB_ACTIONS"), os.getenv("RUNNER_OS"), os.getenv("GITHUB_REF")) != (
        "true",
        "Linux",
        "refs/heads/main",
    ):
        raise SystemExit("CLOUD_ONLY")
    result = run(os.environ, datetime.now(NEW_YORK))
    SUMMARY.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    if "error_code" in result:
        notice = {"error_code": result["error_code"]}
    else:
        # A yearly rate would exaggerate a record of a few weeks.
        notice = {}
        for name in SETS:
            stats = result[name]["record"]
            gains = [v for v in stats["years"].values() if v is not None]
            total = prod(1 + v for v in gains) - 1 if gains else None
            notice[name] = {"sessions": stats["sessions"], "return": total, "drawdown": stats["drawdown"]}
    print("::notice title=futures-trend::" + json.dumps(notice, separators=(",", ":")))
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as out:
            if "error_code" in result:
                print(result["error_code"], file=out)
            else:
                print(f"### Futures trend through {result['as_of']}\n", file=out)
                print("|Markets|Period|Sessions|CAGR|Stress CAGR|Volatility|Sharpe|t|Drawdown|", file=out)
                print("|---|---|---|---|---|---|---|---|---|", file=out)
                keys = ("cagr", "stress_cagr", "volatility", "sharpe", "t", "drawdown")
                for name, period in product(SETS, ("history", "record")):
                    stats = result[name][period]
                    cells = ["—" if stats[k] is None else f"{stats[k]:.4f}" for k in keys]
                    print(name, period, stats["sessions"], *cells, sep="|", file=out)
    return int("error_code" in result)


if __name__ == "__main__":
    raise SystemExit(main())

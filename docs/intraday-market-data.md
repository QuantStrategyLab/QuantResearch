# Intraday market data research

Dispatch **Intraday market data study** manually on `main`. The Linux job reads
Alpaca SIP using protected credentials. It places no orders. No mode
certifies point-in-time coverage or readiness to trade.

## Access probe

Select `probe` to check the six instruments in `config/market-data/intraday-us.json`
for three sessions each in March 2016, March 2021 and December 2026. It reads
raw minute bars from 09:30 through 15:59 New York time and quotes at 10:00:05,
12:00:05 and 15:30:05. It never retries. The summary reports observation time,
coverage, quote age and full spreads by symbol and year.

## Quoted-fill study

The default `study` reads all split-adjusted signal bars before requesting
quotes, from January 4, 2016 through the last full session at least two New
York calendar days old. QQQ needs 360 bars including 15:59. Early closes
end at 13:00 and never qualify. Each signal needs an opening bar by 09:34.
Missing minutes carry the last close, initially the first open. Dropped days
supply the previous close but stay out of the 14-session history.

After warm-up, completed minutes determine half-hourly noise-area targets
from 10:00 through 15:30. Breakouts must clear VWAP. GOLD uses GLD to select
UGL or GLL, BONDS uses TLT for TMF or TMV, and NASDAQ uses QQQ for TQQQ or
SQQQ. Buy at the ask and sell at the bid with a 0.3 bp sale fee. Flatten at 15:58.

Use the latest quote at decision plus 5 seconds or 60 seconds for slow fills.
Reject crossed or one-sided books and quotes over 60 seconds old. Skip missed
entries and force missed exits at the next check. Retry a missed final exit
at 15:59:05 (base only) and 16:00. Otherwise charge 1% against the last
usable post-entry bid or, if absent, the entry fill.

Reports include coverage, trades, half-spreads by ETF and year, both legs,
yearly returns, CAGR, Sharpe, t and drawdown. Annualize over 252 evaluated
sessions. GOLD and BONDS require base Sharpe ≥ 0.8, t ≥ 2.5, Sharpe ≥ 0.5
since June 2024 and positive returns in ≥ 70% of full years. CAGR must be
positive separately with slow fills, an extra 1 bp per side and the ten best
days removed. More than five penalized base exits means INVALID. Drawdown
is descriptive. PASS permits record keeping only. NASDAQ gets no new verdict.

From the first QQQ close, every subsequent close counts for correlations
and daily mixes. Each rule earns zero during warm-up and on early closes
and dropped days. Compare QQQ alone with 80% QQQ plus 20% NASDAQ or 20%
divided equally among NASDAQ and the passing pairs. Correlations cover all
six pairs of return series. A constant series gives a null correlation.

## Output and failures

Only `intraday-summary.json` is uploaded, for 14 days. Progress shows pair,
year, evaluated sessions and request count. No raw market records, daily
returns or credentials are published. Requests end at least 16 minutes in
the past. Four workers share a ceiling of 190 study starts per minute,
including retries for transport errors, HTTP 429 and 5xx after 5, 20 and 60
seconds. A fatal error stops new requests and reports a code, coverage and
attempt and retry counts without performance.

## Monthly NASDAQ record

Run `scripts/run_intraday_study.py --mode record` on a protected Linux
runner on main. Each run replays QQQ signals and TQQQ/SQQQ quoted fills
from 2027-01-04 through the study cutoff. Earlier bars supply only the
14-session history and previous close. The script keeps no state.

`intraday-record-summary.json` reports aggregate results for base fills,
slow fills, an extra 1 bp per side and each base leg. Returns are compounded
fractions. Volatility uses 252 sessions per year. Periods with fewer than
two sessions have null returns. An ETF mean half-spread above 5 bp or a
base drawdown over 35% flags a review only. The base mixture e-value measures the
evidence that the rule earns money and may be read at any time; 20 is the
threshold. Its scale was fixed from returns before the record.
Failures write only an error code.

## Monthly futures trend record

On day 3 of each month or on manual dispatch from main, the record job
replays adjusted daily closes from 2016-01-04 through the last completed
New York session. It keeps no state and places no orders. Missing sessions
stop the run with an error code only. The bundled XNYS schedule covers
2016–2035 and needs updating for exceptional closures.

Twenty-five funds stand in for futures: nine stock, four bond, six
commodity and six currency markets. The main line holds all of them, so no
market is chosen. The first eight, chosen by hand, are reported beside it
(SPY, EFA, IEF, TLT, GLD, USO, FXE and FXY). Add back
each fund's expense and subtract the bill return. The only change from
research is replacing the three-month bill rate with BIL total return
plus its 0.14% annual expense. Expenses accrue by calendar days over 365.

At month end, average the signs of 1-, 3- and 12-month compounded returns
and divide by 63-session volatility. Scale with 126-session covariance to
10% annual volatility, capped at 3 times gross notional. Rebalance at the
next close. Between rebalances, weights drift with prices and sleeve capital. Charge 3 bp on turnover and 0.10% annually on held notional.
Stress triples both costs.

After warm-up, history ends before 2027-01-04. The record carries positions
across that date. The 90-day artifact `futures-trend-summary.json` reports
both sets and both periods separately, with monthly returns, month-end targets and total
turnover only for the record. Returns are fractions, including partial
months and years. Periods with fewer than two sessions have null returns.

# Market data and forward records

The research scripts require a Linux GitHub Actions runner on `main`. The
`market-data-nonlive` environment supplies Alpaca credentials. The scripts
write aggregate results and place no orders. Use the
[market data profile](../config/market-data/intraday-us.json) for session
and quote settings.

## Intraday study

[Intraday market data study](../.github/workflows/intraday-study.yml) accepts
two dispatch modes. The `probe` mode checks historical SIP bars and quotes
for the configured instruments and sessions. The default `study` mode
compares quoted fills for Nasdaq, gold and bond signals. Only the Nasdaq
pair feeds the monthly intraday record. The workflow retains
`intraday-summary.json` for 14 days.

The [signal rule](../src/quant_research/research/intraday_noise_area.py)
uses completed minutes, prior sessions and volume-weighted average price.
The study buys at the ask and sells at the bid. It compares base fills
with slower fills and higher costs. The `settled_cash` series keeps only the
first trade of a day, because a cash account cannot reuse unsettled sale
proceeds. Compare PAPER with this series. Missing entries can be skipped.
A missed exit triggers further exit checks and can incur a penalty.

## Monthly records

[Monthly strategy records](../.github/workflows/monthly-records.yml) runs
at 02:37 UTC on the third of each month and accepts manual dispatch.
The two jobs run serially and retain their JSON summaries for 90 days.
Both use 2027-01-04 as the start of forward measurement.

- [Intraday](../scripts/run_intraday_study.py) runs in `record` mode. QQQ
  signals select TQQQ or SQQQ. Earlier sessions supply warm-up data.
  `intraday-record-summary.json` includes base and stress results. A mean
  half-spread above 5 bp or a base drawdown over 35% flags a review.
- [Futures trend](../scripts/run_futures_trend_record.py) computes a
  [monthly proxy model](../src/quant_research/research/futures_trend.py)
  from adjusted daily closes. It carries positions across the measurement
  boundary. `futures-trend-summary.json` separates history and forward
  results for all markets and for an eight-fund subset. The model is a
  research comparison. The portfolio's trend allocation holds one fund.

Check for an `error_code` before reading a monthly summary. Neither record
can authorize trading or certify point-in-time coverage.

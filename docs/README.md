# Pipeline documentation

- [Operator runbook](operator-runbook.md) covers input refresh, publication and shadow cycles.
- [Snapshot artifacts](artifact-contract.md) lists files, validation rules and publication modes.
- [Market data and forward records](intraday-market-data.md) explains the intraday study and both monthly records.

## Frozen research inputs

The code of these studies was removed. It stays readable at
[the last revision that contains it](https://github.com/QuantStrategyLab/QuantResearch/tree/1b3cdf91eb1304e5453105d2a5bf181c0dfbabd0).

- [TQQQ strict replay](research/tqqq-strict-replay.md) defines a comparison whose workflow is retired.
- [Cost comparison](research/small-account-cost-comparison.md) fixes the cost model used by strict replay. Its workflow is retired.
- [TQQQ volatility rule](tqqq-soxl-optimization-research.md) documents the rule cited by both frozen candidate configurations.

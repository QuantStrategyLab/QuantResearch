# TQQQ volatility rule in the frozen inputs

The [v1](../config/tqqq_core_only_p2_v1.json) and
[v2](../config/tqqq_core_only_p2_v2.json) candidates cite the same
volatility rule. They use five-day QQQ volatility and a rolling 252-day
90th percentile. The dynamic threshold has a 24% floor and a 36% cap.
The rule redirects exposure from TQQQ to QQQM.

The [input binding](https://github.com/QuantStrategyLab/QuantResearch/blob/1b3cdf91eb1304e5453105d2a5bf181c0dfbabd0/src/quant_research/lifecycle/tqqq_core_only_p1_binding.py)
identifies each candidate by its own configuration digest. These values
describe the research inputs and grant no permission to change the portfolio.

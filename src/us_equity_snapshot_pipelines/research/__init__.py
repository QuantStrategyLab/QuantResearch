"""Research and exploration scripts."""

from .ibit_smart_dca_research import IbitDcaResearchConfig, build_ibit_smart_dca_research, main as ibit_smart_dca_research_main
from .ibit_zscore_exit_plugin import build_ibit_zscore_exit_signal, write_ibit_zscore_exit_outputs
from .leaps_growth_overlay_research import LeapsProxyConfig, main as leaps_growth_overlay_research_main, run_leaps_growth_overlay_proxy
from .leveraged_strategy_candidates import LeveragedCandidateSpec, LEVERAGED_CANDIDATES, main as leveraged_strategy_candidates_main, run_candidate_backtest
from .taco_panic_rebound_backtest import main as taco_panic_rebound_backtest_main
from .taco_panic_rebound_research import main as taco_panic_rebound_research_main
from .us_equity_strategy_candidates import EtfCandidateSpec, SnapshotCandidateSpec, main as us_equity_strategy_candidates_main, run_candidate_research as us_equity_run_candidate_research

__all__ = [
    # ibit_smart_dca_research
    "IbitDcaResearchConfig",
    "build_ibit_smart_dca_research",
    "ibit_smart_dca_research_main",
    # ibit_zscore_exit_plugin
    "build_ibit_zscore_exit_signal",
    "write_ibit_zscore_exit_outputs",
    # leaps_growth_overlay_research
    "LeapsProxyConfig",
    "run_leaps_growth_overlay_proxy",
    "leaps_growth_overlay_research_main",
    # leveraged_strategy_candidates
    "LeveragedCandidateSpec",
    "LEVERAGED_CANDIDATES",
    "run_candidate_backtest",
    "leveraged_strategy_candidates_main",
    # taco_panic_rebound_backtest
    "taco_panic_rebound_backtest_main",
    # taco_panic_rebound_research
    "taco_panic_rebound_research_main",
    # us_equity_strategy_candidates
    "EtfCandidateSpec",
    "SnapshotCandidateSpec",
    "us_equity_run_candidate_research",
    "us_equity_strategy_candidates_main",
]

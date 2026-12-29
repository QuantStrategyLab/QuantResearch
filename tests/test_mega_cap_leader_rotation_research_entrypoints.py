from __future__ import annotations

import tomllib
from pathlib import Path


EXPECTED_RUSSELL_PROMOTION_ENTRYPOINTS = {
    "useq-build-live-decay-monitor": "quant_research.pipelines.live_decay_monitor:main",
    "useq-build-russell-top50-shadow-live-ledger": "quant_research.mega_cap_leader_rotation_shadow_live_ledger:main",
    "useq-research-russell-top50-leader-rotation-capacity-stress": "quant_research.mega_cap_leader_rotation_capacity_stress:main",
    "useq-research-russell-top50-leader-rotation-overfit-diagnostics": "quant_research.mega_cap_leader_rotation_overfit_diagnostics:main",
    "useq-research-russell-top50-leader-rotation-reality-check": "quant_research.mega_cap_leader_rotation_reality_check:main",
    "useq-research-russell-top50-leader-rotation-liquidity-diagnostics": "quant_research.mega_cap_leader_rotation_liquidity_diagnostics:main",
    "useq-research-russell-top50-leader-rotation-spa-check": "quant_research.mega_cap_leader_rotation_spa_check:main",
    "useq-research-russell-top50-leader-rotation-era-split": "quant_research.mega_cap_leader_rotation_era_split_diagnostics:main",
    "useq-research-russell-top50-leader-rotation-mcs-diagnostics": "quant_research.mega_cap_leader_rotation_mcs_diagnostics:main",
    "useq-research-russell-top50-leader-rotation-dsr-pbo": "quant_research.mega_cap_leader_rotation_dsr_pbo_diagnostics:main",
    "useq-research-russell-top50-leader-rotation-promotion-review": "quant_research.mega_cap_leader_rotation_promotion_review:main",
    "useq-research-russell-top50-leader-rotation-promotion-bundle": "quant_research.mega_cap_leader_rotation_promotion_bundle:main",
}


def test_russell_promotion_research_entrypoints_are_registered() -> None:
    config = tomllib.loads(Path("pyproject.toml").read_text())
    scripts = config["project"]["scripts"]

    for script_name, target in EXPECTED_RUSSELL_PROMOTION_ENTRYPOINTS.items():
        assert scripts[script_name] == target

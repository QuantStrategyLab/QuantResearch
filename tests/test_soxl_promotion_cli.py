from __future__ import annotations

from pathlib import Path

import pytest


def test_cli_requires_explicit_private_paths() -> None:
    from us_equity_snapshot_pipelines.lifecycle import soxl_promotion_runner as module

    with pytest.raises(SystemExit) as exc:
        module.main([])

    assert exc.value.code == 2


def test_cli_contains_no_provider_or_cloud_fallback() -> None:
    runner = (
        Path(__file__).parents[1]
        / "src/us_equity_snapshot_pipelines/lifecycle/soxl_promotion_runner.py"
    )
    source = runner.read_text(encoding="utf-8").lower()

    assert "--input" in source
    assert "--config" in source
    assert "--output" in source
    for forbidden in ("yfinance", "tiingo", "ibkr", "download", "google.cloud", "boto"):
        assert forbidden not in source

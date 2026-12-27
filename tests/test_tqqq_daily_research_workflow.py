from __future__ import annotations

from pathlib import Path

GITIGNORE = Path(".gitignore")


def test_ephemeral_runner_outputs_do_not_dirty_the_p3_checkout() -> None:
    gitignore = GITIGNORE.read_text(encoding="utf-8")

    assert "build/" in gitignore
    assert "gha-creds-*.json" in gitignore

from __future__ import annotations

import hashlib
from pathlib import Path


CONFIG = Path("config/tqqq_core_only_p2_v1.json")
P2_CONFIG_SHA256 = "969cae10850f5a2d72c17fedd77689301411f62dc24d9a530026e3f7efdc1c69"


def test_tqqq_bundled_candidate_is_exact_canonical_p2_bytes() -> None:
    assert hashlib.sha256(CONFIG.read_bytes()).hexdigest() == P2_CONFIG_SHA256

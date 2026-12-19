"""Generate the synthetic sample drawings into ./samples (safe, non-confidential)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.fixtures.factories import make_all_samples  # noqa: E402

if __name__ == "__main__":
    for p in make_all_samples(ROOT / "samples"):
        print(f"wrote {p.relative_to(ROOT)}")

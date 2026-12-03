"""The API unit's allocator settings (trawl 2026-11-10, M1): Arrow's mimalloc kept 0.9 GB resident
for 28 MB allocated, where the heap trim cannot reach it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

UNIT = Path(__file__).resolve().parents[3] / "deploy" / "systemd" / "whisipedia-api.service"


def _environment() -> dict[str, str]:
    pairs = [
        line.removeprefix("Environment=").split("=", 1)
        for line in UNIT.read_text(encoding="utf-8").splitlines()
        if line.startswith("Environment=")
    ]
    return {key: value for key, value in pairs}


def test_under_the_units_environment_arrow_allocates_from_the_heap_the_api_trims() -> None:
    env = _environment()
    assert env["MALLOC_ARENA_MAX"] == "2"
    chosen = {k: v for k, v in env.items() if k.startswith(("ARROW_", "MALLOC_"))}
    out = subprocess.run(
        [sys.executable, "-c", "import pyarrow as pa; print(pa.default_memory_pool().backend_name)"],
        env={**os.environ, **chosen},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    assert out.stdout.strip() == "system"

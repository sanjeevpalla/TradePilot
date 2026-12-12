from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.config import load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def cfg():
    return load_config(ROOT / "config" / "tradepilot.yaml").config


@pytest.fixture
def fixture_bytes():
    return lambda name: (FIXTURES / name).read_bytes()


# 2026-12-12 20:00 IST — just after the fixture feeds were captured.
FETCHED_AT = datetime(2026, 12, 12, 14, 30, tzinfo=UTC)

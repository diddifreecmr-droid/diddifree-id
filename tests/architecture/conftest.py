"""Override the suite-wide autouse fixtures for the static architecture test.

`tests/conftest.py` recreates the Postgres test database and flushes Redis for
every test. The architecture test only reads source files, so it must run on a
machine with neither. A fixture of the same name in a closer conftest wins.
"""

from __future__ import annotations

import pytest


@pytest.fixture(scope="session", autouse=True)
def database() -> None:
    return None


@pytest.fixture(autouse=True)
def clean_redis() -> None:
    return None

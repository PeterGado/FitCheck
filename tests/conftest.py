"""Shared test setup."""

import pytest

from app.api.routes import limiter


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    """The limiter's memory storage is process-wide; start each test empty.

    Without this, the sixth `/analyze` in a test session would 429 even though
    each test is independent.
    """
    limiter.reset()
    yield
    limiter.reset()

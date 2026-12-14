import pytest

from app.api import ratelimit


@pytest.fixture(autouse=True)
def fresh_rate_limits():
    """The limits are kept in memory for the whole process; every test starts with empty counters."""
    ratelimit.reset_all()
    yield
    ratelimit.reset_all()

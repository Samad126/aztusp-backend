from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.watcher.config import WatcherSettings
from app.watcher.schedule import QuietHours, first_run, next_run

BAKU = ZoneInfo("Asia/Baku")
QUIET = QuietHours(0, 9, BAKU)
HALF_HOUR = timedelta(minutes=30)


def baku(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=BAKU)


def test_the_last_check_of_the_evening_is_23_30_and_the_next_waits_for_09_00():
    assert next_run(baku(15, 23, 0), baku(15, 23, 2), HALF_HOUR, QUIET) == baku(15, 23, 30)
    assert next_run(baku(15, 23, 30), baku(15, 23, 31), HALF_HOUR, QUIET) == baku(16, 9, 0)


def test_the_morning_grid_starts_at_09_00():
    assert next_run(baku(16, 9, 0), baku(16, 9, 1), HALF_HOUR, QUIET) == baku(16, 9, 30)


def test_a_slow_run_does_not_push_the_grid_back():
    # 10:00 started, took 7 minutes: the next start is still 10:30.
    assert next_run(baku(15, 10, 0), baku(15, 10, 7), HALF_HOUR, QUIET) == baku(15, 10, 30)


def test_a_run_that_overran_skips_the_starts_it_missed():
    assert next_run(baku(15, 10, 0), baku(15, 11, 10), HALF_HOUR, QUIET) == baku(15, 11, 30)


def test_a_start_during_the_day_runs_at_once_and_one_at_night_waits_until_morning():
    assert first_run(baku(15, 14, 20), QUIET) == baku(15, 14, 20)
    assert first_run(baku(16, 3, 40), QUIET) == baku(16, 9, 0)
    assert first_run(baku(16, 0, 0), QUIET) == baku(16, 9, 0)


def test_it_follows_baku_time_whatever_the_server_zone_is():
    utc = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)  # 00:00 in Baku
    assert QUIET.contains(utc)
    assert first_run(utc, QUIET) == baku(16, 9, 0)


def test_equal_hours_turn_quiet_time_off():
    off = QuietHours(0, 0, BAKU)
    assert next_run(baku(15, 23, 30), baku(15, 23, 31), HALF_HOUR, off) == baku(16, 0, 0)


def test_quiet_hours_may_wrap_past_midnight():
    night = QuietHours(23, 7, BAKU)
    assert night.contains(baku(15, 23, 30)) and night.contains(baku(16, 6, 59))
    assert not night.contains(baku(16, 7, 0))
    assert night.ends_after(baku(15, 23, 30)) == baku(16, 7, 0)


@pytest.fixture
def clean_env(monkeypatch):
    for key in ("WATCH_QUIET_START", "WATCH_QUIET_END", "WATCH_TIMEZONE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    return monkeypatch


def test_the_default_is_no_checks_from_midnight_until_nine_in_baku(clean_env):
    quiet = WatcherSettings.from_env().quiet
    assert (quiet.start, quiet.end, str(quiet.tz)) == (0, 9, "Asia/Baku")


def test_bad_quiet_settings_are_refused(clean_env):
    from app.config import ConfigError

    clean_env.setenv("WATCH_QUIET_END", "25")
    with pytest.raises(ConfigError):
        WatcherSettings.from_env()
    clean_env.setenv("WATCH_QUIET_END", "9")
    clean_env.setenv("WATCH_TIMEZONE", "Mars/Olympus")
    with pytest.raises(ConfigError):
        WatcherSettings.from_env()

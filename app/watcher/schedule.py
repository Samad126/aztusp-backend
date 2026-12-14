"""When the watcher runs: every interval on a fixed grid, and not during the quiet hours (default 00:00-09:00 Baku).

The next run is counted from the previous planned start, not from the end of the previous run, so a slow run does not
push every later run back. A run that overran skips the starts it missed instead of running back to back.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo


@dataclass(frozen=True)
class QuietHours:
    """Local hours [start, end) with no checks. Equal hours mean no quiet time. start > end wraps past midnight."""

    start: int
    end: int
    tz: tzinfo

    def contains(self, moment: datetime) -> bool:
        hour = moment.astimezone(self.tz).hour
        if self.start == self.end:
            return False
        if self.start < self.end:
            return self.start <= hour < self.end
        return hour >= self.start or hour < self.end

    def ends_after(self, moment: datetime) -> datetime:
        """The first moment at or after `moment` outside the quiet hours."""
        local = moment.astimezone(self.tz)
        if not self.contains(local):
            return local
        wake = local.replace(hour=self.end, minute=0, second=0, microsecond=0)
        if wake <= local:
            wake += timedelta(days=1)
        return wake


def first_run(now: datetime, quiet: QuietHours) -> datetime:
    """Right away, unless it is quiet; then when the quiet hours end."""
    return quiet.ends_after(now)


def next_run(planned: datetime, now: datetime, interval: timedelta, quiet: QuietHours) -> datetime:
    """The start after `planned`: one interval later, skipping starts already past and the quiet hours."""
    following = planned + interval
    while following <= now:
        following += interval
    return quiet.ends_after(following)

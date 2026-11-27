"""Time zone helpers: cached zones and daylight-saving transitions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache, lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
SHORT_SHIFT = timedelta(hours=3)


class UnknownZoneError(ValueError):
    pass


@cache
def get_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise UnknownZoneError(f"unknown time zone '{name}'") from exc


def offset_at(tz: ZoneInfo, instant: datetime) -> timedelta:
    """UTC offset in force at an aware instant."""
    offset = instant.astimezone(tz).utcoffset()
    assert offset is not None
    return offset


@dataclass(frozen=True)
class Transition:
    """A change of UTC offset: ``instant`` is the first real minute under the new offset."""

    instant: datetime
    before: timedelta
    after: timedelta

    @property
    def is_gap(self) -> bool:
        """Clocks jump forward: some wall minutes never occur."""
        return self.after > self.before

    @property
    def length(self) -> timedelta:
        return abs(self.after - self.before)

    @property
    def is_short(self) -> bool:
        return self.length < SHORT_SHIFT

    def wall_interval(self) -> tuple[datetime, datetime]:
        """Naive wall minutes ``[start, end)`` that are skipped (gap) or repeated (overlap)."""
        naive = self.instant.replace(tzinfo=None)
        if self.is_gap:
            return naive + self.before, naive + self.after
        return naive + self.after, naive + self.before


@lru_cache(maxsize=256)
def transitions(key: str, start: datetime, end: datetime) -> tuple[Transition, ...]:
    """Offset changes of zone ``key`` with ``start <= instant < end`` (aware UTC bounds).

    The zone is sampled hourly and each change is then located to the minute by bisection.
    """
    tz = get_zone(key)
    found: list[Transition] = []
    cursor = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0) - HOUR
    previous = offset_at(tz, cursor)
    while cursor < end:
        following = cursor + HOUR
        current = offset_at(tz, following)
        if current != previous:
            low, high = cursor, following
            while high - low > MINUTE:
                middle = low + MINUTE * ((high - low) // MINUTE // 2)
                if offset_at(tz, middle) == previous:
                    low = middle
                else:
                    high = middle
            if start <= high < end:
                found.append(Transition(high, previous, current))
        previous = current
        cursor = following
    return tuple(found)

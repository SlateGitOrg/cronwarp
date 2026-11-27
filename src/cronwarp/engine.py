"""Fast next-fire engine for three scheduling semantics.

``utc``    Fields are matched against UTC. Time zones and daylight saving are ignored.
``wall``   Fields are matched against local wall-clock time at every real minute. A wall minute
           inside a spring-forward gap never occurs, so a job pinned there does not run. A wall
           minute inside a fall-back overlap occurs twice, so the job runs twice.
``vixie``  As ``wall`` for wildcard jobs. A *fixed-time* job (minute and hour fields both not
           starting with ``*``) is treated specially around shifts shorter than three hours:
           if its wall time falls in a forward gap it runs once, at the first real minute
           after the transition; if its wall time falls in a repeated interval it runs only
           on the first occurrence. Several wall minutes of one job landing in the same gap
           collapse to a single run. Shifts of three hours or more behave as in ``wall``.

Implementation: the next matching *wall* minute is found by field-wise carry (month, day,
hour, minute) on naive local time, then each wall minute is mapped to real instants with the
PEP 495 ``fold`` attribute: equal offsets for both folds mean one instant, a larger offset for
``fold=0`` means a repeated wall minute (two instants), a smaller one means a gap (none, or the
transition minute for the vixie rule). The independent brute-force check lives in
:mod:`cronwarp.oracle`.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import islice
from zoneinfo import ZoneInfo

from cronwarp.expr import CronExpr
from cronwarp.tzutil import MINUTE, SHORT_SHIFT

SEMANTICS = ("utc", "wall", "vixie")

_DAYS_IN_MONTH = (0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
# Every instant mapped from wall minute w is at least w - 14h (largest UTC offset); the heap
# only releases instants older than w - 30h, so the margin is generous.
_RELEASE_MARGIN = timedelta(hours=30)


def _days_in_month(year: int, month: int) -> int:
    if month == 2 and (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
        return 29
    return _DAYS_IN_MONTH[month]


def _first_at_or_after(values: tuple[int, ...], target: int) -> int | None:
    for value in values:
        if value >= target:
            return value
    return None


def next_wall_match(expr: CronExpr, start: datetime, limit: datetime) -> datetime | None:
    """Smallest naive minute ``>= start`` matching ``expr``, or None if it is ``>= limit``."""
    year, month, day = start.year, start.month, start.day
    hour, minute = start.hour, start.minute
    while True:
        if datetime(year, month, day, hour, minute) >= limit:
            return None
        if month not in expr.month_set:
            nxt = _first_at_or_after(expr.months, month + 1)
            if nxt is None:
                year, month = year + 1, expr.months[0]
            else:
                month = nxt
            day, hour, minute = 1, 0, 0
            continue
        if day > _days_in_month(year, month) or not expr.day_matches(year, month, day):
            day, hour, minute = day + 1, 0, 0
            if day > _days_in_month(year, month):
                day = 1
                month += 1
                if month > 12:
                    year, month = year + 1, 1
            continue
        next_hour = _first_at_or_after(expr.hours, hour)
        if next_hour is None:
            day, hour, minute = day + 1, 0, 0
            if day > _days_in_month(year, month):
                day = 1
                month += 1
                if month > 12:
                    year, month = year + 1, 1
            continue
        if next_hour != hour:
            hour, minute = next_hour, 0
        next_minute = _first_at_or_after(expr.minutes, minute)
        if next_minute is None:
            hour, minute = hour + 1, 0
            if hour > 23:
                day, hour = day + 1, 0
                if day > _days_in_month(year, month):
                    day = 1
                    month += 1
                    if month > 12:
                        year, month = year + 1, 1
            continue
        found = datetime(year, month, day, hour, next_minute)
        return found if found < limit else None


def _transition_minute(tz: ZoneInfo, wall: datetime, before: timedelta, after: timedelta):
    """Real minute (naive UTC) at which the offset switched from ``before`` to ``after``.

    ``wall`` is a wall minute inside the gap: read with the old offset it lies after the
    transition, read with the new offset it lies before it, so the transition is in between.
    """
    low = wall - after
    high = wall - before
    while (steps := (high - low) // MINUTE) > 1:
        middle = low + MINUTE * (steps // 2)
        if middle.replace(tzinfo=UTC).astimezone(tz).utcoffset() == after:
            high = middle
        else:
            low = middle
    return high


def _wall_instants(tz: ZoneInfo, wall: datetime, vixie_fixed: bool) -> list[datetime]:
    """Real instants (naive UTC) at which wall minute ``wall`` is shown on the clock."""
    off_first = wall.replace(tzinfo=tz).utcoffset()
    off_second = wall.replace(tzinfo=tz, fold=1).utcoffset()
    assert off_first is not None and off_second is not None
    if off_first == off_second:
        return [wall - off_first]
    if off_first > off_second:  # repeated wall minute
        first, second = wall - off_first, wall - off_second
        if vixie_fixed and off_first - off_second < SHORT_SHIFT:
            return [first]
        return [first, second]
    if vixie_fixed and off_second - off_first < SHORT_SHIFT:  # skipped wall minute
        return [_transition_minute(tz, wall, off_first, off_second)]
    return []


def _aware(naive_utc: datetime) -> datetime:
    return naive_utc.replace(tzinfo=UTC)


def fires(
    expr: CronExpr, tz: ZoneInfo, start: datetime, end: datetime, semantics: str
) -> Iterator[datetime]:
    """Yield real firing instants (aware UTC, ascending, unique) with ``start <= t < end``."""
    if semantics not in SEMANTICS:
        raise ValueError(f"unknown semantics '{semantics}'")
    lo = start.astimezone(UTC).replace(tzinfo=None)
    hi = end.astimezone(UTC).replace(tzinfo=None)
    if semantics == "utc":
        cursor = lo
        while (match := next_wall_match(expr, cursor, hi)) is not None:
            yield _aware(match)
            cursor = match + MINUTE
        return

    vixie_fixed = semantics == "vixie" and expr.fixed_time
    wall_lo = lo.replace(tzinfo=UTC).astimezone(tz).replace(tzinfo=None) - timedelta(days=1)
    wall_hi = hi.replace(tzinfo=UTC).astimezone(tz).replace(tzinfo=None) + timedelta(days=1)
    pending: list[datetime] = []
    last: datetime | None = None
    cursor = wall_lo
    while True:
        wall = next_wall_match(expr, cursor, wall_hi)
        horizon = (wall if wall is not None else wall_hi + _RELEASE_MARGIN) - _RELEASE_MARGIN
        while pending and pending[0] < horizon:
            instant = heapq.heappop(pending)
            if instant != last and lo <= instant < hi:
                last = instant
                yield _aware(instant)
        if wall is None:
            break
        for instant in _wall_instants(tz, wall, vixie_fixed):
            heapq.heappush(pending, instant)
        cursor = wall + MINUTE
    while pending:
        instant = heapq.heappop(pending)
        if instant != last and lo <= instant < hi:
            last = instant
            yield _aware(instant)


def fire_list(
    expr: CronExpr, tz: ZoneInfo, start: datetime, end: datetime, semantics: str
) -> list[datetime]:
    return list(fires(expr, tz, start, end, semantics))


def next_fires(
    expr: CronExpr,
    tz: ZoneInfo,
    after: datetime,
    count: int,
    semantics: str,
    horizon: timedelta = timedelta(days=366 * 8),
) -> list[datetime]:
    """The next ``count`` firings at or after ``after`` (fewer if none within ``horizon``)."""
    return list(islice(fires(expr, tz, after, after + horizon, semantics), count))

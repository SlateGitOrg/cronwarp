"""Brute-force reference: walk every real UTC minute and apply the semantics directly.

Nothing here shares logic with :mod:`cronwarp.engine`. The oracle converts each real minute to
local wall time with ``astimezone`` and compares the offset with the previous minute to find
forward gaps (wall minutes that were skipped) and repeated intervals (wall minutes shown a
second time). The semantics are the ones written in the engine docstring.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from cronwarp.expr import CronExpr
from cronwarp.tzutil import MINUTE, SHORT_SHIFT

Parts = tuple[int, int, int, int, int]  # minute, hour, day, month, cron weekday


def _parts(moment: datetime) -> Parts:
    return (
        moment.minute,
        moment.hour,
        moment.day,
        moment.month,
        (moment.weekday() + 1) % 7,
    )


@dataclass
class MinuteGrid:
    """Every real minute of a window with its wall-clock view and shift annotations."""

    instants: list[datetime]  # aware UTC
    utc_parts: list[Parts]
    wall_parts: list[Parts]
    second_pass: list[bool]  # inside the repeated interval of a short fall-back
    gap_parts: dict[int, list[Parts]]  # index of the first real minute after a short gap
    first: int  # first index inside the requested window (earlier ones are padding)


def build_grid(
    tz: ZoneInfo, start: datetime, end: datetime, padding: timedelta = timedelta(hours=4)
) -> MinuteGrid:
    """Annotate every UTC minute in ``[start - padding, end)``; the padding gives the state
    (second pass of an overlap) a chance to be set before the window opens."""
    begin = start.astimezone(UTC) - padding
    stop = end.astimezone(UTC)
    previous = (begin - MINUTE).astimezone(tz).utcoffset()
    grid = MinuteGrid([], [], [], [], {}, 0)
    second_left = 0
    moment = begin
    while moment < stop:
        local = moment.astimezone(tz)
        offset = local.utcoffset()
        wall = local.replace(tzinfo=None)
        if offset != previous:
            assert offset is not None and previous is not None
            shift = abs(offset - previous)
            if offset < previous:  # clocks fall back: wall minutes repeat
                second_left = shift // MINUTE if shift < SHORT_SHIFT else 0
            elif shift < SHORT_SHIFT:  # clocks jump: wall minutes [wall - shift, wall) vanish
                skipped = [wall - shift + MINUTE * k for k in range(shift // MINUTE)]
                grid.gap_parts[len(grid.instants)] = [_parts(w) for w in skipped]
            previous = offset
        if moment < start.astimezone(UTC):
            grid.first = len(grid.instants) + 1
        grid.instants.append(moment)
        grid.utc_parts.append(_parts(moment))
        grid.wall_parts.append(_parts(wall))
        grid.second_pass.append(second_left > 0)
        second_left = max(second_left - 1, 0)
        moment += MINUTE
    return grid


def oracle_fires_on_grid(expr: CronExpr, grid: MinuteGrid, semantics: str) -> list[datetime]:
    """Firing instants (aware UTC, ascending) of ``expr`` on a prepared grid."""
    if semantics not in ("utc", "wall", "vixie"):
        raise ValueError(f"unknown semantics '{semantics}'")
    result: list[datetime] = []
    matches = expr.matches_parts
    fixed = semantics == "vixie" and expr.fixed_time
    for index in range(grid.first, len(grid.instants)):
        if semantics == "utc":
            hit = matches(*grid.utc_parts[index])
        elif not fixed:
            hit = matches(*grid.wall_parts[index])
        else:
            hit = not grid.second_pass[index] and matches(*grid.wall_parts[index])
            if not hit:
                skipped = grid.gap_parts.get(index)
                hit = bool(skipped) and any(matches(*parts) for parts in skipped)
        if hit:
            result.append(grid.instants[index])
    return result


def oracle_fires(
    expr: CronExpr, tz: ZoneInfo, start: datetime, end: datetime, semantics: str
) -> list[datetime]:
    """Convenience wrapper: build a grid for one expression and enumerate its firings."""
    return oracle_fires_on_grid(expr, build_grid(tz, start, end), semantics)

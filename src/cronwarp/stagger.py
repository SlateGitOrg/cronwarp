"""Spread jobs that start together by moving their minute field.

Only jobs marked ``staggerable`` whose minute field is a single number are moved, and only
within the same hour (``minute + offset`` must stay in 0..59) so the hour, day and month
fields keep their meaning. Placement is greedy, longest p95 first (ties by job id): every
other job is placed first at its original time, then each moved job takes the offset in
``[-window, +window]`` that minimises the peak number of jobs running at once during its own
runs, ties broken by smallest ``|offset|`` and then by the lower offset.

Only the jobs listed in the inventory take part (``scope``): jobs marked ``staggerable:
false`` stay where they are and still count as load. A run occupies
``[start, start + p95)`` seconds, with the p95 taken from the run log (jobs without samples
use ``default_seconds``).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from cronwarp.engine import fire_list
from cronwarp.expr import CronExpr
from cronwarp.parse import Entry
from cronwarp.runlog import p95
from cronwarp.tzutil import get_zone

Interval = tuple[float, float]


@dataclass(frozen=True)
class Proposal:
    job_id: str
    host: str
    file: str
    line: int
    old_minute: int
    new_minute: int
    old_schedule: str
    new_schedule: str

    @property
    def offset(self) -> int:
        return self.new_minute - self.old_minute

    def to_dict(self) -> dict:
        return {
            "job": self.job_id,
            "old_schedule": self.old_schedule,
            "new_schedule": self.new_schedule,
            "offset_minutes": self.offset,
        }


@dataclass(frozen=True)
class Peaks:
    busiest_start_minute: int  # most job starts inside one real minute
    peak_concurrency: int  # most runs in progress at once

    def to_dict(self) -> dict:
        return {
            "busiest_start_minute": self.busiest_start_minute,
            "peak_concurrency": self.peak_concurrency,
        }


@dataclass(frozen=True)
class StaggerReport:
    window: int
    proposals: tuple[Proposal, ...]
    unmovable: tuple[tuple[str, str], ...]
    before: Peaks
    after: Peaks

    def to_dict(self) -> dict:
        return {
            "window_minutes": self.window,
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "proposals": [p.to_dict() for p in self.proposals],
            "unmovable": [{"job": job, "reason": reason} for job, reason in self.unmovable],
        }


def measure(intervals: list[Interval]) -> Peaks:
    """Busiest start minute and peak concurrency of half-open ``[start, end)`` intervals."""
    if not intervals:
        return Peaks(0, 0)
    per_minute = Counter(int(start // 60) for start, _ in intervals)
    events = sorted([(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals])
    running = peak = 0
    for _, delta in events:  # -1 sorts before +1 at equal times: half-open intervals
        running += delta
        peak = max(peak, running)
    return Peaks(max(per_minute.values()), peak)


class _Placed:
    """Placed intervals indexed for 'how many run at time t' queries."""

    def __init__(self) -> None:
        self.starts: list[float] = []
        self.ends: list[float] = []

    def add(self, intervals: list[Interval]) -> None:
        for start, end in intervals:
            insort(self.starts, start)
            insort(self.ends, end)

    def running_at(self, moment: float) -> int:
        return bisect_right(self.starts, moment) - bisect_right(self.ends, moment)

    def local_peak(self, candidate: list[Interval]) -> int:
        """Most runs at once (counting the candidate) during the candidate's own runs."""
        peak = 1
        for start, end in candidate:
            first = bisect_right(self.starts, start)
            last = bisect_left(self.starts, end)
            for moment in [start, *self.starts[first:last]]:
                peak = max(peak, self.running_at(moment) + 1)
        return peak


def _intervals(instants: list[datetime], seconds: float) -> list[Interval]:
    return [(t.timestamp(), t.timestamp() + seconds) for t in instants]


def plan_stagger(
    jobs: list[Entry],
    staggerable: set[str],
    durations: dict[str, list[float]],
    *,
    window: int,
    start: datetime,
    end: datetime,
    semantics: str,
    tz_default: str,
    default_seconds: float = 60.0,
    scope: set[str] | None = None,
) -> StaggerReport:
    """Propose minute fields that lower the peak of simultaneous runs.

    ``scope`` limits the analysis to those job ids (the inventory's jobs); ``None`` counts
    every scheduled job, so unrelated long-running jobs add to the load as well.
    """
    scheduled = [
        job for job in jobs if job.expr is not None and (scope is None or job.job_id in scope)
    ]
    seconds = {
        job.job_id: p95(durations[job.job_id]) if durations.get(job.job_id) else default_seconds
        for job in scheduled
    }

    def zone(job: Entry):
        return get_zone("UTC" if semantics == "utc" else (job.tz or tz_default))

    def runs(job: Entry, expr: CronExpr) -> list[Interval]:
        instants = fire_list(expr, zone(job), start, end, semantics)
        return _intervals(instants, seconds[job.job_id])

    original = {job.job_id: runs(job, job.expr) for job in scheduled}  # type: ignore[arg-type]
    before = measure([iv for ivs in original.values() for iv in ivs])

    movable: list[Entry] = []
    unmovable: list[tuple[str, str]] = []
    for job in scheduled:
        if job.job_id not in staggerable:
            continue
        if not job.fields[0].isdigit():
            unmovable.append((job.job_id, "minute field is not a single number"))
        else:
            movable.append(job)

    moving = {job.job_id for job in movable}
    placed = _Placed()
    for job in scheduled:
        if job.job_id not in moving:
            placed.add(original[job.job_id])

    after_intervals = [
        iv for job in scheduled if job.job_id not in moving for iv in original[job.job_id]
    ]
    proposals: list[Proposal] = []
    for job in sorted(movable, key=lambda j: (-seconds[j.job_id], j.job_id)):
        assert job.expr is not None
        current = int(job.fields[0])
        best: tuple[int, int, int] | None = None
        best_runs: list[Interval] = []
        for offset in range(-window, window + 1):
            minute = current + offset
            if not 0 <= minute <= 59:
                continue
            candidate = (
                original[job.job_id] if offset == 0 else runs(job, job.expr.with_minute(minute))
            )
            key = (placed.local_peak(candidate), abs(offset), offset)
            if best is None or key < best:
                best, best_runs = key, candidate
        assert best is not None
        placed.add(best_runs)
        after_intervals.extend(best_runs)
        offset = best[2]
        if offset != 0:
            new_fields = (str(current + offset), *job.fields[1:])
            proposals.append(
                Proposal(
                    job_id=job.job_id,
                    host=job.host,
                    file=job.file,
                    line=job.line,
                    old_minute=current,
                    new_minute=current + offset,
                    old_schedule=" ".join(job.fields),
                    new_schedule=" ".join(new_fields),
                )
            )
    proposals.sort(key=lambda p: (p.host, p.file, p.line))
    return StaggerReport(
        window=window,
        proposals=tuple(proposals),
        unmovable=tuple(sorted(unmovable)),
        before=before,
        after=measure(after_intervals),
    )

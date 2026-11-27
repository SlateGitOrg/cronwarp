"""Cross-check the fast engine against the brute-force oracle on a fleet."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from cronwarp.engine import SEMANTICS, fire_list
from cronwarp.findings import AuditSettings, job_zone_name
from cronwarp.oracle import build_grid, oracle_fires_on_grid
from cronwarp.parse import Entry
from cronwarp.tzutil import get_zone, transitions


@dataclass
class VerifyResult:
    job_id: str
    semantics: str
    windows: int = 0
    firings: int = 0
    mismatches: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.mismatches


def windows_for(
    zone_name: str, start: datetime, end: datetime, margin: timedelta
) -> list[tuple[datetime, datetime]]:
    """Windows ``[T - margin, T + margin)`` around each transition, merged; one fallback
    window at the start of the range for zones without a transition."""
    spans: list[tuple[datetime, datetime]] = []
    for change in transitions(zone_name, start, end):
        low, high = max(change.instant - margin, start), min(change.instant + margin, end)
        if spans and low <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], high))
        else:
            spans.append((low, high))
    if not spans:
        spans.append((start, min(start + 2 * margin, end)))
    return spans


def verify_fleet(
    jobs: list[Entry],
    start: datetime,
    end: datetime,
    *,
    tz_default: str,
    semantics: tuple[str, ...] = SEMANTICS,
    margin: timedelta = timedelta(days=1),
) -> list[VerifyResult]:
    results: list[VerifyResult] = []
    grids: dict[tuple[str, datetime, datetime], object] = {}
    for job in sorted((j for j in jobs if j.expr is not None), key=lambda j: j.job_id):
        for sem in semantics:
            result = VerifyResult(job.job_id, sem)
            settings = AuditSettings(start, end, sem, tz_default)
            real_zone = job.tz or tz_default
            grid_zone = job_zone_name(job, settings)
            for low, high in windows_for(real_zone, start, end, margin):
                key = (grid_zone, low, high)
                if key not in grids:
                    grids[key] = build_grid(get_zone(grid_zone), low, high)
                expected = oracle_fires_on_grid(job.expr, grids[key], sem)  # type: ignore[arg-type]
                actual = fire_list(job.expr, get_zone(grid_zone), low, high, sem)
                result.windows += 1
                result.firings += len(actual)
                if actual != expected:
                    diff = sorted(set(actual) ^ set(expected))
                    result.mismatches.extend(t.strftime("%Y-%m-%dT%H:%MZ") for t in diff[:3])
            results.append(result)
    return results

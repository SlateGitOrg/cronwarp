"""Detectors: turn a fleet and a window of firings into findings.

Kinds and severities:

``DST_SKIPPED``  high    a wall time the job asks for falls in a spring-forward gap and no run
                         replaces it (``wall`` semantics, wildcard jobs, shifts of 3 h or more)
                         (also: several wall minutes of one job in a short gap collapse into the
                         run at the first real minute after it, so runs are lost)
``DST_SHIFTED``  medium  ``vixie`` rule: a fixed-time job with one wall minute in a short gap runs
                         at the first real minute after the transition instead of at its time
``DST_DOUBLED``  high    a wall time falls in a fall-back overlap and runs twice
``DOM_DOW_OR``   high    day-of-month and day-of-week both restricted: cron ORs them
``NEVER_FIRES``  high    no calendar date matches within a leap-year cycle
``OVERLAP``      high    p95 runtime from the run log >= the smallest real gap between fires
``HERD``         medium  one real minute where at least ``herd_threshold`` jobs start

DST events are reported only for jobs that ask for at most ``dst_max_runs`` runs on the
affected local day: a job that runs every few minutes recovers its cadence on its own, so one
lost or repeated run is noise there.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from cronwarp.engine import fire_list
from cronwarp.parse import Entry
from cronwarp.runlog import p95
from cronwarp.tzutil import MINUTE, get_zone, transitions

KINDS = (
    "DST_SKIPPED",
    "DST_SHIFTED",
    "DST_DOUBLED",
    "DOM_DOW_OR",
    "NEVER_FIRES",
    "OVERLAP",
    "HERD",
)
SEVERITY = {
    "DST_SKIPPED": "high",
    "DST_SHIFTED": "medium",
    "DST_DOUBLED": "high",
    "DOM_DOW_OR": "high",
    "NEVER_FIRES": "high",
    "OVERLAP": "high",
    "HERD": "medium",
}
DESCRIPTION = {
    "DST_SKIPPED": "wall time falls in a spring-forward gap and the run is lost",
    "DST_SHIFTED": "fixed-time job in a short gap runs at the first minute after the shift",
    "DST_DOUBLED": "wall time falls in a fall-back overlap and the job runs twice",
    "DOM_DOW_OR": "day-of-month and day-of-week are ORed, not ANDed",
    "NEVER_FIRES": "no calendar date matches within a leap-year cycle",
    "OVERLAP": "p95 runtime reaches the smallest gap between consecutive runs",
    "HERD": "many jobs start in the same minute",
}


@dataclass(frozen=True)
class Finding:
    kind: str
    severity: str
    host: str
    file: str
    line: int
    schedule: str
    tz: str
    semantics: str
    message: str
    examples: tuple[str, ...] = ()
    members: tuple[str, ...] = field(default=())

    @property
    def location(self) -> str:
        return f"{self.host}:{self.file}:{self.line}"

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "host": self.host,
            "file": self.file,
            "line": self.line,
            "schedule": self.schedule,
            "tz": self.tz,
            "semantics": self.semantics,
            "message": self.message,
            "examples": list(self.examples),
            "members": list(self.members),
        }


@dataclass(frozen=True)
class AuditSettings:
    start: datetime
    end: datetime
    semantics: str = "vixie"
    tz_default: str = "America/New_York"
    herd_threshold: int = 10
    dst_max_runs: int = 6
    min_samples: int = 5


def stamp(instant: datetime) -> str:
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")


def job_zone_name(job: Entry, settings: AuditSettings) -> str:
    """Zone name used to read the job's fields (``UTC`` under ``utc`` semantics)."""
    if settings.semantics == "utc":
        return "UTC"
    return job.tz or settings.tz_default


def _finding(job: Entry, kind: str, settings: AuditSettings, message: str, examples=(), **extra):
    return Finding(
        kind=kind,
        severity=SEVERITY[kind],
        host=job.host,
        file=job.file,
        line=job.line,
        schedule=job.schedule_text,
        tz=job_zone_name(job, settings),
        semantics=settings.semantics,
        message=message,
        examples=tuple(examples),
        **extra,
    )


def compute_fires(jobs: list[Entry], settings: AuditSettings) -> dict[str, list[datetime]]:
    """Firing instants of every scheduled job over the audit window."""
    table: dict[str, list[datetime]] = {}
    for job in jobs:
        if job.expr is None:
            continue
        tz = get_zone(job_zone_name(job, settings))
        table[job.job_id] = fire_list(
            job.expr, tz, settings.start, settings.end, settings.semantics
        )
    return table


def detect_never(job: Entry, settings: AuditSettings) -> list[Finding]:
    assert job.expr is not None
    if job.expr.can_ever_fire():
        return []
    message = "no month and day-of-month combination exists, so the job never runs"
    return [_finding(job, "NEVER_FIRES", settings, message)]


def detect_dom_dow(job: Entry, fires: list[datetime], settings: AuditSettings) -> list[Finding]:
    expr = job.expr
    assert expr is not None
    if expr.dom_star or expr.dow_star:
        return []
    tz = get_zone(job_zone_name(job, settings))
    or_days: set = set()
    and_days: set = set()
    odd: list[datetime] = []
    for instant in fires:
        wall = instant.astimezone(tz)
        or_days.add(wall.date())
        if wall.day in expr.dom_set and (wall.weekday() + 1) % 7 in expr.dow_set:
            and_days.add(wall.date())
        elif wall.day not in expr.dom_set:
            odd.append(instant)
    message = (
        f"fires on {len(or_days)} days in the window; AND semantics would fire on {len(and_days)}"
    )
    examples = [stamp(x) for x in (odd or fires)[:3]]
    return [_finding(job, "DOM_DOW_OR", settings, message, examples)]


def detect_dst(
    job: Entry, settings: AuditSettings, fire_fn: Callable[..., list[datetime]] = fire_list
) -> list[Finding]:
    """Classify what the firing list does at each transition of the job's zone.

    A static wall-interval check only picks the transitions where the job asks for a wall
    minute that is skipped or repeated. What happens to those runs is read from the firing
    list of ``fire_fn`` (the engine, or the oracle in the cross-check tests) in a window
    around the transition, never assumed from the rule.
    """
    expr = job.expr
    assert expr is not None
    if settings.semantics == "utc":
        return []
    if expr.runs_per_matching_day > settings.dst_max_runs:
        return []
    zone_name = job_zone_name(job, settings)
    tz = get_zone(zone_name)
    collected: dict[str, list[str]] = defaultdict(list)
    for change in transitions(zone_name, settings.start, settings.end):
        low, high = change.wall_interval()
        wanted = []
        wall = low
        while wall < high:
            if expr.matches(wall):
                wanted.append(wall)
            wall += MINUTE
        if not wanted:
            continue
        window = (change.instant - timedelta(days=2), change.instant + timedelta(days=2))
        fired = set(fire_fn(expr, tz, window[0], window[1], settings.semantics))
        if change.is_gap:
            landing = change.instant  # the first real minute after the gap
            # Under wall nothing moves into the gap: the runs for its wall minutes are lost, and a
            # firing at the landing minute is the job's own (the expression matches it).
            if landing not in fired or settings.semantics == "wall":
                collected["DST_SKIPPED"].append(
                    f"{stamp(change.instant)} ({wanted[0]:%H:%M} {zone_name} does not exist)"
                )
                continue
            first_real = (landing.astimezone(tz)).replace(tzinfo=None)
            if len(wanted) == 1 and not expr.matches(first_real):
                collected["DST_SHIFTED"].append(
                    f"{stamp(change.instant)} ({wanted[0]:%H:%M} {zone_name} does not exist)"
                )
            else:
                times = ", ".join(f"{w:%H:%M}" for w in wanted)
                collected["DST_COLLAPSED"].append(
                    f"{stamp(change.instant)} ({times} {zone_name} do not exist; "
                    f"they share the one run at {first_real:%H:%M})"
                )
        else:
            for wall in wanted:
                first = wall.replace(tzinfo=tz).astimezone(UTC)
                second = wall.replace(tzinfo=tz, fold=1).astimezone(UTC)
                if first in fired and second in fired:
                    collected["DST_DOUBLED"].append(
                        f"{stamp(first)} and {stamp(second)} ({wall:%H:%M} {zone_name} twice)"
                    )
                    break
    findings = []
    # Collapsed runs are lost runs, so they share the DST_SKIPPED kind (one finding per job).
    skipped = collected.get("DST_SKIPPED", [])
    collapsed = collected.get("DST_COLLAPSED", [])
    if skipped or collapsed:
        message = (
            "the run for a wall time in the gap is lost"
            if skipped
            else "runs are lost: wall times in the gap collapse into one run at the first "
            "real minute after it"
        )
        findings.append(_finding(job, "DST_SKIPPED", settings, message, (skipped + collapsed)[:3]))
    if "DST_SHIFTED" in collected:
        findings.append(
            _finding(
                job,
                "DST_SHIFTED",
                settings,
                "the run moves to the first real minute after the gap",
                collected["DST_SHIFTED"][:3],
            )
        )
    if "DST_DOUBLED" in collected:
        findings.append(
            _finding(
                job,
                "DST_DOUBLED",
                settings,
                "the job runs twice, once per pass through the repeated hour",
                collected["DST_DOUBLED"][:3],
            )
        )
    return findings


def detect_overlap(
    job: Entry, fires: list[datetime], durations: list[float] | None, settings: AuditSettings
) -> list[Finding]:
    if not durations or len(durations) < settings.min_samples or len(fires) < 2:
        return []
    gaps = [(b - a).total_seconds() for a, b in zip(fires, fires[1:], strict=False)]
    smallest = min(gaps)
    p95_seconds = p95(durations)
    if p95_seconds < smallest:
        return []
    at = gaps.index(smallest)
    message = (
        f"p95 runtime {p95_seconds / 60:.1f} min >= smallest gap between runs "
        f"{smallest / 60:.1f} min ({len(durations)} samples); runs pile up without a lock"
    )
    examples = [stamp(fires[at]), stamp(fires[at + 1])]
    return [_finding(job, "OVERLAP", settings, message, examples)]


def detect_herds(
    jobs: list[Entry], fire_table: dict[str, list[datetime]], settings: AuditSettings
) -> list[Finding]:
    starts: dict[datetime, list[str]] = defaultdict(list)
    for job_id, instants in fire_table.items():
        for instant in instants:
            starts[instant].append(job_id)
    groups: dict[tuple[str, ...], list[datetime]] = defaultdict(list)
    for instant in sorted(starts):
        ids = starts[instant]
        if len(ids) >= settings.herd_threshold:
            groups[tuple(sorted(ids))].append(instant)
    by_id = {job.job_id: job for job in jobs}
    findings = []
    for members, instants in groups.items():
        lead = by_id[members[0]]
        message = (
            f"{len(members)} jobs start in the same minute on {len(instants)} occasions "
            f"(threshold {settings.herd_threshold})"
        )
        findings.append(
            _finding(
                lead,
                "HERD",
                settings,
                message,
                [stamp(x) for x in instants[:3]],
                members=members,
            )
        )
    return findings


def audit(
    jobs: list[Entry],
    settings: AuditSettings,
    runlog: dict[str, list[float]] | None = None,
) -> list[Finding]:
    """Run every detector and return findings in a stable order."""
    scheduled = [job for job in jobs if job.expr is not None]
    fire_table = compute_fires(scheduled, settings)
    found: list[Finding] = []
    for job in scheduled:
        found.extend(detect_never(job, settings))
        fires = fire_table[job.job_id]
        found.extend(detect_dom_dow(job, fires, settings))
        found.extend(detect_dst(job, settings))
        found.extend(detect_overlap(job, fires, (runlog or {}).get(job.job_id), settings))
    found.extend(detect_herds(scheduled, fire_table, settings))
    order = {kind: i for i, kind in enumerate(KINDS)}
    found.sort(key=lambda f: (order[f.kind], f.host, f.file, f.line, f.members))
    return found

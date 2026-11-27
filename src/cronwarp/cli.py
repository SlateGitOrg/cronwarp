"""Command line interface."""

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from cronwarp import __version__
from cronwarp.engine import next_fires
from cronwarp.expr import CronExpr, ExprError
from cronwarp.findings import AuditSettings, audit
from cronwarp.fleet import Fleet, InventoryError, load_fleet, load_inventory
from cronwarp.report import (
    render_audit,
    stagger_json,
    stagger_text,
    verify_text,
)
from cronwarp.runlog import RunlogError, load_runlog
from cronwarp.stagger import plan_stagger
from cronwarp.synth import generate, write_fleet
from cronwarp.tzutil import UnknownZoneError, get_zone
from cronwarp.verify import verify_fleet

app = typer.Typer(
    help="Audit crontab fleets for daylight-saving and scheduling hazards.",
    no_args_is_help=True,
    add_completion=False,
)


class Semantics(StrEnum):
    utc = "utc"
    wall = "wall"
    vixie = "vixie"


class Format(StrEnum):
    table = "table"
    json = "json"
    md = "md"


class FailOn(StrEnum):
    none = "none"
    medium = "medium"
    high = "high"


FROM = Annotated[str | None, typer.Option("--from", help="Window start (UTC date or ISO time).")]
TO = Annotated[str | None, typer.Option("--to", help="Window end, exclusive.")]
SEM = Annotated[Semantics, typer.Option("--semantics", help="utc, wall or vixie.")]
TZ_DEFAULT = Annotated[
    str, typer.Option("--tz-default", help="Zone for jobs outside a CRON_TZ block.")
]


def utc_now() -> datetime:
    """The only wall-clock read; used when --from is omitted."""
    return datetime.now(UTC)


def parse_instant(text: str) -> datetime:
    """Parse ``YYYY-MM-DD`` or an ISO time; naive values are UTC."""
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise typer.BadParameter(f"cannot read '{text}' as a date or ISO time") from exc
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _fail(message: str, code: int = 2) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(code)


def _window(from_: str | None, to: str | None, default_days: int) -> tuple[datetime, datetime]:
    if from_ is not None:
        start = parse_instant(from_)
    else:
        start = utc_now().replace(hour=0, minute=0, second=0, microsecond=0)
    end = parse_instant(to) if to is not None else start + timedelta(days=default_days)
    if end <= start:
        raise _fail("--to must be after --from")
    return start, end


def _check_zone(name: str) -> None:
    try:
        get_zone(name)
    except UnknownZoneError as exc:
        raise _fail(str(exc)) from exc


def _load(directory: Path, runlog: Path | None) -> tuple[Fleet, dict[str, list[float]]]:
    try:
        fleet = load_fleet(directory)
    except FileNotFoundError as exc:
        raise _fail(str(exc)) from exc
    path = runlog if runlog is not None else directory / "runlog.csv"
    durations: dict[str, list[float]] = {}
    if path.is_file():
        try:
            durations = load_runlog(path)
        except RunlogError as exc:
            raise _fail(str(exc)) from exc
    elif runlog is not None:
        raise _fail(f"{runlog} does not exist")
    return fleet, durations


def _meta(fleet: Fleet, start: datetime, end: datetime, sem: str, tz_default: str) -> dict:
    return {
        "from": start.strftime("%Y-%m-%d"),
        "to": end.strftime("%Y-%m-%d"),
        "semantics": sem,
        "tz_default": tz_default,
        "jobs": len(fleet.jobs),
        "scheduled": len(fleet.scheduled),
        "reboot": len(fleet.jobs) - len(fleet.scheduled),
        "hosts": fleet.hosts,
        "errors": [str(e) for e in fleet.errors],
    }


def _run_audit(
    fleet: Fleet,
    durations: dict[str, list[float]],
    start: datetime,
    end: datetime,
    sem: str,
    tz_default: str,
    herd_threshold: int,
    dst_max_runs: int,
):
    settings = AuditSettings(start, end, sem, tz_default, herd_threshold, dst_max_runs)
    return audit(fleet.jobs, settings, durations)


@app.command("audit")
def audit_command(
    directory: Annotated[Path, typer.Argument(help="Fleet directory (one folder per host).")],
    from_: FROM = None,
    to: TO = None,
    semantics: SEM = Semantics.vixie,
    tz_default: TZ_DEFAULT = "America/New_York",
    runlog: Annotated[Path | None, typer.Option(help="Run-log CSV (job,duration_seconds).")] = None,
    fmt: Annotated[Format, typer.Option("--format", help="table, json or md.")] = Format.table,
    herd_threshold: Annotated[int, typer.Option(help="Jobs per minute that make a herd.")] = 10,
    dst_max_runs: Annotated[
        int, typer.Option(help="Ignore DST events for jobs with more runs/day.")
    ] = 6,
    fail_on: Annotated[
        FailOn, typer.Option(help="Exit 1 if a finding of this severity exists.")
    ] = FailOn.none,
) -> None:
    """Replay a window of firings and report DST, day-rule, overlap and herd hazards."""
    _check_zone(tz_default)
    start, end = _window(from_, to, 365)
    fleet, durations = _load(directory, runlog)
    findings = _run_audit(
        fleet, durations, start, end, semantics.value, tz_default, herd_threshold, dst_max_runs
    )
    meta = _meta(fleet, start, end, semantics.value, tz_default)
    typer.echo(render_audit(findings, meta, fmt.value))
    if fleet.errors:
        raise typer.Exit(2)
    rank = {"none": 99, "medium": 1, "high": 2}[fail_on.value]
    severity = {"medium": 1, "high": 2}
    if any(severity[f.severity] >= rank for f in findings):
        raise typer.Exit(1)


@app.command("next")
def next_command(
    expression: Annotated[str, typer.Argument(help='Schedule, e.g. "30 2 * * *" or "@daily".')],
    tz: Annotated[str, typer.Option(help="Zone the fields are written in.")] = "UTC",
    from_: FROM = None,
    n: Annotated[int, typer.Option("--n", min=1, help="How many firings to list.")] = 5,
    semantics: SEM = Semantics.vixie,
) -> None:
    """List the next firings of one expression."""
    _check_zone(tz)
    try:
        expr = CronExpr.parse(expression)
    except ExprError as exc:
        raise _fail(str(exc)) from exc
    start = parse_instant(from_) if from_ else utc_now().replace(second=0, microsecond=0)
    zone = get_zone("UTC" if semantics is Semantics.utc else tz)
    for instant in next_fires(expr, zone, start, n, semantics.value):
        local = instant.astimezone(zone)
        typer.echo(f"{instant:%Y-%m-%dT%H:%M:%SZ}  {local:%Y-%m-%d %H:%M %Z}")


def _stagger(
    directory: Path,
    window: int,
    inventory: Path | None,
    runlog: Path | None,
    start: datetime,
    end: datetime,
    sem: str,
    tz_default: str,
    with_background: bool = False,
):
    fleet, durations = _load(directory, runlog)
    path = inventory if inventory is not None else directory / "inventory.yaml"
    if not path.is_file():
        raise _fail(f"inventory {path} does not exist")
    try:
        flags = load_inventory(path)
    except InventoryError as exc:
        raise _fail(str(exc)) from exc
    chosen = {job_id for job_id, flag in flags.items() if flag}
    report = plan_stagger(
        fleet.jobs,
        chosen,
        durations,
        window=window,
        start=start,
        end=end,
        semantics=sem,
        tz_default=tz_default,
        scope=None if with_background else set(flags),
    )
    return fleet, report


@app.command("stagger")
def stagger_command(
    directory: Annotated[Path, typer.Argument(help="Fleet directory.")],
    window: Annotated[int, typer.Option(min=1, max=59, help="Largest move in minutes.")] = 20,
    inventory: Annotated[Path | None, typer.Option(help="Inventory YAML.")] = None,
    runlog: Annotated[Path | None, typer.Option(help="Run-log CSV.")] = None,
    from_: FROM = None,
    to: TO = None,
    semantics: SEM = Semantics.vixie,
    tz_default: TZ_DEFAULT = "America/New_York",
    fmt: Annotated[Format, typer.Option("--format", help="table or json.")] = Format.table,
    with_background: Annotated[
        bool, typer.Option(help="Also count jobs missing from the inventory as load.")
    ] = False,
) -> None:
    """Propose new minute fields for jobs marked staggerable in the inventory."""
    _check_zone(tz_default)
    start, end = _window(from_, to, 7)
    fleet, report = _stagger(
        directory,
        window,
        inventory,
        runlog,
        start,
        end,
        semantics.value,
        tz_default,
        with_background,
    )
    meta = _meta(fleet, start, end, semantics.value, tz_default)
    typer.echo(stagger_json(report, meta) if fmt is Format.json else stagger_text(report, meta))


@app.command("verify")
def verify_command(
    directory: Annotated[Path, typer.Argument(help="Fleet directory.")],
    from_: FROM = None,
    to: TO = None,
    semantics: Annotated[
        Semantics | None, typer.Option("--semantics", help="Default: all three.")
    ] = None,
    tz_default: TZ_DEFAULT = "America/New_York",
    margin_days: Annotated[int, typer.Option(min=1, help="Days either side of each shift.")] = 1,
) -> None:
    """Compare the engine with the brute-force oracle around every DST shift."""
    _check_zone(tz_default)
    start, end = _window(from_, to, 365)
    fleet, _ = _load(directory, None)
    chosen = (semantics.value,) if semantics else ("utc", "wall", "vixie")
    results = verify_fleet(
        fleet.jobs,
        start,
        end,
        tz_default=tz_default,
        semantics=chosen,
        margin=timedelta(days=margin_days),
    )
    typer.echo(verify_text(results))
    if any(not r.ok for r in results):
        raise typer.Exit(1)


@app.command("demo")
def demo_command(
    out: Annotated[Path, typer.Option(help="Where to write the generated fleet.")] = Path(
        ".tmp/cronwarp-demo"
    ),
    semantics: SEM = Semantics.vixie,
    seed: Annotated[int, typer.Option(help="Generator seed.")] = 7,
) -> None:
    """Generate the synthetic fleet, audit a 2026 year, then show the stagger plan."""
    fleet_data = generate(seed)
    write_fleet(fleet_data, out)
    typer.echo(f"wrote {fleet_data.entry_count} entries on 3 hosts to {out} (seed {seed})")
    typer.echo("")
    fleet, durations = _load(out, None)
    start, end = parse_instant("2026-01-01"), parse_instant("2027-01-01")
    tz_default = "America/New_York"
    findings = _run_audit(fleet, durations, start, end, semantics.value, tz_default, 10, 6)
    meta = _meta(fleet, start, end, semantics.value, tz_default)
    typer.echo(render_audit(findings, meta, "table"))
    typer.echo("")
    s_start, s_end = parse_instant("2026-06-01"), parse_instant("2026-06-08")
    _, report = _stagger(out, 20, None, None, s_start, s_end, semantics.value, tz_default)
    typer.echo(stagger_text(report, _meta(fleet, s_start, s_end, semantics.value, tz_default)))


@app.callback(invoke_without_command=True)
def root(
    version: Annotated[bool, typer.Option("--version", help="Show the version.")] = False,
) -> None:
    if version:
        typer.echo(f"cronwarp {__version__}")
        raise typer.Exit()


def main() -> None:
    app()


if __name__ == "__main__":
    main()

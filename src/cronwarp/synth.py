"""Seeded synthetic fleet and run-log generator.

``generate(seed)`` builds three hosts with about 120 entries and a run log of lognormal
durations. Everything is derived from one ``random.Random(seed)`` in a fixed order, so the
same seed always yields byte-identical files.

Planted, with the role each gets in the manifest:

* ``dst_gap_fixed``   three fixed-time jobs at 02:xx New York (inside the 2026-03-08 gap)
* ``dst_overlap_fixed`` two fixed-time jobs at 01:xx New York (inside the 2026-11-01 overlap)
* ``dst_overlap_wild``  ``*/20 1 * * *`` (wildcard minute, runs twice in the overlap)
* ``dst_london``      a London job at 01:30 (gap 2026-03-29, repeat 2026-10-25)
* ``dom_dow``         two day-of-month / day-of-week traps
* ``never``           ``0 0 31 4 *`` and ``0 0 30 2 *``
* ``overlap``         hourly job with p95 70 min; ``no_overlap`` hourly job with p95 50 min
* ``herd`` / ``herd_pinned``  24 jobs at 00:00 New York, 20 staggerable and 4 pinned

Background entries avoid local hours 01 and 02, never use minute 0 and never restrict both
day-of-month and day-of-week, so the planted entries are the only high-severity findings.
"""

from __future__ import annotations

import io
import math
import random
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from cronwarp.runlog import p95

HOSTS = ("batch-nyc-1", "batch-nyc-2", "lon-1")


@dataclass(frozen=True)
class Planted:
    role: str
    job_id: str
    host: str
    file: str
    line: int


@dataclass
class SynthFleet:
    seed: int
    files: dict[str, str]  # path relative to the fleet root -> text
    runlog_csv: str
    inventory_yaml: str
    planted: list[Planted] = field(default_factory=list)
    entry_count: int = 0

    def by_role(self, *roles: str) -> list[Planted]:
        return [p for p in self.planted if p.role in roles]


class _File:
    """Accumulates lines and remembers the line number of every entry."""

    def __init__(self, host: str, path: str, system: bool) -> None:
        self.host, self.path, self.system = host, path, system
        self.lines: list[str] = []
        self.p95: dict[str, tuple[float, float]] = {}  # job id -> (target p95 s, runs/day)

    def raw(self, text: str) -> None:
        self.lines.append(text)

    def entry(self, schedule: str, command: str, user: str = "ops") -> tuple[str, int]:
        body = f"{schedule} {user} {command}" if self.system else f"{schedule} {command}"
        self.lines.append(body)
        line = len(self.lines)
        return f"{self.host}:{self.path}:{line}", line

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


_NAMES = (
    "ledger-close", "fx-rates", "card-recon", "payout-batch", "chargeback-sync", "aml-screen",
    "invoice-render", "tax-rollup", "audit-export", "kyc-refresh", "merchant-stats", "vacuum-db",
    "rotate-logs", "backup-wal", "cache-warm", "report-daily", "settle-check", "dunning-run",
    "refund-sweep", "fee-accrual", "limits-reset", "fraud-model-sync", "partner-feed", "sftp-pull",
    "metrics-flush", "cert-renew", "ticket-digest", "queue-drain", "dedupe-events", "archive-old",
)  # fmt: skip


def _background(rng: random.Random, index: int) -> tuple[str, float, float, str]:
    """A background schedule: (schedule, smallest gap in s, runs/day, name)."""
    name = f"{_NAMES[index % len(_NAMES)]}"
    kind = rng.choice(
        ["daily"] * 30 + ["weekdays"] * 12 + ["weekly"] * 6 + ["monthly"] * 6 + ["hourly"] * 6
        + ["quarter"] * 3 + ["twice"] * 8 + ["business"] * 4 + ["six"] * 4 + ["reboot"] * 4
    )  # fmt: skip
    minute = rng.randint(3, 58)
    hour = rng.randint(3, 23)
    if kind == "daily":
        return f"{minute} {hour} * * *", 82800.0, 1.0, name
    if kind == "weekdays":
        days = rng.choice(["1-5", "MON-FRI"])
        return f"{minute} {hour} * * {days}", 82800.0, 1.0, name
    if kind == "weekly":
        day = rng.choice(["0", "3", "5", "SUN", "wed", "Fri"])
        return f"{minute} {hour} * * {day}", 6 * 86400.0, 1.0, name
    if kind == "monthly":
        return f"{minute} {hour} {rng.randint(2, 28)} * *", 27 * 86400.0, 1.0, name
    if kind == "hourly":
        return f"{minute} * * * *", 3600.0, 24.0, name
    if kind == "quarter":
        first = rng.randint(2, 13)
        return f"{first}-59/15 * * * *", 900.0, 96.0, name
    if kind == "twice":
        first = rng.randint(3, 9)
        return f"{minute} {first},{first + 12} * * *", 43200.0, 2.0, name
    if kind == "business":
        first = rng.randint(3, 19)
        return f"{first}-59/20 8-18 * * 1-5", 1200.0, 33.0, name
    if kind == "six":
        return f"{minute} */6 * * *", 21600.0, 4.0, name
    return "@reboot", 0.0, 0.0, name


def _command(name: str, host: str) -> str:
    return f"/opt/payments/bin/{name} --host {host} >> /var/log/payments/{name}.log 2>&1"


def generate(seed: int = 7) -> SynthFleet:
    rng = random.Random(seed)
    files: dict[str, _File] = {}
    planted: list[Planted] = []
    targets: dict[str, tuple[float, float]] = {}  # job id -> (p95 seconds, runs per day)
    staggerable: dict[str, bool] = {}

    def new_file(host: str, path: str, system: bool) -> _File:
        handle = _File(host, path, system)
        files[f"{host}/{path}"] = handle
        return handle

    def plant(role: str, job: tuple[str, int], handle: _File) -> str:
        planted.append(Planted(role, job[0], handle.host, handle.path, job[1]))
        return job[0]

    # Background pool, shared out in a fixed order.
    pool = [_background(rng, i) for i in range(83)]
    shares = {"nyc1": 20, "nyc2_default": 18, "nyc2_utc": 15, "nyc2_cron_d": 10, "lon": 20}
    assert sum(shares.values()) == len(pool)
    cursor = 0

    def add_background(handle: _File, count: int) -> None:
        nonlocal cursor
        for schedule, gap, per_day, name in pool[cursor : cursor + count]:
            user = rng.choice(["ops", "svc-batch", "reports"])
            job = handle.entry(schedule, _command(name, handle.host), user)
            if schedule != "@reboot":
                cap = min(rng.uniform(20.0, 900.0), 0.25 * gap)
                targets[job[0]] = (cap, per_day)
        cursor += count

    # ---- batch-nyc-1: user crontab, default zone America/New_York -----------------------
    f1 = new_file("batch-nyc-1", "crontabs/settle", system=False)
    f1.raw("# settlement and ledger jobs, local time (America/New_York)")
    f1.raw("MAILTO=settlement-alerts")
    f1.raw("SHELL=/bin/bash")
    f1.raw("")
    f1.raw("# --- cutoff jobs")
    for schedule, name in (("30 2 * * *", "settle-cutoff"), ("0 2 * * *", "ledger-snapshot"),
                           ("45 2 * * *", "fx-close")):  # fmt: skip
        job = f1.entry(schedule, _command(name, f1.host))
        targets[plant("dst_gap_fixed", job, f1)] = (rng.uniform(60, 600), 1.0)
    for schedule, name in (("30 1 * * *", "settlement-export"), ("15 1 * * *", "ledger-export")):
        job = f1.entry(schedule, _command(name, f1.host))
        targets[plant("dst_overlap_fixed", job, f1)] = (rng.uniform(60, 600), 1.0)
    job = f1.entry("*/20 1 * * *", _command("card-recon-incremental", f1.host))
    targets[plant("dst_overlap_wild", job, f1)] = (rng.uniform(30, 120), 3.0)
    f1.raw("")
    f1.raw("# --- 'first Monday' jobs that are not")
    job = f1.entry("0 9 1-7 * MON", _command("monthly-statement", f1.host))
    targets[plant("dom_dow", job, f1)] = (rng.uniform(120, 900), 1.0)
    job = f1.entry("15 6 8-14 * 0", _command("second-sunday-rollup", f1.host))
    targets[plant("dom_dow", job, f1)] = (rng.uniform(120, 900), 1.0)
    f1.raw("")
    f1.raw("# --- retired schedules left in place")
    plant("never", f1.entry("0 0 31 4 *", _command("april-31-close", f1.host)), f1)
    plant("never", f1.entry("0 0 30 2 *", _command("feb-30-true-up", f1.host)), f1)
    f1.raw("")
    f1.raw("# --- hourly loaders")
    job = f1.entry("10 * * * *", _command("warehouse-load", f1.host))
    targets[plant("overlap", job, f1)] = (70 * 60.0, 24.0)
    job = f1.entry("40 * * * *", _command("clickstream-load", f1.host))
    targets[plant("no_overlap", job, f1)] = (50 * 60.0, 24.0)
    f1.raw("")
    f1.raw("# --- midnight rollups")
    for number in range(24):
        pinned = number % 6 == 5  # 4 of 24 are pinned
        job = f1.entry("0 0 * * *", _command(f"rollup-{number:02d}", f1.host))
        role = "herd_pinned" if pinned else "herd"
        targets[plant(role, job, f1)] = (
            rng.uniform(20, 60) if not pinned else rng.uniform(30, 60),
            1.0,
        )
        staggerable[job[0]] = not pinned
    f1.raw("")
    f1.raw("# --- background")
    add_background(f1, shares["nyc1"])

    # ---- batch-nyc-2: system crontab with a UTC block, plus cron.d --------------------
    f2 = new_file("batch-nyc-2", "crontab", system=True)
    f2.raw("SHELL=/bin/sh")
    f2.raw("PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin")
    f2.raw("# m h dom mon dow user command")
    add_background(f2, shares["nyc2_default"])
    f2.raw("")
    f2.raw("# jobs below are scheduled in UTC")
    f2.raw("CRON_TZ=UTC")
    add_background(f2, shares["nyc2_utc"])
    f3 = new_file("batch-nyc-2", "cron.d/reports", system=True)
    f3.raw("# reporting jobs")
    f3.raw("MAILTO=reports")
    f3.raw("TZ=America/New_York")
    add_background(f3, shares["nyc2_cron_d"])

    # ---- lon-1: user crontab in Europe/London ------------------------------------------
    f4 = new_file("lon-1", "crontabs/ops", system=False)
    f4.raw("# London settlement desk")
    f4.raw("CRON_TZ=Europe/London")
    job = f4.entry("30 1 * * *", _command("uk-faster-payments-recon", f4.host))
    targets[plant("dst_london", job, f4)] = (rng.uniform(60, 600), 1.0)
    add_background(f4, shares["lon"])

    assert cursor == len(pool)
    ordered = [files[key] for key in sorted(files)]
    texts = {key: files[key].text() for key in sorted(files)}
    entry_count = sum(
        1 for handle in ordered for line in handle.lines if line and not line.startswith("#")
        and "=" not in line.split()[0]
    )  # fmt: skip

    # ---- run log -----------------------------------------------------------------------
    out = io.StringIO()
    out.write("job,duration_seconds\n")
    sigma = 0.3
    for job_id in sorted(targets):
        target, per_day = targets[job_id]
        count = int(min(max(60 * per_day, 60), 240))
        mu = math.log(target) - 1.645 * sigma
        samples = [rng.lognormvariate(mu, sigma) for _ in range(count)]
        scale = target / p95(samples)
        for value in samples:
            out.write(f"{job_id},{max(round(value * scale), 1)}\n")

    inventory = {
        "version": 1,
        "jobs": [
            {"id": job_id, "staggerable": staggerable[job_id]} for job_id in sorted(staggerable)
        ],
    }
    return SynthFleet(
        seed=seed,
        files=texts,
        runlog_csv=out.getvalue(),
        inventory_yaml=yaml.safe_dump(inventory, sort_keys=False),
        planted=sorted(planted, key=lambda p: (p.host, p.file, p.line)),
        entry_count=entry_count,
    )


def write_fleet(fleet: SynthFleet, root: Path) -> None:
    """Write a generated fleet below ``root`` in the layout :func:`load_fleet` reads."""
    for relative, text in fleet.files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "runlog.csv").write_text(fleet.runlog_csv, encoding="utf-8")
    (root / "inventory.yaml").write_text(fleet.inventory_yaml, encoding="utf-8")

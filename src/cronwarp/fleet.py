"""Load a directory of crontabs into a flat list of jobs.

Layout, one directory per host::

    <root>/<host>/crontab          system format (user field)
    <root>/<host>/cron.d/<name>    system format
    <root>/<host>/crontabs/<user>  user format
    <root>/inventory.yaml          optional: which jobs may be staggered
    <root>/runlog.csv              optional: run durations

A job id is ``host:file:line`` with ``file`` relative to the host directory.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from cronwarp.parse import CronParseError, Entry, parse_crontab


@dataclass
class Fleet:
    root: Path
    jobs: list[Entry] = field(default_factory=list)
    errors: list[CronParseError] = field(default_factory=list)

    @property
    def scheduled(self) -> list[Entry]:
        return [job for job in self.jobs if job.expr is not None]

    @property
    def hosts(self) -> list[str]:
        return sorted({job.host for job in self.jobs})


class InventoryError(ValueError):
    pass


def _host_files(host_dir: Path) -> list[tuple[Path, bool]]:
    found: list[tuple[Path, bool]] = []
    system = host_dir / "crontab"
    if system.is_file():
        found.append((system, True))
    for sub, is_system in (("cron.d", True), ("crontabs", False)):
        directory = host_dir / sub
        if directory.is_dir():
            found.extend(
                (path, is_system) for path in sorted(directory.iterdir()) if path.is_file()
            )
    return found


def load_fleet(root: Path) -> Fleet:
    """Parse every crontab under ``root``; parse errors are collected, not raised."""
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a directory")
    fleet = Fleet(root=root)
    for host_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for path, is_system in _host_files(host_dir):
            label = path.relative_to(host_dir).as_posix()
            text = path.read_text(encoding="utf-8")
            parsed = parse_crontab(text, file=label, system=is_system)
            fleet.jobs.extend(replace(entry, host=host_dir.name) for entry in parsed.entries)
            for error in parsed.errors:
                fleet.errors.append(
                    CronParseError(
                        f"{host_dir.name}/{label}", error.line, error.field, error.message
                    )
                )
    return fleet


def load_inventory(path: Path) -> dict[str, bool]:
    """Read ``inventory.yaml`` into ``{job id: staggerable}``."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise InventoryError(f"{path}: expected a top-level 'jobs' list")
    result: dict[str, bool] = {}
    for position, item in enumerate(jobs, start=1):
        if not isinstance(item, dict) or "id" not in item:
            raise InventoryError(f"{path}: jobs[{position}] needs an 'id'")
        result[str(item["id"])] = bool(item.get("staggerable", False))
    return result

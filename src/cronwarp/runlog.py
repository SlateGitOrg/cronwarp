"""Run-log CSV: one row per execution, ``job,duration_seconds``."""

from __future__ import annotations

import csv
import math
from pathlib import Path


class RunlogError(ValueError):
    pass


def percentile(samples: list[float], q: float) -> float:
    """Nearest-rank percentile (``q`` in 0..1) of a non-empty list."""
    if not samples:
        raise ValueError("no samples")
    ordered = sorted(samples)
    rank = max(math.ceil(q * len(ordered)), 1)
    return ordered[rank - 1]


def p95(samples: list[float]) -> float:
    return percentile(samples, 0.95)


def load_runlog(path: Path) -> dict[str, list[float]]:
    """Read durations per job id."""
    durations: dict[str, list[float]] = {}
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or not {"job", "duration_seconds"} <= set(reader.fieldnames):
            raise RunlogError(f"{path}: expected columns job,duration_seconds")
        for number, row in enumerate(reader, start=2):
            try:
                value = float(row["duration_seconds"])
            except (TypeError, ValueError) as exc:
                raise RunlogError(
                    f"{path}:{number}: bad duration '{row['duration_seconds']}'"
                ) from exc
            if value < 0:
                raise RunlogError(f"{path}:{number}: negative duration")
            durations.setdefault(row["job"], []).append(value)
    return durations

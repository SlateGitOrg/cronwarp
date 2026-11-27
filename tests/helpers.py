"""Shared test helpers."""

import re
from datetime import UTC, datetime

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def clean(text: str) -> str:
    """Strip ANSI codes and collapse whitespace."""
    return re.sub(r"\s+", " ", ANSI.sub("", text)).strip()


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def iso(instants) -> list[str]:
    return [t.strftime("%Y-%m-%dT%H:%MZ") for t in instants]

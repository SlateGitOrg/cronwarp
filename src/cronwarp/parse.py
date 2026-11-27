"""Crontab parser for user crontabs, system crontabs and ``cron.d`` files.

Recognised lines: comments and blanks (skipped), environment assignments (``NAME=value``;
``CRON_TZ=`` and ``TZ=`` open a time zone block that lasts until the next such line, and an
empty value closes it), the ``@`` macros, ``@reboot`` (recorded, never scheduled) and the
five-field schedule. System crontabs carry a user name between the schedule and the command.
Errors name the file, the line and the field.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from cronwarp.expr import FIELD_NAMES, MACROS, CronExpr, ExprError
from cronwarp.tzutil import UnknownZoneError, get_zone

_ENV_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
TZ_VARIABLES = ("CRON_TZ", "TZ")


class CronParseError(ValueError):
    """A crontab line could not be parsed."""

    def __init__(self, file: str, line: int, field_name: str, message: str) -> None:
        super().__init__(f"{file}:{line}: field '{field_name}': {message}")
        self.file = file
        self.line = line
        self.field = field_name
        self.message = message


@dataclass(frozen=True)
class Entry:
    """One scheduled (or ``@reboot``) line."""

    file: str
    line: int
    fields: tuple[str, ...]  # five schedule field texts, macros expanded; () for @reboot
    expr: CronExpr | None
    command: str
    user: str | None = None
    tz: str | None = None  # from the CRON_TZ/TZ block in force on this line
    macro: str | None = None
    host: str = ""

    @property
    def reboot(self) -> bool:
        return self.macro == "@reboot"

    @property
    def job_id(self) -> str:
        return f"{self.host}:{self.file}:{self.line}"

    @property
    def schedule_text(self) -> str:
        if self.reboot:
            return "@reboot"
        return " ".join(self.fields)


@dataclass(frozen=True)
class EnvLine:
    line: int
    name: str
    value: str


@dataclass
class Crontab:
    file: str
    entries: list[Entry] = field(default_factory=list)
    env: list[EnvLine] = field(default_factory=list)
    errors: list[CronParseError] = field(default_factory=list)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _parse_schedule_line(
    stripped: str, system: bool, file: str, number: int, tz: str | None
) -> Entry:
    if stripped.startswith("@"):
        macro, _, rest = stripped.partition(" ")
        macro = macro.lower()
        rest = rest.strip()
        if macro != "@reboot" and macro not in MACROS:
            raise CronParseError(file, number, "macro", f"unknown macro '{macro}'")
        fields: tuple[str, ...] = () if macro == "@reboot" else tuple(MACROS[macro].split())
        expr = None if macro == "@reboot" else CronExpr(fields)  # type: ignore[arg-type]
        macro_name: str | None = macro
        remainder = rest
    else:
        pieces = stripped.split(None, 5)
        if len(pieces) < 5:
            missing = FIELD_NAMES[len(pieces)]
            raise CronParseError(file, number, missing, "schedule has fewer than five fields")
        fields = tuple(pieces[:5])
        try:
            expr = CronExpr(fields)  # type: ignore[arg-type]
        except ExprError as exc:
            raise CronParseError(file, number, exc.field, exc.message) from exc
        macro_name = None
        remainder = pieces[5] if len(pieces) == 6 else ""
    user: str | None = None
    if system:
        parts = remainder.split(None, 1)
        if not parts:
            raise CronParseError(file, number, "user", "system crontab line has no user")
        user = parts[0]
        remainder = parts[1] if len(parts) == 2 else ""
    if not remainder.strip():
        raise CronParseError(file, number, "command", "line has no command")
    return Entry(
        file=file,
        line=number,
        fields=fields,
        expr=expr,
        command=remainder.strip(),
        user=user,
        tz=tz,
        macro=macro_name,
    )


def parse_crontab(text: str, *, file: str = "crontab", system: bool = False) -> Crontab:
    """Parse a crontab, collecting every error in ``Crontab.errors`` instead of raising."""
    result = Crontab(file=file)
    tz: str | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        env = _ENV_LINE.match(stripped)
        try:
            if env:
                name, value = env.group(1), _unquote(env.group(2))
                if name in TZ_VARIABLES:
                    if value:
                        try:
                            get_zone(value)
                        except UnknownZoneError as exc:
                            raise CronParseError(file, number, name, str(exc)) from exc
                    tz = value or None
                result.env.append(EnvLine(number, name, value))
                continue
            result.entries.append(_parse_schedule_line(stripped, system, file, number, tz))
        except CronParseError as exc:
            result.errors.append(exc)
    return result


def parse_crontab_strict(text: str, *, file: str = "crontab", system: bool = False) -> Crontab:
    """Like :func:`parse_crontab` but raises the first error."""
    result = parse_crontab(text, file=file, system=system)
    if result.errors:
        raise result.errors[0]
    return result

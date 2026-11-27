"""Cron expressions: field parsing, the compiled form and the Vixie day rule.

A schedule is five fields (minute, hour, day-of-month, month, day-of-week). Each field is a
comma-separated list of ``*``, a value, a range ``a-b`` or a step ``x/n`` where ``x`` is ``*``,
a range, or a single value (which then means ``value-max``). Month and weekday names are
accepted in any case. Weekday ``7`` is Sunday and is stored as ``0``.

Day rule (Vixie cron): a day-of-month or day-of-week field is *unrestricted* when its text
starts with ``*`` (so ``*/2`` in day-of-week is still unrestricted). When both are restricted a
day matches if either matches (OR); otherwise both must match (AND).
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime

FIELD_NAMES = ("minute", "hour", "day-of-month", "month", "day-of-week")

MACROS = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}

_MONTH_NAMES = {
    name: number
    for number, name in enumerate(
        ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"),
        start=1,
    )
}
_DAY_NAMES = {
    name: number for number, name in enumerate(("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"))
}


@dataclass(frozen=True)
class FieldSpec:
    name: str
    low: int
    high: int
    names: dict[str, int]


SPECS = (
    FieldSpec("minute", 0, 59, {}),
    FieldSpec("hour", 0, 23, {}),
    FieldSpec("day-of-month", 1, 31, {}),
    FieldSpec("month", 1, 12, _MONTH_NAMES),
    FieldSpec("day-of-week", 0, 7, _DAY_NAMES),
)


class ExprError(ValueError):
    """A schedule field could not be parsed; ``field`` names the offending field."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"field '{field}': {message}")
        self.field = field
        self.message = message


def _number(token: str, spec: FieldSpec) -> int:
    if token.isdigit():
        return int(token)
    if token.upper() in spec.names:
        return spec.names[token.upper()]
    if spec.names:
        raise ExprError(spec.name, f"'{token}' is not a number or a known name")
    raise ExprError(spec.name, f"'{token}' is not a number")


def parse_field(text: str, spec: FieldSpec) -> tuple[int, ...]:
    """Expand one field to a sorted tuple of values (weekday 7 becomes 0)."""
    if text == "":
        raise ExprError(spec.name, "field is empty")
    values: set[int] = set()
    for part in text.split(","):
        if part == "":
            raise ExprError(spec.name, f"empty item in list '{text}'")
        base, slash, step_text = part.partition("/")
        step = 1
        if slash:
            if not step_text.isdigit():
                raise ExprError(spec.name, f"step '{step_text}' is not a number")
            step = int(step_text)
            if step < 1:
                raise ExprError(spec.name, "step must be at least 1")
        if base == "*":
            low, high = spec.low, spec.high
        elif "-" in base:
            left, _, right = base.partition("-")
            low, high = _number(left, spec), _number(right, spec)
            if low > high:
                raise ExprError(spec.name, f"range '{base}' runs backwards")
        else:
            low = _number(base, spec)
            high = spec.high if slash else low
        for value in (low, high):
            if not spec.low <= value <= spec.high:
                raise ExprError(spec.name, f"value {value} is out of range {spec.low}-{spec.high}")
        values.update(range(low, high + 1, step))
    if spec.name == "day-of-week":
        values = {0 if value == 7 else value for value in values}
    return tuple(sorted(values))


class CronExpr:
    """A compiled five-field expression."""

    __slots__ = (
        "fields",
        "minutes",
        "hours",
        "doms",
        "months",
        "dows",
        "minute_set",
        "hour_set",
        "dom_set",
        "month_set",
        "dow_set",
        "dom_star",
        "dow_star",
    )

    def __init__(self, fields: tuple[str, str, str, str, str]) -> None:
        if len(fields) != 5:
            raise ExprError("expression", f"expected 5 fields, found {len(fields)}")
        self.fields = fields
        parsed = [parse_field(text, spec) for text, spec in zip(fields, SPECS, strict=True)]
        self.minutes, self.hours, self.doms, self.months, self.dows = parsed
        self.minute_set = frozenset(self.minutes)
        self.hour_set = frozenset(self.hours)
        self.dom_set = frozenset(self.doms)
        self.month_set = frozenset(self.months)
        self.dow_set = frozenset(self.dows)
        self.dom_star = fields[2].startswith("*")
        self.dow_star = fields[4].startswith("*")

    @classmethod
    def parse(cls, text: str) -> CronExpr:
        """Parse ``"m h dom mon dow"`` or one of the ``@`` macros (not ``@reboot``)."""
        stripped = text.strip()
        if stripped.startswith("@"):
            if stripped.lower() not in MACROS:
                raise ExprError("macro", f"unknown macro '{stripped}'")
            stripped = MACROS[stripped.lower()]
        parts = tuple(stripped.split())
        return cls(parts)  # type: ignore[arg-type]

    @property
    def text(self) -> str:
        return " ".join(self.fields)

    @property
    def fixed_time(self) -> bool:
        """True when neither the minute nor the hour field starts with ``*``."""
        return not self.fields[0].startswith("*") and not self.fields[1].startswith("*")

    @property
    def runs_per_matching_day(self) -> int:
        return len(self.minutes) * len(self.hours)

    def with_minute(self, minute: int) -> CronExpr:
        return CronExpr((str(minute),) + self.fields[1:])  # type: ignore[arg-type]

    def day_matches(self, year: int, month: int, day: int) -> bool:
        """Apply the month filter and the Vixie day-of-month / day-of-week rule."""
        if month not in self.month_set:
            return False
        cron_dow = (date(year, month, day).weekday() + 1) % 7
        return self._day_rule(day, cron_dow)

    def _day_rule(self, day: int, cron_dow: int) -> bool:
        dom_ok = day in self.dom_set
        dow_ok = cron_dow in self.dow_set
        if self.dom_star or self.dow_star:
            return dom_ok and dow_ok
        return dom_ok or dow_ok

    def matches_parts(self, minute: int, hour: int, day: int, month: int, cron_dow: int) -> bool:
        return (
            minute in self.minute_set
            and hour in self.hour_set
            and month in self.month_set
            and self._day_rule(day, cron_dow)
        )

    def matches(self, wall: datetime) -> bool:
        """Does this wall-clock minute satisfy the expression?"""
        return self.matches_parts(
            wall.minute, wall.hour, wall.day, wall.month, (wall.weekday() + 1) % 7
        )

    def can_ever_fire(self) -> bool:
        """True if some calendar date matches within a full leap-year cycle (2024-2051)."""
        for year in range(2024, 2052):
            for month in self.months:
                for day in range(1, calendar.monthrange(year, month)[1] + 1):
                    if self.day_matches(year, month, day):
                        return True
        return False

    def _key(self) -> tuple:
        return (
            self.minutes,
            self.hours,
            self.doms,
            self.months,
            self.dows,
            self.dom_star,
            self.dow_star,
        )

    def __eq__(self, other: object) -> bool:
        return isinstance(other, CronExpr) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __repr__(self) -> str:
        return f"CronExpr({self.text!r})"

from datetime import date, datetime

import pytest

from cronwarp.expr import CronExpr, ExprError


def days_matching(text: str, year: int, month: int) -> list[int]:
    expr = CronExpr.parse(text)
    result = []
    for day in range(1, 32):
        try:
            date(year, month, day)
        except ValueError:
            break
        if expr.day_matches(year, month, day):
            result.append(day)
    return result


def test_first_monday_trap_fires_on_every_monday_as_well():
    assert days_matching("0 9 1-7 * MON", 2026, 6) == [1, 2, 3, 4, 5, 6, 7, 8, 15, 22, 29]


def test_star_step_in_day_of_week_keeps_and_semantics():
    assert days_matching("0 9 1-7 * */1", 2026, 6) == [1, 2, 3, 4, 5, 6, 7]


def test_star_step_in_day_of_month_keeps_and_semantics():
    # 2026-06-01 is a Monday; */2 is unrestricted, so only Mondays survive.
    assert days_matching("0 9 */2 * MON", 2026, 6) == [1, 15, 29]


def test_sunday_is_zero_or_seven():
    assert CronExpr.parse("0 0 * * 7") == CronExpr.parse("0 0 * * 0")
    assert CronExpr.parse("0 0 * * 5-7").dows == (0, 5, 6)


def test_names_are_case_insensitive_and_work_in_ranges_and_lists():
    expr = CronExpr.parse("0 0 1 jan,Mar-MAY mon-Wed,fri")
    assert expr.months == (1, 3, 4, 5)
    assert expr.dows == (1, 2, 3, 5)


def test_steps_and_ranges():
    assert CronExpr.parse("5-55/10 */6 * * *").minutes == (5, 15, 25, 35, 45, 55)
    assert CronExpr.parse("5-55/10 */6 * * *").hours == (0, 6, 12, 18)
    assert CronExpr.parse("10/20 * * * *").minutes == (10, 30, 50)
    assert CronExpr.parse("1,2,3-5 * * * *").minutes == (1, 2, 3, 4, 5)


def test_macros_expand():
    assert CronExpr.parse("@daily").text == "0 0 * * *"
    assert CronExpr.parse("@Hourly").text == "0 * * * *"
    assert CronExpr.parse("@weekly").dows == (0,)
    assert CronExpr.parse("@annually") == CronExpr.parse("0 0 1 1 *")


@pytest.mark.parametrize(
    ("text", "field", "fragment"),
    [
        ("61 * * * *", "minute", "out of range 0-59"),
        ("* 24 * * *", "hour", "out of range 0-23"),
        ("* * 0 * *", "day-of-month", "out of range 1-31"),
        ("* * * 13 *", "month", "out of range 1-12"),
        ("* * * * 8", "day-of-week", "out of range 0-7"),
        ("*/0 * * * *", "minute", "step must be at least 1"),
        ("5-1 * * * *", "minute", "runs backwards"),
        ("0 0 * * FRI-SUN", "day-of-week", "runs backwards"),
        ("* * * foo *", "month", "not a number or a known name"),
        ("a * * * *", "minute", "not a number"),
        ("1,,2 * * * *", "minute", "empty item"),
        ("*/x * * * *", "minute", "step 'x' is not a number"),
    ],
)
def test_field_errors_name_the_field(text, field, fragment):
    with pytest.raises(ExprError) as info:
        CronExpr.parse(text)
    assert info.value.field == field
    assert fragment in info.value.message


def test_wrapping_weekday_range_is_written_as_a_list():
    assert CronExpr.parse("0 0 * * FRI,SAT,SUN").dow_set == frozenset({5, 6, 0})


def test_wrong_field_count_and_unknown_macro():
    with pytest.raises(ExprError, match="expected 5 fields"):
        CronExpr.parse("* * * *")
    with pytest.raises(ExprError, match="unknown macro"):
        CronExpr.parse("@fortnightly")


def test_fixed_time_means_neither_minute_nor_hour_starts_with_star():
    assert CronExpr.parse("30 2 * * *").fixed_time
    assert CronExpr.parse("0,30 2,3 * * *").fixed_time
    assert not CronExpr.parse("*/20 1 * * *").fixed_time
    assert not CronExpr.parse("30 * * * *").fixed_time
    assert not CronExpr.parse("30 */2 * * *").fixed_time


def test_matches_uses_the_wall_minute():
    expr = CronExpr.parse("30 2 * * 0")  # Sundays 02:30
    assert expr.matches(datetime(2026, 3, 8, 2, 30))
    assert not expr.matches(datetime(2026, 3, 8, 2, 31))
    assert not expr.matches(datetime(2026, 3, 9, 2, 30))


def test_never_fires_is_decided_over_a_leap_year_cycle():
    assert not CronExpr.parse("0 0 31 4 *").can_ever_fire()
    assert not CronExpr.parse("0 0 30 2 *").can_ever_fire()
    assert CronExpr.parse("0 0 29 2 *").can_ever_fire()
    assert CronExpr.parse("0 0 29 2 MON").can_ever_fire()  # needs the 28-year weekday cycle
    # day-of-week restricted too: ORed, so every Monday in April qualifies
    assert CronExpr.parse("0 0 31 4 MON").can_ever_fire()


def test_with_minute_replaces_only_the_minute_field():
    moved = CronExpr.parse("0 0 1 * MON").with_minute(7)
    assert moved.text == "7 0 1 * MON"
    assert not moved.dom_star and not moved.dow_star

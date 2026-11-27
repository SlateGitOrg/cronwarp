"""Known answers for the engine, worked out by hand from the 2026 transition rules."""

from datetime import timedelta

import pytest

from cronwarp.engine import fire_list, fires, next_fires
from cronwarp.expr import CronExpr
from cronwarp.oracle import oracle_fires
from cronwarp.tzutil import get_zone
from helpers import iso, utc

NY = get_zone("America/New_York")
LONDON = get_zone("Europe/London")
LORD_HOWE = get_zone("Australia/Lord_Howe")
KOLKATA = get_zone("Asia/Kolkata")


def run(text, tz, start, end, semantics):
    return iso(fire_list(CronExpr.parse(text), tz, start, end, semantics))


def test_first_monday_trap_counts_eleven_days_in_june_2026():
    june = (utc(2026, 6, 1, 4), utc(2026, 7, 1, 4))
    days = run("0 9 1-7 * MON", NY, *june, "wall")
    assert [d[8:10] for d in days] == [
        "01", "02", "03", "04", "05", "06", "07", "08", "15", "22", "29",
    ]  # fmt: skip
    anded = run("0 9 1-7 * */1", NY, *june, "wall")
    assert [d[8:10] for d in anded] == ["01", "02", "03", "04", "05", "06", "07"]


def test_spring_forward_new_york_wall_skips_and_vixie_shifts():
    window = (utc(2026, 3, 7), utc(2026, 3, 10))
    assert run("30 2 * * *", NY, *window, "wall") == ["2026-03-07T07:30Z", "2026-03-09T06:30Z"]
    assert run("30 2 * * *", NY, *window, "vixie") == [
        "2026-03-07T07:30Z",
        "2026-03-08T07:00Z",
        "2026-03-09T06:30Z",
    ]
    assert run("30 2 * * *", NY, *window, "utc") == [
        "2026-03-07T02:30Z",
        "2026-03-08T02:30Z",
        "2026-03-09T02:30Z",
    ]


def test_fall_back_new_york_wall_doubles_and_vixie_keeps_the_first():
    window = (utc(2026, 11, 1), utc(2026, 11, 2))
    assert run("30 1 * * *", NY, *window, "wall") == ["2026-11-01T05:30Z", "2026-11-01T06:30Z"]
    assert run("30 1 * * *", NY, *window, "vixie") == ["2026-11-01T05:30Z"]
    assert run("30 1 * * *", NY, *window, "utc") == ["2026-11-01T01:30Z"]


def test_wildcard_minute_job_is_doubled_under_both_wall_and_vixie():
    window = (utc(2026, 11, 1), utc(2026, 11, 2))
    expected = [f"2026-11-01T{t}Z" for t in ("05:00", "05:20", "05:40", "06:00", "06:20", "06:40")]
    assert run("*/20 1 * * *", NY, *window, "wall") == expected
    assert run("*/20 1 * * *", NY, *window, "vixie") == expected


def test_lord_howe_has_a_thirty_minute_shift():
    spring = (utc(2026, 10, 3), utc(2026, 10, 6))
    assert run("15 2 * * *", LORD_HOWE, *spring, "wall") == [
        "2026-10-04T15:15Z",
        "2026-10-05T15:15Z",
    ]
    assert run("15 2 * * *", LORD_HOWE, *spring, "vixie") == [
        "2026-10-03T15:30Z",  # 02:30 local, first real minute after the 02:00 -> 02:30 jump
        "2026-10-04T15:15Z",
        "2026-10-05T15:15Z",
    ]
    autumn = (utc(2026, 4, 4), utc(2026, 4, 7))
    assert run("45 1 * * *", LORD_HOWE, *autumn, "wall") == [
        "2026-04-04T14:45Z",
        "2026-04-04T15:15Z",  # 01:45 again, one half hour of clock repeated
        "2026-04-05T15:15Z",
        "2026-04-06T15:15Z",
    ]
    assert run("45 1 * * *", LORD_HOWE, *autumn, "vixie") == [
        "2026-04-04T14:45Z",
        "2026-04-05T15:15Z",
        "2026-04-06T15:15Z",
    ]


def test_london_gap_and_repeat():
    gap = (utc(2026, 3, 28), utc(2026, 3, 31))
    assert run("30 1 * * *", LONDON, *gap, "wall") == ["2026-03-28T01:30Z", "2026-03-30T00:30Z"]
    assert run("30 1 * * *", LONDON, *gap, "vixie") == [
        "2026-03-28T01:30Z",
        "2026-03-29T01:00Z",
        "2026-03-30T00:30Z",
    ]
    repeat = (utc(2026, 10, 24), utc(2026, 10, 27))
    assert run("30 1 * * *", LONDON, *repeat, "wall") == [
        "2026-10-24T00:30Z",
        "2026-10-25T00:30Z",
        "2026-10-25T01:30Z",
        "2026-10-26T01:30Z",
    ]


def test_kolkata_has_no_shift_so_all_local_semantics_agree():
    window = (utc(2026, 7, 1), utc(2026, 7, 4))
    expected = ["2026-07-01T03:30Z", "2026-07-02T03:30Z", "2026-07-03T03:30Z"]
    for semantics in ("wall", "vixie"):
        assert run("0 9 * * *", KOLKATA, *window, semantics) == expected


def test_hourly_job_keeps_a_steady_real_cadence_across_both_shifts():
    for window in ((utc(2026, 3, 8), utc(2026, 3, 9)), (utc(2026, 11, 1), utc(2026, 11, 2))):
        instants = fire_list(CronExpr.parse("10 * * * *"), NY, *window, "wall")
        gaps = {(b - a) for a, b in zip(instants, instants[1:], strict=False)}
        assert gaps == {timedelta(hours=1)}


def test_year_counts_for_a_daily_fixed_job():
    year = (utc(2026, 1, 1), utc(2027, 1, 1))
    gap_job, repeat_job = CronExpr.parse("30 2 * * *"), CronExpr.parse("30 1 * * *")
    assert len(fire_list(gap_job, NY, *year, "wall")) == 364
    assert len(fire_list(gap_job, NY, *year, "vixie")) == 365
    assert len(fire_list(repeat_job, NY, *year, "wall")) == 366
    assert len(fire_list(repeat_job, NY, *year, "vixie")) == 365
    assert len(fire_list(repeat_job, NY, *year, "utc")) == 365


def test_results_are_ascending_unique_and_inside_the_window():
    start, end = utc(2026, 11, 1, 5, 25), utc(2026, 11, 1, 6, 25)
    got = fire_list(CronExpr.parse("*/20 1 * * *"), NY, start, end, "wall")
    assert iso(got) == ["2026-11-01T05:40Z", "2026-11-01T06:00Z", "2026-11-01T06:20Z"]
    assert got == sorted(set(got))


def test_end_is_exclusive_even_when_the_next_match_is_far_away():
    # regression: a match one day past the window used to be yielded under utc semantics
    start, end = utc(2027, 3, 13, 7), utc(2027, 3, 15, 7)
    expr = CronExpr.parse("0 9 1-7 * MON")
    assert fire_list(expr, get_zone("UTC"), start, end, "utc") == []
    assert oracle_fires(expr, get_zone("UTC"), start, end, "utc") == []


def test_next_fires_walks_to_the_next_leap_day():
    assert iso(
        next_fires(CronExpr.parse("0 0 29 2 *"), get_zone("UTC"), utc(2026, 1, 1), 2, "wall")
    ) == [
        "2028-02-29T00:00Z",
        "2032-02-29T00:00Z",
    ]


def test_impossible_date_yields_nothing():
    assert next_fires(CronExpr.parse("0 0 31 4 *"), NY, utc(2026, 1, 1), 3, "vixie") == []


def test_unknown_semantics_is_rejected():
    with pytest.raises(ValueError, match="unknown semantics"):
        list(fires(CronExpr.parse("* * * * *"), NY, utc(2026, 1, 1), utc(2026, 1, 2), "local"))


def test_shift_of_three_hours_or_more_behaves_as_wall():
    # Samoa skipped 2011-12-30 entirely (a 24 hour jump): no run that day under any local rule,
    # and the vixie special case does not apply to shifts of three hours or more.
    apia = get_zone("Pacific/Apia")
    window = (utc(2011, 12, 28), utc(2012, 1, 2))
    for text in ("0 12 * * *", "0 12 30 12 *", "30 */6 * * *"):
        expr = CronExpr.parse(text)
        for semantics in ("wall", "vixie"):
            got = fire_list(expr, apia, *window, semantics)
            assert got == oracle_fires(expr, apia, *window, semantics)
            assert all(t.astimezone(apia).day != 30 or t.month != 12 for t in got)
    noon = fire_list(CronExpr.parse("0 12 * * *"), apia, *window, "vixie")
    assert [t.astimezone(apia).strftime("%m-%d") for t in noon][:4] == [
        "12-28",
        "12-29",
        "12-31",
        "01-01",
    ]

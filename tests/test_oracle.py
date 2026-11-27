"""Engine against oracle: independent implementations of the same written semantics."""

import random

from hypothesis import given, settings
from hypothesis import strategies as st

from cronwarp.engine import SEMANTICS, fire_list
from cronwarp.expr import CronExpr
from cronwarp.oracle import build_grid, oracle_fires, oracle_fires_on_grid
from cronwarp.tzutil import get_zone
from helpers import iso, utc

# 8-day windows around each zone's two 2026 transitions (Kolkata has none: January and July).
WINDOWS = {
    "America/New_York": [
        (utc(2026, 3, 4), utc(2026, 3, 12)),
        (utc(2026, 10, 28), utc(2026, 11, 5)),
    ],
    "Europe/London": [(utc(2026, 3, 25), utc(2026, 4, 2)), (utc(2026, 10, 21), utc(2026, 10, 29))],
    "Australia/Lord_Howe": [
        (utc(2026, 4, 1), utc(2026, 4, 9)),
        (utc(2026, 9, 30), utc(2026, 10, 8)),
    ],
    "Asia/Kolkata": [(utc(2026, 1, 5), utc(2026, 1, 13)), (utc(2026, 7, 5), utc(2026, 7, 13))],
}


def random_expression(rng: random.Random) -> CronExpr:
    minute = rng.choice(
        [str(rng.randrange(60)), "0,30", "*/15", "*/20", "5-55/10", "*", "15,45", "59", "0"]
    )
    hour = rng.choice(
        [str(rng.choice([0, 1, 2, 3, 4, 12])) for _ in range(4)]
        + ["*", "*/2", "1-3", "0,2", "1,2,3", "2-4", "0-5/2"]
    )
    dom = rng.choice(["*"] * 6 + ["1-7", "*/2", "8", "28-31"])
    dow = rng.choice(["*"] * 6 + ["MON", "0", "SUN-TUE", "*/2", "1-5", "6,0"])
    return CronExpr.parse(f"{minute} {hour} {dom} * {dow}")


def test_engine_equals_oracle_for_seeded_random_expressions():
    rng = random.Random(2026)
    expressions = [random_expression(rng) for _ in range(30)]
    total = differ_wall_vixie = differ_wall_utc = 0
    for name, windows in WINDOWS.items():
        tz = get_zone(name)
        for start, end in windows:
            grid = build_grid(tz, start, end)
            for expr in expressions:
                lists = {}
                for semantics in SEMANTICS:
                    expected = oracle_fires_on_grid(expr, grid, semantics)
                    actual = fire_list(expr, tz, start, end, semantics)
                    assert actual == expected, (name, expr.text, semantics, start)
                    lists[semantics] = actual
                total += len(lists["wall"])
                differ_wall_vixie += lists["wall"] != lists["vixie"]
                differ_wall_utc += lists["wall"] != lists["utc"]
    # the comparison must exercise the shifts, not just agree on empty lists
    assert total > 2000
    assert differ_wall_vixie >= 8
    assert differ_wall_utc >= 100


def test_oracle_matches_a_hand_count_without_using_the_engine():
    ny = get_zone("America/New_York")
    start, end = utc(2026, 3, 8), utc(2026, 3, 9)
    wall = oracle_fires(CronExpr.parse("0,30 1-3 * * *"), ny, start, end, "wall")
    # local 01:00, 01:30 (EST) then 03:00, 03:30 (EDT); the whole 02:xx hour does not exist
    assert iso(wall) == [
        "2026-03-08T06:00Z",
        "2026-03-08T06:30Z",
        "2026-03-08T07:00Z",
        "2026-03-08T07:30Z",
    ]
    vixie = oracle_fires(CronExpr.parse("0,30 1-3 * * *"), ny, start, end, "vixie")
    assert vixie == wall  # 03:00 is already the first real minute after the gap: one run, not two


def test_oracle_vixie_collapses_two_gap_minutes_into_one_run():
    ny = get_zone("America/New_York")
    got = oracle_fires(
        CronExpr.parse("0,30 2 * * *"), ny, utc(2026, 3, 8), utc(2026, 3, 9), "vixie"
    )
    assert iso(got) == ["2026-03-08T07:00Z"]
    assert (
        fire_list(CronExpr.parse("0,30 2 * * *"), ny, utc(2026, 3, 8), utc(2026, 3, 9), "vixie")
        == got
    )


def test_oracle_window_starting_inside_the_repeated_hour_still_knows_it_is_the_second_pass():
    ny = get_zone("America/New_York")
    start, end = utc(2026, 11, 1, 6, 10), utc(2026, 11, 1, 8)  # 01:10 EST, second pass
    expr = CronExpr.parse("30 1 * * *")
    assert oracle_fires(expr, ny, start, end, "vixie") == []
    assert iso(oracle_fires(expr, ny, start, end, "wall")) == ["2026-11-01T06:30Z"]
    assert fire_list(expr, ny, start, end, "vixie") == []


@settings(max_examples=60, deadline=None, derandomize=True)
@given(
    zone=st.sampled_from(
        ["America/New_York", "Europe/London", "Australia/Lord_Howe", "Asia/Kolkata"]
    ),
    minutes=st.lists(st.integers(0, 59), min_size=1, max_size=3, unique=True),
    hours=st.lists(st.integers(0, 5), min_size=1, max_size=3, unique=True),
    star_minute=st.booleans(),
    star_hour=st.booleans(),
    offset_hours=st.integers(0, 40),
    semantics=st.sampled_from(SEMANTICS),
)
def test_property_engine_equals_oracle(
    zone, minutes, hours, star_minute, star_hour, offset_hours, semantics
):
    text = "{} {} * * *".format(
        "*/7" if star_minute else ",".join(map(str, minutes)),
        "*" if star_hour else ",".join(map(str, hours)),
    )
    expr = CronExpr.parse(text)
    tz = get_zone(zone)
    # a 4-day window sliding across the first transition of the year
    base = WINDOWS[zone][0][0]
    start = base + (utc(2026, 1, 1, 1) - utc(2026, 1, 1)) * offset_hours
    end = start + (utc(2026, 1, 5) - utc(2026, 1, 1))
    assert fire_list(expr, tz, start, end, semantics) == oracle_fires(
        expr, tz, start, end, semantics
    )

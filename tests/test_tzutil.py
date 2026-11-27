from datetime import timedelta

import pytest

from cronwarp.tzutil import UnknownZoneError, get_zone, transitions
from helpers import iso, utc


def test_new_york_2026_transitions():
    found = transitions("America/New_York", utc(2026, 1, 1), utc(2027, 1, 1))
    assert iso(t.instant for t in found) == ["2026-03-08T07:00Z", "2026-11-01T06:00Z"]
    spring, autumn = found
    assert spring.is_gap and spring.length == timedelta(hours=1)
    assert spring.wall_interval() == (
        spring.wall_interval()[0].replace(hour=2, minute=0),
        spring.wall_interval()[0].replace(hour=3, minute=0),
    )
    assert not autumn.is_gap
    low, high = autumn.wall_interval()
    assert (low.hour, high.hour, low.day) == (1, 2, 1)


def test_lord_howe_shift_is_thirty_minutes_and_located_to_the_minute():
    found = transitions("Australia/Lord_Howe", utc(2026, 1, 1), utc(2027, 1, 1))
    assert iso(t.instant for t in found) == ["2026-04-04T15:00Z", "2026-10-03T15:30Z"]
    assert all(t.length == timedelta(minutes=30) and t.is_short for t in found)


def test_zone_without_dst_has_no_transitions():
    assert transitions("Asia/Kolkata", utc(2026, 1, 1), utc(2027, 1, 1)) == ()
    assert transitions("UTC", utc(2026, 1, 1), utc(2027, 1, 1)) == ()


def test_samoa_date_line_jump_is_not_short():
    (jump,) = transitions("Pacific/Apia", utc(2011, 12, 1), utc(2012, 1, 31))
    assert jump.is_gap and jump.length == timedelta(hours=24) and not jump.is_short


def test_bounds_are_respected():
    assert transitions("America/New_York", utc(2026, 3, 8, 7, 1), utc(2026, 11, 1, 6)) == ()
    assert len(transitions("America/New_York", utc(2026, 3, 8, 7), utc(2026, 11, 1, 6, 1))) == 2


def test_unknown_zone():
    with pytest.raises(UnknownZoneError):
        get_zone("Mars/Olympus")

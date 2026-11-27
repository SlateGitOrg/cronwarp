from datetime import timedelta

from cronwarp import verify
from cronwarp.parse import parse_crontab
from cronwarp.verify import verify_fleet, windows_for
from helpers import iso, utc


def test_windows_surround_each_transition_and_merge():
    margin = timedelta(days=1)
    spans = windows_for("America/New_York", utc(2026, 1, 1), utc(2027, 1, 1), margin)
    assert [(iso([a])[0], iso([b])[0]) for a, b in spans] == [
        ("2026-03-07T07:00Z", "2026-03-09T07:00Z"),
        ("2026-10-31T06:00Z", "2026-11-02T06:00Z"),
    ]
    wide = windows_for("America/New_York", utc(2026, 1, 1), utc(2027, 1, 1), timedelta(days=200))
    assert len(wide) == 1  # the two windows touch and are merged


def test_zone_without_transitions_gets_one_window_at_the_start():
    spans = windows_for("Asia/Kolkata", utc(2026, 1, 1), utc(2027, 1, 1), timedelta(days=1))
    assert spans == [(utc(2026, 1, 1), utc(2026, 1, 3))]


def test_clean_fleet_verifies():
    jobs = parse_crontab("30 2 * * * /a\n*/20 1 * * * /b\n").entries
    results = verify_fleet(jobs, utc(2026, 1, 1), utc(2027, 1, 1), tz_default="America/New_York")
    assert len(results) == 6 and all(r.ok for r in results)
    assert sum(r.firings for r in results) > 40


def test_a_broken_engine_is_caught(monkeypatch):
    real = verify.fire_list

    def lossy(expr, tz, start, end, semantics):
        got = real(expr, tz, start, end, semantics)
        return got[:-1] if semantics == "vixie" and got else got

    monkeypatch.setattr(verify, "fire_list", lossy)
    jobs = parse_crontab("30 2 * * * /a\n").entries
    results = verify_fleet(jobs, utc(2026, 1, 1), utc(2027, 1, 1), tz_default="America/New_York")
    bad = [r for r in results if not r.ok]
    assert [r.semantics for r in bad] == ["vixie"]
    assert bad[0].mismatches

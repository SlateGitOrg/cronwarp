from dataclasses import replace
from datetime import timedelta

import pytest

from cronwarp.findings import AuditSettings, audit
from cronwarp.parse import parse_crontab
from helpers import utc

YEAR = (utc(2026, 1, 1), utc(2027, 1, 1))


def run_audit(text, semantics="vixie", runlog=None, **kwargs):
    jobs = parse_crontab(text, file="crontab").entries
    jobs = [replace(j, host="h1") for j in jobs]
    settings = AuditSettings(*YEAR, semantics, "America/New_York", **kwargs)
    return audit(jobs, settings, runlog)


def kinds(findings):
    return [(f.kind, f.line) for f in findings]


def test_fixed_job_in_the_gap_is_skipped_under_wall_and_shifted_under_vixie():
    assert kinds(run_audit("30 2 * * * /bin/x", "wall")) == [("DST_SKIPPED", 1)]
    found = run_audit("30 2 * * * /bin/x", "vixie")
    assert kinds(found) == [("DST_SHIFTED", 1)]
    assert found[0].examples[0].startswith("2026-03-08T07:00Z")
    assert found[0].severity == "medium"


def test_wildcard_minute_job_in_the_gap_is_skipped_even_under_vixie():
    assert kinds(run_audit("*/20 2 * * * /bin/x", "vixie")) == [("DST_SKIPPED", 1)]


def test_overlap_doubles_wall_but_vixie_keeps_a_fixed_job_single():
    assert kinds(run_audit("30 1 * * * /bin/x", "wall")) == [("DST_DOUBLED", 1)]
    assert run_audit("30 1 * * * /bin/x", "vixie") == []
    assert kinds(run_audit("*/20 1 * * * /bin/x", "vixie")) == [("DST_DOUBLED", 1)]


def test_utc_semantics_has_no_dst_findings():
    assert run_audit("30 2 * * *\n30 1 * * *\n".replace("\n", " /bin/x\n"), "utc") == []


def test_job_pinned_to_a_zone_without_dst_is_clean():
    text = "CRON_TZ=Asia/Kolkata\n30 2 * * * /bin/x\n30 1 * * * /bin/y\n"
    assert run_audit(text, "wall") == []
    assert run_audit("CRON_TZ=UTC\n30 2 * * * /bin/x\n", "wall") == []


def test_busy_jobs_are_not_reported_for_dst_events():
    assert run_audit("0 * * * * /bin/x", "wall") == []
    assert run_audit("*/15 1-3 * * * /bin/x", "wall") == []
    # ... unless the threshold is raised
    assert kinds(run_audit("*/15 1-3 * * * /bin/x", "wall", dst_max_runs=100))


def test_day_that_does_not_match_means_no_dst_event():
    # Sunday-only job: 2026-03-08 and 2026-11-01 are Sundays, a Monday-only one is untouched
    assert kinds(run_audit("30 2 * * SUN /bin/x", "wall")) == [("DST_SKIPPED", 1)]
    assert run_audit("30 2 * * MON /bin/x", "wall") == []


def test_dom_dow_or_reports_counts_and_examples():
    (finding,) = run_audit("0 9 1-7 * MON /bin/x", "wall")
    assert finding.kind == "DOM_DOW_OR" and finding.severity == "high"
    assert "fires on 124 days" in finding.message and "would fire on 12" in finding.message
    assert finding.examples[0] == "2026-01-12T14:00Z"  # a Monday that is not in 1-7


def test_dom_dow_or_ignores_star_steps():
    assert run_audit("0 9 1-7 * */2 /bin/x", "wall") == []
    assert run_audit("0 9 */2 * MON /bin/x", "wall") == []
    assert run_audit("0 9 1-7 * * /bin/x", "wall") == []


def test_never_fires():
    found = run_audit("0 0 31 4 * /bin/a\n0 0 30 2 * /bin/b\n0 0 29 2 * /bin/c\n")
    assert [(f.kind, f.line) for f in found] == [("NEVER_FIRES", 1), ("NEVER_FIRES", 2)]


def test_overlap_compares_p95_with_the_smallest_real_gap():
    text = "10 * * * * /bin/slow\n40 * * * * /bin/ok\n"
    slow = ["h1:crontab:1"]
    ok = ["h1:crontab:2"]
    runs = {slow[0]: [4200.0] * 20, ok[0]: [3000.0] * 20}
    assert kinds(run_audit(text, "wall", runlog=runs)) == [("OVERLAP", 1)]
    runs[ok[0]] = [3600.0] * 20  # exactly the gap counts
    assert kinds(run_audit(text, "wall", runlog=runs)) == [("OVERLAP", 1), ("OVERLAP", 2)]
    assert run_audit(text, "wall", runlog={slow[0]: [4200.0, 4200.0]}) == []  # too few samples


def test_overlap_uses_the_p95_not_the_maximum():
    runs = {"h1:crontab:1": [10.0] * 99 + [99999.0]}
    assert run_audit("10 * * * * /bin/x", "wall", runlog=runs) == []


def test_herd_groups_identical_job_sets_and_respects_threshold():
    lines = "\n".join(f"0 0 * * * /bin/j{i}" for i in range(10))
    (finding,) = run_audit(lines, "wall")
    assert finding.kind == "HERD" and len(finding.members) == 10
    assert "365 occasions" in finding.message
    assert run_audit(lines, "wall", herd_threshold=11) == []
    assert run_audit(lines + "\n", "wall", herd_threshold=10)[0].line == 1


def test_findings_are_in_a_stable_order():
    text = "0 0 31 4 * /bin/a\n30 2 * * * /bin/b\n0 9 1-7 * MON /bin/c\n"
    first = [f.to_dict() for f in run_audit(text, "wall")]
    assert first == [f.to_dict() for f in run_audit(text, "wall")]
    assert [f["kind"] for f in first] == ["DST_SKIPPED", "DOM_DOW_OR", "NEVER_FIRES"]


def test_reboot_entries_are_never_audited():
    assert run_audit("@reboot /bin/x\n", "wall") == []


@pytest.mark.parametrize("semantics", ["wall", "vixie", "utc"])
def test_window_outside_the_transitions_reports_no_dst(semantics):
    jobs = parse_crontab("30 2 * * * /bin/x\n").entries
    settings = AuditSettings(
        utc(2026, 6, 1), utc(2026, 6, 1) + timedelta(days=30), semantics, "America/New_York"
    )
    assert audit([replace(j, host="h") for j in jobs], settings, None) == []


def test_vixie_runs_that_collapse_into_an_existing_run_are_lost_not_shifted():
    found = run_audit("0,30 1-3 * * * /bin/x", "vixie")
    assert kinds(found) == [("DST_SKIPPED", 1)]
    assert "collapse" in found[0].message
    assert "03:00" in found[0].examples[0]


def test_vixie_two_gap_minutes_sharing_one_run_are_lost_not_shifted():
    found = run_audit("0,30 2 * * * /bin/x", "vixie")
    assert kinds(found) == [("DST_SKIPPED", 1)]
    assert "02:00, 02:30" in found[0].examples[0]


DST_SCHEDULES = [
    "30 2 * * *",
    "0,30 2 * * *",
    "0,30 1-3 * * *",
    "*/20 2 * * *",
    "*/20 1 * * *",
    "30 1 * * *",
    "15 1,2 * * *",
    "30 3 * * *",
    "30 4 * * *",
    "0 0 * * *",
]


@pytest.mark.parametrize("semantics", ["wall", "vixie"])
@pytest.mark.parametrize("zone", ["America/New_York", "Europe/London", "Australia/Lord_Howe"])
def test_dst_findings_are_the_same_from_the_engine_and_the_oracle(semantics, zone):
    """Each DST finding is read from a firing list, so engine and oracle must agree on it."""
    from cronwarp.findings import detect_dst
    from cronwarp.oracle import oracle_fires

    settings = AuditSettings(*YEAR, semantics, zone, dst_max_runs=100)
    for text in DST_SCHEDULES:
        job = replace(parse_crontab(f"{text} /bin/x", file="crontab").entries[0], host="h1")
        from_engine = detect_dst(job, settings)
        from_oracle = detect_dst(job, settings, fire_fn=oracle_fires)
        assert from_engine == from_oracle, (zone, semantics, text)


def test_dst_finding_matches_the_engine_firing_list_around_the_gap():
    from cronwarp.engine import fire_list
    from cronwarp.parse import parse_crontab as parse
    from cronwarp.tzutil import get_zone

    expr = parse("30 2 * * * /bin/x", file="c").entries[0].expr
    window = (utc(2026, 3, 8, 0), utc(2026, 3, 9, 0))
    tz = get_zone("America/New_York")
    assert fire_list(expr, tz, *window, "wall") == []
    assert fire_list(expr, tz, *window, "vixie") == [utc(2026, 3, 8, 7, 0)]


@pytest.mark.parametrize("text", ["0,30 1-3 * * * /bin/x", "0 2,3 * * * /bin/x"])
def test_wall_gap_runs_are_skipped_and_nothing_collapses(text):
    found = [
        f for f in run_audit(text, "wall") if f.kind.startswith("DST_S")
    ]  # DOUBLED is real too
    assert kinds(found) == [("DST_SKIPPED", 1)]
    assert found[0].message == "the run for a wall time in the gap is lost"
    assert "collapse" not in found[0].message
    assert "share" not in found[0].examples[0]

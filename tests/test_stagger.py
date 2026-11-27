import json
from dataclasses import replace

from cronwarp.fleet import load_inventory
from cronwarp.parse import parse_crontab
from cronwarp.stagger import _Placed, measure, plan_stagger
from helpers import utc

WEEK = (utc(2026, 6, 1), utc(2026, 6, 8))


def plan(fleet, runlog, inventory, window=20, everything=False, **kwargs):
    flags = load_inventory(inventory)
    return plan_stagger(
        fleet.jobs,
        {job for job, on in flags.items() if on},
        runlog,
        window=window,
        start=WEEK[0],
        end=WEEK[1],
        semantics="vixie",
        tz_default="America/New_York",
        scope=None if everything else set(flags),
        **kwargs,
    )


def test_measure_counts_half_open_intervals():
    assert measure([]).peak_concurrency == 0
    touching = [(0.0, 60.0), (60.0, 120.0)]
    assert measure(touching).peak_concurrency == 1
    stacked = [(0.0, 90.0), (60.0, 120.0), (60.0, 61.0)]
    peaks = measure(stacked)
    assert (peaks.peak_concurrency, peaks.busiest_start_minute) == (3, 2)


def test_local_peak_counts_the_candidate_and_neighbours():
    placed = _Placed()
    placed.add([(0.0, 100.0), (50.0, 150.0)])
    assert placed.local_peak([(60.0, 70.0)]) == 3
    assert placed.local_peak([(120.0, 130.0)]) == 2
    assert placed.local_peak([(200.0, 210.0)]) == 1


def test_herd_of_24_drops_to_the_four_pinned_jobs(fleet, runlog, fleet_dir, synth):
    report = plan(fleet, runlog, fleet_dir / "inventory.yaml")
    assert report.before.busiest_start_minute == 24
    assert report.after.busiest_start_minute == 4
    assert report.before.peak_concurrency == 24
    assert report.after.peak_concurrency < report.before.peak_concurrency
    assert len(report.proposals) == 20
    assert not report.unmovable
    moved = {p.job_id for p in report.proposals}
    assert moved == {p.job_id for p in synth.by_role("herd")}
    for proposal in report.proposals:
        assert 1 <= proposal.offset <= 20  # minute 0 cannot go negative without changing the hour
        assert proposal.new_schedule == f"{proposal.new_minute} 0 * * *"
    assert sorted(p.offset for p in report.proposals) == list(range(1, 21))


def test_stagger_is_deterministic(fleet, runlog, fleet_dir):
    inventory = fleet_dir / "inventory.yaml"
    first = json.dumps(plan(fleet, runlog, inventory).to_dict())
    assert first == json.dumps(plan(fleet, runlog, inventory).to_dict())


def test_smaller_window_limits_moves(fleet, runlog, fleet_dir):
    report = plan(fleet, runlog, fleet_dir / "inventory.yaml", window=5)
    assert all(abs(p.offset) <= 5 for p in report.proposals)
    assert report.after.busiest_start_minute >= 4


def jobs_from(text):
    return [replace(e, host="h") for e in parse_crontab(text).entries]


def test_ties_go_to_the_smallest_offset_then_job_id():
    jobs = jobs_from("0 0 * * * /a\n0 0 * * * /b\n0 0 * * * /pinned\n")
    ids = [j.job_id for j in jobs]
    runs = {i: [60.0] * 10 for i in ids}
    report = plan_stagger(
        jobs,
        set(ids[:2]),
        runs,
        window=10,
        start=WEEK[0],
        end=WEEK[1],
        semantics="wall",
        tz_default="UTC",
    )
    # the pinned job holds minute 0 for 60 s; /a takes minute 1 (offset 0 would stack), /b minute 2
    assert [(p.job_id, p.new_minute) for p in report.proposals] == [(ids[0], 1), (ids[1], 2)]
    assert (report.before.peak_concurrency, report.after.peak_concurrency) == (3, 1)


def test_longest_job_is_placed_first():
    jobs = jobs_from("0 0 * * * /short\n0 0 * * * /long\n")
    ids = [j.job_id for j in jobs]
    runs = {ids[0]: [30.0] * 10, ids[1]: [600.0] * 10}
    report = plan_stagger(
        jobs, set(ids), runs, window=15, start=WEEK[0], end=WEEK[1],
        semantics="wall", tz_default="UTC",
    )  # fmt: skip
    # The 10 minute job is placed first and keeps minute 0; the 30 second job then moves to
    # minute 10, the first slot where it no longer overlaps it. Placing the short one first
    # would have moved the long one instead.
    assert [(p.job_id, p.new_minute) for p in report.proposals] == [(ids[0], 10)]


def test_minute_stays_inside_the_hour_and_non_numeric_minutes_are_unmovable():
    jobs = jobs_from("59 3 * * * /late\n59 3 * * * /late2\n*/10 3 * * * /stepped\n")
    ids = [j.job_id for j in jobs]
    report = plan_stagger(
        jobs, set(ids), {i: [60.0] * 5 for i in ids}, window=10, start=WEEK[0], end=WEEK[1],
        semantics="wall", tz_default="UTC",
    )  # fmt: skip
    assert report.unmovable == ((ids[2], "minute field is not a single number"),)
    assert all(0 <= p.new_minute <= 59 for p in report.proposals)
    assert [p.new_minute for p in report.proposals] == [58]  # first stays, second steps back one


def test_jobs_outside_the_scope_are_ignored_unless_requested(fleet, runlog, fleet_dir):
    inventory = fleet_dir / "inventory.yaml"
    scoped = plan(fleet, runlog, inventory)
    everything = plan(fleet, runlog, inventory, everything=True)
    assert everything.before.peak_concurrency > scoped.before.peak_concurrency

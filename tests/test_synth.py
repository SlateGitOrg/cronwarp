from collections import Counter

from cronwarp.runlog import load_runlog, p95
from cronwarp.synth import HOSTS, generate, write_fleet


def test_same_seed_gives_byte_identical_output_and_other_seeds_differ():
    a, b, c = generate(7), generate(7), generate(8)
    assert (
        a.files == b.files and a.runlog_csv == b.runlog_csv and a.inventory_yaml == b.inventory_yaml
    )
    assert a.files != c.files


def test_fleet_shape(synth, fleet):
    assert synth.entry_count == 120 == len(fleet.jobs)
    assert fleet.hosts == sorted(HOSTS)
    assert not fleet.errors
    assert sorted(synth.files) == [
        "batch-nyc-1/crontabs/settle",
        "batch-nyc-2/cron.d/reports",
        "batch-nyc-2/crontab",
        "lon-1/crontabs/ops",
    ]
    zones = Counter(job.tz for job in fleet.jobs)
    assert set(zones) == {None, "UTC", "Europe/London", "America/New_York"}


def test_planted_roles_and_counts(synth):
    roles = Counter(p.role for p in synth.planted)
    assert roles == {
        "dst_gap_fixed": 3,
        "dst_overlap_fixed": 2,
        "dst_overlap_wild": 1,
        "dst_london": 1,
        "dom_dow": 2,
        "never": 2,
        "overlap": 1,
        "no_overlap": 1,
        "herd": 20,
        "herd_pinned": 4,
    }


def test_planted_line_numbers_point_at_the_planted_schedules(synth, fleet):
    by_id = {job.job_id: job for job in fleet.jobs}
    expected = {
        "dst_gap_fixed": {"30 2 * * *", "0 2 * * *", "45 2 * * *"},
        "dst_overlap_fixed": {"30 1 * * *", "15 1 * * *"},
        "dst_overlap_wild": {"*/20 1 * * *"},
        "dst_london": {"30 1 * * *"},
        "dom_dow": {"0 9 1-7 * MON", "15 6 8-14 * 0"},
        "never": {"0 0 31 4 *", "0 0 30 2 *"},
        "overlap": {"10 * * * *"},
        "no_overlap": {"40 * * * *"},
        "herd": {"0 0 * * *"},
        "herd_pinned": {"0 0 * * *"},
    }
    for planted in synth.planted:
        assert by_id[planted.job_id].schedule_text in expected[planted.role]
    london = by_id[synth.by_role("dst_london")[0].job_id]
    assert (london.host, london.tz) == ("lon-1", "Europe/London")


def test_background_entries_respect_the_documented_rules(synth, fleet):
    planted_ids = {p.job_id for p in synth.planted}
    background = [j for j in fleet.scheduled if j.job_id not in planted_ids]
    assert len(background) >= 75
    for job in background:
        expr = job.expr
        assert 0 not in expr.minutes, job.job_id
        assert not (expr.fixed_time and {1, 2} & set(expr.hours)), job.job_id
        assert expr.dom_star or expr.dow_star, job.job_id


def test_runlog_p95_matches_the_planted_targets(synth, tmp_path):
    write_fleet(synth, tmp_path)
    durations = load_runlog(tmp_path / "runlog.csv")
    slow = synth.by_role("overlap")[0].job_id
    fast = synth.by_role("no_overlap")[0].job_id
    assert abs(p95(durations[slow]) - 4200) <= 1
    assert abs(p95(durations[fast]) - 3000) <= 1
    herd = [p.job_id for p in synth.by_role("herd", "herd_pinned")]
    assert all(20 <= p95(durations[j]) <= 60 for j in herd)
    never = [p.job_id for p in synth.by_role("never")]
    assert not any(j in durations for j in never)
    assert len(durations) >= 100


def test_inventory_has_twenty_staggerable_and_four_pinned(synth):
    import yaml

    jobs = yaml.safe_load(synth.inventory_yaml)["jobs"]
    assert Counter(item["staggerable"] for item in jobs) == {True: 20, False: 4}
    herd = {p.job_id for p in synth.by_role("herd", "herd_pinned")}
    assert {item["id"] for item in jobs} == herd

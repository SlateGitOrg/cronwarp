import pytest

from cronwarp.fleet import InventoryError, load_fleet, load_inventory
from cronwarp.runlog import RunlogError, load_runlog, p95, percentile


def test_percentile_is_nearest_rank():
    data = list(range(1, 101))
    assert percentile(data, 0.95) == 95
    assert p95([5, 1, 3]) == 5
    assert p95([7]) == 7
    assert percentile([1, 2, 3, 4], 0.5) == 2
    with pytest.raises(ValueError):
        p95([])


def test_runlog_reads_durations_per_job(tmp_path):
    path = tmp_path / "runs.csv"
    path.write_text("job,duration_seconds\na:f:1,10\na:f:1,12.5\nb:f:2,3\n")
    assert load_runlog(path) == {"a:f:1": [10.0, 12.5], "b:f:2": [3.0]}


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("job,seconds\na,1\n", "expected columns"),
        ("job,duration_seconds\na,fast\n", "bad duration"),
        ("job,duration_seconds\na,-1\n", "negative"),
    ],
)
def test_runlog_errors(tmp_path, body, fragment):
    path = tmp_path / "runs.csv"
    path.write_text(body)
    with pytest.raises(RunlogError, match=fragment):
        load_runlog(path)


def test_fleet_layout_hosts_files_and_job_ids(tmp_path):
    (tmp_path / "web-1" / "cron.d").mkdir(parents=True)
    (tmp_path / "web-1" / "crontabs").mkdir()
    (tmp_path / "web-1" / "crontab").write_text("0 1 * * * root /bin/a\n")
    (tmp_path / "web-1" / "cron.d" / "extra").write_text("# c\n5 2 * * * www /bin/b\n")
    (tmp_path / "web-1" / "crontabs" / "deploy").write_text("@reboot /bin/c\n61 * * * * /bin/bad\n")
    (tmp_path / "notes.txt").write_text("ignored")
    fleet = load_fleet(tmp_path)
    assert [j.job_id for j in fleet.jobs] == [
        "web-1:crontab:1",
        "web-1:cron.d/extra:2",
        "web-1:crontabs/deploy:1",
    ]
    assert [j.user for j in fleet.jobs] == ["root", "www", None]
    assert len(fleet.scheduled) == 2
    assert [(str(e).split(":")[0], e.line, e.field) for e in fleet.errors] == [
        ("web-1/crontabs/deploy", 2, "minute")
    ]
    assert fleet.hosts == ["web-1"]


def test_fleet_needs_a_directory(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_fleet(tmp_path / "missing")


def test_inventory_loading_and_errors(tmp_path):
    ok = tmp_path / "inv.yaml"
    ok.write_text("jobs:\n  - id: a:f:1\n    staggerable: true\n  - id: b:f:2\n")
    assert load_inventory(ok) == {"a:f:1": True, "b:f:2": False}
    bad = tmp_path / "bad.yaml"
    bad.write_text("jobs: nope\n")
    with pytest.raises(InventoryError, match="'jobs' list"):
        load_inventory(bad)
    bad.write_text("jobs:\n  - staggerable: true\n")
    with pytest.raises(InventoryError, match="needs an 'id'"):
        load_inventory(bad)

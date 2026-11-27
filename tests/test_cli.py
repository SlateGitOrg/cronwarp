import json

import pytest
from typer.testing import CliRunner

from cronwarp.cli import app, parse_instant
from helpers import clean, utc

runner = CliRunner()
YEAR = ["--from", "2026-01-01", "--to", "2027-01-01"]


def invoke(*args):
    result = runner.invoke(app, [str(a) for a in args])
    return result, clean(result.output)


def test_next_under_wall_and_vixie_across_the_spring_gap():
    base = ["next", "30 2 * * *", "--tz", "America/New_York", "--from", "2026-03-07", "--n", "3"]
    wall, text = invoke(*base, "--semantics", "wall")
    assert wall.exit_code == 0
    assert text == (
        "2026-03-07T07:30:00Z 2026-03-07 02:30 EST "
        "2026-03-09T06:30:00Z 2026-03-09 02:30 EDT "
        "2026-03-10T06:30:00Z 2026-03-10 02:30 EDT"
    )
    vixie, text = invoke(*base, "--semantics", "vixie")
    assert vixie.exit_code == 0
    assert "2026-03-08T07:00:00Z 2026-03-08 03:00 EDT" in text


def test_next_utc_semantics_ignores_the_zone():
    _, text = invoke("next", "30 2 * * *", "--tz", "America/New_York", "--from", "2026-03-07",
                     "--n", "2", "--semantics", "utc")  # fmt: skip
    assert (
        text
        == "2026-03-07T02:30:00Z 2026-03-07 02:30 UTC 2026-03-08T02:30:00Z 2026-03-08 02:30 UTC"
    )


def test_next_accepts_macros_and_reports_bad_input():
    result, text = invoke("next", "@daily", "--from", "2026-06-01T12:00:00Z", "--n", "1")
    assert result.exit_code == 0 and text.startswith("2026-06-02T00:00:00Z")
    bad, text = invoke("next", "61 * * * *", "--from", "2026-06-01")
    assert bad.exit_code == 2 and "field 'minute'" in text
    bad, text = invoke("next", "* * * * *", "--tz", "Mars/Olympus", "--from", "2026-06-01")
    assert bad.exit_code == 2 and "unknown time zone" in text
    bad, _ = invoke("next", "* * * * *", "--from", "yesterday")
    assert bad.exit_code != 0


def test_audit_json_matches_the_planted_findings(fleet_dir):
    result, _ = invoke("audit", fleet_dir, *YEAR, "--format", "json")
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["semantics"] == "vixie" and data["jobs"] == 120
    assert data["summary"] == {
        "DST_SHIFTED": 4,
        "DST_DOUBLED": 1,
        "DOM_DOW_OR": 2,
        "NEVER_FIRES": 2,
        "OVERLAP": 1,
        "HERD": 1,
    }
    first = data["findings"][0]
    assert (first["kind"], first["host"], first["file"], first["line"]) == (
        "DST_SHIFTED",
        "batch-nyc-1",
        "crontabs/settle",
        6,
    )


def test_audit_table_groups_by_kind(fleet_dir):
    result, text = invoke("audit", fleet_dir, *YEAR, "--semantics", "wall")
    assert result.exit_code == 0
    assert "semantics=wall" in text and "120 entries (119 scheduled, 1 @reboot)" in text
    assert "DST_SKIPPED high (4)" in text and "DST_DOUBLED high (4)" in text
    assert (
        "batch-nyc-1:crontabs/settle:6 30 2 * * * America/New_York e.g. 2026-03-08T07:00Z" in text
    )
    assert text.endswith(
        "summary: DST_SKIPPED=4, DST_DOUBLED=4, DOM_DOW_OR=2, NEVER_FIRES=2, OVERLAP=1, HERD=1"
    )
    kinds = [w for w in text.split() if w in ("DST_SKIPPED", "DST_DOUBLED", "DOM_DOW_OR", "HERD")]
    assert kinds.index("DST_SKIPPED") < kinds.index("DST_DOUBLED") < kinds.index("DOM_DOW_OR")


def test_audit_markdown(fleet_dir):
    result, _ = invoke("audit", fleet_dir, *YEAR, "--format", "md")
    assert result.exit_code == 0
    assert "## DST_SHIFTED (4, medium)" in result.output
    assert "| `batch-nyc-1:crontabs/settle:14` | `0 9 1-7 * MON` |" in result.output


def test_audit_fail_on_sets_the_exit_code(fleet_dir):
    assert invoke("audit", fleet_dir, *YEAR, "--fail-on", "high")[0].exit_code == 1
    assert invoke("audit", fleet_dir, *YEAR, "--fail-on", "none")[0].exit_code == 0


def test_audit_reports_parse_errors_and_exits_2(tmp_path):
    host = tmp_path / "h" / "crontabs"
    host.mkdir(parents=True)
    (host / "ops").write_text("0 0 * * * ok\n61 * * * * bad\n")
    result, text = invoke("audit", tmp_path, *YEAR, "--format", "json")
    assert result.exit_code == 2
    assert "h/crontabs/ops:2: field 'minute'" in text


def test_audit_input_errors(tmp_path):
    missing, text = invoke("audit", tmp_path / "nope")
    assert missing.exit_code == 2 and "not a directory" in text
    backwards, text = invoke("audit", tmp_path, "--from", "2026-02-01", "--to", "2026-01-01")
    assert backwards.exit_code == 2 and "--to must be after --from" in text
    zone, text = invoke("audit", tmp_path, "--tz-default", "Nowhere/Land")
    assert zone.exit_code == 2 and "unknown time zone" in text


def test_audit_default_window_uses_the_injected_clock(fleet_dir, monkeypatch):
    monkeypatch.setattr("cronwarp.cli.utc_now", lambda: utc(2026, 1, 1, 13, 45))
    result, _ = invoke("audit", fleet_dir, "--format", "json")
    assert json.loads(result.output)["window"] == {"from": "2026-01-01", "to": "2027-01-01"}


def test_stagger_command(fleet_dir):
    result, text = invoke("stagger", fleet_dir, "--from", "2026-06-01", "--to", "2026-06-08")
    assert result.exit_code == 0
    assert "busiest start minute 24 -> 4 starts" in text
    assert "peak running jobs 24 -> 4" in text
    assert "moved 20 jobs" in text
    as_json, _ = invoke("stagger", fleet_dir, "--from", "2026-06-01", "--to", "2026-06-08",
                        "--format", "json", "--window", "5")  # fmt: skip
    data = json.loads(as_json.output)
    assert all(abs(p["offset_minutes"]) <= 5 for p in data["proposals"])


def test_stagger_requires_an_inventory(tmp_path):
    (tmp_path / "h" / "crontabs").mkdir(parents=True)
    (tmp_path / "h" / "crontabs" / "ops").write_text("0 0 * * * x\n")
    result, text = invoke("stagger", tmp_path, "--from", "2026-06-01")
    assert result.exit_code == 2 and "inventory" in text


def test_verify_command(fleet_dir):
    result, text = invoke("verify", fleet_dir, *YEAR)
    assert result.exit_code == 0
    assert "119 jobs x 3 semantics" in text
    assert text.endswith("engine and oracle agree on every firing")
    one, text = invoke("verify", fleet_dir, *YEAR, "--semantics", "wall")
    assert one.exit_code == 0 and "1 semantics (wall)" in text


def test_demo_writes_the_fleet_and_prints_both_reports(tmp_path):
    out = tmp_path / "demo"
    result, text = invoke("demo", "--out", out)
    assert result.exit_code == 0
    assert text.startswith(f"wrote 120 entries on 3 hosts to {out} (seed 7)")
    assert (out / "batch-nyc-1" / "crontabs" / "settle").is_file()
    assert (
        "summary: DST_SHIFTED=4, DST_DOUBLED=1, DOM_DOW_OR=2, NEVER_FIRES=2, OVERLAP=1, HERD=1"
        in text
    )
    assert "busiest start minute 24 -> 4 starts" in text


def test_version_flag():
    result, text = invoke("--version")
    assert result.exit_code == 0 and text.startswith("cronwarp 0.1.0")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-03-08", utc(2026, 3, 8)),
        ("2026-03-08T07:00:00Z", utc(2026, 3, 8, 7)),
        ("2026-03-08T03:00:00-04:00", utc(2026, 3, 8, 7)),
        ("2026-03-08T07:30", utc(2026, 3, 8, 7, 30)),
    ],
)
def test_parse_instant(text, expected):
    assert parse_instant(text) == expected


def test_runlog_option_errors(fleet_dir, tmp_path):
    missing, text = invoke("audit", fleet_dir, *YEAR, "--runlog", tmp_path / "none.csv")
    assert missing.exit_code == 2 and "does not exist" in text
    broken = tmp_path / "broken.csv"
    broken.write_text("a,b\n1,2\n")
    result, text = invoke("audit", fleet_dir, *YEAR, "--runlog", broken)
    assert result.exit_code == 2 and "expected columns job,duration_seconds" in text

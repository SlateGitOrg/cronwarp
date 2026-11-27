"""The audit of the synthetic fleet recovers exactly what was planted."""

from collections import Counter

from helpers import iso  # noqa: F401


def locations(findings, kind):
    return sorted(f.location for f in findings if f.kind == kind)


def ids(synth, *roles):
    return sorted(p.job_id for p in synth.by_role(*roles))


def test_vixie_counts_and_locations(audits, synth):
    found = audits["vixie"]
    assert Counter(f.kind for f in found) == {
        "DST_SHIFTED": 4,
        "DST_DOUBLED": 1,
        "DOM_DOW_OR": 2,
        "NEVER_FIRES": 2,
        "OVERLAP": 1,
        "HERD": 1,
    }
    assert locations(found, "DST_SHIFTED") == ids(synth, "dst_gap_fixed", "dst_london")
    assert locations(found, "DST_DOUBLED") == ids(synth, "dst_overlap_wild")
    assert locations(found, "DOM_DOW_OR") == ids(synth, "dom_dow")
    assert locations(found, "NEVER_FIRES") == ids(synth, "never")
    assert locations(found, "OVERLAP") == ids(synth, "overlap")


def test_wall_counts_and_locations(audits, synth):
    found = audits["wall"]
    assert Counter(f.kind for f in found) == {
        "DST_SKIPPED": 4,
        "DST_DOUBLED": 4,
        "DOM_DOW_OR": 2,
        "NEVER_FIRES": 2,
        "OVERLAP": 1,
        "HERD": 1,
    }
    assert locations(found, "DST_SKIPPED") == ids(synth, "dst_gap_fixed", "dst_london")
    assert locations(found, "DST_DOUBLED") == ids(
        synth, "dst_overlap_fixed", "dst_overlap_wild", "dst_london"
    )


def test_utc_semantics_only_has_the_calendar_findings(audits):
    assert Counter(f.kind for f in audits["utc"]) == {
        "DOM_DOW_OR": 2,
        "NEVER_FIRES": 2,
        "OVERLAP": 1,
        "HERD": 1,
    }


def test_nothing_but_the_planted_entries_is_high_severity(audits, synth):
    planted = {p.job_id for p in synth.planted}
    for semantics, found in audits.items():
        high = [f for f in found if f.severity == "high"]
        assert high, semantics
        assert {f.location for f in high} <= planted, semantics


def test_no_overlap_finding_for_the_fifty_minute_job(audits, synth):
    quiet = synth.by_role("no_overlap")[0].job_id
    assert all(f.location != quiet for f in audits["vixie"])


def test_herd_members_are_the_24_midnight_jobs(audits, synth):
    (herd,) = [f for f in audits["vixie"] if f.kind == "HERD"]
    assert list(herd.members) == ids(synth, "herd", "herd_pinned")
    assert len(herd.members) == 24
    assert herd.examples[0] == "2026-01-01T05:00Z"
    assert "365 occasions" in herd.message


def test_known_locations_and_examples(audits):
    shifted = {f.location: f for f in audits["vixie"] if f.kind == "DST_SHIFTED"}
    assert shifted["batch-nyc-1:crontabs/settle:6"].schedule == "30 2 * * *"
    assert shifted["batch-nyc-1:crontabs/settle:6"].examples[0].startswith("2026-03-08T07:00Z")
    assert shifted["lon-1:crontabs/ops:3"].examples[0].startswith("2026-03-29T01:00Z")
    doubled = [f for f in audits["vixie"] if f.kind == "DST_DOUBLED"][0]
    assert doubled.location == "batch-nyc-1:crontabs/settle:11"
    assert doubled.examples[0].startswith("2026-11-01T05:00Z and 2026-11-01T06:00Z")
    london_doubled = [f for f in audits["wall"] if f.kind == "DST_DOUBLED" and f.host == "lon-1"][0]
    assert london_doubled.examples[0].startswith("2026-10-25T00:30Z and 2026-10-25T01:30Z")

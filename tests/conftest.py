import pytest

from cronwarp.findings import AuditSettings, audit
from cronwarp.fleet import load_fleet
from cronwarp.runlog import load_runlog
from cronwarp.synth import generate, write_fleet
from helpers import utc


@pytest.fixture(scope="session")
def synth():
    return generate(7)


@pytest.fixture(scope="session")
def fleet_dir(tmp_path_factory, synth):
    root = tmp_path_factory.mktemp("fleet")
    write_fleet(synth, root)
    return root


@pytest.fixture(scope="session")
def fleet(fleet_dir):
    return load_fleet(fleet_dir)


@pytest.fixture(scope="session")
def runlog(fleet_dir):
    return load_runlog(fleet_dir / "runlog.csv")


@pytest.fixture(scope="session")
def audits(fleet, runlog):
    """Audit of the synthetic fleet for the whole of 2026 under each semantics."""
    result = {}
    for semantics in ("utc", "wall", "vixie"):
        settings = AuditSettings(utc(2026, 1, 1), utc(2027, 1, 1), semantics, "America/New_York")
        result[semantics] = audit(fleet.jobs, settings, runlog)
    return result

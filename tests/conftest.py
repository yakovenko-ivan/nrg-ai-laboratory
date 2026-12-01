"""Portable default collection; no model, native executable or historical host replay."""
import hashlib, json, tempfile
from pathlib import Path
from nrg_control import pr_authority

PROFILES = {
    "historical-replay": {"test_oc5b_local_development.py"},
    "native-replay": {"test_nrg_mission_real_execution.py", "test_nrg_mission_reference.py"},
    "live-model": {"test_nrg_control_rpc_roundtrip.py"},
}
OPTIONAL_TESTS = {
    ("test_g3c_c2_history_integration.py", "test_both_read_paths_accept_the_actual_g3c_histories"): "historical-replay",
    ("test_implicit_fortran_exponents.py", "test_both_readers_and_profile_replay_the_archived_i7c_case"): "historical-replay",
    ("test_campaign_generator_0d_chemistry_compat.py", "test_real_keromnes_resources_resolve_from_configured_laboratory"): "local-resources",
}


def pytest_addoption(parser):
    for profile in (*PROFILES, "local-resources"):
        parser.addoption("--" + profile, action="store_true", help=f"Opt in to {profile}; separate scoped execution authority is required")


def pytest_ignore_collect(collection_path, config):
    for profile, names in PROFILES.items():
        if collection_path.name in names and not config.getoption("--" + profile):
            return True
    return None


def pytest_configure(config):
    # Only synthetic GitHub API doubles use this test-scoped identity.
    raw = json.dumps({"schema":"nrg-control-identity/1", "repository":"example-owner/control-fixture", "repository_id":987654321, "principal_login":"example-owner", "principal_id":987654322}).encode()
    with tempfile.TemporaryDirectory() as d:
        p = Path(d)/"identity.json"; p.write_bytes(raw)
        pr_authority.configure_identity(p, hashlib.sha256(raw).hexdigest())


def pytest_collection_modifyitems(config, items):
    import pytest
    for item in items:
        for profile, names in PROFILES.items():
            if Path(item.path).name in names and not config.getoption("--" + profile):
                raise pytest.UsageError(f"{item.path.name} requires --{profile} and separate scoped authority")
        profile = OPTIONAL_TESTS.get((Path(item.path).name, item.name))
        if profile and not config.getoption("--" + profile):
            item.add_marker(pytest.mark.skip(reason=f"optional profile --{profile} not selected"))

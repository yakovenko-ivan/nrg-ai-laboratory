"""Offline dependency reconstruction and the actual Development dispatcher."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys

import pytest
from nrg_control import offline_env as oe


@pytest.fixture(scope="session")
def source_hashes():
    site = Path(pytest.__file__).resolve().parent.parent
    hashes = {}
    for root in sorted(site.iterdir()):
        if root.name not in oe.ROOTS and not oe.DIST.fullmatch(root.name):
            continue
        for path in ([root] if root.is_file() else root.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                name = path.relative_to(site).as_posix()
                oe.member(name)
                hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return site, hashes


@pytest.fixture
def offline_factory(tmp_path, source_hashes):
    site, hashes = source_hashes
    target = tmp_path / "trusted-dependencies"
    pin = oe.create_snapshot(site=site, hashes=hashes, destination=target,
                             python=Path(sys.executable), pytest_version=pytest.__version__)
    return oe.OfflineVenvFactory(target, pin, pytest_version=pytest.__version__)


def test_real_offline_pytest_and_recreation(tmp_path, offline_factory, monkeypatch):
    import shutil
    child = tmp_path / "child"
    child.mkdir()
    (child / "test_example.py").write_text("def test_value():\n    assert 2 + 2 == 4\n")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--not-a-real-option")
    monkeypatch.setenv("GITHUB_TOKEN", "fixture-secret")
    assert "PYTEST_ADDOPTS" not in oe.test_environment()
    assert "GITHUB_TOKEN" not in oe.test_environment()
    for _ in range(2):
        python = offline_factory(child, sys.executable)
        result = subprocess.run([str(python), "-m", "pytest", "-q", "test_example.py"],
                                cwd=child, env=oe.test_environment(), capture_output=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        offline_factory.verify(child, python)
        shutil.rmtree(child / ".venv")


def test_manifest_mismatch(offline_factory):
    with pytest.raises(oe.OfflineEnvironmentError, match="manifest digest"):
        oe.OfflineVenvFactory(offline_factory.snapshot, "0" * 64, pytest_version=pytest.__version__)


def test_dependency_drift_refused(tmp_path, offline_factory):
    child = tmp_path / "child"
    child.mkdir()
    path = offline_factory.snapshot / "files/pytest/__init__.py"
    path.chmod(0o644)
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(oe.OfflineEnvironmentError, match="nonregular or oversized|dependency drift"):
        offline_factory(child, sys.executable)


def test_dependency_symlink_and_fifo_refused(tmp_path):
    p = tmp_path / "fifo"
    os.mkfifo(p)
    with pytest.raises(oe.OfflineEnvironmentError, match="nonregular"):
        oe.read_regular(p, 32)
    link = tmp_path / "link"
    link.symlink_to(p)
    with pytest.raises(oe.OfflineEnvironmentError, match="symlink"):
        oe.read_regular(link, 32)


@pytest.mark.parametrize("name", ["../pytest/a.py", "pytest/a.pth", "pytest/a.so", "pytest/a/../b.py", "pytest\\x.py", "sitecustomize.py"])
def test_unsafe_inventory_refused(name):
    with pytest.raises(oe.OfflineEnvironmentError):
        oe.member(name)


def test_deadline_and_no_overwrite(tmp_path, offline_factory):
    child = tmp_path / "child"
    child.mkdir()
    with pytest.raises(oe.OfflineEnvironmentError, match="deadline"):
        offline_factory(child, sys.executable, remaining=lambda _: 0.0)
    assert not (child / ".venv").exists()
    (child / ".venv").mkdir()
    with pytest.raises(oe.OfflineEnvironmentError, match="already exists"):
        offline_factory(child, sys.executable)


def test_test_mutation_of_dependency_is_detected(tmp_path, offline_factory):
    child = tmp_path / "child"
    child.mkdir()
    python = offline_factory(child, sys.executable)
    site = child / ".venv/lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    (site / "sitecustomize.py").write_text("# unapproved\n")
    with pytest.raises(oe.OfflineEnvironmentError, match="unexpected installed"):
        offline_factory.verify(child, python)


def test_actual_strict_receiver_uses_offline_factory(tmp_path, offline_factory, monkeypatch):
    import test_operational_acceptance_authority as a
    # The existing full dispatcher fixture injects its venv factory. Here the
    # real offline provisioner replaces it; Git, ledger, tests, commit, custody
    # and role process remain real, with only model/API fixture doubles.
    monkeypatch.setattr(a.f, "_make_test_venv", offline_factory)
    remote_root = tmp_path / "remote-root"
    remote_root.mkdir()
    remote = a.f.make_control_remote(remote_root)
    lane = tmp_path / "lane"
    lane.mkdir()
    grant, result, _ = a._new_case(lane, remote, "offline-real-1234567890", a.c.TEST_BODY, deadline=60.)
    assert result["jobs"][0]["accepted"], result
    assert result["jobs"][0]["result_commit"]


def test_git_budget_is_applied_and_context_is_restored(tmp_path, monkeypatch):
    from nrg_control import supervisor as sup
    observed = []
    real = subprocess.run
    def capture(*args, **kwargs):
        observed.append(kwargs["timeout"])
        return real(*args, **kwargs)
    monkeypatch.setattr(sup.subprocess, "run", capture)
    token = sup._EXECUTION_BUDGET.set(lambda phase: 1.0)
    try:
        sup._git(tmp_path, "--version", timeout=60)
    finally:
        sup._EXECUTION_BUDGET.reset(token)
    sup._git(tmp_path, "--version", timeout=60)
    assert observed == [1.0, 60]


def test_expired_git_budget_refuses_process(tmp_path, monkeypatch):
    from nrg_control import supervisor as sup
    def never(*args, **kwargs):
        pytest.fail("Git was started after deadline")
    def expired(phase):
        raise sup.SafetyStop("test deadline expired")
    monkeypatch.setattr(sup.subprocess, "run", never)
    token = sup._EXECUTION_BUDGET.set(expired)
    try:
        with pytest.raises(sup.SafetyStop, match="test deadline expired"):
            sup._git(tmp_path, "--version")
    finally:
        sup._EXECUTION_BUDGET.reset(token)


def test_local_scope_and_protected_catalog_are_mandatory_when_installed(tmp_path):
    from nrg_control import supervisor as sup
    import test_a1_2c_development as f
    cand, head = f.make_candidate(tmp_path)
    grant = f.make_grant(tmp_path, tmp_path / "unused-remote", cand)
    # Use the actual validated manifest, with the additional locally installed
    # exact scope exercised at PR intake by DevelopmentGrant.check_manifest.
    data = dict(grant.data)
    data["local_edit_paths"] = ["nrg_mission/commission_probe.py"]
    data["test_catalog"] = {"fixture-test": "tests/test_catalog_oracle.py",
                            "second-test": "tests/test_mission_sample.py"}
    data.update(attempt="development", grant_id="development-" + grant.challenge[:16],
                review_policy={"policy_path": str(tmp_path / "policy.json"),
                               "role_root": str(tmp_path), "policy_sha256": "0" * 64,
                               "pi_sha256": "0" * 64})
    local = sup.DevelopmentGrant(sup.DevelopmentGrant.validate(data))
    body = f.manifest(local, f.JOB1, head, path="nrg_mission/commission_probe.py")
    body["test_ids"] = ["fixture-test", "second-test"]
    assert local.check_manifest(body, expected_base=head)
    body["modification_paths"] = ["nrg_mission/other_probe.py"]
    with pytest.raises(sup.SupervisorError, match="locally approved exact edit"):
        local.check_manifest(body, expected_base=head)
    body["modification_paths"] = ["nrg_mission/commission_probe.py"]
    body["test_ids"] = ["fixture-test"]
    with pytest.raises(sup.SupervisorError, match="required acceptance test"):
        local.check_manifest(body, expected_base=head)

"""Focused negative cases for the authenticated development correction path.

Only the model is a deterministic local double; Git transport, review
authority, claim, ledger, worker RPC, pytest execution, commit and custody
all use the real dispatcher exercised by the frozen external oracle.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_a1_2c_development as f

PROBE = "nrg_mission/commission_probe.py"
REGRESSION = "tests/test_operational_regression.py"
TEST_BODY = (
    "from nrg_mission.commission_probe import value\n\n"
    "def test_reference_adapter_fixture():\n"
    "    assert value() == 42, \"COMMISSION_INITIAL_FAILURE\"\n"
)


def _publish(tmp_path, remote, grant, head, github, *, actor_id=None,
             pr_number=1, review_id=1):
    body = f.manifest(
        grant, f.JOB1, head, path=REGRESSION,
        objective="Implement and correct a disposable regression fixture.",
    )
    body["modification_paths"] = [PROBE, REGRESSION]
    return f.publish_pr(
        tmp_path, remote, grant, f.JOB1, body, github,
        pr_number=pr_number, review_id=review_id, actor_id=actor_id,
    )


def _replace_prompt_write(worker, replacement: str) -> None:
    source = worker.path.read_text()
    old = '        with open(TARGET, "w") as fh: fh.write(CONTENT)'
    assert source.count(old) == 1
    worker.path.write_text(source.replace(old, replacement))


def _attempt_dir(tmp_path, grant):
    return tmppath(tmp_path) / "attempts" / grant.grant_id / f.JOB1


def tmppath(tmp_path):
    return f.paths(tmp_path)["state_root"]


def _assert_no_accepted_commit(result, grant, tmp_path):
    job = result["jobs"][0]
    assert job["accepted"] is False
    assert not job["result_commit"] or job["result_commit"] == "None"
    assert job["state"] == "failed"
    child = _attempt_dir(tmp_path, grant) / "candidate"
    assert f.git(child, "rev-parse", "HEAD").stdout.strip() == job["base_revision"]
    return job


def test_persistent_regression_failure_stops_without_commit(tmp_path):
    cand, head = f.make_candidate(tmp_path)
    remote = f.make_control_remote(tmp_path)
    grant = f.make_grant(tmp_path, remote, cand)
    github = f.FakeGitHub()
    _publish(tmp_path, remote, grant, head, github)
    worker = f.FakePi(tmp_path, "persistent", REGRESSION, TEST_BODY)
    _replace_prompt_write(
        worker,
        "        calls = len(open(COUNT).read().splitlines())\n"
        f"        probe = {PROBE!r}\n"
        "        with open(TARGET, \"w\") as fh: fh.write(CONTENT)\n"
        "        with open(probe, \"w\") as fh:\n"
        "            fh.write(\"def value():\\n    return \" + str(calls - 1) + \"\\n\")",
    )
    result = f.run_commission(
        tmp_path, remote, cand, grant, worker, github, deadline=30.0
    )
    # One first attempt plus at most three real corrections; the tree changes
    # on every attempt but the regression never passes.
    assert worker.calls == 4
    assert result["verdict"] == "SUPERVISOR_STOP"
    _assert_no_accepted_commit(result, grant, tmp_path)
    attempt = _attempt_dir(tmp_path, grant)
    first = json.loads((attempt / "FIRST_FAILURE.json").read_text())
    assert first["test_id"] == REGRESSION
    assert first["test_rc"] != 0
    assert any(
        b"COMMISSION_INITIAL_FAILURE" in path.read_bytes()
        for path in attempt.rglob("*")
        if path.is_file() and not path.is_symlink()
        and "candidate" not in path.relative_to(attempt).parts
        and path.stat().st_size < 2 ** 20
    )


def test_missing_authorized_regression_is_rejected(tmp_path):
    cand, head = f.make_candidate(tmp_path)
    remote = f.make_control_remote(tmp_path)
    grant = f.make_grant(tmp_path, remote, cand)
    github = f.FakeGitHub()
    _publish(tmp_path, remote, grant, head, github)
    # The worker writes the implementation but never the authorized test.
    worker = f.FakePi(tmp_path, "missing", PROBE,
                      "def value():\n    return 0\n")
    result = f.run_commission(
        tmp_path, remote, cand, grant, worker, github, deadline=10.0
    )
    assert worker.calls == 1
    assert result["verdict"] == "SUPERVISOR_STOP"
    _assert_no_accepted_commit(result, grant, tmp_path)
    assert "authorized regression test was not created" in json.dumps(
        result["first_fault"]
    )


def test_frozen_regression_change_during_correction_is_rejected(tmp_path):
    cand, head = f.make_candidate(tmp_path)
    remote = f.make_control_remote(tmp_path)
    grant = f.make_grant(tmp_path, remote, cand)
    github = f.FakeGitHub()
    _publish(tmp_path, remote, grant, head, github)
    weakened = (
        "from nrg_mission.commission_probe import value\n\n"
        "def test_reference_adapter_fixture():\n"
        "    assert value() == 0\n"
    )
    worker = f.FakePi(tmp_path, "frozen", REGRESSION, TEST_BODY)
    _replace_prompt_write(
        worker,
        "        calls = len(open(COUNT).read().splitlines())\n"
        f"        probe = {PROBE!r}\n"
        f"        weakened = {weakened!r}\n"
        "        with open(TARGET, \"w\") as fh:\n"
        "            fh.write(weakened if calls > 1 else CONTENT)\n"
        "        with open(probe, \"w\") as fh:\n"
        "            fh.write(\"def value():\\n    return \" + "
        "(\"0\" if calls == 1 else \"42\") + \"\\n\")",
    )
    result = f.run_commission(
        tmp_path, remote, cand, grant, worker, github, deadline=15.0
    )
    assert worker.calls == 2
    assert result["verdict"] == "SUPERVISOR_STOP"
    _assert_no_accepted_commit(result, grant, tmp_path)
    assert "frozen regression test changed" in json.dumps(
        result["first_fault"]
    )


def test_unauthorized_review_never_dispatches(tmp_path):
    cand, head = f.make_candidate(tmp_path)
    remote = f.make_control_remote(tmp_path)
    grant = f.make_grant(tmp_path, remote, cand)
    github = f.FakeGitHub()
    _publish(tmp_path, remote, grant, head, github, actor_id=999)
    worker = f.FakePi(tmp_path, "unauthorized", REGRESSION, TEST_BODY)
    result = f.run_commission(
        tmp_path, remote, cand, grant, worker, github, deadline=5.0
    )
    assert worker.calls == 0
    assert result["verdict"] in ("READY_EXPIRED", "SUPERVISOR_STOP")
    assert all(not job["accepted"] for job in result["jobs"])

"""Exercise real authenticated dispatch; only model/API are fixture doubles."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_operational_dispatch_correction as c

f = c.f


@pytest.mark.parametrize(
    "body,protected_body,expected_rc",
    [
        ("# no executable tests\n", None, 5),
        ("def test_broken(:\n    pass\n", None, 2),
        (c.TEST_BODY, "def test_catalog_oracle():\n    assert False\n", 1),
    ],
    ids=["no-tests", "collection-error", "protected-and-regression-fail"],
)
def test_noncorrectable_failure_stops(tmp_path, body, protected_body, expected_rc):
    cand, head = f.make_candidate(tmp_path)
    if protected_body is not None:
        (cand / "tests/test_catalog_oracle.py").write_text(protected_body)
        head = f.commit(cand, "freeze failing protected oracle")
    remote = f.make_control_remote(tmp_path)
    grant = f.make_grant(tmp_path, remote, cand)
    github = f.FakeGitHub()
    c._publish(tmp_path, remote, grant, head, github)
    worker = f.FakePi(tmp_path, "noncorrectable", c.REGRESSION, body)
    c._replace_prompt_write(
        worker,
        '        calls = len(open(COUNT).read().splitlines())\n'
        f'        probe = {c.PROBE!r}\n'
        '        if calls == 1:\n'
        '            with open(TARGET, "w") as fh: fh.write(CONTENT)\n'
        '        with open(probe, "w") as fh: fh.write("def value():\\n    return " + str(calls) + "\\n")',
    )
    result = f.run_commission(tmp_path, remote, cand, grant, worker, github,
                              deadline=45.0)
    assert result["verdict"] == "SUPERVISOR_STOP"
    c._assert_no_accepted_commit(result, grant, tmp_path)
    first = json.loads((c._attempt_dir(tmp_path, grant) / "FIRST_FAILURE.json").read_text())
    assert first["test_rc"] == expected_rc
    assert worker.calls == 1, f"noncorrectable failure rc={expected_rc}: {worker.calls} invocations"
    assert result["jobs_consumed"] == 1

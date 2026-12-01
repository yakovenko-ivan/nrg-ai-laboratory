"""A1.3 WP2: protected acceptance catalog and bounded execution."""

from __future__ import annotations

import hashlib
import sys
import time
from pathlib import Path

import pytest

from nrg_control import acceptance as acc


def _candidate(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "candidate"
    (root / "tests").mkdir(parents=True)
    (root / ".venv").symlink_to(Path(sys.executable).parents[1])
    for name, body in files.items():
        path = root / "tests" / name
        path.write_text(body)
    return root


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_catalog_rejects_absolute_traversal_symlink_and_unknown(tmp_path):
    root = _candidate(tmp_path, {"test_a1_3_ok.py": "def test_ok():\n    pass\n"})
    for bad in ("/etc/passwd", "../tests/test_a1_3_ok.py",
                "tests/../tests/test_a1_3_ok.py", "tests/test_a1_3_ok.txt"):
        with pytest.raises(acc.AcceptanceError):
            acc.AcceptanceCatalog([bad]).verify(root)
    link = root / "tests" / "test_a1_3_link.py"
    link.symlink_to(root / "tests" / "test_a1_3_ok.py")
    with pytest.raises(acc.AcceptanceError, match="symlink"):
        acc.AcceptanceCatalog(["tests/test_a1_3_link.py"]).verify(root)
    with pytest.raises(acc.AcceptanceError, match="missing"):
        acc.AcceptanceCatalog(["tests/test_a1_3_missing.py"]).verify(root)


def test_catalog_cannot_weaken_frozen_protected_baseline(tmp_path):
    root = _candidate(tmp_path, {"test_a1_3_ok.py": "def test_ok():\n    pass\n"})
    protected = root / "tests" / "test_a1_3_ok.py"
    digest = _sha(protected)
    catalog = acc.AcceptanceCatalog(
        ["tests/test_a1_3_ok.py"], baseline={"tests/test_a1_3_ok.py": digest}
    )
    assert catalog.verify(root)["tests/test_a1_3_ok.py"] == digest
    protected.write_text("def test_ok():\n    pass  # weakened\n")
    with pytest.raises(acc.AcceptanceError, match="changed"):
        catalog.verify(root)
    with pytest.raises(acc.AcceptanceError, match="removed"):
        acc.AcceptanceCatalog(
            ["tests/test_a1_3_other.py"],
            baseline={"tests/test_a1_3_ok.py": digest},
        )


def test_acceptance_requires_candidate_local_venv_python(tmp_path):
    root = _candidate(tmp_path, {"test_a1_3_ok.py": "def test_ok():\n    pass\n"})
    catalog = acc.AcceptanceCatalog(["tests/test_a1_3_ok.py"])
    with pytest.raises(acc.AcceptanceError, match="candidate-local"):
        acc.build_pytest_argv("/usr/bin/python3", root, catalog)
    assert acc.build_pytest_argv(
        str(root / ".venv" / "bin" / "python"), root, catalog
    )[1:4] == ["-m", "pytest", "-q"]


def test_acceptance_pass_runs_fixed_argv_in_stripped_env(tmp_path):
    root = _candidate(
        tmp_path,
        {"test_a1_3_ok.py": "def test_ok():\n    assert True\n"},
    )
    catalog = acc.AcceptanceCatalog(["tests/test_a1_3_ok.py"])
    result = acc.run_acceptance(
        python_bin=root / ".venv" / "bin" / "python",
        root=root,
        catalog=catalog,
        deadline_s=60,
        env={"PATH": "/usr/bin:/bin", "GH_TOKEN": "should-not-leak",
             "SSH_AUTH_SOCK": "/tmp/agent", "HOME": str(tmp_path)},
    )
    assert result["verdict"] == "PASS", result
    assert result["rc"] == 0
    assert result["first_fault"] is None


def test_acceptance_failure_retains_first_fault(tmp_path):
    root = _candidate(
        tmp_path,
        {"test_a1_3_fail.py": "def test_bad():\n    assert False, 'boom'\n"},
    )
    catalog = acc.AcceptanceCatalog(["tests/test_a1_3_fail.py"])
    result = acc.run_acceptance(
        python_bin=root / ".venv" / "bin" / "python",
        root=root, catalog=catalog, deadline_s=60,
    )
    assert result["verdict"] == "FAIL"
    assert result["first_fault"]["stage"] == "acceptance"
    assert result["first_fault"]["error"]


def test_acceptance_deadline_is_bounded(tmp_path):
    root = _candidate(
        tmp_path,
        {"test_a1_3_slow.py":
         "import time\ndef test_slow():\n    time.sleep(30)\n"},
    )
    catalog = acc.AcceptanceCatalog(["tests/test_a1_3_slow.py"])
    started = time.monotonic()
    result = acc.run_acceptance(
        python_bin=root / ".venv" / "bin" / "python",
        root=root, catalog=catalog, deadline_s=2, grace_s=1,
    )
    assert time.monotonic() - started < 20
    assert result["deadline_hit"] is True
    assert result["first_fault"]["stage"] == "acceptance_deadline"


def test_correction_budget_refuses_identical_blind_retry_and_caps():
    budget = acc.CorrectionBudget(max_per_blocker=3)
    assert budget.record("pytest", tree_sha256="a" * 64,
                         fault={"stage": "acceptance", "error": "x"}) is False
    assert budget.first_fault == {"stage": "acceptance", "error": "x"}
    assert budget.may_retry("pytest", "b" * 64) is True
    assert budget.record("pytest", tree_sha256="b" * 64, fault=None) is False
    assert budget.may_retry("pytest", "c" * 64) is True
    assert budget.record("pytest", tree_sha256="c" * 64, fault=None) is False
    assert budget.attempts("pytest") == 3
    assert budget.may_retry("pytest", "d" * 64) is False
    capped = acc.CorrectionBudget(max_per_blocker=1)
    assert capped.record("x", tree_sha256="a" * 64, fault=None) is False
    assert capped.may_retry("x", "b" * 64) is False


def test_discover_new_tests_is_sorted_and_bounded(tmp_path):
    root = _candidate(
        tmp_path,
        {"test_a1_3_b.py": "", "test_a1_3_a.py": "", "test_other.py": ""},
    )
    assert acc.discover_new_tests(root) == [
        "tests/test_a1_3_a.py", "tests/test_a1_3_b.py"
    ]


def test_catalog_requires_external_trust_anchor(tmp_path):
    root = _candidate(tmp_path, {"test_a1_3_ok.py": "def test_ok():\n    pass\n"})
    digest = _sha(root / "tests" / "test_a1_3_ok.py")
    document = {
        "schema": acc.CATALOG_SCHEMA,
        "entries": ["tests/test_a1_3_ok.py"],
        "protected_baseline": {"tests/test_a1_3_ok.py": digest},
    }
    path = tmp_path / "catalog.json"
    import json
    path.write_text(json.dumps(document))
    raw_digest = _sha(path)
    with pytest.raises(acc.AcceptanceError, match="self-referential"):
        acc.AcceptanceCatalog.load(path)
    with pytest.raises(acc.AcceptanceError, match="does not match"):
        acc.AcceptanceCatalog.load(
            path, trusted_baseline={"tests/test_a1_3_ok.py": "0" * 64}
        )
    with pytest.raises(acc.AcceptanceError, match="pinned digest"):
        acc.AcceptanceCatalog.load(path, expected_sha256="f" * 64)
    loaded = acc.AcceptanceCatalog.load(
        path, expected_sha256=raw_digest,
        trusted_baseline={"tests/test_a1_3_ok.py": digest},
    )
    assert loaded.baseline == {"tests/test_a1_3_ok.py": digest}


def test_frozen_git_baseline_detects_candidate_weakening(tmp_path):
    import subprocess
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a1_3_protected.py").write_text(
        "def test_protected():\n    assert True\n"
    )
    env = {"PATH": "/usr/bin:/bin", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "HOME": str(tmp_path)}
    for args in (("init", "-q", "-b", "main"), ("add", "-A"),
                 ("commit", "-qm", "base")):
        assert subprocess.run(("git", *args), cwd=repo, env=env,
                              capture_output=True).returncode == 0
    base = subprocess.run(("git", "rev-parse", "HEAD"), cwd=repo, env=env,
                          capture_output=True, text=True).stdout.strip()
    frozen = acc.protected_baseline_from_git(
        repo, base, ["tests/test_a1_3_protected.py"]
    )
    # Candidate weakens the protected file in the worktree.
    (repo / "tests" / "test_a1_3_protected.py").write_text(
        "def test_protected():\n    pass\n"
    )
    catalog = acc.AcceptanceCatalog(
        ["tests/test_a1_3_protected.py"], baseline=frozen
    )
    with pytest.raises(acc.AcceptanceError, match="changed"):
        catalog.verify(repo)


def test_catalog_must_cover_candidate_authored_tests(tmp_path):
    root = _candidate(
        tmp_path,
        {
            "test_a1_3_a.py": "def test_a():\n    assert True\n",
            "test_a1_3_b.py": "def test_b():\n    assert True\n",
        },
    )
    catalog = acc.AcceptanceCatalog(["tests/test_a1_3_a.py"])
    with pytest.raises(acc.AcceptanceError, match="omits"):
        catalog.verify_coverage(root)
    full = acc.AcceptanceCatalog(
        ["tests/test_a1_3_a.py", "tests/test_a1_3_b.py"]
    )
    assert full.verify_coverage(root) == [
        "tests/test_a1_3_a.py", "tests/test_a1_3_b.py"
    ]


def test_run_acceptance_refuses_uncovered_candidate_tests(tmp_path):
    root = _candidate(
        tmp_path,
        {
            "test_a1_3_a.py": "def test_a():\n    assert True\n",
            "test_a1_3_b.py": "def test_b():\n    assert True\n",
        },
    )
    catalog = acc.AcceptanceCatalog(["tests/test_a1_3_a.py"])
    with pytest.raises(acc.AcceptanceError, match="omits"):
        acc.run_acceptance(
            python_bin=root / ".venv" / "bin" / "python",
            root=root, catalog=catalog, deadline_s=30,
        )


def test_catalog_document_roundtrip():
    catalog = acc.AcceptanceCatalog(
        ["tests/test_a1_3_a.py"],
        baseline={"tests/test_a1_3_a.py": "a" * 64},
    )
    document = catalog.to_document()
    assert document["schema"] == acc.CATALOG_SCHEMA
    assert document["protected_baseline"] == {
        "tests/test_a1_3_a.py": "a" * 64
    }
    assert acc.AcceptanceCatalog.from_document(document).entries == (
        "tests/test_a1_3_a.py",
    )

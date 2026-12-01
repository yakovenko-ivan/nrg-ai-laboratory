"""A1.3 WP1: deterministic pinned-role dispatch (fake Pi, no live model)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from nrg_control import role_dispatch as rd

FAKE_PI = """#!/usr/bin/env python3
import json, os, sys, time
time.sleep(float(os.environ.get("FAKE_PI_SLEEP", "0")))
print(json.dumps({
    "type": "message",
    "message": {
        "role": "assistant",
        "content": [{"type": "text", "text": "ROLE_OK"}],
        "usage": {"input": 10, "output": 2, "totalTokens": 12,
                  "cost": {"total": 0.001}},
    },
}))
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _policy_root(tmp_path: Path) -> tuple[Path, dict]:
    root = tmp_path / "root"
    agents = root / ".pi" / "agents"
    agents.mkdir(parents=True)
    roles = {}
    for name in rd.ROLES:
        body = f"# {name}\nread only role\n".encode()
        (agents / f"{name}.md").write_bytes(body)
        roles[name] = {
            "definition_sha256": _sha(body),
            "model": rd.DEFAULT_MODEL,
            "thinking": rd.DEFAULT_THINKING[name],
            "tools": rd.DEFAULT_TOOLS[name],
            "max_deadline_s": 60,
        }
    document = {
        "schema": rd.POLICY_SCHEMA,
        "root": str(root),
        "roles": roles,
        "budget": {"max_invocations": 3, "max_total_tokens": 1000},
    }
    return root, document


def _fake_pi(tmp_path: Path) -> Path:
    path = tmp_path / "fake-pi"
    path.write_text(FAKE_PI)
    path.chmod(0o755)
    return path


def _dispatcher(tmp_path: Path, document: dict, root: Path, pi: Path):
    policy = rd.RolePolicy(document, root=root)
    return rd.RoleDispatcher(
        policy=policy,
        pi_bin=str(pi),
        cwd=tmp_path,
        evidence_dir=tmp_path / "evidence",
        budget_path=tmp_path / "budget.json",
    )


def test_dispatch_actual_rc_usage_evidence_and_shared_budget(tmp_path):
    root, document = _policy_root(tmp_path)
    dispatcher = _dispatcher(tmp_path, document, root, _fake_pi(tmp_path))
    result = dispatcher.invoke(
        "nrg-evidence", "Collect the control facts.", evidence_name="ev-1"
    )
    assert result["rc"] == 0
    assert result["role"] == "nrg-evidence"
    assert result["model"] == rd.DEFAULT_MODEL
    path = Path(result["evidence_path"])
    data = path.read_bytes()
    assert _sha(data) == result["sha256"]
    evidence = json.loads(data)
    assert evidence["role"] == "nrg-evidence"
    assert evidence["usage"]["responses"] == 1
    assert evidence["usage"]["totalTokens"] == 12
    assert evidence["final_text"] == "ROLE_OK"
    assert evidence["authoritative"] is False
    budget = json.loads((tmp_path / "budget.json").read_text())
    assert budget["invocations"] == 1
    assert budget["tokens"] == 12
    assert dispatcher.remaining()["invocations"] == 2


def test_policy_digest_mismatch_fails_closed(tmp_path):
    root, document = _policy_root(tmp_path)
    dispatcher = _dispatcher(tmp_path, document, root, _fake_pi(tmp_path))
    (root / ".pi" / "agents" / "nrg-evidence.md").write_text("changed\n")
    with pytest.raises(rd.DispatchError, match="digest mismatch"):
        dispatcher.invoke("nrg-evidence", "x")


def test_read_only_role_cannot_receive_shell_or_write_tools(tmp_path):
    root, document = _policy_root(tmp_path)
    for bad in ("read,bash", "read,edit", "read,*", "read,write"):
        broken = json.loads(json.dumps(document))
        broken["roles"]["nrg-scientist"]["tools"] = bad
        with pytest.raises(rd.DispatchError):
            rd.RolePolicy(broken, root=root)


def test_policy_root_must_match_candidate_root(tmp_path):
    root, document = _policy_root(tmp_path)
    document["root"] = str(tmp_path)
    with pytest.raises(rd.DispatchError, match="root"):
        rd.RolePolicy(document, root=root)


def test_shared_budget_exhaustion_refuses_second_invocation(tmp_path):
    root, document = _policy_root(tmp_path)
    document["budget"]["max_invocations"] = 1
    dispatcher = _dispatcher(tmp_path, document, root, _fake_pi(tmp_path))
    dispatcher.invoke("nrg-evidence", "one")
    with pytest.raises(rd.DispatchError, match="budget"):
        dispatcher.invoke("nrg-evidence", "two")


def test_bounded_lifetime_is_enforced(tmp_path, monkeypatch):
    root, document = _policy_root(tmp_path)
    document["roles"]["nrg-architect"]["max_deadline_s"] = 1
    monkeypatch.setenv("FAKE_PI_SLEEP", "10")
    pi = _fake_pi(tmp_path)
    dispatcher = _dispatcher(tmp_path, document, root, pi)
    result = dispatcher.invoke("nrg-architect", "slow", deadline_s=1)
    assert result["deadline_hit"] is True
    assert result["rc"] != 0


def test_argv_and_env_are_closed_and_credential_free(tmp_path, monkeypatch):
    root, document = _policy_root(tmp_path)
    captured = {}

    def fake_run(argv, *, cwd, deadline_s, grace_s, env, stdout_path):
        captured["argv"] = argv
        captured["env"] = env
        Path(stdout_path).write_text(json.dumps({
            "type": "message",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "OK"}],
                        "usage": {"input": 1, "output": 1, "totalTokens": 2}},
        }))
        return {"rc": 0, "wall_s": 0.1, "stderr_tail": "", "deadline_hit": False}

    monkeypatch.setattr(rd, "run_bounded", fake_run)
    monkeypatch.setenv("GH_TOKEN", "leak")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent")
    dispatcher = _dispatcher(tmp_path, document, root, Path("/usr/bin/pi"))
    dispatcher.invoke("nrg-scientist", "assess")
    argv = captured["argv"]
    assert argv[0] == "/usr/bin/pi"
    assert "--no-session" in argv
    for flag in ("-ne", "-ns", "-np", "-nc", "--no-tools"):
        assert flag in argv
    assert argv[argv.index("--mode") + 1] == "json"
    assert argv[argv.index("--thinking") + 1] == "medium"
    assert argv[argv.index("--model") + 1] == rd.DEFAULT_MODEL
    assert "bash" not in argv and "edit" not in argv and "write" not in argv
    assert str(root / ".pi" / "agents" / "nrg-scientist.md") in argv
    assert "GH_TOKEN" not in captured["env"]
    assert "SSH_AUTH_SOCK" not in captured["env"]
    assert captured["env"]["PI_OFFLINE"] == "1"


def test_readme_style_role_headers_keep_grant_defaults():
    assert rd.DEFAULT_THINKING["nrg-evidence"] == "low"
    assert rd.DEFAULT_THINKING["nrg-architect"] == "medium"
    assert rd.DEFAULT_THINKING["nrg-scientist"] == "medium"
    assert rd.DEFAULT_MODEL == "ollama/deepseek-v4.1-flash:cloud"

from copy import deepcopy
from dataclasses import asdict
import pytest
from nrg_control import pr_authority as a

COMMIT = "1" * 40
REF = "missions/grant-1/job-1"
START = a._epoch("2026-11-24T13:00:00Z")
NOW = START + 60
END = START + 120


def records():
    pr = {"number": 3, "state": "open", "merged": False, "draft": False,
          "head": {"repo": {"id": a.identity().repository_id}, "ref": REF, "sha": COMMIT},
          "base": {"repo": {"id": a.identity().repository_id}, "ref": "main"},
          "user": {"id": a.identity().principal_id, "login": a.identity().principal_login},
          "created_at": "2026-11-24T13:00:01Z"}
    review = {"id": 10, "user": {"id": a.identity().principal_id, "login": a.identity().principal_login},
              "state": "COMMENTED", "commit_id": COMMIT,
              "pull_request_url": a.identity().api + "/pulls/3", "submitted_at": "2026-11-24T13:00:05Z"}
    return pr, review


def verify(pr, review, **kw):
    args = dict(expected_pr=3, expected_head_ref=REF, expected_commit=COMMIT,
                issued_at=START, expires_at=END, now=NOW)
    args.update(kw)
    return a.verify_review(pr, review, **args)


def test_accept_exact_review_and_ignore_mutable_body():
    pr, rev = records()
    rev["body"] = "arbitrary mutable text; never read by verifier"
    proof = verify(pr, rev)
    assert proof.commit == COMMIT and proof.review_id == 10
    assert proof.principal_id == a.identity().principal_id
    assert "body" not in asdict(proof)


@pytest.mark.parametrize("record,path,value", [
    (0, ("user", "id"), 11), (1, ("user", "id"), 11),
    (1, ("user", "login"), "spoof"), (1, ("commit_id",), "2"*40),
    (0, ("head", "sha"), "2"*40), (0, ("head", "repo", "id"), 1),
    (0, ("base", "repo", "id"), 1), (0, ("base", "ref"), "other"),
    (0, ("head", "ref"), "missions/another/job-1"),
    (0, ("state",), "closed"), (0, ("merged",), True), (0, ("draft",), True),
    (1, ("state",), "DISMISSED"), (1, ("state",), "PENDING"),
    (1, ("pull_request_url",), a.identity().api+"/pulls/4"),
    (1, ("submitted_at",), "2026-11-24T12:59:59Z"),
    (1, ("submitted_at",), "2026-11-24T13:01:01Z"),
    (0, ("created_at",), "2026-11-24T13:00:07Z"),
    (1, ("id",), True),
])
def test_reject_altered_identity_or_binding(record, path, value):
    data = records()
    obj = data[record]
    for key in path[:-1]:
        obj = obj[key]
    obj[path[-1]] = value
    with pytest.raises(a.AuthorityError):
        verify(*data)


def test_expired_or_invalid_window():
    for now in (START-1, END, float("nan")):
        with pytest.raises(a.AuthorityError):
            verify(*records(), now=now)


def test_missing_metadata_fails_closed():
    pr, rev = records()
    del rev["user"]
    with pytest.raises(a.AuthorityError): verify(pr, rev)


def test_api_endpoint_and_secret_hygiene():
    token = "github_pat_"+"x"*30
    client = a.GitHubReadClient(token)
    assert token not in repr(client)
    for suffix in ("/../../user", "https://example.org", "/pulls/1?secret=x"):
        with pytest.raises(a.AuthorityError, match="unapproved API endpoint"):
            client._get(suffix)
    with pytest.raises(a.AuthorityError): a.GitHubReadClient("other-token")


def test_strict_api_json():
    for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'\xff'):
        with pytest.raises(a.AuthorityError): a._strict_json(raw)


def test_real_legacy_paths_and_missing_fail_closed():
    from types import SimpleNamespace
    from nrg_control.supervisor import Supervisor, SafetyStop, sha_bytes
    from nrg_control.sanitize import strip_child_env
    paths = {"BRIDGE_READY.md": b"ready", "requests/bridge-probe-001.json": b"req",
             "claims/bridge-probe-001.json": b"claim", "reports/bridge-probe-001.json": b"report"}
    fake = SimpleNamespace(transport=SimpleNamespace(read_worktree_bytes=paths.get))
    before = Supervisor._legacy_probe_snapshot(fake)
    assert before['legacy_bridge_ready_sha256'] == sha_bytes(b'ready')
    paths['reports/bridge-probe-001.json'] = b'changed'
    assert Supervisor._legacy_probe_snapshot(fake)['probe_artifact_sha256'] != before['probe_artifact_sha256']
    del paths['claims/bridge-probe-001.json']
    with pytest.raises(SafetyStop):
        Supervisor._legacy_probe_snapshot(fake)
    assert strip_child_env({})['PYTHONDONTWRITEBYTECODE'] == '1'

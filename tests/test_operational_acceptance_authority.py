"""Exercise the actual authenticated receiver, using local Git and API/model doubles."""
from pathlib import Path
import hashlib
import json
import sys
import threading
import time
import shutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_operational_dispatch_correction as c
f = c.f
sup = f.sup


def _passing_worker(tmp_path, name, body):
    worker = f.FakePi(tmp_path, name, c.REGRESSION, body)
    c._replace_prompt_write(worker,
        '        with open(TARGET, "w") as fh: fh.write(CONTENT)\n'
        f'        with open({c.PROBE!r}, "w") as fh: fh.write("def value():\\n    return 42\\n")')
    return worker


def _legacy_case(tmp_path, body, name, trigger_action):
    cand, head = f.make_candidate(tmp_path)
    remote = f.make_control_remote(tmp_path)
    grant = f.make_grant(tmp_path, remote, cand)
    github = f.FakeGitHub()
    c._publish(tmp_path, remote, grant, head, github)
    worker = _passing_worker(tmp_path, name, body)
    trigger = tmp_path / 'entered'
    done = threading.Event()
    observed = threading.Event()
    def operator():
        while not done.is_set():
            if trigger.exists():
                trigger_action(github)
                (tmp_path / 'action-complete').touch()
                observed.set()
                return
            done.wait(0.01)
    thread = threading.Thread(target=operator, daemon=True)
    thread.start()
    try:
        result = f.run_commission(tmp_path, remote, cand, grant, worker, github, deadline=25.)
    finally:
        done.set()
        thread.join(2)
    assert observed.is_set()
    assert worker.calls == 1
    assert result['jobs_consumed'] == 1
    c._assert_no_accepted_commit(result, grant, tmp_path)
    assert result['verdict'] == 'SUPERVISOR_STOP'
    return result


def _synchronized_test(tmp_path):
    return ('import time\nfrom pathlib import Path\n'
            'from nrg_mission.commission_probe import value\n'
            'def test_reference_adapter_fixture():\n'
            f'    Path({str(tmp_path / "entered")!r}).touch()\n'
            '    deadline = time.monotonic() + 5\n'
            f'    while not Path({str(tmp_path / "action-complete")!r}).exists() and time.monotonic() < deadline:\n'
            '        time.sleep(0.01)\n'
            f'    assert Path({str(tmp_path / "action-complete")!r}).exists()\n'
            '    assert value() == 42\n')


def test_review_withdrawn_during_passing_regression(tmp_path):
    def withdraw(github):
        github.review_records[1]['state'] = 'DISMISSED'
    result = _legacy_case(tmp_path, _synchronized_test(tmp_path), 'withdraw', withdraw)
    assert 'authority changed before candidate commit' in json.dumps(result['first_fault'])


def _new_case(tmp_path, remote, challenge, body, *, deadline=25., review_ok=True):
    cand, head = f.make_candidate(tmp_path)
    outer_path = f.make_outer(tmp_path, remote, head)
    outer = json.loads(outer_path.read_text())
    outer['attempt'] = 'development'
    worker = _passing_worker(tmp_path, 'new-lane', body)
    # Model output is a deterministic double in both RPC and headless modes;
    # the production RoleDispatcher and its subprocess/evidence path are real.
    source = worker.path.read_text()
    headless = (
        'import re\n'
        'if "--no-session" in sys.argv and "json" in sys.argv:\n'
        '    marker = re.search(r"ARCHITECT_REVIEW: PASS commit=[0-9a-f]{40}", sys.argv[-1]).group(0)\n'
        f'    text = marker if {review_ok!r} else "CHANGES_REQUIRED"\n'
        '    print(json.dumps({"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":text}],"usage":{"totalTokens":1}}}))\n'
        '    sys.exit(0)\n'
    )
    worker.path.write_text(source.replace('import json, os, sys\n', 'import json, os, sys\n'+headless, 1))
    role_root = tmp_path / 'trusted-roles'
    shutil.copytree(f.LAB_ROOT / '.pi' / 'agents', role_root / '.pi' / 'agents')
    policy = {'schema': 'nrg-a1-3-role-policy/1', 'root': str(role_root),
              'roles': {}, 'budget': {'max_invocations': 2, 'max_total_tokens': 10000}}
    for role in sup.role_dispatch.ROLES:
        definition = role_root / '.pi' / 'agents' / f'{role}.md'
        policy['roles'][role] = {'definition_sha256': hashlib.sha256(definition.read_bytes()).hexdigest(),
                                 'model': sup.DEV_MODEL, 'thinking': 'low',
                                 'tools': 'read,grep,find,ls', 'max_deadline_s': 5}
    policy_path = role_root / 'policy.json'
    policy_path.write_text(json.dumps(policy))
    outer['review_policy'] = {'policy_path': str(policy_path), 'role_root': str(role_root),
                              'policy_sha256': hashlib.sha256(policy_path.read_bytes()).hexdigest(),
                              'pi_sha256': hashlib.sha256(worker.path.read_bytes()).hexdigest()}
    outer_path.chmod(0o644)
    outer_path.write_text(json.dumps(outer))
    outer_path.chmod(0o444)
    now = time.time() - 5
    data = sup.derive_development_grant(outer, cand, now=now, challenge=challenge)
    data['test_catalog'] = {'fixture-test': 'tests/test_catalog_oracle.py'}
    grant = sup.DevelopmentGrant(sup.DevelopmentGrant.validate(data))
    github = f.FakeGitHub()
    c._publish(tmp_path, remote, grant, head, github)
    start = time.monotonic()
    result = sup.run_development_commission(
        **f.paths(tmp_path), outer_grant_path=outer_path,
        deadline_epoch=time.time()+deadline, control_repo=str(remote), branch='main',
        pi_bin=str(worker.path), venv_factory=f._make_test_venv,
        poll_interval=0.02, challenge=challenge, github_factory=lambda: github,
        max_polls=2, now=now, test_catalog=grant.test_catalog,
    )
    assert worker.calls == 1, result
    assert result['jobs_consumed'] == 1
    return grant, result, time.monotonic()-start


def test_two_actual_receivers_use_distinct_grant_namespaces(tmp_path):
    remote = f.make_control_remote(tmp_path)
    root = tmp_path / 'seed'
    historical = root / sup.DEV_READY_PATH
    historical.parent.mkdir(parents=True, exist_ok=True)
    historical.write_text('historical readiness\n')
    f.commit(root, 'historical A1.2c readiness')
    f.git(root, 'push', 'origin', 'main')
    grants = []
    for i, challenge in enumerate(('newgrant-first-0123456789', 'newgrant-second-0123456789')):
        lane = tmp_path / f'lane-{i}'
        lane.mkdir()
        grant, result, _ = _new_case(lane, remote, challenge, c.TEST_BODY)
        grants.append(grant)
        job = result['jobs'][0]
        assert job['accepted'], result
        prefix = f'supervisor/development/{grant.grant_id}'
        claim = f.git(remote, 'show', f'main:{prefix}/claims/{f.JOB1}.json').stdout.encode()
        report = json.loads(f.git(remote, 'show', f'main:{prefix}/reports/{f.JOB1}.json').stdout)
        terminal = json.loads(f.git(remote, 'show', f'main:{prefix}/terminal/{f.JOB1}.json').stdout)
        digest = hashlib.sha256(claim).hexdigest()
        assert report['claim_sha256'] == terminal['claim_sha256'] == digest
        assert report['grant_id'] == grant.grant_id
        review = report['architect_review']
        assert review['candidate_commit'] == job['result_commit'] and review['verdict'] == 'PASS'
        attempt = c._attempt_dir(lane, grant)
        assert hashlib.sha256((attempt / 'review' / 'architect-final.json').read_bytes()).hexdigest() == review['evidence_sha256']
        assert (attempt / 'ARCHITECT_REVIEW_STARTED.json').is_file()
        assert result['transport']['ready_path'] == prefix + '/READY.md'
    assert grants[0].grant_id != grants[1].grant_id
    assert f.git(remote, 'show', f'main:{sup.DEV_READY_PATH}').stdout == 'historical readiness\n'


def test_strict_development_deadline_prevents_acceptance(tmp_path):
    remote = f.make_control_remote(tmp_path)
    trigger = tmp_path / 'slow-test-entered'
    body = ('import time\nfrom pathlib import Path\n'
            'def test_slow_fixture():\n'
            f'    Path({str(trigger)!r}).touch()\n'
            '    time.sleep(60)\n')
    grant, result, elapsed = _new_case(tmp_path, remote, 'deadline-grant-0123456789', body, deadline=14.)
    assert trigger.exists(), result
    assert elapsed < 25., elapsed
    c._assert_no_accepted_commit(result, grant, tmp_path)
    assert result['verdict'] == 'SUPERVISOR_STOP'


def test_failed_architect_retains_checkpoint_without_acceptance(tmp_path):
    remote = f.make_control_remote(tmp_path)
    grant, result, _ = _new_case(tmp_path, remote, 'review-hold-0123456789', c.TEST_BODY, review_ok=False)
    job = result['jobs'][0]
    assert not job['accepted'] and job['result_commit'] in (None, 'None')
    assert result['verdict'] == 'SUPERVISOR_STOP'
    attempt = c._attempt_dir(tmp_path, grant)
    assert (attempt / 'review' / 'architect-final.json').is_file()
    bundles = list((f.paths(tmp_path)['state_root'] / 'source-custody').rglob('*.bundle'))
    assert len(bundles) == 1
    assert f.git(attempt / 'candidate', 'bundle', 'verify', str(bundles[0])).returncode == 0
    assert 'architect did not accept' in json.dumps(result['first_fault'])


def test_revoke_after_custody_retains_checkpoint_without_acceptance(tmp_path, monkeypatch):
    # Insert a local operator event at the actual custody boundary; the original
    # bundle implementation still runs and is independently read back.
    original = sup.DevelopmentSupervisor._bundle
    def revoke_after_bundle(self, *args, **kwargs):
        custody = original(self, *args, **kwargs)
        (self.state_root / 'REVOKE').touch()
        return custody
    monkeypatch.setattr(sup.DevelopmentSupervisor, '_bundle', revoke_after_bundle)
    cand, head = f.make_candidate(tmp_path)
    remote = f.make_control_remote(tmp_path)
    grant = f.make_grant(tmp_path, remote, cand)
    github = f.FakeGitHub()
    c._publish(tmp_path, remote, grant, head, github)
    worker = _passing_worker(tmp_path, 'revoke-after-custody', c.TEST_BODY)
    result = f.run_commission(tmp_path, remote, cand, grant, worker, github, deadline=25.)
    assert result['verdict'] == 'SUPERVISOR_STOP'
    assert not result['jobs'][0]['accepted']
    assert result['jobs'][0]['result_commit'] in (None, 'None')
    assert worker.calls == 1
    child = c._attempt_dir(tmp_path, grant) / 'candidate'
    bundles = list((f.paths(tmp_path)['state_root'] / 'source-custody').rglob('*.bundle'))
    assert len(bundles) == 1
    assert f.git(child, 'bundle', 'verify', str(bundles[0])).returncode == 0
    assert 'stop/revoke requested before result acceptance' in json.dumps(result['first_fault'])

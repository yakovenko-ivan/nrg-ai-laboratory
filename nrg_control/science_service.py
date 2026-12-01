"""OC4 fixture-only shared Science intake.

A trusted local caller or the authenticated Git adapter submits the same
bounded document. Neither can supply a command, source path or launch
permission. The existing Science admission registry owns the operation.
This is not a native-CFD controller or a security boundary for same-user code.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import time
from typing import Callable

from nrg_control import releases as rel, workspaces as ws
from nrg_control.offline_env import OfflineVenvFactory, read_regular
from nrg_control.pr_authority import _strict_json
from nrg_mission import admission as adm
from nrg_mission.spec import check_pins, validate_spec, validate_grant

SCHEMA = 'nrg-oc4-science-request/1'
RESULT_SCHEMA = 'nrg-oc4-science-result/1'
FIXTURE = 'fixture_evaluate'
MISSING = 'fixture_missing_capability'
MAX_REQUEST = 16 * 1024
MAX_RESULT = 64 * 1024
FIELDS = {'schema', 'lane_grant_sha256', 'release_manifest_sha256',
          'spec_sha256', 'request', 'operation_args', 'scientific_question',
          'proposed_acceptance', 'resource_estimate'}
REQUEST_FIELDS = {'lane', 'workspace_id', 'grant_id', 'job_id', 'base_commit',
                  'release_id', 'operation', 'mission_type', 'paths',
                  'created_at', 'expires_at'}


class ScienceStop(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise ScienceStop(message)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(obj) -> bytes:
    return (json.dumps(obj, sort_keys=True, indent=1, ensure_ascii=True,
                       allow_nan=False) + '\n').encode()


def fresh(path: Path, raw: bytes) -> None:
    """Immutable receipt: never overwrite, fsync before returning."""
    path.parent.mkdir(parents=True, exist_ok=True)
    require(path.parent.resolve() == path.parent.absolute(), 'unsafe receipt root')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    with os.fdopen(fd, 'wb') as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def selection_lock(root: Path):
    """Same lock as release adoption/rollback, held for the complete operation.

    This is cooperative exclusion, not OS isolation from arbitrary programs.
    No blocking wait or stale-marker deletion is permitted.
    """
    require(root.is_dir() and root.resolve() == root.absolute(), 'unsafe release store')
    fd = os.open(root / '.store.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ScienceStop('release selection or science operation is busy') from None
        yield
    finally:
        os.close(fd)


class _BoundLaneStore(ws.LaneJobStore):
    """Use existing durable claim and budget; notify only after actual claim."""
    on_claim = None
    began = None

    def claim(self, request, *, now=None):
        record = super().claim(request, now=now)
        if self.on_claim is not None:
            self.on_claim(record)
        return record

    def charge(self, *, wall_s, bytes_written):
        if self.began is not None:
            wall_s = time.monotonic() - self.began
            bytes_written = sum(p.stat().st_size for p in self.root.rglob('*') if p.is_file())
        return super().charge(wall_s=wall_s, bytes_written=bytes_written)


class ScienceFixtureService:
    """One locally authorized, single-use fixture job; no grant minting.

    ``origin`` and ``authority_check`` are trusted adapter configuration,
    never fields in the incoming document. The legacy admission result is
    operation evidence; only this service's final receipt is an acceptance.
    """
    def __init__(self, *, workspace: ws.Workspace, lane_grant_path: Path,
                 lane_grant_sha256: str, spec_path: Path, spec_sha256: str,
                 mission_grant_path: Path, mission_grant_sha256: str,
                 release_manifest_sha256: str, snapshot: Path,
                 dependency_manifest_sha256: str, pytest_version: str,
                 origin: str):
        require(origin in ('local', 'github'), 'invalid trusted origin')
        require(workspace.lane == 'science' and workspace.release_store_root is not None,
                'Science workspace required')
        self.workspace = workspace
        self.grant_path = Path(lane_grant_path)
        self.grant_sha256 = lane_grant_sha256
        self.grant = ws.LaneGrant.load(self.grant_path, expected_sha256=lane_grant_sha256)
        self.grant.check_workspace(workspace)
        require(self.grant.max_jobs == 1 and self.grant.revocable
                and set(self.grant.operations) <= {FIXTURE, MISSING}
                and self.grant.base_commit == workspace.lab_commit,
                'fixture-only single-job grant required')
        self.spec_path = Path(spec_path)
        self.spec_sha256 = spec_sha256
        self.mission_grant_path = Path(mission_grant_path)
        self.mission_grant_sha256 = mission_grant_sha256
        self.release_sha256 = release_manifest_sha256
        self.env = OfflineVenvFactory(snapshot, dependency_manifest_sha256,
                                      pytest_version=pytest_version)
        self.origin = origin
        self.store = rel.ScienceReleaseStore(workspace.release_store_root)
        self.job = _BoundLaneStore(workspace=workspace, grant=self.grant)
        self.intake = self.job.root / 'intake.json'
        self.result = self.job.root / 'science-result.json'
        self.claim_path = self.job.root / 'science-claim.json'
        self.closeout_path = self.job.root / 'science-closeout.json'

    def parse(self, raw: bytes) -> dict:
        require(type(raw) is bytes and 0 < len(raw) <= MAX_REQUEST, 'request size invalid')
        doc = _strict_json(raw)
        require(type(doc) is dict and set(doc) == FIELDS and doc['schema'] == SCHEMA,
                'closed Science request schema mismatch')
        require(doc['lane_grant_sha256'] == self.grant_sha256
                and doc['release_manifest_sha256'] == self.release_sha256
                and doc['spec_sha256'] == self.spec_sha256, 'request pin mismatch')
        r = doc['request']
        require(type(r) is dict and set(r) == REQUEST_FIELDS, 'closed lane request schema mismatch')
        require(r['operation'] in (FIXTURE, MISSING) and r['mission_type'] == 'nrg-mission/1'
                and r['paths'] == ['nrg_mission/admission.py'], 'outside fixture operation scope')
        self.grant.check_request(r, workspace=self.workspace)
        require(r['created_at'] >= self.grant.issued_at, 'request predates local grant')
        args = doc['operation_args']
        if r['operation'] == FIXTURE:
            require(type(args) is dict and set(args) == {'fixture_id', 'expected_value'}
                    and type(args['expected_value']) is int and abs(args['expected_value']) <= 10**9,
                    'invalid bounded fixture arguments')
            adm._slug(args['fixture_id'], 'fixture_id')
            require(doc['scientific_question'] is None and doc['proposed_acceptance'] is None
                    and doc['resource_estimate'] is None, 'fixture has unexpected capability fields')
        else:
            require(args == {}, 'unsupported fixture accepts no arguments')
            adm._text(doc['scientific_question'], 'scientific_question', adm.MAX_QUESTION_BYTES)
            adm._text(doc['proposed_acceptance'], 'proposed_acceptance', adm.MAX_ACCEPTANCE_BYTES)
            e = doc['resource_estimate']
            require(type(e) is dict and set(e) == {'wall_s', 'bytes'}
                    and type(e['wall_s']) in (int, float) and 0 <= e['wall_s'] <= 86400
                    and type(e['bytes']) is int and 0 <= e['bytes'] <= 2**40,
                    'invalid advisory resource estimate')
        return doc

    def _local_grant_live(self, remaining: Callable[[str], float]):
        remaining('authority')
        current = ws.LaneGrant.load(self.grant_path, expected_sha256=self.grant_sha256)
        ws.GrantStore(self.workspace).check_live(current)
        g = validate_grant(self.mission_grant_path, self.mission_grant_sha256)
        require(g.get('scope') == 'oc4-fixture-admission' and g.get('fixture_only') is True
                and g.get('production_launch') is False and g.get('origin') == self.origin
                and g.get('lane_grant_sha256') == self.grant_sha256
                and g.get('release_manifest_sha256') == self.release_sha256
                and g.get('workspace_id') == self.workspace.workspace_id
                and g.get('release_id') == self.workspace.release_id
                and g.get('lane') == 'science'
                and g.get('launch_authority') is True and g.get('hard_caps_resolved') is True,
                'local mission grant is not the bound fixture-only grant')
        require(g['issued_at'] >= self.grant.issued_at and g['expires_at'] <= self.grant.expires_at,
                'mission grant window exceeds lane authority')
        return current

    def _live(self, doc, remaining):
        self._local_grant_live(remaining).check_request(doc['request'], workspace=self.workspace)

    def preflight(self):
        def remaining(phase):
            left = min(60.0, self.grant.expires_at-time.time())
            require(left>0, 'readiness expired: '+phase)
            return left
        with selection_lock(self.store.root):
            self._local_grant_live(remaining)
            self._selection(remaining)
            self._spec()
            self._local_grant_live(remaining)

    def _selection(self, remaining):
        remaining('release verification')
        w = self.workspace
        w.verify_layout()
        # Verify installed dependencies before select_for_new_mission runs
        # the Python prefix probe (which would otherwise import site code).
        self.env.verify(w.venv_python.parent.parent.parent, w.venv_python, remaining=remaining)
        chosen = rel.select_for_new_mission(store_root=self.store.root,
                                           workspace=w, quiescent=True)
        require(chosen['verdict'] == 'SELECTED' and chosen['manifest_sha256'] == self.release_sha256
                and chosen['source_root'] == str(w.source_root)
                and chosen['venv_python'] == str(w.venv_python), 'release selection or paths changed')
        record = self.store.current()['record']
        m = rel.ReleaseManifest.from_record(record)
        require(m.policy_schema == 'oc3-fixture-only-1' and m.nrg_commit is None
                and m.nrg_build_sha256 is None and m.mechanism_sha256 is None
                and m.config_sha256 is None and w.nrg_commit is None and w.nrg_build_sha256 is None,
                'only the adopted OC3 non-native fixture is authorized')
        require(m.environment_lock_sha256 == self.env.manifest_sha256,
                'release dependency pin mismatch')
        require(any(role == 'tool_policy' and h == w.tool_policy_sha256 for _, h, role in m.artifacts),
                'workspace tool policy mismatch')
        review = Path(record['artifact_root']) / 'review.json'
        require(sha(read_regular(review, 2 * 1024 * 1024)) == m.review_evidence_sha256,
                'review evidence changed')
        # The trusted controller calls the existing pure operation in-process.
        # Prove the executed admission/validation modules are the same bytes
        # as the selected fixture release, not a second implementation.
        from nrg_mission import spec as spec_module
        for mod in (adm, spec_module):
            selected = w.source_root / 'nrg_mission' / Path(mod.__file__).name
            require(sha(read_regular(selected, 2**20)) == sha(read_regular(Path(mod.__file__), 2**20)),
                    'controller admission code differs from selected release')
        remaining('release readback')
        return m

    def _spec(self):
        raw = read_regular(self.spec_path, 64 * 1024)
        require(sha(raw) == self.spec_sha256, 'local fixture spec changed')
        spec = validate_spec(_strict_json(raw))
        require(spec['mission_id'] == self.grant.job_id
                and spec['grant_sha256'] == self.mission_grant_sha256
                and not spec.get('reference') and not spec.get('inheritance'), 'fixture spec binding mismatch')
        # These pins identify the pure fixture and spec module, never a native executable.
        expected = {'computing_module': self.workspace.source_root / 'nrg_mission/admission.py',
                    'interface': self.workspace.source_root / 'nrg_mission/spec.py'}
        require(set(spec['pins']) == set(expected)
                and all(spec['pins'][k]['path'] == str(v) for k,v in expected.items()),
                'fixture source pins mismatch')
        check_pins(spec)
        return spec

    def execute(self, raw: bytes, *, authority_check=None, publish_claim=None) -> dict:
        """Trusted adapters call this once. No replay even after interrupted intake.

        The optional GitHub check is a transport identity check, not an
        execution grant. Local execution uses exactly the same local gates.
        """
        require((self.origin == 'github') == (authority_check is not None)
                and (self.origin == 'github') == (publish_claim is not None),
                'origin requires its configured authority adapter')
        doc = self.parse(raw)
        begin = time.monotonic()
        deadline = min(self.grant.expires_at, doc['request']['expires_at'])
        def remaining(phase):
            left = min(self.grant.max_wall_s - (time.monotonic() - begin), deadline - time.time())
            require(math.isfinite(left) and left > 0, 'fixture deadline: ' + phase)
            return left
        proof = None
        def authority():
            nonlocal proof
            self._live(doc, remaining)
            if authority_check is not None:
                observed = authority_check()
                require(type(observed) is dict and set(observed) == {'pr_number','review_id','head_commit'},
                        'invalid remote authority binding')
                require(proof is None or observed == proof, 'remote authority identity changed')
                proof = observed
            self._live(doc, remaining)
        with selection_lock(self.store.root):
            require(not self.intake.exists() and not self.result.exists() and self.job.consumed() == 0,
                    'fixture already consumed or interrupted; inspect, never rerun')
            authority()
            require(self.grant.max_bytes >= 256 * 1024, 'insufficient bounded receipt reserve')
            manifest = self._selection(remaining)
            spec = self._spec()
            authority()
            fresh(self.intake, raw)
            evidence = {'schema': RESULT_SCHEMA, 'origin': self.origin,
                        'request_sha256': sha(raw), 'lane_grant_sha256': self.grant_sha256,
                        'release_manifest_sha256': self.release_sha256, 'release_commit': manifest.lab_commit,
                        'job_id': self.grant.job_id, 'grant_id': self.grant.grant_id,
                        'operation': doc['request']['operation'], 'production_launch': False,
                        'fixture_only': True, 'accepted': False, 'remote_proof': proof}
            try:
                # Bind the full incoming bytes to the actual durable lane claim.
                def claimed(record):
                    claim = {'schema':'nrg-oc4-science-claim/1', 'request_sha256':sha(raw),
                             'grant_sha256':self.grant_sha256,'job_id':self.grant.job_id,
                             'origin':self.origin,'remote_proof':proof,
                             'lane_claim_receipt_sha256':record['receipt']['sha256']}
                    claim_raw = canonical(claim)
                    fresh(self.claim_path, claim_raw)
                    if publish_claim is not None:
                        publish_claim(claim_raw)
                    authority()
                self.job.on_claim = claimed
                self.job.began = begin
                operation = doc['request']['operation']
                if operation == MISSING:
                    require(operation not in adm.OPERATION_REGISTRY, 'missing-operation fixture is unexpectedly registered')
                    self.job.claim(doc['request'])
                # Existing admission owns the operation; the fixture flags are
                # local authority for no-child computation only, not G hard caps.
                outcome = adm.admit_science_mission(spec,
                    grant_path=self.mission_grant_path, grant_sha256=self.mission_grant_sha256,
                    release=manifest, workspace=self.workspace, operation=operation,
                    operation_args=doc['operation_args'], launch_authority=True,
                    hard_caps_resolved=True, lane_store=self.job, request=doc['request'],
                    release_store=self.store)
                # Store raw operation evidence even if the final authority check refuses it.
                outcome_raw = canonical(outcome)
                fresh(self.job.root / 'operation-evidence.json', outcome_raw)
                evidence['operation_evidence_sha256'] = sha(outcome_raw)
                evidence['executed_operation'] = outcome['executed_operation']
                if operation == MISSING:
                    require(outcome['disposition'] == 'HOLD' and outcome['code'] == 'unsupported_operation'
                            and not outcome['executed_operation'], 'missing operation did not refuse safely')
                    capability = adm.build_capability_request(workspace_id=self.workspace.workspace_id,
                        release_id=self.workspace.release_id, mission_id=self.grant.job_id,
                        scientific_question=doc['scientific_question'], missing_operation=operation,
                        first_fault=outcome['first_fault'], evidence_sha256=sha(outcome_raw),
                        proposed_acceptance=doc['proposed_acceptance'], resource_estimate=doc['resource_estimate'],
                        disposition='HOLD')
                    cap_raw = canonical(capability)
                    fresh(self.job.root / 'capability-request.json', cap_raw)
                    evidence['capability_request_sha256'] = sha(cap_raw)
                    evidence['capability_request'] = capability
                    evidence['disposition'] = 'HOLD'
                    evidence['code'] = 'unsupported_operation'
                    self.job.charge(wall_s=0, bytes_written=0)
                else:
                    require(outcome['disposition'] == 'ACCEPTED' and outcome['scientific_verdict'] == 'FIXTURE_ONLY'
                            and outcome['production_execution'] is False, 'fixture admission did not pass')
                    evidence.update(disposition='ACCEPTED', code='fixture_accepted', result=outcome['result'],
                                    evidence_sha256=outcome['evidence_sha256'])
                authority()
                self._selection(remaining)
                self._spec()
                authority()
                evidence['wall_s'] = time.monotonic() - begin
                # Charge the existing budget at operation completion; measure
                # the later receipt footprint separately with closeout reserve.
                measured = sum(p.stat().st_size for p in self.job.root.rglob('*') if p.is_file())
                require(measured + MAX_RESULT * 2 <= self.grant.max_bytes, 'fixture receipt budget exhausted')
                evidence['receipt_bytes_before_closeout'] = measured
                evidence['accepted'] = evidence['disposition'] == 'ACCEPTED'
            except Exception as exc:
                evidence.update(disposition='STOP', code='service_stop', accepted=False,
                                first_fault={'stage':'science_service', 'error':str(exc)[:512]})
            # Serialize local revocation with the durable acceptance decision.
            # External review was rechecked above; it is not a distributed lock.
            grants = ws.GrantStore(self.workspace)
            with ws._locked(grants.path):
                if evidence['disposition'] in ('ACCEPTED', 'HOLD'):
                    try:
                        self._live(doc, remaining)
                    except Exception as exc:
                        evidence.update(disposition='STOP', code='service_stop', accepted=False,
                                        first_fault={'stage':'acceptance_authority', 'error':str(exc)[:512]})
                evidence['production_execution'] = False
                evidence['promotion'] = False
                evidence['scientific_verdict'] = 'FIXTURE_ONLY' if evidence['accepted'] else 'NOT_EVALUATED'
                evidence['consumed'] = self.job.consumed()
                if self.claim_path.is_file():
                    evidence['claim_sha256'] = sha(read_regular(self.claim_path, MAX_RESULT))
                out = canonical(evidence)
                require(len(out) <= MAX_RESULT, 'fixture result exceeds receipt ceiling')
                # Preserve bytes before the ledger commits their identity. A crash
                # between the writes leaves an unaccepted, non-replayable artifact.
                fresh(self.result, out)
                require(read_regular(self.result, MAX_RESULT) == out, 'result readback mismatch')
                if self.job.entry() is not None:
                    with self.job.ledger:
                        if evidence['disposition'] in ('ACCEPTED', 'HOLD'):
                            # Fail closed if receipt staging consumed the last
                            # authorized instant. An unbound file is not acceptance.
                            self._live(doc, remaining)
                        self.job.ledger.mark(self.grant.job_id,
                            'completed' if evidence['accepted'] else 'rejected' if evidence['disposition']=='HOLD' else 'failed',
                            science_result_sha256=sha(out), intake_sha256=sha(raw))
            grants = ws.GrantStore(self.workspace)
            status = next(g for g in grants.status()['grants'] if g['grant_id']==self.grant.grant_id)
            if status['state'] != 'revoked':
                grants.revoke(self.grant.grant_id)
            status = next(g for g in grants.status()['grants'] if g['grant_id']==self.grant.grant_id)
            require(status['state']=='revoked','single-use fixture grant did not close')
            fresh(self.closeout_path, canonical({'schema':'nrg-oc4-science-closeout/1',
                'grant_id':self.grant.grant_id,'authority_closed':True,'result_sha256':sha(out),
                'consumed':self.job.consumed()}))
            return evidence

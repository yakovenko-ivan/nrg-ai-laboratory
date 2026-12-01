"""Local-only, single-use Development admission for OC5B.

Reuse DevelopmentSupervisor's actual dispatch engine, not its remote transport
or PR admission. Local authority is installed by the operator-owned launcher.
The model may propose an objective but cannot choose paths, grant or tests.
This is cooperative same-user policy, not a security sandbox.
"""
from __future__ import annotations
import math
import json
import os
import time
from pathlib import Path
from nrg_control import supervisor as sup, role_dispatch as rd, offline_env as oe
from nrg_control.local_lead import load, text, journal_lock
from nrg_control.science_service import canonical, fresh, require, sha

EDIT = 'nrg_mission/fixture_exhaustive.py'
ORACLE = 'tests/test_oc5b_exhaustive_oracle.py'
CATALOG = {'exhaustive-oracle': ORACLE, 'numeric-limits': 'tests/test_nrg_mission_numeric_limits.py'}
JOB = 'exhaustive-check'
SCHEMA = 'nrg-oc5b-local-development/1'
CAP_SHA = '5ecae4b271a36f8efffd2340e29ec268e58fd5640b9f7055381287b6ba15a359'
MAX_TOKENS = 1_000_000
# Limits are UTF-8 bytes, not Python code points or JS UTF-16 units.
RATIONALE_BYTES = 4096
RECONCILIATION_BYTES = 4096
CONCLUSION_BYTES = 8192
NEXT_ACTION_BYTES = 4096
TOOL_ARG_BYTES = 32768
TECHNICAL_OBJECTIVE = ('Implement check_exhaustive() in nrg_mission/fixture_exhaustive.py. Read the protected oracle '+ORACLE+' and existing nrg_mission/admission.py. '
    'Use actual existing registry fixture_evaluate with mission_id probe-ab and fixture_id oc5-lead-probe once per v=0..96. '
    'Return per-input records, match count, complete PASS or fail-hard partial FAIL; no IO, subprocess, registry change or promotion. '
    'Do not change any test. This checks only the bounded identity mapping, not wraparound.')

class NoTransport:
    def __init__(self,*args,**kwargs): pass
    def __getattr__(self,name): raise sup.SafetyStop('local-only service has no transport: '+name)

class LocalGrant:
    """Only the execution-engine fields; no PR, principal or review proof."""
    attempt_id = sup.DEV_WORKSPACE  # use the existing strict engine
    control_repo = 'local-only'
    control_branch = 'local-only'
    grant_id = 'oc5b-local-single-use'
    max_remote_jobs = 1  # inherited review-budget ceiling; no remote authority
    model = sup.DEV_MODEL
    thinking = sup.DEV_THINKING
    test_catalog = CATALOG
    def __init__(self, path, pin):
        self.path=Path(path); self.source_sha256=pin; d=load(self.path,pin)
        require(set(d)=={'schema','origin','baseline','expires_at','capability_sha256','review_policy','edit_paths','max_jobs','production_launch','promotion','remote_execution'},'local grant schema drift')
        require(d['schema']==SCHEMA and d['origin']=='local' and d['capability_sha256']==CAP_SHA and d['edit_paths']==[EDIT] and type(d['max_jobs']) is int and d['max_jobs']==1 and all(d[k] is False for k in ('production_launch','promotion','remote_execution')),'local grant exceeds scope')
        require(sup._COMMIT_RE.fullmatch(d['baseline']) and type(d['expires_at']) in (int,float) and math.isfinite(d['expires_at']),'invalid local grant identity/deadline')
        require(type(d['review_policy']) is dict and set(d['review_policy'])=={'policy_path','policy_sha256','role_root','pi_sha256'},'invalid local role policy')
        require(not self.path.stat().st_mode & 0o222,'local grant must be immutable')
        self.baseline=d['baseline']; self.expires_at=d['expires_at']; self.review_policy=d['review_policy']
    def remaining_seconds(self): return max(0.,self.expires_at-time.time())

class TraceWorker(sup.DevelopmentPiWorker):
    """Keep the existing RPC worker/tool policy and capture real events."""
    def __init__(self, *, trace, **kw):
        super().__init__(**kw); self.trace=trace; self.nbytes=0
    def _child_env(self):
        env=super()._child_env()
        for k in list(env):
            if k.startswith('NRG_OC5') or k=='PYTHONPATH': env.pop(k,None)
        env.update(GIT_CONFIG_GLOBAL='/dev/null',GIT_CONFIG_SYSTEM='/dev/null',GIT_ALLOW_PROTOCOL='file')
        return env
    def _read_record(self,deadline,stop_check=None):
        record=super()._read_record(deadline,stop_check)
        if record is not None:
            raw=(json.dumps(record,ensure_ascii=True,separators=(',',':'))+'\n').encode(); self.nbytes+=len(raw)
            if self.nbytes>8*2**20: raise sup.SafetyStop('implementation trace exceeded cap')
            with self.trace.open('ab') as f: f.write(raw); f.flush()
            if record.get('type')=='tool_execution_start' and record.get('toolName') not in ('read','write','edit'):
                raise sup.SafetyStop('implementation worker used unapproved tool')
        return record

class LocalDevelopment(sup.DevelopmentSupervisor):
    def __init__(self, *, root, baseline, grant_path, grant_pin, snapshot, dependency_pin, python_bin, pi_bin, parent_stop, pytest_version='8.3.5'):
        self.root=Path(root); self.parent_stop=Path(parent_stop)
        g=LocalGrant(grant_path,grant_pin)
        super().__init__(state_root=self.root,control_workdir=self.root/'unused-transport',candidate_root=baseline,
            grant=g,require_github=False,transport_factory=NoTransport,python_bin=python_bin,pi_bin=pi_bin,
            venv_factory=oe.OfflineVenvFactory(Path(snapshot),dependency_pin,pytest_version=pytest_version),
            child_timeout=240,git_timeout=60,outer={'max_corrections_per_blocker':0})
        self.grant_path=Path(grant_path)
        self._service_deadline_mono=time.monotonic()+g.remaining_seconds()
        self.claim_path=self.root/'LOCAL_CLAIM.json'; self.result_path=self.root/'LOCAL_RESULT.json'
        require((self.root/'authority').is_dir(), 'missing local authority lock root')
    def _stop_requested(self):
        return self.parent_stop.exists() or (self.root/'STOP').exists() or super()._stop_requested()
    def _check_dispatch_authority(self,entry,phase):
        self._execution_remaining(phase)
        current=LocalGrant(self.grant_path,self.grant.source_sha256)
        m=entry.get('mission_manifest')
        require(type(m) is dict and set(m)=={'job_id','base_revision','modification_paths','test_ids','objective','expires_at','capability_sha256','scientific_rationale','review_reconciliation'},'invalid local manifest')
        require(m['job_id']==JOB and m['base_revision']==current.baseline and m['modification_paths']==[EDIT] and m['test_ids']==list(CATALOG) and m['capability_sha256']==CAP_SHA and m['expires_at']==current.expires_at,'local manifest exceeds exact grant')
        require(m['objective']==TECHNICAL_OBJECTIVE,'fixed technical objective drift')
        text(m['scientific_rationale'],RATIONALE_BYTES,'rationale'); text(m['review_reconciliation'],RECONCILIATION_BYTES,'review reconciliation')
        claim=load(self.claim_path,entry['claim_sha256'])
        require(claim=={'origin':'local','grant_sha256':current.source_sha256,'manifest_sha256':sha(canonical(m)),'job_id':JOB},'local claim drift')
        require(load(self.root/'LOCAL_MANIFEST.json',claim['manifest_sha256'])==m,'local manifest bytes changed')
        require(sup._git_head(self.candidate_root)==current.baseline and not sup._git(self.candidate_root,'status','--porcelain','--untracked-files=all').stdout.strip(),'development source changed')
        self._execution_remaining(phase); return m
    def _run_development_worker(self,child,prompt,*,timeout):
        started=child.parent/'WORKER_STARTED.json'; trace=child.parent/'worker.jsonl'
        fresh(started,canonical({'model':self.grant.model,'tools':['read','write','edit'],'prompt_sha256':sha(prompt.encode())}))
        # Trace is evidence, not an instruction channel.
        with trace.open('xb'): pass
        worker=TraceWorker(cwd=child,model=self.grant.model,thinking=self.grant.thinking,pi_bin=self.pi_bin,trace=trace)
        self.worker=worker
        try:
            worker.start(('read','write','edit'))
            if worker._proc is not None: self._set_child(worker._proc.pid)
            reply=worker.run_prompt(prompt,tools=('read','write','edit'),deadline_seconds=min(timeout,self._execution_remaining('worker prompt')),stop_check=self._worker_should_stop)
            usage=rd.parse_usage(trace.read_text())['usage']
            require(reply.strip()=='DONE' and 0<usage['totalTokens']<=MAX_TOKENS and usage['responses']>0,'implementation reply or resource gate failed')
            fresh(child.parent/'WORKER_RESULT.json',canonical({'usage':usage,'trace_sha256':sha(trace.read_bytes()),'reply':reply}))
        finally:
            worker.stop(); self.worker=None; self._set_child(None)
    def _review_checkpoint(self,job_id,child,base,result_commit,test_results,entry):
        # Reuse the accepted independent review machinery, including source
        # recheck. The operator's existing exact-marker policy is unchanged.
        return super()._review_checkpoint(job_id,child,base,result_commit,test_results,entry)
    def execute(self, rationale, review_reconciliation):
        text(rationale,RATIONALE_BYTES,'rationale'); text(review_reconciliation,RECONCILIATION_BYTES,'review reconciliation')
        with journal_lock(self.root):
            require(not self.claim_path.exists() and not self.result_path.exists() and not (self.root/'REVOKE').exists(),'local Development authority already consumed or revoked')
            self._execution_remaining('local Development preflight'); self._load_architect_policy()
            require(self.github is None and isinstance(self.transport,NoTransport),'local adapter unexpectedly has remote transport')
            require(sup._git_head(self.candidate_root)==self.grant.baseline and not sup._git(self.candidate_root,'status','--porcelain','--untracked-files=all').stdout.strip(),'local Development baseline drift')
            require(not (self.candidate_root/EDIT).exists() and (self.candidate_root/ORACLE).is_file(),'unexpected implementation or missing frozen oracle')
            # Retain scientific reasoning as data. The worker receives only
            # the fixed operator-owned technical objective, never model prose.
            manifest={'job_id':JOB,'base_revision':self.grant.baseline,'modification_paths':[EDIT],'test_ids':list(CATALOG),'objective':TECHNICAL_OBJECTIVE,'scientific_rationale':rationale,'review_reconciliation':review_reconciliation,'expires_at':self.grant.expires_at,'capability_sha256':CAP_SHA}
            raw=canonical(manifest); fresh(self.root/'LOCAL_MANIFEST.json',raw)
            claim=canonical({'origin':'local','grant_sha256':self.grant.source_sha256,'manifest_sha256':sha(raw),'job_id':JOB}); fresh(self.claim_path,claim)
            entry={'mission_manifest':manifest,'claim_sha256':sha(claim)}
            out={'accepted':False,'disposition':'HOLD','origin':'local','claim_sha256':sha(claim),'capability_sha256':CAP_SHA,'promotion':False,'production_launch':False}
            try:
                self._check_dispatch_authority(entry,'local dispatch')
                with self._dispatch_git_budget(): result=self._dispatch(JOB,entry)
                out['dispatch']=result
                require(result['test_rc']==0 and result['changed_paths']==[EDIT] and result['architect_review']['verdict']=='PASS','implementation, tests or architect gate not accepted')
                attempt=self.root/'attempts'/self.grant.grant_id/JOB
                out['test_log_sha256']={t['log']:sha(oe.read_regular(attempt/t['log'],2**20)) for t in result['test_results']}
                # Revoke takes this same short lock; dispatch does not block STOP.
                with journal_lock(self.root/'authority'):
                    with self._dispatch_git_budget(): self._check_dispatch_authority(entry,'local acceptance')
                    out.update(accepted=True,disposition='PROMOTION_AUTHORITY_PENDING')
                    fresh(self.result_path,canonical(out))
                    fresh(self.root/'REVOKE',b'local single-use authority closed\n')
                return out
            except BaseException as exc:
                out['first_failure']={'type':type(exc).__name__,'reason':str(exc)[:800]}
                if not self.result_path.exists(): fresh(self.result_path,canonical(out))
                raise
            finally:
                with journal_lock(self.root/'authority'):
                    if not (self.root/'REVOKE').exists(): fresh(self.root/'REVOKE',b'local single-use authority closed\n')

"""Shared dispatcher tests: real clone, offline venv, oracle, commit, custody.
Implementation and independent review responses are explicit model doubles.
"""
import json, os, subprocess, sys, time
from pathlib import Path
import pytest
from nrg_control import offline_env as oe, supervisor as sup, role_dispatch as rd
from nrg_control.local_development import LocalDevelopment, LocalGrant, CAP_SHA, JOB, EDIT, ORACLE, SCHEMA
from nrg_control.local_continuation import Continuation, verify_trace, first_tool_failure, TOOLS, PILOT_SHA, SCI_SHA
from nrg_control.local_development import TECHNICAL_OBJECTIVE, RATIONALE_BYTES, RECONCILIATION_BYTES, CONCLUSION_BYTES, NEXT_ACTION_BYTES, TOOL_ARG_BYTES
REJECTED=json.loads(Path(__file__).with_name("oc5b_rejected_arguments.json").read_text())
from nrg_control.science_service import canonical, fresh, sha
from test_operational_offline_env import source_hashes, offline_factory

IMPLEMENTATION='''from nrg_mission import admission

def check_exhaustive():
    rows=[]
    for v in range(97):
        try:
            r=admission.OPERATION_REGISTRY['fixture_evaluate']({'mission_id':'probe-ab'},{'fixture_id':'oc5-lead-probe','expected_value':v})
            e=r['result']
            if r['accepted'] is not True or e['deterministic'] is not True or e['production_execution'] is not False or type(e['observed_value']) is not int or e['observed_value'] != v:
                return {'verdict':'FAIL','matches':len(rows),'records':rows,'reason':'invalid or mismatched response'}
            rows.append({'input':v,'observed_value':e['observed_value'],'deterministic':True})
        except Exception as e:
            return {'verdict':'FAIL','matches':len(rows),'records':rows,'reason':type(e).__name__}
    return {'verdict':'PASS','matches':len(rows),'records':rows}
'''

def git(root,*args): return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
def grant_document(base,policy):
    return {'schema':SCHEMA,'origin':'local','baseline':base,'expires_at':time.time()+300,'capability_sha256':CAP_SHA,'review_policy':policy,'edit_paths':[EDIT],'max_jobs':1,'production_launch':False,'promotion':False,'remote_execution':False}

@pytest.fixture
def local(tmp_path,offline_factory,monkeypatch):
    source=Path(os.environ['OC5B_ORACLE_BASE']).resolve(); base=git(source,'rev-parse','HEAD')
    roles=tmp_path/'roles'; (roles/'.pi/agents').mkdir(parents=True)
    role_specs={}
    for name in rd.ROLES:
        raw=(Path(__file__).parents[1]/'.pi/agents'/f'{name}.md').read_bytes(); fresh(roles/'.pi/agents'/f'{name}.md',raw)
        role_specs[name]={'definition_sha256':sha(raw),'model':sup.DEV_MODEL,'thinking':'medium','tools':'read,grep,find,ls','max_deadline_s':120}
    pp=tmp_path/'policy.json'; fresh(pp,canonical({'schema':rd.POLICY_SCHEMA,'root':str(roles),'roles':role_specs,'budget':{'max_invocations':1,'max_total_tokens':1_000_000}}))
    py=Path(sys.executable); pin=sha(py.resolve().read_bytes())
    root=tmp_path/'development'; (root/'authority').mkdir(parents=True); gp=root/'GRANT.json'
    data=grant_document(base,{'policy_path':str(pp),'policy_sha256':sha(pp.read_bytes()),'role_root':str(roles),'pi_sha256':pin}); fresh(gp,canonical(data))
    svc=LocalDevelopment(root=root,baseline=source,grant_path=gp,grant_pin=sha(gp.read_bytes()),snapshot=offline_factory.snapshot,dependency_pin=offline_factory.manifest_sha256,python_bin=str(py),pi_bin=str(py),parent_stop=tmp_path/'STOP',pytest_version=pytest.__version__)
    def worker(child,prompt,*,timeout):
        assert 'Do not change any test' in prompt
        assert TECHNICAL_OBJECTIVE in prompt
        assert REJECTED['nrg_continue_develop']['rationale'] not in prompt
        assert REJECTED['nrg_continue_develop']['review_reconciliation'] not in prompt
        (child/EDIT).write_text(IMPLEMENTATION)
        trace=b'{"type":"model-test-double"}\n'; fresh(child.parent/'worker.jsonl',trace)
        fresh(child.parent/'WORKER_RESULT.json',canonical({'usage':{'totalTokens':123,'responses':1,'costUsd':0.0},'trace_sha256':sha(trace),'reply':'DONE'}))
    monkeypatch.setattr(svc,'_run_development_worker',worker)
    def role(self,name,prompt,**kw):
        assert name=='nrg-architect'; head=git(self.cwd,'rev-parse','HEAD')
        p=self.evidence_dir/'architect-final.json'; raw=canonical({'role':name,'rc':0,'deadline_hit':False,'final_text':f'ARCHITECT_REVIEW: PASS commit={head}','usage':{'totalTokens':123,'responses':1,'costUsd':0.0}}); fresh(p,raw)
        self._save_budget({'invocations':1,'tokens':123,'cost_usd':0.0,'roles':{}})
        return {'evidence_path':str(p),'sha256':sha(raw),'rc':0,'deadline_hit':False}
    monkeypatch.setattr(rd.RoleDispatcher,'invoke',role)
    # WSL uses original 8.3.5 guard. Explicit sandbox test substitution only.
    if pytest.__version__!='8.3.5':
        def verify(child,python,*,timeout):
            p=subprocess.check_output([str(python),'-c','import pytest,nrg_mission;print(pytest.__version__);print(nrg_mission.__file__)'],cwd=child,env=oe.test_environment(),text=True,timeout=timeout).splitlines()
            assert p[0]==pytest.__version__ and Path(p[1]).is_relative_to(child)
        monkeypatch.setattr(svc,'_verify_dev_venv',verify)
    return svc

def test_actual_local_dispatch_with_frozen_oracle(local,monkeypatch):
    import nrg_control.local_continuation as lc
    root=local.root.parent; prior=Path(os.environ['OC5B_PRIOR_EVIDENCE']); (root/'prior').mkdir(); (root/'journal').mkdir()
    for n,h in [('PILOT_RESULT.json',PILOT_SHA),('scientist-final.json',SCI_SHA)]:
        raw=(prior/n).read_bytes(); assert sha(raw)==h; fresh(root/'prior'/n,raw)
    cfg={'schema':'nrg-oc5b-continuation/1','grant_sha256':local.grant.source_sha256,'baseline':local.grant.baseline,'dependency_sha256':local.venv_factory.manifest_sha256,'pytest_version':pytest.__version__,'python':sys.executable,'pi':sys.executable,'expires_at':local.grant.expires_at,'fixture_only':True,'promotion':False,'production_launch':False,'remote_execution':False}
    p=root/'CONFIG.json'; fresh(p,canonical(cfg)); obj=Continuation(p,sha(p.read_bytes()))
    monkeypatch.setattr(lc,'LocalDevelopment',lambda **kw:local)
    obj.call('status',{}); out=obj.call('develop',REJECTED['nrg_continue_develop'])['payload']
    assert out['accepted'] and out['disposition']=='PROMOTION_AUTHORITY_PENDING'
    assert out['dispatch']['changed_paths']==[EDIT] and out['dispatch']['test_rc']==0
    assert out['dispatch']['architect_review']['verdict']=='PASS'
    assert out['test_log_sha256'] and local.result_path.exists() and (local.root/'REVOKE').exists()
    assert not local.control_workdir.exists() and local.github is None
    manifest=json.loads((local.root/'LOCAL_MANIFEST.json').read_text()); assert manifest['scientific_rationale']==REJECTED['nrg_continue_develop']['rationale'] and manifest['review_reconciliation']==REJECTED['nrg_continue_develop']['review_reconciliation'] and manifest['objective']==TECHNICAL_OBJECTIVE
    # Use a synthetic size-matched finish payload as a boundary/custody test.
    obj.call('finish',REJECTED['nrg_continue_finish'])
    final=obj.finalize(); assert final['verdict']=='OC5B_LOCAL_DEVELOPMENT_PASS' and final['authority_closed']
    assert final['candidate_commit']==out['dispatch']['result_commit']
    with pytest.raises(Exception): local.execute('second request','test review')
    # Finalizer independently detects test-log tampering.
    log=local.root/'attempts'/local.grant.grant_id/JOB/'attempt-1-0.txt'; log.write_text('tampered')
    with pytest.raises(Exception,match='test log custody'): obj.finalize()

def test_revocation_before_claim(local):
    fresh(local.parent_stop,b'STOP\n')
    with pytest.raises(Exception,match='stop/revoke'): local.execute('test','test review')
    assert not local.claim_path.exists()

def test_protected_file_mutation_rejected(local,monkeypatch):
    def worker(child,prompt,*,timeout):
        (child/EDIT).write_text(IMPLEMENTATION); (child/ORACLE).write_text('def test_fake(): pass\n')
    monkeypatch.setattr(local,'_run_development_worker',worker)
    with pytest.raises(Exception,match='protected file'): local.execute('test','test review')
    assert not json.loads(local.result_path.read_text())['accepted'] and (local.root/'REVOKE').exists()

def test_claim_and_grant_tamper_refused(local,monkeypatch):
    def dispatch(job,entry):
        local.grant_path.chmod(0o600); local.grant_path.write_bytes(local.grant_path.read_bytes()+b' ')
        local._check_dispatch_authority(entry,'local acceptance')
    monkeypatch.setattr(local,'_dispatch',dispatch)
    with pytest.raises(Exception,match='pinned local input changed'): local.execute('test','test review')
    assert local.claim_path.exists() and (local.root/'REVOKE').exists()

def test_exact_local_grant_scope_rejects_expansion(tmp_path):
    data=grant_document('a'*40,{'policy_path':'/tmp/p','policy_sha256':'b'*64,'role_root':'/tmp/r','pi_sha256':'c'*64}); data['max_jobs']=2
    p=tmp_path/'grant.json'; fresh(p,canonical(data))
    with pytest.raises(Exception,match='scope'): LocalGrant(p,sha(p.read_bytes()))

def test_full_specialist_feedback_and_journal_binding(tmp_path):
    prior=Path(os.environ['OC5B_PRIOR_EVIDENCE']); (tmp_path/'prior').mkdir(); (tmp_path/'journal').mkdir(); (tmp_path/'development/authority').mkdir(parents=True)
    for n,h in [('PILOT_RESULT.json',PILOT_SHA),('scientist-final.json',SCI_SHA)]:
        raw=(prior/n).read_bytes(); assert sha(raw)==h; fresh(tmp_path/'prior'/n,raw)
    data=grant_document('a'*40,{'policy_path':'/tmp/p','policy_sha256':'b'*64,'role_root':'/tmp/r','pi_sha256':'c'*64}); gp=tmp_path/'development/GRANT.json'; fresh(gp,canonical(data))
    cfg={'schema':'nrg-oc5b-continuation/1','grant_sha256':sha(gp.read_bytes()),'baseline':data['baseline'],'dependency_sha256':'d'*64,'pytest_version':pytest.__version__,'python':sys.executable,'pi':sys.executable,'expires_at':data['expires_at'],'fixture_only':True,'promotion':False,'production_launch':False,'remote_execution':False}; p=tmp_path/'CONFIG.json'; fresh(p,canonical(cfg)); pin=sha(p.read_bytes())
    obj=Continuation(p,pin); st=obj.call('status',{}); assert st['scientist_review']==json.loads((prior/'scientist-final.json').read_text())['final_text'] and len(st['scientist_review'])>2400 and 'No wrap was exercised' in st['scientist_review']
    args={'conclusion':'HOLD, no development needed','next_action':'stop'}; result=obj.call('finish',args); final=obj.finalize(); assert final['verdict']=='HOLD' and final['authority_closed']
    registry={'active':sorted(TOOLS),'config_sha256':pin}
    def event(typ,name,ident,**kw): return {'type':typ,'toolName':name,'toolCallId':ident,**kw}
    def end(name,ident,data): return event('tool_execution_end',name,ident,isError=False,result={'content':[{'type':'text','text':json.dumps(data)}]})
    events=[event('tool_execution_start',TOOLS[0],'1',args={}),end(TOOLS[0],'1',st),event('tool_execution_start',TOOLS[2],'2',args=args),end(TOOLS[2],'2',result),{'type':'message_end','message':{'role':'assistant','usage':{'totalTokens':10},'content':[]}}, {'type':'agent_settled','aborted':False}]
    raw='\n'.join(json.dumps(e) for e in events)
    assert verify_trace(raw,final,registry,pin,st['scientist_review'])['full_review_delivered']
    with pytest.raises(Exception,match='feedback absent'): verify_trace(raw,final,registry,pin,st['scientist_review'][:2400])


def test_late_revocation_refuses_acceptance(local,monkeypatch):
    # Inject revocation after a nominal successful dispatch but before acceptance.
    def dispatch(job,entry):
        attempt=local.root/'attempts'/local.grant.grant_id/JOB; attempt.mkdir(parents=True)
        fresh(attempt/'test.txt',b'7 passed\n'); fresh(local.parent_stop,b'operator STOP\n')
        return {'test_rc':0,'changed_paths':[EDIT],'architect_review':{'verdict':'PASS'},'test_results':[{'log':'test.txt'}]}
    monkeypatch.setattr(local,'_dispatch',dispatch)
    with pytest.raises(Exception,match='stop/revoke'): local.execute('test','test review')
    assert json.loads(local.result_path.read_text())['accepted'] is False
    assert (local.root/'REVOKE').exists()


def test_representative_args_and_utf8_bounds():
    from nrg_control.local_lead import text
    for action,fields in [('develop',{'rationale':RATIONALE_BYTES,'review_reconciliation':RECONCILIATION_BYTES}),('finish',{'conclusion':CONCLUSION_BYTES,'next_action':NEXT_ACTION_BYTES})]:
        raw=REJECTED['nrg_continue_'+action]
        assert len(json.dumps(raw,ensure_ascii=False).encode())<=TOOL_ARG_BYTES
        for field,limit in fields.items():
            assert text(raw[field],limit,field)==raw[field]
            assert text('é'*(limit//2),limit,field)
            with pytest.raises(Exception,match='invalid bounded'): text('é'*(limit//2)+'a',limit,field)
            with pytest.raises(Exception,match='control character'): text('x\x00',limit,field)


def test_first_failure_precedes_closeout_and_rejects_later_success():
    first={'type':'tool_execution_end','toolName':TOOLS[1],'toolCallId':'failed','isError':True,'result':{'content':[{'type':'text','text':'Validation failed for tool: rationale too long'}]}}
    second=dict(first,toolName=TOOLS[2],toolCallId='later')
    raw='\n'.join(json.dumps(x) for x in [first,second,{'type':'agent_settled','aborted':False}])
    fault=first_tool_failure(raw)
    assert fault['tool']==TOOLS[1] and fault['trace_line']==1 and fault['tool_call_id']=='failed' and fault['reason'].startswith('Validation failed')
    assert fault['event_sha256']==sha(raw.splitlines()[0].encode())
    with pytest.raises(Exception,match='first tool failure'): verify_trace(raw,{}, {},'a'*64,'')
    assert first_tool_failure('{"type":"agent_settled","aborted":false}') is None

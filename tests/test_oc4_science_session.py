from pathlib import Path
import json, time
from test_oc4_science_intake import selected, source_hashes, ApiDouble, git, iso
from nrg_control import workspaces as ws, pr_authority as auth
from nrg_control.science_service import FIXTURE, MISSING, canonical, sha
from nrg_control.science_transport import ScienceGitAdapter
from nrg_control.science_session import run_two
from nrg_control.transport import GitTransport
import pytest


def run_fixture_session(selected,tmp_path,fail=False):
    w,h,snapshot,pin=selected
    # Separate test-owned runtime/state; selected immutable source and release are shared.
    doc=w.to_document(); state=w.root/('session-state-'+tmp_path.name); state.mkdir()
    runtime=w.root/('session-runtime-'+tmp_path.name); runtime.mkdir()
    doc.update(state_root=str(state),runtime_root=str(runtime))
    selected_doc={'workspace':doc,'release_manifest_sha256':h,'snapshot':str(snapshot),
        'dependency_manifest_sha256':pin,'fixture_only':True,'production_launch':False}
    bare=tmp_path/'control.git'; bare.mkdir(); git(bare,'init','--bare','--initial-branch=main')
    operator=tmp_path/'operator'; operator.mkdir(); git(operator,'init','--initial-branch=main')
    git(operator,'config','user.email','fixture@example.invalid'); git(operator,'config','user.name','fixture')
    (operator/'README.md').write_text('science session fixture\n');git(operator,'add','.');git(operator,'commit','-qm','seed')
    git(operator,'remote','add','origin',bare);git(operator,'push','-q','-u','origin','main')
    client=ApiDouble(); transport=GitTransport(tmp_path/'receiver',str(bare),branch='main',timeout=10)
    def factory(service):
        client.pr=client.rev=None
        return ScienceGitAdapter(service=service,transport=transport,client=client)
    def ready(i,adapter,r):
        git(operator,'checkout','main');git(operator,'pull','--ff-only');git(operator,'checkout','-qb',adapter.branch)
        s=adapter.service; g=s.grant; op=g.operations[0]; now=time.time()
        req={'schema':'nrg-oc4-science-request/1','lane_grant_sha256':s.grant_sha256,'release_manifest_sha256':s.release_sha256,'spec_sha256':s.spec_sha256,
            'request':{'lane':'science','workspace_id':g.workspace_id,'grant_id':g.grant_id,'job_id':g.job_id,'base_commit':g.base_commit,'release_id':g.release_id,'operation':op if not fail else 'shell','mission_type':'nrg-mission/1','paths':['nrg_mission/admission.py'],'created_at':now,'expires_at':g.expires_at},
            'operation_args':{'fixture_id':'session','expected_value':3} if op==FIXTURE else {},
            'scientific_question':None if op==FIXTURE else 'Evaluate missing fixture capability',
            'proposed_acceptance':None if op==FIXTURE else 'Deterministic non-native fixture only',
            'resource_estimate':None if op==FIXTURE else {'wall_s':1.,'bytes':1024}}
        raw=canonical(req);(operator/'mission').mkdir();(operator/'mission/manifest.json').write_bytes(raw)
        git(operator,'add','mission/manifest.json');git(operator,'commit','-qm','typed mission');git(operator,'push','-q','origin',adapter.branch)
        commit=git(operator,'rev-parse','HEAD');actor={'id':auth.identity().principal_id,'login':auth.identity().principal_login};repo={'id':auth.identity().repository_id};stamp=iso(time.time())
        client.pr={'number':i,'state':'open','merged':False,'draft':False,'user':actor,'created_at':stamp,'head':{'repo':repo,'ref':adapter.branch,'sha':commit},'base':{'repo':repo,'ref':'main'}}
        client.rev={'id':i+10,'state':'COMMENTED','user':actor,'commit_id':commit,'submitted_at':stamp,'pull_request_url':auth.identity().api+'/pulls/'+str(i),'body':f'NRG-MISSION-AUTHORIZATION grant={g.grant_id} job={g.job_id} manifest_sha256={sha(raw)}'}
    result=run_two(selected=selected_doc,root=tmp_path,expires_at=time.time()+180,
        review_sha256='a'*64,approval_sha256='b'*64,pytest_version=pytest.__version__,adapter_factory=factory,on_ready=ready,checkpoint=lambda:None,poll_s=.01)
    return result


def test_two_actual_git_missions(selected,tmp_path):
    out=run_fixture_session(selected,tmp_path)
    assert out['verdict']=='FIXTURE_SESSION_PASS',out
    assert [r['disposition'] for r in out['jobs']]==['ACCEPTED','HOLD']
    assert len({g['grant_id'] for g in out['grants']['grants']})==2
    assert all(g['state']=='revoked' for g in out['grants']['grants'])


def test_first_failure_prevents_second_grant(selected,tmp_path):
    out=run_fixture_session(selected,tmp_path,fail=True)
    assert out['verdict']=='STOP' and len(out['grants']['grants'])==1
    assert out['grants']['grants'][0]['state']=='revoked' and not (tmp_path/'READY-2.json').exists()


def test_trusted_local_fixture_same_intake(selected,tmp_path):
    from nrg_control.science_session import issue_fixture
    w,h,snapshot,pin=selected
    doc={'workspace':w.to_document(),'release_manifest_sha256':h,'snapshot':str(snapshot),
         'dependency_manifest_sha256':pin,'fixture_only':True,'production_launch':False}
    s=issue_fixture(selected=doc,root=tmp_path/'authority',job_id='local-issued',operation=FIXTURE,origin='local',
        expires_at=time.time()+180,review_sha256='a'*64,approval_sha256='b'*64,pytest_version=pytest.__version__)
    g=s.grant; now=time.time()
    request={'schema':'nrg-oc4-science-request/1','lane_grant_sha256':s.grant_sha256,'release_manifest_sha256':h,'spec_sha256':s.spec_sha256,
        'request':{'lane':'science','workspace_id':g.workspace_id,'grant_id':g.grant_id,'job_id':g.job_id,'base_commit':g.base_commit,'release_id':g.release_id,'operation':FIXTURE,'mission_type':'nrg-mission/1','paths':['nrg_mission/admission.py'],'created_at':now,'expires_at':g.expires_at},
        'operation_args':{'fixture_id':'local','expected_value':3},'scientific_question':None,'proposed_acceptance':None,'resource_estimate':None}
    out=s.execute(canonical(request)); assert out['accepted'] and out['origin']=='local' and out['remote_proof'] is None
    assert s.job.entry()['science_result_sha256']==sha(s.result.read_bytes())

"""OC4 shared local/remote fixture intake using real Git and offline venvs.

GitHub API records are doubles; all claim, admission, custody, environment,
release and Git transport operations are the actual implementation.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import copy
import json
import os
import shutil
import subprocess
import sys
import time

import pytest
from nrg_control import offline_env as oe, releases as rel, workspaces as ws
from nrg_control import pr_authority as auth
from nrg_control.science_service import (ScienceFixtureService, ScienceStop,
    canonical, fresh, sha, selection_lock, SCHEMA, FIXTURE, MISSING)
from nrg_control.science_transport import ScienceGitAdapter
from nrg_control.transport import GitTransport, TransportError
from nrg_mission import admission as adm
from test_a1_3b_release_adoption import make_repo, make_manifest, make_approval
from test_operational_offline_env import source_hashes


def git(repo, *args):
    p = subprocess.run(['git','-C',str(repo),*map(str,args)], check=True,
                       capture_output=True, timeout=30)
    return p.stdout.decode().strip()


def workspace_from_record(science, record):
    m=rel.ReleaseManifest.from_record(record)
    source=Path(record['source_root'])
    tool=next(h for _,h,role in m.artifacts if role=='tool_policy')
    return ws.Workspace.from_document({'workspace_id':'science-fixture', 'lane':'science',
        'root':str(science),'source_root':str(source),'git_dir':str(source/'.git'),
        'venv_python':record['venv_python'],'runtime_root':str(science/'runtime'),
        'state_root':str(science/'state'),'profile':'science','tool_policy_sha256':tool,
        'release_id':m.release_id,'lab_commit':m.lab_commit,
        'release_store_root':str(science/'release-store')})


@pytest.fixture(scope='module')
def selected(tmp_path_factory, source_hashes):
    exact = os.environ.get('OC4_EXACT_TEST_FIXTURE')
    if exact:
        record = Path(exact).resolve(strict=True)
        doc = json.loads(record.read_bytes())
        assert doc['fixture_only'] is True and doc['production_launch'] is False
        w = ws.Workspace.from_document(doc['workspace'])
        # Only a newly staged, test-owned root can be used by mutation tests.
        assert record.parent == w.root.parent and record.parent.name == 'exact-fixture'
        assert w.root.name == 'science' and w.source_root.is_relative_to(w.root)
        assert rel.ScienceReleaseStore(w.release_store_root).current()['manifest_sha256']==doc['release_manifest_sha256']
        return w, doc['release_manifest_sha256'], Path(doc['snapshot']), doc['dependency_manifest_sha256']
    root=tmp_path_factory.mktemp('oc4-real-release')
    site, hashes=source_hashes
    snapshot=root/'snapshot'
    pin=oe.create_snapshot(site=site,hashes=hashes,destination=snapshot,
                           python=Path(sys.executable),pytest_version=pytest.__version__)
    factory=oe.OfflineVenvFactory(snapshot,pin,pytest_version=pytest.__version__)
    repo,_=make_repo(root)
    mod=repo/'nrg_mission'; mod.mkdir()
    for name in ('admission.py','spec.py'):
        shutil.copyfile(Path(adm.__file__).parent/name,mod/name)
    git(repo,'add','.'); git(repo,'commit','-qm','actual admission source')
    commit=git(repo,'rev-parse','HEAD')
    evidence=root/'evidence'; shutil.copytree(repo/'release',evidence)
    # The actual adopted record uses independently retained evidence.
    (evidence/'review.json').write_text('fixture review evidence\n')
    (evidence/'environment.lock').write_bytes((snapshot/'manifest.json').read_bytes())
    old=make_manifest(repo,commit).to_document()
    old.update(nrg_commit=None,nrg_build_sha256=None,mechanism_sha256=None,config_sha256=None,
               policy_schema='oc3-fixture-only-1',environment_lock_sha256=pin,
               review={'evidence_sha256':sha((evidence/'review.json').read_bytes()),'reviewer':'nrg-architect','verdict':'PASS'})
    old['artifacts']=[{'path':Path(x['path']).name,'sha256':sha((evidence/Path(x['path']).name).read_bytes()),'role':x['role']}
                      for x in old['artifacts']]
    m=rel.ReleaseManifest.from_document(old)
    science=root/'science'; science.mkdir(); (science/'runtime').mkdir(); (science/'state').mkdir()
    w=workspace_from_record(science,{'manifest':m.to_document(),'manifest_sha256':m.source_sha256,
        'release_id':m.release_id,'source_root':str(science/'pending-source'),
        'venv_python':str(science/'pending/.venv/bin/python')})
    def venv(dest):
        py=factory(dest.parent,sys.executable)
        if py.is_symlink():
            target=py.resolve(); temp=py.with_name('python-copy')
            shutil.copyfile(target,temp); temp.chmod(0o755); os.replace(temp,py)
        factory.verify(dest.parent,py)
        return py
    def smoke(staged):
        p=subprocess.run([staged['venv_python'],'-m','pytest','-q','-p','no:cacheprovider','tests/test_smoke.py'],
                         cwd=staged['source_root'],env=oe.test_environment(),capture_output=True,timeout=30)
        assert p.returncode==0, p.stdout+p.stderr
        factory.verify(Path(staged['venv_prefix']).parent,Path(staged['venv_python']))
        return {'verdict':'PASS'}
    out=rel.adopt_release(store_root=w.release_store_root,manifest=m,approval=make_approval(m),workspace=w,
        source_root=repo,quiescent=True,smoke_gate=smoke,venv_fn=venv,
        artifact_root=evidence,venv_dir_name='.venv')
    assert out['verdict']=='ADOPTED'
    current=rel.ScienceReleaseStore(w.release_store_root).current()
    return workspace_from_record(science,current['record']), current['manifest_sha256'], snapshot, pin


def make_service(selected, root, job_id, operation=FIXTURE, origin='local'):
    w, release_sha, snapshot, pin=selected
    root.mkdir(exist_ok=False)
    now=time.time()-1
    grant_doc={'schema':ws.LANE_GRANT_SCHEMA,'grant_id':'science-'+job_id,'workspace_id':w.workspace_id,
        'lane':'science','job_id':job_id,'base_commit':w.lab_commit,'release_id':w.release_id,
        'operations':[operation],'allowed_paths':['nrg_mission/admission.py'],
        'allowed_mission_types':['nrg-mission/1'],'limits':{'max_jobs':1,'max_wall_s':120.,'max_bytes':1024**2},
        'issued_at':now,'expires_at':now+600,'revocable':True,
        'review_sha256':'c'*64,'readiness_sha256':'d'*64}
    gp=root/'lane-grant.json'; gb=canonical(grant_doc); fresh(gp,gb); gh=sha(gb)
    grant=ws.LaneGrant.load(gp,expected_sha256=gh); ws.GrantStore(w).register(grant)
    mg={'issued_at':now,'expires_at':now+600,'scope':'oc4-fixture-admission','lane':'science',
        'workspace_id':w.workspace_id,'release_id':w.release_id,'lane_grant_sha256':gh,
        'release_manifest_sha256':release_sha,'fixture_only':True,'production_launch':False,'origin':origin,
        'launch_authority':True,'hard_caps_resolved':True}
    mgp=root/'mission-grant.json'; mgb=canonical(mg); fresh(mgp,mgb); mgh=sha(mgb)
    paths={'computing_module':w.source_root/'nrg_mission/admission.py','interface':w.source_root/'nrg_mission/spec.py'}
    spec={'schema':'nrg-mission/1','mission_id':job_id,'grant_sha256':mgh,
        'pins':{k:{'path':str(v),'sha256':sha(v.read_bytes())} for k,v in paths.items()},
        'roots':{'stage_dir':str(w.runtime_root/job_id),'archive_dir':str(w.state_root/'archive'/job_id)},
        'limits':{'mission_wall_s':120.,'child_external_s':5.,'child_grace_s':1.,'reference_external_s':5.,
                  'stage_bytes_cap':1024**2,'combined_bytes_cap':1024**2,'min_free_bytes':1024**2,
                  'poll_interval_s':0.1,'seal_reserve_s':1.},
        'forecast':{'payload_bytes_forecast':1024,'wall_s_forecast':1.},
        # Structural placeholders for the legacy mission schema, never parsed as native inputs.
        'cases':[{'case_id':'fixture','namelist':str(paths['computing_module'])}], 'inheritance':[]}
    sp=root/'spec.json'; sb=canonical(spec); fresh(sp,sb); sh=sha(sb)
    service=ScienceFixtureService(workspace=w,lane_grant_path=gp,lane_grant_sha256=gh,
        spec_path=sp,spec_sha256=sh,mission_grant_path=mgp,mission_grant_sha256=mgh,
        release_manifest_sha256=release_sha,snapshot=snapshot,dependency_manifest_sha256=pin,
        pytest_version=pytest.__version__,origin=origin)
    r={'lane':'science','workspace_id':w.workspace_id,'grant_id':grant.grant_id,'job_id':job_id,
        'base_commit':w.lab_commit,'release_id':w.release_id,'operation':operation,
        'mission_type':'nrg-mission/1','paths':['nrg_mission/admission.py'],
        'created_at':now+0.5,'expires_at':now+550}
    doc={'schema':SCHEMA,'lane_grant_sha256':gh,'release_manifest_sha256':release_sha,
        'spec_sha256':sh,'request':r,'operation_args':{'fixture_id':'commissioning','expected_value':3} if operation==FIXTURE else {},
        'scientific_question':None if operation==FIXTURE else 'Can the missing fixture operation be supported?',
        'proposed_acceptance':None if operation==FIXTURE else 'Independent deterministic fixture result, no native solver',
        'resource_estimate':None if operation==FIXTURE else {'wall_s':10.,'bytes':1024}}
    return service,doc


def iso(epoch): return datetime.fromtimestamp(epoch,timezone.utc).isoformat().replace('+00:00','Z')


class ApiDouble:
    """Server-shaped records; actual authority verifier is not mocked."""
    def __init__(self): self.pr=None; self.rev=None
    def verify_repository(self): return None
    def pulls(self, page=1): return [copy.deepcopy(self.pr)] if self.pr is not None and page==1 else []
    def reviews(self, number, page=1): return [copy.deepcopy(self.rev)] if self.rev is not None and page==1 else []
    def pull(self, number): return copy.deepcopy(self.pr)
    def review(self, number, review_id): return copy.deepcopy(self.rev)


def make_remote(service, doc, root):
    root.mkdir()
    bare=root/'control.git'; bare.mkdir(); git(bare,'init','--bare','--initial-branch=main')
    operator=root/'operator'; operator.mkdir(); git(operator,'init','--initial-branch=main')
    git(operator,'config','user.email','fixture@example.invalid'); git(operator,'config','user.name','fixture')
    (operator/'README.md').write_text('local OC4 control fixture\n')
    git(operator,'add','.'); git(operator,'commit','-qm','seed'); git(operator,'remote','add','origin',bare); git(operator,'push','-q','-u','origin','main')
    client=ApiDouble(); t=GitTransport(root/'receiver',str(bare),branch='main',timeout=10)
    adapter=ScienceGitAdapter(service=service,transport=t,client=client)
    ready=adapter.publish_ready(); assert ready['production_launch'] is False
    assert adapter.receive_once() is None
    git(operator,'pull','--ff-only'); git(operator,'checkout','-qb',adapter.branch)
    (operator/'mission').mkdir(); raw=canonical(doc); (operator/'mission/manifest.json').write_bytes(raw)
    git(operator,'add','mission/manifest.json'); git(operator,'commit','-qm','exact typed Science mission')
    git(operator,'push','-q','origin',adapter.branch); commit=git(operator,'rev-parse','HEAD')
    actor={'id':auth.identity().principal_id,'login':auth.identity().principal_login}; repository={'id':auth.identity().repository_id}
    stamp=iso(time.time())
    client.pr={'number':1,'state':'open','merged':False,'draft':False,'user':actor,'created_at':stamp,
        'head':{'repo':repository,'ref':adapter.branch,'sha':commit},'base':{'repo':repository,'ref':'main'}}
    client.rev={'id':2,'state':'COMMENTED','user':actor,'commit_id':commit,'submitted_at':stamp,
        'pull_request_url':auth.identity().api+'/pulls/1',
        'body':f'NRG-MISSION-AUTHORIZATION grant={service.grant.grant_id} job={service.grant.job_id} manifest_sha256={sha(raw)}'}
    return adapter,client


def test_local_fixture_and_replay(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','local-job')
    raw=canonical(d); result=s.execute(raw)
    assert result['accepted'] and result['scientific_verdict']=='FIXTURE_ONLY'
    assert result['result']['observed_value']==(sum(map(ord,s.grant.job_id))+3)%97
    assert result['request_sha256']==sha(raw) and s.job.entry()['state']=='completed'
    assert s.job.entry()['science_result_sha256']==sha(s.result.read_bytes())
    assert s.job.budget.load()['total_wall_s']>0
    assert s.job.budget.load()['total_bytes']>0
    with pytest.raises(ScienceStop,match='consumed'): s.execute(raw)
    assert s.job.consumed()==1
    assert json.loads(s.closeout_path.read_bytes())['authority_closed'] is True


def test_remote_fixture_real_git(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','remote-job',origin='github')
    a,c=make_remote(s,d,tmp_path/'remote')
    result=a.receive_once()
    assert result['accepted'], result
    assert result['result']['observed_value']==(sum(map(ord,s.grant.job_id))+3)%97
    assert result['remote_proof']['head_commit']==c.pr['head']['sha']
    terminal=json.loads(a.transport.remote_bytes(a.path))
    assert terminal['accepted'] and terminal['retained_result_sha256']==sha(s.result.read_bytes()) and terminal['authority_closed']
    assert terminal['claim_sha256']==sha(s.claim_path.read_bytes())
    claim=a.transport.remote_bytes(a.namespace+f'/claims/{s.grant.job_id}.json')
    assert claim==s.claim_path.read_bytes()
    with pytest.raises(ScienceStop,match='consumed'): a.receive_once()


def test_remote_unsupported_emits_data_only_capability(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','missing-job',operation=MISSING,origin='github')
    a,_=make_remote(s,d,tmp_path/'remote'); result=a.receive_once()
    assert result['disposition']=='HOLD' and not result['accepted'] and not result['executed_operation']
    assert s.job.entry()['state']=='rejected' and s.job.consumed()==1
    raw=a.transport.remote_bytes(a.namespace+f'/capabilities/{s.grant.job_id}.json')
    cap=adm.validate_capability_request(json.loads(raw))
    assert cap['missing_operation']==MISSING and sha(raw)==result['capability_request_sha256']
    assert cap['evidence_sha256']==sha((s.job.root/'operation-evidence.json').read_bytes())
    assert json.loads(a.transport.remote_bytes(a.path))['disposition']=='HOLD'


def test_remote_cannot_choose_arbitrary_operation(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','bad-operation',origin='github')
    d['request']['operation']='shell'
    a,_=make_remote(s,d,tmp_path/'remote')
    with pytest.raises(ScienceStop,match='scope'): a.receive_once()
    assert s.job.consumed()==0 and not s.intake.exists()


def test_wrong_review_marker_unconsumed(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','bad-review',origin='github')
    a,c=make_remote(s,d,tmp_path/'remote'); c.rev['body']='wrong marker'
    assert a.receive_once() is None and s.job.consumed()==0


def test_revocation_after_fixture_prevents_acceptance(selected,tmp_path,monkeypatch):
    s,d=make_service(selected,tmp_path/'authority','revoked-job')
    actual=adm.OPERATION_REGISTRY[FIXTURE]
    def run(*args,**kwargs):
        result=actual(*args,**kwargs)
        ws.GrantStore(s.workspace).revoke(s.grant.grant_id)
        return result
    monkeypatch.setitem(adm.OPERATION_REGISTRY,FIXTURE,run)
    out=s.execute(canonical(d))
    assert out['disposition']=='STOP' and not out['accepted'] and 'revoked' in out['first_fault']['error']
    assert s.job.entry()['state']=='failed' and (s.job.root/'operation-evidence.json').is_file()


def test_release_lock_excludes_science(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','busy-job')
    with selection_lock(s.store.root):
        with pytest.raises(ScienceStop,match='busy'): s.execute(canonical(d))
    assert s.job.consumed()==0


def test_dependency_drift_before_claim(selected,tmp_path,monkeypatch):
    s,d=make_service(selected,tmp_path/'authority','drift-job')
    site=s.workspace.venv_python.parent.parent/'lib'/f'python{sys.version_info.major}.{sys.version_info.minor}'/'site-packages'
    p=site/'oc4-unapproved.py'
    try:
        p.write_text('# unapproved fixture mutation\n')
        monkeypatch.setattr(rel,'_verify_venv_prefix',lambda *a,**k: pytest.fail('unverified Python was started'))
        with pytest.raises(oe.OfflineEnvironmentError,match='unexpected installed'): s.execute(canonical(d))
    finally: p.unlink(missing_ok=True)
    assert s.job.consumed()==0


def test_remote_publication_failure_no_reexecution(selected,tmp_path,monkeypatch):
    s,d=make_service(selected,tmp_path/'authority','publish-job',origin='github')
    a,_=make_remote(s,d,tmp_path/'remote'); real=a.transport.publish_bytes
    def fail(path,*args,**kwargs):
        if path==a.path: raise TransportError('deliberate terminal publication failure')
        return real(path,*args,**kwargs)
    monkeypatch.setattr(a.transport,'publish_bytes',fail)
    with pytest.raises(TransportError,match='deliberate'): a.receive_once()
    assert s.job.consumed()==1 and json.loads(s.result.read_bytes())['accepted']
    monkeypatch.setattr(a.transport,'publish_bytes',real)
    public=a.publish_retained()
    assert public['accepted'] and s.job.consumed()==1


def test_origin_cannot_be_changed_by_local_caller(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','origin-job',origin='github')
    s.origin='local' # trusted configuration mismatch deliberately introduced
    with pytest.raises(ScienceStop,match='fixture-only grant'): s.execute(canonical(d))
    assert s.job.consumed()==0


def test_retained_evidence_tamper_refuses_publication(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','tamper-job',origin='github')
    a,_=make_remote(s,d,tmp_path/'remote'); assert a.receive_once()['accepted']
    p=s.job.root/'operation-evidence.json'; p.chmod(0o600); p.write_text('tampered')
    with pytest.raises(ScienceStop,match='evidence digest mismatch'): a.publish_retained()
    assert s.job.consumed()==1


def test_review_withdrawal_after_fixture_prevents_acceptance(selected,tmp_path,monkeypatch):
    s,d=make_service(selected,tmp_path/'authority','withdrawn-review',origin='github')
    a,c=make_remote(s,d,tmp_path/'remote')
    actual=adm.OPERATION_REGISTRY[FIXTURE]
    def run(*args,**kwargs):
        outcome=actual(*args,**kwargs)
        c.rev['state']='DISMISSED'
        return outcome
    monkeypatch.setitem(adm.OPERATION_REGISTRY,FIXTURE,run)
    result=a.receive_once()
    assert result['disposition']=='STOP' and not result['accepted']
    assert s.job.entry()['state']=='failed'
    terminal=json.loads(a.transport.remote_bytes(a.path))
    assert not terminal['accepted'] and terminal['authority_closed']


def test_exact_payload_and_release_pin(selected,tmp_path):
    s,d=make_service(selected,tmp_path/'authority','wrong-pin')
    d['release_manifest_sha256']='0'*64
    with pytest.raises(ScienceStop,match='pin mismatch'): s.execute(canonical(d))
    assert s.job.consumed()==0 and not s.intake.exists()

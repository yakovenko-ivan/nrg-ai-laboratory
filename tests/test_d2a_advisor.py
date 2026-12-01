import hashlib,json,subprocess
from pathlib import Path
import pytest
from nrg_control import advisor as a
from nrg_control.sanitize import SanitizationError
from nrg_control.transport import GitTransport


def doc():
    return {'schema':a.CHECKPOINT_SCHEMA,'checkpoint_id':'cp-1','mission_id':'study-1','release_id':'rel-1','phase':'interpretation',
        'lab_commit':'1'*40,'nrg_commit':'2'*40,'produced_at':1,'case_ids':['case-1'],'state_summary':str(Path.home())+'/evidence',
        'decisions':'compare trajectories','specialist_findings':'reference unresolved','question':'assess accuracy','requested_advice':True,
        'first_fault_sha256':None,'artifact_hashes':['3'*64], 'metrics':{'operator_interventions':0,'tool_calls':6,'usage_by_role':{'lead':{'input':3,'cacheRead':5,'output':1,'totalTokens':9,'costUsd':0}}}}


@pytest.fixture
def store(tmp_path):
    p=tmp_path/'state';p.mkdir();s=a.AdvisorStore(p);s.save_checkpoint(doc());return s


def recommendation(s):
    return {'schema':a.ADVISORY_SCHEMA,'advisory_id':'review-1','checkpoint_id':'cp-1','checkpoint_sha256':a.sha(s.read_checkpoint('cp-1')),
            'text':'Consider reference-ladder uncertainty.','model':'advisor','produced_at':2}


def git(path,*args):
    return subprocess.run(['git','-c','core.hooksPath=/dev/null','-C',str(path),*args],check=True,capture_output=True,text=True).stdout.strip()


@pytest.fixture
def fixture_remote(tmp_path):
    bare=tmp_path/'remote.git';bare.mkdir();git(bare,'init','--bare','-b','main')
    op=tmp_path/'operator';op.mkdir();git(op,'init','-b','main');git(op,'config','user.name','fixture');git(op,'config','user.email','fixture@example.invalid');(op/'README').write_text('fixture\n');git(op,'add','README');git(op,'commit','-m','init');git(op,'remote','add','origin',str(bare));git(op,'push','origin','main');return bare,op


def test_local_only_checkpoint_sanitized_immutable(store):
    raw=store.read_checkpoint('cp-1');assert str(Path.home()).encode() not in raw and b'<HOME>' in raw
    assert a.AdvisorSync(store).flush('cp-1')['disposition']=='LOCAL_ONLY'
    assert a.AdvisorSync(store).poll('cp-1')['disposition']=='ADVICE_DISABLED'
    with pytest.raises(a.AdvisorError,match='conflicting'): store.save_checkpoint(dict(doc(),question='changed'))
    assert store.read_checkpoint('cp-1')==raw
    with pytest.raises(SanitizationError):store.save_checkpoint(dict(doc(),checkpoint_id='cp-2',state_summary='github_pat_'+'x'*40))
    with pytest.raises(a.AdvisorError):store.save_checkpoint(dict(doc(),operations=['native']))
    with pytest.raises(a.AdvisorError):store.save_checkpoint(dict(doc(),metrics={'usage_by_role':{'lead':{'totalTokens':float('nan')}}}))


def test_real_git_roundtrip_and_reconciliation(store,fixture_remote,tmp_path):
    bare,op=fixture_remote;t=GitTransport(tmp_path/'checkout',str(bare),branch='main',timeout=5);s=a.AdvisorSync(store,t,lambda:None,publish=True,receive=True)
    assert s.flush('cp-1')['disposition']=='PUBLISHED';head=git(bare,'rev-parse','main');assert s.flush('cp-1')['disposition']=='PUBLISHED' and git(bare,'rev-parse','main')==head
    git(op,'pull','--ff-only','origin','main');assert (op/'observations/cp-1.json').read_bytes()==store.read_checkpoint('cp-1')
    (op/'advisories').mkdir();p=op/'advisories/cp-1.json';p.write_bytes(a.encode(recommendation(store)));git(op,'add','advisories');git(op,'commit','-m','advice');git(op,'push','origin','main')
    received=s.poll('cp-1');assert received['authority']=='none' and received['advisory']['text'].startswith('Consider')
    result=store.reconcile('cp-1',received['source_sha256'],'deferred','await reference');assert result['authority']=='none' and result['decision']=='deferred'
    with pytest.raises(a.AdvisorError):store.reconcile('cp-1',received['source_sha256'],'accepted','changed')
    assert {x.name for x in store.root.iterdir()}=={'outbox','inbox','reconciled','published','LOCK'}


def test_unreachable_transport_retains_checkpoint(store,tmp_path):
    s=a.AdvisorSync(store,GitTransport(tmp_path/'checkout',str(tmp_path/'missing.git'),branch='main',timeout=3),lambda:None,publish=True,receive=True)
    raw=store.read_checkpoint('cp-1');assert s.flush('cp-1')['disposition']=='LOCAL_ONLY_PENDING';assert s.poll('cp-1')['authority']=='none';assert store.read_checkpoint('cp-1')==raw;assert not list((store.root/'published').iterdir())


@pytest.mark.parametrize('bad',[{'operations':['native']},{'caps':{'jobs':999}},{'verdict':'PASS'},{'checkpoint_sha256':'0'*64}])
def test_advice_cannot_supply_authority_or_wrong_checkpoint(store,bad):
    with pytest.raises(a.AdvisorError): store.receive('cp-1',a.encode(dict(recommendation(store),**bad)))
    assert not list((store.root/'inbox').iterdir())


def test_remote_malicious_advice_refused(store,fixture_remote,tmp_path):
    bare,op=fixture_remote;s=a.AdvisorSync(store,GitTransport(tmp_path/'checkout',str(bare),branch='main',timeout=5),lambda:None,receive=True)
    (op/'advisories').mkdir();(op/'advisories/cp-1.json').write_bytes(a.encode(dict(recommendation(store),operations=['native'])));git(op,'add','advisories');git(op,'commit','-m','bad');git(op,'push','origin','main')
    assert s.poll('cp-1')['disposition']=='ADVICE_UNAVAILABLE_OR_REJECTED';assert not list((store.root/'inbox').iterdir())


def test_trusted_cli_local_only(tmp_path):
    import sys
    root=tmp_path/'state';root.mkdir();p=tmp_path/'checkpoint.json';p.write_bytes(a.encode(doc()))
    def run(*args):
        return subprocess.run([sys.executable,'-m','nrg_control.advisor_cli','--root',str(root),*args],capture_output=True,text=True)
    r=run('record','--input',str(p));assert r.returncode==0 and json.loads(r.stdout)['disposition']=='LOCAL_RETAINED'
    r=run('exchange','--checkpoint','cp-1');assert r.returncode==0 and json.loads(r.stdout)['publication']['disposition']=='LOCAL_ONLY'
    r=run('exchange','--checkpoint','cp-1','--publish');assert r.returncode!=0 and 'identity' in r.stderr
    assert not (root/'transport').exists()

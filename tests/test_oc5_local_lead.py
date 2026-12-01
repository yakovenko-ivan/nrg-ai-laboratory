"""Real release/Science service tests; only independent role output is simulated."""
from pathlib import Path
import json
import time
import pytest
from nrg_control.local_lead import Pilot, SCHEMA_LOCAL, MAX_TOKEN_REVIEW, canonical, fresh, sha
from nrg_control.science_service import ScienceStop
from test_oc4_science_intake import selected as original_selected
from test_operational_offline_env import source_hashes


@pytest.fixture
def pilot(tmp_path, source_hashes, monkeypatch):
    monkeypatch.delenv('OC4_EXACT_TEST_FIXTURE',raising=False)
    fixture=tmp_path/'exact-fixture'; fixture.mkdir()
    class Factory:
        def mktemp(self,*a): return fixture
    w,pin,snapshot,dep=original_selected.__wrapped__(Factory(),source_hashes)
    selected={'workspace':w.to_document(),'release_manifest_sha256':pin,'snapshot':str(snapshot),
              'dependency_manifest_sha256':dep,'fixture_only':True,'production_launch':False}
    data=canonical(selected); fresh(fixture/'FIXTURE.json',data)
    config={'schema':SCHEMA_LOCAL,'fixture_sha256':sha(data),'review_sha256':'a'*64,'approval_sha256':'b'*64,
            'expires_at':time.time()+900,'fixture_only':True,'production_launch':False,'promotion':False,
            'pytest_version':pytest.__version__,'pi_bin':'/not-used','pi_sha256':'c'*64,'role_policy_sha256':'d'*64,
            'max_review_tokens':MAX_TOKEN_REVIEW}
    raw=canonical(config); path=tmp_path/'LOCAL_CONFIG.json'; fresh(path,raw)
    def role(root,prompt):
        evidence={'role':'nrg-scientist','rc':0,'deadline_hit':False,'usage':{'totalTokens':123,'responses':1},
                  'final_text':'Two sampled points support the hypothesis, not exhaustive validation.\nSCIENTIST_REVIEW: PASS'}
        ep=root/'fake-review.json'; b=canonical(evidence); fresh(ep,b)
        return {'evidence_path':str(ep),'sha256':sha(b)}
    return Pilot(path,sha(raw),review_fn=role)


def plan(p):
    p.call('plan',{'hypothesis':'Unit slope modulo 97','method':'Choose two distinct values','acceptance':'Prospective prediction agrees; no exhaustive claim'})


def probes(p):
    a=p.call('probe',{'value':3,'prediction':None,'rationale':'Establish observed offset'})['payload']['result']['observed_value']
    return p.call('probe',{'value':90,'prediction':(a+87)%97,'rationale':'Test extrapolation through wrap'})


def cap(p):
    return p.call('capability',{'question':'Can all 97 residues be checked independently?',
             'acceptance':'Exhaustive integer comparison, no native run','wall_s':1,'bytes':4096})


def test_real_local_lead_journal_and_science(pilot):
    plan(pilot); probes(pilot); c=cap(pilot); assert c['payload']['disposition']=='HOLD'
    assert c['payload']['executed_operation'] is False
    pilot.call('review',{})
    pilot.call('finish',{'conclusion':'Two sampled points consistent only','next_action':'Request local Development authority'})
    v=pilot.verdict(); assert v['verdict']=='OC5_LOCAL_SCIENCE_PILOT_PASS',v
    assert len(v['grants']['grants'])==3 and v['grants_closed']
    assert v['development_executed'] is False
    # New process/object sees persisted state, not conversation history.
    reopened=Pilot(pilot.path,pilot.pin)
    assert reopened.verdict()==v
    with pytest.raises(ScienceStop): reopened.call('probe',{'value':12,'prediction':None,'rationale':'replay'})


def test_prospective_prediction_is_mandatory(pilot):
    plan(pilot); pilot.call('probe',{'value':3,'prediction':None,'rationale':'first'})
    with pytest.raises(ScienceStop): pilot.call('probe',{'value':4,'prediction':None,'rationale':'no prediction'})
    assert len(pilot.records())==2 and len(pilot.inspect()['grants']['grants'])==1


def test_wrong_prediction_cannot_pass(pilot):
    plan(pilot); a=pilot.call('probe',{'value':3,'prediction':None,'rationale':'first'})['payload']['result']['observed_value']
    pilot.call('probe',{'value':4,'prediction':(a+2)%97,'rationale':'wrong prediction'})
    cap(pilot); pilot.call('review',{}); pilot.call('finish',{'conclusion':'incorrect prediction','next_action':'HOLD'})
    assert pilot.verdict()['verdict']=='HOLD'


def test_unknown_fields_and_operations_refused(pilot):
    with pytest.raises(ScienceStop): pilot.call('shell',{'command':'arbitrary'})
    with pytest.raises(ScienceStop): pilot.call('plan',{'hypothesis':'h','method':'m','acceptance':'a','production_launch':True})
    with pytest.raises(ScienceStop): pilot.call('probe',{'value':3,'prediction':None,'rationale':'no plan'})
    assert pilot.inspect()['grants']['grants']==[]


def test_stop_and_interrupted_intent_no_replay(pilot):
    plan(pilot); p=pilot.journal/'02'; p.mkdir(); fresh(p/'INTENT.json',canonical({'sequence':2,'config_sha256':pilot.pin,'action':'probe','args':{}}))
    with pytest.raises(ScienceStop): pilot.call('probe',{'value':3,'prediction':None,'rationale':'retry'})
    assert pilot.inspect()['records'][1]['result'] is None
    fresh(pilot.root/'STOP',b'stop\n')
    with pytest.raises(ScienceStop): pilot.call('probe',{'value':3,'prediction':None,'rationale':'retry'})
    assert pilot.inspect()['grants']['grants']==[]


def test_config_tamper_refused(pilot):
    pilot.path.chmod(0o600); pilot.path.write_bytes(pilot.path.read_bytes()+b' ')
    with pytest.raises(ScienceStop): pilot.call('plan',{'hypothesis':'h','method':'m','acceptance':'a'})


def test_review_overrun_retained_and_no_retry(pilot):
    plan(pilot); probes(pilot); cap(pilot)
    def overrun(root,prompt):
        b=canonical({'role':'nrg-scientist','rc':0,'deadline_hit':False,'usage':{'totalTokens':1000001,'responses':1},'final_text':'SCIENTIST_REVIEW: PASS'})
        p=root/'fake.json'; fresh(p,b); return {'evidence_path':str(p),'sha256':sha(b)}
    pilot.review_fn=overrun
    with pytest.raises(ScienceStop): pilot.call('review',{})
    assert pilot.records()[-1]['result']['ok'] is False
    with pytest.raises(ScienceStop): pilot.call('review',{})
    assert pilot.verdict()['verdict']=='HOLD'


def test_early_scientific_hold_is_not_pass(pilot):
    plan(pilot)
    pilot.call('finish',{'conclusion':'Insufficient evidence','next_action':'Stop before any experiment'})
    assert pilot.verdict()['verdict']=='HOLD'
    assert pilot.verdict()['grants']['grants']==[]


def test_retained_science_tamper_detected(pilot):
    plan(pilot); probe=pilot.call('probe',{'value':3,'prediction':None,'rationale':'first'})['payload']
    from nrg_control import workspaces as ws
    gp=pilot.root/'authorities'/probe['job_id']/'lane-grant.json'
    g=ws.LaneGrant.load(gp,expected_sha256=probe['grant_sha256'])
    path=ws.LaneJobStore(workspace=pilot.w,grant=g).root/'science-result.json'
    path.chmod(0o600); path.write_bytes(path.read_bytes()+b' ')
    with pytest.raises(ScienceStop): pilot.verdict()


def test_trace_is_bound_to_actual_calls():
    from nrg_control.local_lead_trace import verify_trace
    from nrg_control.local_lead import TOOLS
    args={'hypothesis':'h','method':'m','acceptance':'a'}
    result={'records':[{'intent':{'action':'plan','args':args}}]}
    reg={'active':sorted(TOOLS),'config_sha256':'p'}
    events=[{'type':'tool_execution_start','toolName':'nrg_local_plan','args':args},
            {'type':'message_end','message':{'role':'assistant','usage':{'totalTokens':10},'content':[{'type':'text','text':'done'}]}},
            {'type':'agent_settled','aborted':False}]
    raw='\n'.join(json.dumps(x) for x in events)
    assert verify_trace(raw,result,reg,'p')['actual_tool_calls']==1
    events[0]['toolName']='bash'
    with pytest.raises(ScienceStop): verify_trace('\n'.join(json.dumps(x) for x in events),result,reg,'p')


def test_full_scientist_feedback_retained_without_truncation(pilot):
    plan(pilot); probes(pilot); cap(pilot)
    assessment='Positive evidence. '+('Caution: two samples are not exhaustive. '*100)+'\nCritical limitation: wraparound not exercised.\nSCIENTIST_REVIEW: PASS'
    def role(root,prompt):
        data={'role':'nrg-scientist','rc':0,'deadline_hit':False,'usage':{'totalTokens':123,'responses':1},'final_text':assessment}
        p=root/'long-review.json'; raw=canonical(data); fresh(p,raw); return {'evidence_path':str(p),'sha256':sha(raw)}
    pilot.review_fn=role
    p=pilot.call('review',{})['payload']; assert len(assessment)>2400 and p['assessment']==assessment
    pilot.call('finish',{'conclusion':'Consistency only; no wraparound test','next_action':'Stop at Development boundary'})
    assert pilot.verdict()['verdict']=='OC5_LOCAL_SCIENCE_PILOT_PASS'

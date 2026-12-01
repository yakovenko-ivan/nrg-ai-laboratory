"""One bounded continuation of accepted OC5A; typed local calls only."""
from __future__ import annotations
import argparse
from nrg_control.pr_authority import _strict_json
import json
import os
import signal
import sys
import time
from pathlib import Path
from nrg_control import offline_env as oe, role_dispatch as rd, supervisor as sup
from nrg_control.local_lead import load, text, journal_lock
from nrg_control.local_development import LocalDevelopment, LocalGrant, CAP_SHA, JOB, EDIT, ORACLE, RATIONALE_BYTES, RECONCILIATION_BYTES, CONCLUSION_BYTES, NEXT_ACTION_BYTES, TOOL_ARG_BYTES, TECHNICAL_OBJECTIVE
from nrg_control.science_service import canonical, fresh, require, sha

TOOLS=('nrg_continue_status','nrg_continue_develop','nrg_continue_finish')
PILOT_SHA='933dfa0850aaff6a0da7e382f16177dd9a9333622e4cfd72f8798ce1445981c6'
SCI_SHA='538a68b3408ad0369504375d24354ea2398517b27602857688d45709842ac1f5'
SCHEMA='nrg-oc5b-continuation/1'

class Continuation:
    def __init__(self,path,pin):
        self.path=Path(path).absolute(); self.root=self.path.parent; self.pin=pin
        self.cfg=load(self.path,pin); c=self.cfg
        require(set(c)=={'schema','grant_sha256','baseline','dependency_sha256','pytest_version','python','pi','expires_at','fixture_only','promotion','production_launch','remote_execution'},'continuation config schema mismatch')
        require(c['schema']==SCHEMA and c['fixture_only'] is True and all(c[k] is False for k in ('promotion','production_launch','remote_execution')),'continuation authority drift')
        require(self.root.resolve()==self.root,'unsafe continuation root')
        self.pilot=load(self.root/'prior/PILOT_RESULT.json',PILOT_SHA,2**20)
        self.scientist=load(self.root/'prior/scientist-final.json',SCI_SHA,2**20)
        require(self.pilot['verdict']=='OC5_LOCAL_SCIENCE_PILOT_PASS' and self.pilot['grants_closed'] is True and self.pilot['development_executed'] is False,'prior pilot not accepted')
        cap=next(r['result']['payload'] for r in self.pilot['records'] if r['intent']['action']=='capability')
        self.cap=cap['capability_request']; require(cap['capability_request_sha256']==CAP_SHA and sha(canonical(self.cap))==CAP_SHA and not cap['executed_operation'] and cap['disposition']=='HOLD','capability identity or disposition mismatch')
        require(self.scientist['final_text'].strip().endswith('SCIENTIST_REVIEW: PASS') and len(self.scientist['final_text'].encode())<=24*1024,'prior scientist review not accepted or oversized')
        self.g=LocalGrant(self.root/'development/GRANT.json',c['grant_sha256'])
        require(self.g.baseline==c['baseline'] and self.g.expires_at==c['expires_at'],'continuation grant/config mismatch')
        self.journal=self.root/'journal'; require(self.journal.is_dir(),'missing continuation journal')
    def live(self):
        require(load(self.path,self.pin)==self.cfg and time.time()<self.cfg['expires_at'] and not (self.root/'STOP').exists(),'continuation expired/revoked/changed')
    def rows(self):
        rows=[]
        for p in sorted(self.journal.iterdir()):
            if p.name.startswith('.'): continue
            require(p.is_dir() and p.name==f'{len(rows)+1:02d}','unexpected journal member')
            i=load(p/'INTENT.json'); require(i['config_sha256']==self.pin and i['sequence']==len(rows)+1,'journal binding mismatch')
            r=load(p/'RESULT.json',ceiling=2**20) if (p/'RESULT.json').exists() else None
            require(r is None or r['intent_sha256']==sha(canonical(i)),'journal result binding mismatch'); rows.append({'intent':i,'result':r})
        return rows
    def status(self):
        # The complete retained specialist review is returned, not an arbitrary prefix.
        rp=self.root/'REVIEW_DELIVERED.json'
        if not rp.exists(): fresh(rp,canonical({'scientist_sha256':SCI_SHA,'capability_sha256':CAP_SHA,'config_sha256':self.pin}))
        return {'objective':'Continue OC5A; decide whether its bounded exhaustive-check implementation is justified.',
                'previous_conclusion':self.pilot['records'][-1]['intent']['args'],
                'capability_request':self.cap,'capability_sha256':CAP_SHA,
                'scientist_review':self.scientist['final_text'],'scientist_sha256':SCI_SHA,
                'text_limits_utf8_bytes':{'rationale':RATIONALE_BYTES,'review_reconciliation':RECONCILIATION_BYTES,'conclusion':CONCLUSION_BYTES,'next_action':NEXT_ACTION_BYTES},
                'development_available':not (self.root/'development/LOCAL_CLAIM.json').exists() and not (self.root/'development/REVOKE').exists() and not (self.root/'STOP').exists() and time.time()<self.cfg['expires_at'],
                'development_scope':{'edit':EDIT,'frozen_oracle':ORACLE,'max_jobs':1,'corrections':0,'registry_activation':False,'promotion':False},'records':self.rows()}
    def call(self,action,args):
        with journal_lock(self.journal):
            if action=='status': require(args=={},'status takes no arguments'); return self.status()
            self.live(); rows=self.rows(); require(not (self.root/'REFUSAL.json').exists(),'prior refusal; no retry')
            try:
                require(all(r['result'] and r['result']['ok'] for r in rows) and not any(r['intent']['action']=='finish' for r in rows),'interrupted/failed/finished continuation')
                require((self.root/'REVIEW_DELIVERED.json').is_file(),'read full review and capability before deciding')
                if action=='develop':
                    require(not rows and set(args)=={'capability_sha256','rationale','review_reconciliation'} and args['capability_sha256']==CAP_SHA,'invalid Development request or replay')
                    text(args['rationale'],RATIONALE_BYTES,'rationale'); text(args['review_reconciliation'],RECONCILIATION_BYTES,'review reconciliation')
                elif action=='finish':
                    require(set(args)=={'conclusion','next_action'},'invalid finish fields'); text(args['conclusion'],CONCLUSION_BYTES,'conclusion'); text(args['next_action'],NEXT_ACTION_BYTES,'next_action')
                else: raise RuntimeError('unregistered action')
            except BaseException as e:
                fresh(self.root/'REFUSAL.json',canonical({'stage':'local_continuation_admission','reason':str(e)[:800]})); raise
            dest=self.journal/f'{len(rows)+1:02d}'; dest.mkdir(exist_ok=False)
            i={'sequence':len(rows)+1,'action':action,'args':args,'time':time.time(),'config_sha256':self.pin}; fresh(dest/'INTENT.json',canonical(i))
            r={'intent_sha256':sha(canonical(i)),'ok':False}
            try:
                if action=='develop':
                    c=self.cfg; svc=LocalDevelopment(root=self.root/'development',baseline=self.root/'development-base',grant_path=self.root/'development/GRANT.json',grant_pin=c['grant_sha256'],snapshot=self.root/'dependencies',dependency_pin=c['dependency_sha256'],python_bin=c['python'],pi_bin=c['pi'],parent_stop=self.root/'STOP',pytest_version=c['pytest_version'])
                    out=svc.execute(args['rationale'],args['review_reconciliation']); require(out['accepted'],'Development result not accepted')
                    payload=out
                else:
                    payload={'conclusion':args['conclusion'],'next_action':args['next_action'],'disposition':'PROMOTION_AUTHORITY_PENDING' if rows and rows[0]['intent']['action']=='develop' else 'HOLD'}
                self.live(); r.update(ok=True,payload=payload)
            except BaseException as e:
                r['first_failure']={'type':type(e).__name__,'reason':str(e)[:800]}; fresh(dest/'RESULT.json',canonical(r)); raise
            fresh(dest/'RESULT.json',canonical(r)); return r
    def finalize(self):
        rows=self.rows(); root=self.root/'development'; claim=root/'LOCAL_CLAIM.json'; res=root/'LOCAL_RESULT.json'
        with journal_lock(root/'authority'):
            if not (root/'REVOKE').exists(): fresh(root/'REVOKE',b'continuation closed\n')
        success=([r['intent']['action'] for r in rows]==['develop','finish'] and all(r['result'] and r['result']['ok'] for r in rows) and not (self.root/'STOP').exists() and not (self.root/'REFUSAL.json').exists())
        out={'verdict':'HOLD','records':rows,'authority_closed':True,'promotion':False,'production_launch':False,'remote_execution':False}
        if success:
            r=load(res,ceiling=2**20); d=r['dispatch']; g=load(claim,r['claim_sha256']); require(r==rows[0]['result']['payload'] and r['accepted'] is True and g['origin']=='local' and g['grant_sha256']==self.cfg['grant_sha256'] and r['capability_sha256']==CAP_SHA,'local result/claim mismatch')
            manifest=load(root/'LOCAL_MANIFEST.json',g['manifest_sha256']); require(manifest['modification_paths']==[EDIT] and manifest['base_revision']==self.cfg['baseline'],'manifest scope drift')
            require(manifest['objective']==TECHNICAL_OBJECTIVE and manifest['scientific_rationale']==rows[0]['intent']['args']['rationale'] and manifest['review_reconciliation']==rows[0]['intent']['args']['review_reconciliation'],'scientific rationale or worker objective drift')
            source=d['source_custody']; child=root/source['retained']; bundle=root/source['bundle_path']; require(child.resolve()==child and bundle.resolve()==bundle and sha(oe.read_regular(bundle,16*2**20))==source['bundle_sha256'],'candidate bundle drift')
            require(sup._git_head(child)==d['result_commit'] and not sup._git(child,'status','--porcelain','--untracked-files=all').stdout.strip() and sup._git(child,'rev-list','--parents','-n','1','HEAD').stdout.strip()==d['result_commit']+' '+self.cfg['baseline'] and sup._git(child,'diff','--name-only',self.cfg['baseline'],'HEAD').stdout.strip()==EDIT,'candidate source identity drift')
            sup._git(child,'bundle','verify',str(bundle)); sup._git(child,'fsck','--full','--no-reflogs')
            attempt=child.parent; review=load(attempt/'review/architect-final.json',d['architect_review']['evidence_sha256'],4*2**20)
            require(review['rc']==0 and not review['deadline_hit'] and review['final_text'].strip()==f"ARCHITECT_REVIEW: PASS commit={d['result_commit']}" and 0<review['usage']['totalTokens']<=1_000_000,'architect review identity or budget mismatch')
            worker=load(attempt/'WORKER_RESULT.json'); require(sha(oe.read_regular(attempt/'worker.jsonl',8*2**20))==worker['trace_sha256'],'worker trace drift')
            require(d['test_rc']==0 and len(d['test_results'])==2 and all(t['test_rc']==0 for t in d['test_results']),'test acceptance mismatch')
            require(set(r['test_log_sha256'])=={t['log'] for t in d['test_results']} and all(sha(oe.read_regular(attempt/n,2**20))==h for n,h in r['test_log_sha256'].items()),'test log custody mismatch')
            out.update(verdict='OC5B_LOCAL_DEVELOPMENT_PASS',candidate_commit=d['result_commit'],source_custody=source,worker_usage=worker['usage'],architect_usage=review['usage'],capability_sha256=CAP_SHA,claim_sha256=r['claim_sha256'])
        return out

def first_tool_failure(raw):
    """Preserve the first real harness/broker error, not the later verifier rc."""
    for number,line in enumerate(raw.splitlines(),1):
        try: d=json.loads(line)
        except ValueError: continue
        if isinstance(d,dict) and d.get('type')=='tool_execution_end' and d.get('isError'):
            content=d.get('result',{}).get('content',[])
            message=next((x.get('text','') for x in content if isinstance(x,dict) and isinstance(x.get('text'),str)), '')
            return {'stage':'OC5B_ACTUAL_PI_LOCAL_DEVELOPMENT','reason':message[:800] or 'Pi tool reported failure','tool':d.get('toolName'),'tool_call_id':d.get('toolCallId'),'trace_line':number,'event_sha256':sha(line.encode())}
    return None


def verify_trace(raw,result,registry,pin,scientist_text):
    failed=first_tool_failure(raw)
    require(failed is None, 'first tool failure: '+str(failed))
    require(registry=={'active':sorted(TOOLS),'config_sha256':pin},'live registry mismatch')
    calls=[]; replies=[]; delivered=False; settled=False; pending={}
    for line in raw.splitlines():
        try: d=json.loads(line)
        except ValueError: continue
        if not isinstance(d,dict): continue
        if d.get('type')=='tool_execution_start':
            name=d.get('toolName'); require(name in TOOLS and d['toolCallId'] not in pending,'unexpected lead tool')
            pending[d['toolCallId']]=name
            if name!=TOOLS[0]: require(delivered,'lead did not inspect full prior evidence first'); calls.append((name,d['args']))
        if d.get('type')=='tool_execution_end':
            name=pending.pop(d['toolCallId'],None); require(name==d['toolName'] and not d.get('isError'),'tool trace failed or mismatched')
            reply=json.loads(d['result']['content'][0]['text'])
            if name==TOOLS[0]:
                require(reply['scientist_review']==scientist_text and reply['capability_sha256']==CAP_SHA,'full specialist feedback absent from actual tool reply'); delivered=True
            else: replies.append(reply)
        if d.get('type')=='agent_settled': settled=not d.get('aborted',False)
    expected=[('nrg_continue_'+r['intent']['action'],r['intent']['args']) for r in result['records']]
    require(calls==expected and replies==[r['result'] for r in result['records']] and not pending and settled and delivered,'lead trace does not match continuation journal')
    usage=rd.parse_usage(raw)['usage']; require(0<usage['totalTokens']<=1_000_000 and usage['responses']>0,'lead resource policy exceeded')
    return {'usage':usage,'actual_tool_calls':len(calls),'settled':settled,'full_review_delivered':True}

def main():
    p=argparse.ArgumentParser(); p.add_argument('--config',required=True); p.add_argument('--config-sha256',required=True); p.add_argument('action',choices=['status','develop','finish','finalize']); p.add_argument('args',nargs='?',default='{}'); a=p.parse_args()
    def interrupted(sig,frame): raise RuntimeError('local broker interrupted '+str(sig))
    signal.signal(signal.SIGTERM,interrupted); signal.signal(signal.SIGHUP,interrupted)
    try:
        obj=Continuation(a.config,a.config_sha256)
        require(len(a.args.encode())<=TOOL_ARG_BYTES,'tool args too large')
        result=obj.finalize() if a.action=='finalize' else obj.call(a.action,_strict_json(a.args.encode()))
        if a.action=='finalize': fresh(obj.root/'CONTINUATION_RESULT.json',canonical(result))
        print(json.dumps(result,ensure_ascii=True)); return 0
    except BaseException as e: print(json.dumps({'ok':False,'error':str(e)[:800]})); return 2
if __name__=='__main__': raise SystemExit(main())

"""One-job authenticated Git transport adapter for the shared Science intake.

Uses existing GitTransport and PR review verification. No authority is
inferred from Git authors, request prose, or the GitHub review alone.
The local service/grant has already been selected by the trusted host.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import time

from nrg_control import pr_authority as auth
from nrg_control.science_service import (ScienceFixtureService, ScienceStop,
    MAX_REQUEST, MAX_RESULT, canonical, sha, require, SCHEMA, FIXTURE, MISSING)
from nrg_control.offline_env import read_regular
from nrg_control.transport import GitTransport

MANIFEST_PATH = 'mission/manifest.json'


class ScienceGitAdapter:
    def __init__(self, *, service: ScienceFixtureService, transport: GitTransport, client):
        require(service.origin == 'github' and transport.branch == 'main',
                'Git adapter requires a locally configured remote Science service')
        if isinstance(client, auth.GitHubReadClient):
            require(transport.remote==client.identity.remote, 'live control remote mismatch')
        self.service = service
        self.transport = transport
        self.client = client
        g = service.grant
        self.branch = f'missions/{g.grant_id}/{g.job_id}'
        self.namespace = service.job.namespace
        self.path = f'{self.namespace}/terminal/{g.job_id}.json'

    def _publish(self, path, raw):
        require(len(raw) <= MAX_RESULT, 'remote receipt exceeds limit')
        self.transport.sync()
        self.transport.verify_checkout()
        self.transport.publish_bytes(path, raw, 'science: ' + path.rsplit('/',1)[-1])
        self.transport.sync()
        require(self.transport.remote_bytes(path) == raw, 'remote receipt readback mismatch')

    def publish_ready(self):
        s = self.service
        s.preflight()
        self.client.verify_repository()
        self.transport.ensure_clone()
        self.transport.verify_checkout()
        doc = {'schema':'nrg-oc4-science-ready/1','lane':'science',
               'workspace_id':s.workspace.workspace_id,'release_id':s.workspace.release_id,
               'release_commit':s.workspace.lab_commit,'grant_id':s.grant.grant_id,
               'job_id':s.grant.job_id,'lane_grant_sha256':s.grant_sha256,
               'release_manifest_sha256':s.release_sha256,'spec_sha256':s.spec_sha256,
               'mission_schema':SCHEMA,'manifest_path':MANIFEST_PATH,'pr_head':self.branch,
               'pr_base':'main','operations':list(s.grant.operations),
               'issued_at':s.grant.issued_at,'expires_at':s.grant.expires_at,
               'namespace':self.namespace,'fixture_only':True,'production_launch':False}
        self._publish(self.namespace+'/READY.json',canonical(doc))
        return doc

    def _read_exact_manifest(self, commit):
        require(isinstance(commit,str) and auth.SHA.fullmatch(commit), 'invalid PR commit')
        t = self.transport
        t.verify_checkout()
        t._git('fetch','--no-tags','--quiet','origin',f'refs/heads/{self.branch}')
        require(t._git('rev-parse','FETCH_HEAD').stdout.strip() == commit, 'PR ref changed while fetching')
        tree = t._git('ls-tree',commit,'--',MANIFEST_PATH).stdout.strip()
        parts = tree.split('\t',1)
        require(len(parts)==2 and parts[1]==MANIFEST_PATH and parts[0].startswith('100644 blob '),
                'manifest must be one regular nonexecutable blob')
        spec = f'{commit}:{MANIFEST_PATH}'
        size = int(t._git('cat-file','-s',spec).stdout.strip())
        require(0 < size <= MAX_REQUEST, 'manifest exceeds bounded intake')
        proc = subprocess.run(['git','-C',str(t.workdir),'cat-file','blob',spec],
                              capture_output=True,timeout=t.timeout,check=True)
        require(len(proc.stdout)==size, 'manifest byte readback mismatch')
        return proc.stdout

    def _proof(self, pr_number, review_id, commit, raw):
        pr = self.client.pull(pr_number)
        review = self.client.review(pr_number, review_id)
        g = self.service.grant
        p = auth.verify_review(pr, review, expected_pr=pr_number,
            expected_head_ref=self.branch, expected_commit=commit,
            issued_at=g.issued_at, expires_at=g.expires_at)
        marker = f'NRG-MISSION-AUTHORIZATION grant={g.grant_id} job={g.job_id} manifest_sha256={sha(raw)}'
        require(p.review_id==review_id and review.get('body')==marker,'review marker/hash mismatch')
        return {'pr_number':p.pr_number,'review_id':p.review_id,'head_commit':p.commit}

    def receive_once(self):
        """Discover one exact-branch authenticated PR; never choose another job.

        Empty or not-yet-reviewed PRs leave the grant unconsumed. Conflicting
        candidate identities STOP; there is no retry of a claimed operation.
        """
        g = self.service.grant
        require(not self.service.intake.exists() and self.service.job.consumed()==0, 'fixture already consumed or interrupted; inspect, never rerun')
        require(g.is_live(), 'Science grant no longer live')
        self.client.verify_repository()
        candidates=[]
        for page in range(1,4):
            rows=self.client.pulls(page=page)
            candidates.extend(x for x in rows if x.get('head',{}).get('ref')==self.branch)
            if len(rows)<100: break
        else:
            raise ScienceStop('bounded PR discovery exceeded page limit')
        require(len(candidates)<=1,'ambiguous Science PR')
        if not candidates: return None
        pr=candidates[0]; number=pr['number']; commit=pr['head']['sha']
        # Exact Git object is read once; subsequent checks bind the same digest.
        raw=self._read_exact_manifest(commit)
        marker=f'NRG-MISSION-AUTHORIZATION grant={g.grant_id} job={g.job_id} manifest_sha256={sha(raw)}'
        reviews=[]
        for page in range(1,4):
            rows=self.client.reviews(number,page=page)
            reviews.extend(x for x in rows if x.get('body')==marker and x.get('commit_id')==commit
                           and x.get('state')=='COMMENTED' and x.get('user',{}).get('id')==auth.identity().principal_id)
            if len(rows)<100: break
        else:
            raise ScienceStop('bounded review discovery exceeded page limit')
        require(len(reviews)<=1,'ambiguous authenticated Science review')
        if not reviews: return None
        review_id=reviews[0]['id']
        def identity(): return self._proof(number,review_id,commit,raw)
        identity()
        result=self.service.execute(raw, authority_check=identity,
            publish_claim=lambda claim:self._publish(self.namespace+f'/claims/{g.job_id}.json',claim))
        self.publish_retained()
        return result

    def publish_retained(self):
        """Publication only, never re-execution; requires exact durable result."""
        s=self.service
        raw=read_regular(s.result,MAX_RESULT)
        doc=auth._strict_json(raw)
        entry=s.job.entry()
        require(entry is not None and entry.get('science_result_sha256')==sha(raw)
                and entry.get('intake_sha256')==doc.get('request_sha256')
                and sha(read_regular(s.intake,MAX_REQUEST))==doc.get('request_sha256')
                and doc.get('origin')=='github' and doc.get('grant_id')==s.grant.grant_id,
                'retained Science result identity mismatch')
        close = auth._strict_json(read_regular(s.closeout_path,MAX_RESULT))
        from nrg_control.workspaces import GrantStore
        states = {x['grant_id']:x['state'] for x in GrantStore(s.workspace).status()['grants']}
        require(close.get('result_sha256')==sha(raw) and close.get('authority_closed') is True
                and close.get('grant_id')==s.grant.grant_id and states.get(s.grant.grant_id)=='revoked',
                'fixture authority not closed')
        if 'claim_sha256' in doc:
            require(sha(read_regular(s.claim_path,MAX_RESULT))==doc['claim_sha256'],'retained claim digest mismatch')
        if 'operation_evidence_sha256' in doc:
            require(sha(read_regular(s.job.root/'operation-evidence.json',MAX_RESULT))==doc['operation_evidence_sha256'],
                    'operation evidence digest mismatch')
        self.client.verify_repository()
        # Only bounded data are exported, not local paths or exception text.
        keys=('schema','origin','request_sha256','lane_grant_sha256','release_manifest_sha256',
              'release_commit','job_id','grant_id','operation','production_launch','fixture_only',
              'accepted','remote_proof','disposition','code','scientific_verdict','consumed',
              'claim_sha256','operation_evidence_sha256','executed_operation','result','evidence_sha256',
              'capability_request_sha256')
        public={k:doc[k] for k in keys if k in doc}
        public['retained_result_sha256']=sha(raw)
        public['authority_closed']=True
        # Capability request remains data-only and is exported as its own exact bytes.
        if doc.get('disposition')=='HOLD' and doc.get('capability_request_sha256'):
            cap=read_regular(s.job.root/'capability-request.json',MAX_RESULT)
            require(sha(cap)==doc['capability_request_sha256'],'capability evidence hash mismatch')
            self._publish(self.namespace+f'/capabilities/{s.grant.job_id}.json',cap)
        self._publish(self.path,canonical(public))
        return public

"""Exercise the local authority linearization boundary using real flock."""
from contextlib import contextmanager
import threading
from test_oc4_science_intake import selected, make_service
from test_operational_offline_env import source_hashes
from nrg_control.science_service import canonical
from nrg_control import workspaces as ws


def test_revocation_before_acceptance_lock(selected,tmp_path,monkeypatch):
    s,d=make_service(selected,tmp_path/'authority','late-revocation')
    real=ws._locked
    store=ws.GrantStore(s.workspace)
    injected=False
    @contextmanager
    def lock(path):
        nonlocal injected
        if path==store.path and not injected:
            injected=True
            store.revoke(s.grant.grant_id)
        with real(path): yield
    monkeypatch.setattr(ws,'_locked',lock)
    result=s.execute(canonical(d))
    assert injected and not result['accepted'] and s.job.entry()['state']=='failed'
    assert result['first_fault']['stage']=='acceptance_authority'


def test_revocation_serialized_with_durable_decision(selected,tmp_path,monkeypatch):
    s,d=make_service(selected,tmp_path/'authority','serialized-revocation')
    store=ws.GrantStore(s.workspace)
    real=s.job.ledger.mark
    started=threading.Event(); done=threading.Event(); worker=[]; observed=[]
    def revoke():
        started.set(); store.revoke(s.grant.grant_id)
        observed.append(s.job.entry()['state']); done.set()
    def mark(*args,**kwargs):
        if 'science_result_sha256' in kwargs:
            t=threading.Thread(target=revoke,daemon=True); worker.append(t); t.start()
            assert started.wait(1)
            assert not done.wait(.1), 'revocation bypassed the acceptance lock'
        return real(*args,**kwargs)
    monkeypatch.setattr(s.job.ledger,'mark',mark)
    out=s.execute(canonical(d))
    for t in worker: t.join(3)
    assert done.is_set() and observed==['completed'] and out['accepted']
    assert next(g for g in store.status()['grants'] if g['grant_id']==s.grant.grant_id)['state']=='revoked'

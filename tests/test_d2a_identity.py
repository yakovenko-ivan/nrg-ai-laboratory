import hashlib,json,subprocess,sys
from pathlib import Path
import pytest
from nrg_control import pr_authority as auth


def test_unconfigured_process_fails_closed():
    p=subprocess.run([sys.executable,'-c','from nrg_control.pr_authority import identity; identity()'],capture_output=True,text=True)
    assert p.returncode!=0 and 'not configured' in p.stderr


def test_hash_and_identity_rebinding_refused(tmp_path):
    d={'schema':'nrg-control-identity/1','repository':'some-owner/some-control','repository_id':111,'principal_login':'some-owner','principal_id':222}
    raw=json.dumps(d).encode(); p=tmp_path/'identity.json';p.write_bytes(raw)
    with pytest.raises(auth.AuthorityError,match='digest mismatch'): auth.configure_identity(p,'0'*64)
    with pytest.raises(auth.AuthorityError,match='already pinned'): auth.configure_identity(p,hashlib.sha256(raw).hexdigest())
    p.write_text('{"schema":"nrg-control-identity/1","schema":"other"}')
    with pytest.raises(auth.AuthorityError,match='duplicate'): auth.configure_identity(p,hashlib.sha256(p.read_bytes()).hexdigest())


def test_client_repository_proof_still_requires_exact_private_identity(monkeypatch):
    b=auth.identity(); c=auth.GitHubReadClient('github_pat_'+'x'*30)
    good={'id':b.repository_id,'full_name':b.repository,'private':True,'default_branch':'main'}
    monkeypatch.setattr(c,'_get',lambda _:good);c.verify_repository()
    for key,value in [('id',1),('full_name','different/repo'),('private',False),('default_branch','other')]:
        monkeypatch.setattr(c,'_get',lambda _,k=key,v=value:dict(good,**{k:v}))
        with pytest.raises(auth.AuthorityError):c.verify_repository()

import json,hashlib
from pathlib import Path
import pytest
from nrg_control.deployment_layout import planned_roots,registry_document
from nrg_control.workspaces import WorkspaceRegistry,WorkspaceError


def test_planned_registry_pins_and_independence(tmp_path):
    roots=planned_roots(tmp_path);assert len(set(roots.values()))==5 and not any(p.exists() for p in roots.values())
    pins=dict(release_id='reviewed-release',lab_commit='a'*40,nrg_commit='b'*40,nrg_build_sha256='c'*64,science_policy_sha256='d'*64,development_policy_sha256='e'*64)
    doc=registry_document(tmp_path,**pins);r=WorkspaceRegistry(doc);s=r.by_lane('science');d=r.by_lane('development')
    assert s.nrg_commit=='b'*40 and s.nrg_build_sha256=='c'*64 and s.source_root!=d.source_root
    path=tmp_path/'registry.json';raw=json.dumps(doc).encode();path.write_bytes(raw);p=hashlib.sha256(raw).hexdigest();assert WorkspaceRegistry.load(path,expected_sha256=p).digest==p
    with pytest.raises(WorkspaceError):WorkspaceRegistry.load(path,expected_sha256='0'*64)
    with pytest.raises(WorkspaceError):registry_document(tmp_path,**dict(pins,nrg_build_sha256=None))
    doc['workspaces'][1]['venv_python']=doc['workspaces'][0]['venv_python']
    with pytest.raises(WorkspaceError):WorkspaceRegistry(doc)


def test_inert_plan_cannot_be_used_as_registry(tmp_path):
    from nrg_control.deployment_layout import staging_document,verify_staging,DORMANT
    pins=dict(lab_commit='a'*40,nrg_commit='b'*40,python_sha256='c'*64,policy_sha256='d'*64,python_version=[3,12,3],pytest_version='8.3.5')
    doc=staging_document(tmp_path,lane_pins={lane:pins for lane in ('science','development')})
    assert doc['authority']=='none' and set(doc['disabled'])==set(DORMANT)
    assert not list(tmp_path.iterdir())
    with pytest.raises(WorkspaceError): WorkspaceRegistry(doc)
    with pytest.raises(WorkspaceError,match='missing'): verify_staging(doc)
    doc['disabled']=[]
    with pytest.raises(WorkspaceError,match='mutated'): verify_staging(doc)


@pytest.fixture
def staged_fixture(tmp_path):
    """Real local Git clones; minimal isolated venvs with a test-only pytest stub.

    This checks the staging verifier, not the pinned dependency snapshot. The
    stub deliberately reports the schema-required version; actual provisioning
    is tested separately by OfflineVenvFactory, and must be repeated on host.
    """
    import subprocess,sys
    from nrg_control.deployment_layout import staging_document
    seed=tmp_path/'seed';seed.mkdir()
    def git(root,*args):
        return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
    git(seed,'init','-q');(seed/'.gitignore').write_text('/.venv/\n/.local/\n')
    git(seed,'add','.gitignore');git(seed,'-c','user.name=fixture','-c','user.email=fixture@example.invalid','commit','-qm','seed')
    commit=git(seed,'rev-parse','HEAD')
    policy=b'{"authority":"none"}'
    pins=dict(lab_commit=commit,nrg_commit=commit,python_sha256=hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest(),policy_sha256=hashlib.sha256(policy).hexdigest(),python_version=list(sys.version_info[:3]),pytest_version='8.3.5')
    doc=staging_document(tmp_path,lane_pins={lane:pins for lane in ('science','development')})
    for key in ('controller','evidence','release_store'):Path(doc[key]).mkdir(parents=True)
    for row in doc['lanes'].values():
        lab=Path(row['lab']);nrg=Path(row['nrg']);lab.parent.mkdir(exist_ok=True)
        git(tmp_path,'clone','-q','--no-hardlinks',str(seed),str(lab));nrg.parent.mkdir()
        git(tmp_path,'clone','-q','--no-hardlinks',str(seed),str(nrg))
        for key in ('runtime','state','build'):Path(row[key]).mkdir()
        venv=lab/'.venv';subprocess.run([sys.executable,'-m','venv','--copies','--without-pip',str(venv)],check=True)
        site=venv/'lib'/f'python{sys.version_info.major}.{sys.version_info.minor}'/'site-packages'
        (site/'pytest.py').write_text('__version__="8.3.5"\n')
        row['python_sha256']=hashlib.sha256(Path(row['python']).read_bytes()).hexdigest()
        path=Path(row['policy']);path.parent.mkdir(exist_ok=True);path.write_bytes(policy)
    return doc


def test_staged_layout_actual_git_and_prefix(staged_fixture):
    from nrg_control.deployment_layout import verify_staging
    assert verify_staging(staged_fixture)['verdict']=='STAGED_NON_NATIVE'


@pytest.mark.parametrize('fault', ['alternate','hardlink','dirty_nrg','wrong_policy','symlink_runtime','interpreter_drift','selected_release','wrong_prefix'])
def test_staging_refuses_drift(staged_fixture,fault):
    import os
    from nrg_control.deployment_layout import verify_staging
    doc=staged_fixture;s=doc['lanes']['science'];d=doc['lanes']['development']
    if fault=='alternate': (Path(s['nrg'])/'.git/objects/info/alternates').write_text(str(Path(d['nrg'])/'.git/objects'))
    elif fault=='hardlink':
        obj=next(p for p in (Path(d['lab'])/'.git/objects').rglob('*') if p.is_file())
        os.link(obj,Path(s['lab'])/'.git/objects/linked-object')
    elif fault=='dirty_nrg': (Path(s['nrg'])/'dirty').write_text('keep')
    elif fault=='wrong_policy':Path(s['policy']).write_text('drift')
    elif fault=='symlink_runtime':
        p=Path(s['runtime']);p.rmdir();p.symlink_to(d['runtime'])
    elif fault=='interpreter_drift':s['python_sha256']='0'*64
    elif fault=='selected_release':(Path(doc['release_store'])/'CURRENT.json').write_text('{}')
    elif fault=='wrong_prefix':
        # A regular executable with its expected digest but the wrong prefix.
        p=Path(s['python']);p.write_text('#!/bin/sh\nprintf \'["/wrong", [3,12,3], "8.3.5", "/wrong/pytest.py"]\\n\'\n');s['python_sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
    with pytest.raises(WorkspaceError):verify_staging(doc)

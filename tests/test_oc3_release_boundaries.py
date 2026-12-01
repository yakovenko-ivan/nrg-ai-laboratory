"""Frozen release boundary tests: real clone, no model or external transport."""
from pathlib import Path
import pytest
from nrg_control import releases as r
from test_a1_3b_release_adoption import make_repo, make_manifest, make_registry, make_approval, clone_fn, venv_fn


def test_active_marker_during_smoke_refuses_selection(tmp_path):
    repo, commit = make_repo(tmp_path)
    m = make_manifest(repo, commit)
    ws = make_registry(tmp_path, lab_commit=commit).by_lane('science')
    def smoke(_):
        (ws.state_root/'ACTIVE').write_text('fixture active')
        return {'verdict':'PASS'}
    with pytest.raises(r.AdoptionRefused, match='quiescent'):
        r.adopt_release(store_root=ws.release_store_root, manifest=m, approval=make_approval(m), workspace=ws, source_root=repo, quiescent=True, smoke_gate=smoke, clone_fn=clone_fn, venv_fn=venv_fn)
    assert not r.ScienceReleaseStore(ws.release_store_root).current()['installed']


def test_source_mutation_during_smoke_refuses_selection(tmp_path):
    repo, commit = make_repo(tmp_path)
    m = make_manifest(repo, commit)
    ws = make_registry(tmp_path, lab_commit=commit).by_lane('science')
    def smoke(staged):
        (Path(staged['source_root'])/'README.md').write_text('unexpected change')
        return {'verdict':'PASS'}
    with pytest.raises(r.ReleaseError, match='dirty'):
        r.adopt_release(store_root=ws.release_store_root, manifest=m, approval=make_approval(m), workspace=ws, source_root=repo, quiescent=True, smoke_gate=smoke, clone_fn=clone_fn, venv_fn=venv_fn)
    assert not r.ScienceReleaseStore(ws.release_store_root).current()['installed']


def test_rollback_refuses_changed_target(tmp_path):
    repo, commit = make_repo(tmp_path)
    m = make_manifest(repo, commit)
    ws = make_registry(tmp_path, lab_commit=commit).by_lane('science')
    out = r.adopt_release(store_root=ws.release_store_root, manifest=m, approval=make_approval(m), workspace=ws, source_root=repo, quiescent=True, smoke_gate=lambda _: {'verdict':'PASS'}, clone_fn=clone_fn, venv_fn=venv_fn)
    before = (ws.release_store_root/'CURRENT.json').read_bytes()
    (Path(out['staged']['source_root'])/'README.md').write_text('drift')
    with pytest.raises(r.ReleaseError, match='dirty'):
        r.rollback_release(store_root=ws.release_store_root, release_id=m.release_id, workspace=ws, quiescent=True)
    assert (ws.release_store_root/'CURRENT.json').read_bytes() == before

"""Trusted, bounded OC4 commissioning session, not a model-facing grant issuer.

Only two inert operations, one grant at a time. Both enter ScienceFixtureService;
there is no automatic Development dispatch, promotion, or native execution.
"""
from pathlib import Path
import secrets
import time

from nrg_control import workspaces as ws
from nrg_control.science_service import (ScienceFixtureService, FIXTURE, MISSING,
    canonical, fresh, sha, require, SCHEMA)
from nrg_control.science_transport import ScienceGitAdapter

OPERATIONS = (FIXTURE, MISSING)


def issue_fixture(*, selected, root, job_id, operation, origin, expires_at,
                  review_sha256, approval_sha256, pytest_version):
    """Host-owned mint, deliberately not exposed to the lead agent."""
    require(operation in OPERATIONS and origin in ('local', 'github'), 'fixture scope only')
    require(selected['fixture_only'] is True and selected['production_launch'] is False,
            'fixture release required')
    w = ws.Workspace.from_document(selected['workspace'])
    now = time.time()
    require(0 < expires_at-now <= 1800, 'invalid session grant window')
    grant_id = 'science-' + secrets.token_hex(12)
    root.mkdir(exist_ok=False, parents=True)
    grant_doc = {'schema':ws.LANE_GRANT_SCHEMA,'grant_id':grant_id,'workspace_id':w.workspace_id,
        'lane':'science','job_id':job_id,'base_commit':w.lab_commit,'release_id':w.release_id,
        'operations':[operation],'allowed_paths':['nrg_mission/admission.py'],
        'allowed_mission_types':['nrg-mission/1'],'limits':{'max_jobs':1,'max_wall_s':120.,'max_bytes':1024**2},
        'issued_at':now,'expires_at':expires_at,'revocable':True,
        'review_sha256':review_sha256,'readiness_sha256':approval_sha256}
    gp=root/'lane-grant.json'; gb=canonical(grant_doc); fresh(gp,gb); gh=sha(gb)
    grant=ws.LaneGrant.load(gp,expected_sha256=gh)
    mg={'issued_at':now,'expires_at':expires_at,'scope':'oc4-fixture-admission','lane':'science',
        'workspace_id':w.workspace_id,'release_id':w.release_id,'lane_grant_sha256':gh,
        'release_manifest_sha256':selected['release_manifest_sha256'],'fixture_only':True,
        'production_launch':False,'origin':origin,'launch_authority':True,'hard_caps_resolved':True}
    mgp=root/'mission-grant.json'; mgb=canonical(mg); fresh(mgp,mgb); mgh=sha(mgb)
    paths={'computing_module':w.source_root/'nrg_mission/admission.py','interface':w.source_root/'nrg_mission/spec.py'}
    spec={'schema':'nrg-mission/1','mission_id':job_id,'grant_sha256':mgh,
        'pins':{k:{'path':str(v),'sha256':sha(v.read_bytes())} for k,v in paths.items()},
        'roots':{'stage_dir':str(w.runtime_root/grant_id),'archive_dir':str(w.state_root/'archive'/grant_id)},
        'limits':{'mission_wall_s':120.,'child_external_s':5.,'child_grace_s':1.,'reference_external_s':5.,
                  'stage_bytes_cap':1024**2,'combined_bytes_cap':1024**2,'min_free_bytes':1024**2,
                  'poll_interval_s':0.1,'seal_reserve_s':1.},
        'forecast':{'payload_bytes_forecast':1024,'wall_s_forecast':1.},
        'cases':[{'case_id':'fixture','namelist':str(paths['computing_module'])}], 'inheritance':[]}
    sp=root/'spec.json'; sb=canonical(spec); fresh(sp,sb); sh=sha(sb)
    service=ScienceFixtureService(workspace=w,lane_grant_path=gp,lane_grant_sha256=gh,
        spec_path=sp,spec_sha256=sh,mission_grant_path=mgp,mission_grant_sha256=mgh,
        release_manifest_sha256=selected['release_manifest_sha256'],snapshot=Path(selected['snapshot']),
        dependency_manifest_sha256=selected['dependency_manifest_sha256'],pytest_version=pytest_version,origin=origin)
    ws.GrantStore(w).register(grant)
    return service


def close_fixture_grants(workspace):
    """Only on a session-owned, independently adopted disposable workspace."""
    gs=ws.GrantStore(workspace)
    for grant in gs.status()['grants']:
        if grant['state']!='revoked': gs.revoke(grant['grant_id'])
    status=gs.status()
    require(all(g['state']=='revoked' for g in status['grants']), 'grant closure incomplete')
    return status


def run_two(*, selected, root, expires_at, review_sha256, approval_sha256,
            pytest_version, adapter_factory, on_ready, checkpoint, poll_s=2.):
    """One accepted pure fixture, then one unsupported capability HOLD.

    adapter_factory/on_ready are trusted controller wiring, never remote data.
    No retry of a consumed job, and no second grant after first failure.
    """
    w=ws.Workspace.from_document(selected['workspace'])
    require(not ws.GrantStore(w).status()['grants'], 'session workspace already has grants')
    results=[]; fault=None; service=None
    try:
        for i,op in enumerate(OPERATIONS,1):
            checkpoint(); require(expires_at-time.time()>60,'insufficient remaining session authority')
            job_id=f'job-{i}'
            service=issue_fixture(selected=selected,root=root/'authorities'/job_id,
                job_id=job_id,operation=op,origin='github',expires_at=expires_at,
                review_sha256=review_sha256,approval_sha256=approval_sha256,pytest_version=pytest_version)
            checkpoint()  # A concurrent STOP must prevent publication or dispatch.
            adapter=adapter_factory(service)
            ready=adapter.publish_ready(); fresh(root/f'READY-{i}.json',canonical(ready))
            on_ready(i,adapter,ready)
            while True:
                checkpoint(); require(time.time()<expires_at,'Science session authority expired')
                result=adapter.receive_once()
                if result is not None: break
                time.sleep(poll_s)
            require(service.job.consumed()==1,'one claim required')
            terminal=adapter.transport.remote_bytes(adapter.path)
            require(terminal is not None,'missing terminal readback')
            item={'job_id':job_id,'grant_id':service.grant.grant_id,'namespace':adapter.namespace,
                'operation':op,'result_sha256':sha(service.result.read_bytes()),'terminal_sha256':sha(terminal),
                'disposition':result['disposition'],'accepted':result['accepted'],
                'executed_operation':result.get('executed_operation',False),
                'capability_request_sha256':result.get('capability_request_sha256')}
            results.append(item); fresh(root/f'JOB-{i}.json',canonical(item))
            if i==1:
                require(result['accepted'] and result['disposition']=='ACCEPTED' and result['scientific_verdict']=='FIXTURE_ONLY', 'first fixture not accepted')
                v=result['result']; require(v['observed_value']==(sum(map(ord,job_id))+v['expected_value'])%97,'fixture result mismatch')
            else:
                require(result['disposition']=='HOLD' and not result['accepted'] and not result['executed_operation'] and item['capability_request_sha256'], 'expected unsupported-capability HOLD missing')
            checkpoint()
    except BaseException as exc:
        fault={'stage':'science_session','job_id':service.grant.job_id if service else None,
               'error':f'{type(exc).__name__}: {str(exc)[:400]}'}
    finally:
        grants=close_fixture_grants(w)
    outcome={'schema':'nrg-oc4-science-session/1','verdict':'FIXTURE_SESSION_PASS' if fault is None and len(results)==2 else 'STOP',
        'jobs':results,'first_failure':fault,'grants':grants,'authority_closed':True,
        'fixture_only':True,'production_launch':False,'promotion':False}
    fresh(root/'SESSION_RESULT.json',canonical(outcome))
    return outcome

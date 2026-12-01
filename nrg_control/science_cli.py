"""Host-owned live transport entry; not a Pi tool and not a grant approval UI."""
import argparse
import json
import os
from pathlib import Path
import signal
import time

from nrg_control import pr_authority as auth, offline_env as oe
from nrg_control.science_service import require, sha
from nrg_control.science_session import run_two
from nrg_control.science_transport import ScienceGitAdapter
from nrg_control.transport import GitTransport


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',type=Path,required=True); p.add_argument('--config-sha256',required=True)
    p.add_argument('--auth-fd',type=int,required=True); auth.add_identity_args(p); a=p.parse_args()
    auth.configure_from_args(a)
    root=a.config.parent.resolve(strict=True)
    raw=oe.read_regular(a.config,64*1024)
    require(sha(raw)==a.config_sha256,'trusted session config hash mismatch')
    cfg=auth._strict_json(raw)
    require(set(cfg)=={'schema','fixture_sha256','review_sha256','approval_sha256','expires_at','fixture_only','production_launch','promotion'}
            and cfg['schema']=='nrg-oc4-science-session-config/1' and cfg['fixture_only'] is True
            and cfg['production_launch'] is False and cfg['promotion'] is False,'session scope mismatch')
    fixture=oe.read_regular(root/'exact-fixture/FIXTURE.json',64*1024)
    require(sha(fixture)==cfg['fixture_sha256'],'fixture config hash mismatch')
    selected=auth._strict_json(fixture)
    require(Path(selected['workspace']['root'])==root/'exact-fixture/science','session workspace outside owned root')
    with os.fdopen(a.auth_fd,'rb') as f: token=f.read(1025)
    require(len(token)<=1024,'credential input exceeds limit')
    client=auth.GitHubReadClient(token.decode('ascii'),timeout=10); del token
    client.verify_repository() # Before issuing any local execution authority.
    transport=GitTransport(root/'control',client.identity.remote,branch='main',timeout=10)
    def checkpoint():
        require(time.time()<cfg['expires_at'],'session deadline')
        require(not (root/'STOP').exists(),'local operator STOP')
    def interrupted(sig,frame): raise RuntimeError('operator/system signal '+str(sig))
    for sig in (signal.SIGTERM,signal.SIGHUP): signal.signal(sig,interrupted)
    run_two(selected=selected,root=root,expires_at=cfg['expires_at'],review_sha256=cfg['review_sha256'],
        approval_sha256=cfg['approval_sha256'],pytest_version='8.3.5',
        adapter_factory=lambda s:ScienceGitAdapter(service=s,transport=transport,client=client),
        on_ready=lambda *args:None,checkpoint=checkpoint)
    return 0

if __name__=='__main__': raise SystemExit(main())
